"""
실제 PostgreSQL에서 검색 인덱스 세대 전환 명령의
작업 대기·재대기·완료 판정·이전 세대 정리를 검사한다.

OpenSearch·Garage에 접속하지 않는다. 별도 문서 테스트 DB만 허용한다.
다른 테스트가 남긴 문서가 있어도 판정이 흔들리지 않도록, 테스트가 만든 문서 행만 직접 확인하고
완료 판정은 테스트 전후 차이로 비교한다.
이전 세대 작업 정리(retire_old_jobs)는 문서 테스트 DB 전체의 이전 세대 행을 지운다.
끝나면 테스트가 만든 문서(작업은 cascade)만 지운다.
"""

import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import Document, SearchIndexJob
from domain.search.chunk_index import CHUNK_INDEX_GENERATION
from provision.search_generation import enqueue_jobs, readiness, retire_old_jobs
from tests.fixtures.accounts import insert_project

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]
OLD = datetime(2000, 1, 1, tzinfo=UTC)


async def add_document(
    engine: AsyncEngine, project: UUID, status: str, result_key: str | None, deleted: bool
) -> UUID:
    """
    합성 문서 행 하나를 만든다.

    :param engine: 비동기 DB 엔진.
    :param project: 합성 프로젝트 ID.
    :param status: 문서 처리 상태.
    :param result_key: 파싱 결과 위치. 없으면 None.
    :param deleted: True면 검색 데이터를 남긴 삭제 상태로 만든다.
    :return: 만든 문서 ID.
    """

    document_id = uuid4()
    async with engine.begin() as connection:
        await connection.execute(
            insert(Document).values(
                id=document_id,
                job_id=uuid4(),
                project_id=project,
                idempotency_key=uuid4(),
                filename="synthetic.docx",
                checksum="0" * 64,
                size_bytes=1,
                object_key=f"projects/{project}/documents/{document_id}/original.docx",
                status=status,
                attempts=1,
                next_attempt_at=OLD,
                result_key=result_key,
                deleted_at=OLD if deleted else None,
                search_data_removed=False if deleted else None,
                created_at=OLD,
                updated_at=OLD,
            )
        )

    return document_id


async def target_jobs(engine: AsyncEngine, ids: list[UUID]) -> dict[UUID, tuple[str, str]]:
    """
    테스트 문서의 대상 세대 작업 상태와 결과 위치를 읽는다.

    :param engine: 비동기 DB 엔진.
    :param ids: 테스트 문서 ID.
    :return: 문서 ID별 (상태, 결과 위치).
    """

    query = select(SearchIndexJob.document_id, SearchIndexJob.status, SearchIndexJob.result_key)
    query = query.where(
        SearchIndexJob.document_id.in_(ids), SearchIndexJob.generation == CHUNK_INDEX_GENERATION
    )

    async with engine.connect() as connection:
        rows = (await connection.execute(query)).all()

    return {document_id: (status, key) for document_id, status, key in rows}


async def set_job(engine: AsyncEngine, document_id: UUID, status: str, chunks: int | None) -> None:
    """
    테스트 문서의 대상 세대 작업 상태와 chunk 수를 바꾼다(worker 처리 결과 흉내).

    :param engine: 비동기 DB 엔진.
    :param document_id: 테스트 문서 ID.
    :param status: 기록할 상태.
    :param chunks: 기록할 chunk 수.
    :return: 없음.
    """

    async with engine.begin() as connection:
        await connection.execute(
            update(SearchIndexJob)
            .where(
                SearchIndexJob.document_id == document_id,
                SearchIndexJob.generation == CHUNK_INDEX_GENERATION,
            )
            .values(status=status, chunk_count=chunks)
        )


@pytest.mark.asyncio
async def test_generation_enqueue_readiness_and_retire() -> None:
    """
    파싱 결과가 있는 문서(삭제 문서 포함)만 대상 세대 작업을 받고,
    재실행은 성공 작업을 건드리지 않으며
    실패·결과 변경 작업만 다시 대기시키는지, 완료 판정이 결과 위치까지 비교하는지,
    이전 세대 작업 행만 지우는지 확인한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()
    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("SEARCH_GENERATION_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    project = await insert_project(engine)
    ids: list[UUID] = []

    try:
        base_unfinished, base_chunks = await readiness(engine)
        current = await add_document(engine, project, "succeeded", "r/a.json", deleted=False)
        review = await add_document(engine, project, "needs_review", "r/b.json", deleted=False)
        deleted = await add_document(engine, project, "succeeded", "r/c.json", deleted=True)
        failed = await add_document(engine, project, "failed", None, deleted=False)
        ids = [current, review, deleted, failed]

        # 이전 세대 행은 정리 대상이다.
        async with engine.begin() as connection:
            await connection.execute(
                insert(SearchIndexJob).values(
                    document_id=current,
                    generation=CHUNK_INDEX_GENERATION - 1,
                    result_key="r/a.json",
                    status="succeeded",
                    next_attempt_at=OLD,
                    created_at=OLD,
                    updated_at=OLD,
                )
            )

        assert (await readiness(engine))[0] == base_unfinished + 3

        # 파싱 결과가 있는 세 문서만 작업을 받는다. 결과 없는 실패 문서는 대상이 아니다.
        assert await enqueue_jobs(engine) >= 3
        jobs = await target_jobs(engine, ids)
        assert set(jobs) == {current, review, deleted}
        assert {status for status, _ in jobs.values()} == {"queued"}

        # 성공한 작업은 재실행해도 그대로이고, 완료 수와 chunk 합에 반영된다.
        await set_job(engine, current, "succeeded", 3)
        await set_job(engine, review, "succeeded", 2)
        await set_job(engine, deleted, "succeeded", 0)
        await enqueue_jobs(engine)
        assert {status for status, _ in (await target_jobs(engine, ids)).values()} == {"succeeded"}
        assert await readiness(engine) == (base_unfinished, base_chunks + 5)

        # 결과 위치가 바뀐 문서는 미완료로 세고, 재실행이 새 결과로 다시 대기시킨다.
        async with engine.begin() as connection:
            await connection.execute(
                update(Document).where(Document.id == review).values(result_key="r/b2.json")
            )

        assert (await readiness(engine))[0] == base_unfinished + 1
        await set_job(engine, current, "failed", None)
        await enqueue_jobs(engine)
        jobs = await target_jobs(engine, ids)
        assert jobs[review] == ("queued", "r/b2.json")
        assert jobs[current] == ("queued", "r/a.json")
        assert jobs[deleted][0] == "succeeded"

        # 이전 세대 행만 지우고 대상 세대 행은 남긴다.
        assert await retire_old_jobs(engine) >= 1
        async with engine.connect() as connection:
            remaining = (
                await connection.execute(
                    select(SearchIndexJob.generation).where(SearchIndexJob.document_id == current)
                )
            ).scalars()
            assert list(remaining) == [CHUNK_INDEX_GENERATION]
    finally:
        if ids:
            async with engine.begin() as connection:
                await connection.execute(delete(Document).where(Document.id.in_(ids)))

        await engine.dispose()
