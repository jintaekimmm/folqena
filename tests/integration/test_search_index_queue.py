"""
실제 PostgreSQL에서 검색 색인 작업의 등록·재등록·claim 경쟁·lease 인계·재시도 상한과
결과가 바뀐 작업의 원본 확인을 검사한다.

OpenSearch·Garage에 접속하지 않는다. 별도 문서 테스트 DB만 허용하며 테스트가 만든 행만 정리한다.
"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from domain.models import Document, SearchIndexJob
from tests.fixtures.accounts import insert_project
from worker.documents import claim_document, publish_result
from worker.indexing import (
    claim_index_job,
    fail_job,
    finish_job,
    is_current_source,
    load_document,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]
OLD = datetime(2000, 1, 1, tzinfo=UTC)
# 기본 분석 제한 시간에 자동 재시도를 켠 설정(lease 만료 작업을 다시 가져간다).
RETRY_POLICY = DEFAULT_SYSTEM_SETTINGS.documents.model_copy(update={"auto_retry": True})


@pytest.mark.asyncio
async def test_index_job_enqueue_claim_lease_retry_and_source_change() -> None:
    """
    파싱 결과 게시가 색인 작업을 만들고 재파싱이 같은 행을 새 결과로 되돌리는지, claim·lease·
    재시도 상한·결과 변경 취소가 파싱 큐와 같은 규칙으로 동작하는지 확인한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()
    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("SEARCH_INDEX_QUEUE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    project = await insert_project(engine)
    ids = [uuid4(), uuid4()]

    try:
        async with engine.begin() as connection:
            for number, document_id in enumerate(ids):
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
                        status="queued",
                        attempts=0,
                        next_attempt_at=OLD - timedelta(days=1),
                        created_at=OLD - timedelta(days=1, seconds=-number),
                        updated_at=OLD,
                    )
                )

        # 파싱 결과 게시가 같은 트랜잭션에서 색인 작업을 만든다.
        first_key = f"projects/{project}/documents/{ids[0]}/results/a.json"
        for document_id in ids:
            parse = await claim_document(engine, RETRY_POLICY)
            assert parse is not None and parse.id == document_id
            key = f"projects/{project}/documents/{document_id}/results/a.json"
            assert await publish_result(engine, parse, key)

        async with engine.begin() as connection:
            await connection.execute(
                update(SearchIndexJob)
                .where(SearchIndexJob.document_id.in_(ids))
                .values(next_attempt_at=OLD)
            )

        # 두 worker가 동시에 가져가도 서로 다른 작업을 받는다.
        first, second = await asyncio.gather(claim_index_job(engine), claim_index_job(engine))
        assert first is not None and second is not None
        assert {first.document_id, second.document_id} == set(ids)
        assert first.claim_token != second.claim_token
        assert first.status == "running" and first.attempts == 1

        # lease가 끝나면 다른 시도가 인계받고, 이전 시도는 완료를 기록하지 못한다.
        async with engine.begin() as connection:
            await connection.execute(
                update(SearchIndexJob)
                .where(SearchIndexJob.document_id == first.document_id)
                .values(lease_until=OLD)
            )

        replacement = await claim_index_job(engine)
        assert replacement is not None and replacement.document_id == first.document_id
        assert replacement.attempts == 2
        assert not await finish_job(engine, first, "succeeded", 3, None)
        assert await finish_job(engine, replacement, "succeeded", 3, None)

        # 재시도 가능한 실패는 시도 상한 안에서만 다시 대기하고, 상한 뒤에는 실패로 남는다.
        await fail_job(engine, second, "SEARCH_UNAVAILABLE", retry=True)
        for attempt in (2, 3):
            async with engine.begin() as connection:
                await connection.execute(
                    update(SearchIndexJob)
                    .where(SearchIndexJob.document_id == second.document_id)
                    .values(next_attempt_at=OLD)
                )

            retry = await claim_index_job(engine)
            assert retry is not None and retry.document_id == second.document_id
            assert retry.attempts == attempt
            await fail_job(engine, retry, "SEARCH_UNAVAILABLE", retry=True)

        async with engine.connect() as connection:
            state = await connection.execute(
                select(SearchIndexJob.status, SearchIndexJob.attempts).where(
                    SearchIndexJob.document_id == second.document_id
                )
            )
            assert state.one() == ("failed", 3)

        # 다시 파싱해 결과가 바뀌면 같은 행이 새 결과 위치로 초기화되어 대기한다.
        async with engine.begin() as connection:
            await connection.execute(
                update(Document)
                .where(Document.id == ids[0])
                .values(status="queued", attempts=0, next_attempt_at=OLD - timedelta(days=1))
            )

        reparse = await claim_document(engine, RETRY_POLICY)
        assert reparse is not None and reparse.id == ids[0]
        second_key = f"projects/{project}/documents/{ids[0]}/results/b.json"
        assert await publish_result(engine, reparse, second_key)
        async with engine.connect() as connection:
            row = await connection.execute(
                select(
                    SearchIndexJob.result_key, SearchIndexJob.status, SearchIndexJob.attempts
                ).where(SearchIndexJob.document_id == ids[0])
            )
            assert row.one() == (second_key, "queued", 0)

        # 작업이 가리키는 결과가 문서의 현재 결과가 아니면 원본 문서를 돌려주지 않는다.
        stale = SearchIndexJob(document_id=ids[0], generation=1, result_key=first_key)
        current = SearchIndexJob(document_id=ids[0], generation=1, result_key=second_key)
        reparsed = await load_document(engine, current)
        assert reparsed is not None
        assert not is_current_source(reparsed, stale)
        assert is_current_source(reparsed, current)
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete(Document).where(Document.project_id == project))

        await engine.dispose()
