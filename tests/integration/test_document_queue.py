"""
실제 PostgreSQL·Garage에서 문서 claim 경쟁·lease fencing·재시도 상한·업로드 복구를 검사한다.

별도 문서 테스트 DB/bucket만 허용하며 테스트가 만든 행/객체만 정리한다.
"""

import asyncio
import hashlib
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.common.storage import ObjectStorage
from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from domain.models import Document
from tests.fixtures.accounts import insert_project
from tests.fixtures.documents import make_docx
from worker.documents import (
    claim_document,
    process_document,
    publish_result,
    recover_upload,
)
from worker.parser_process import ParserStandby

# 기본 문서 분석 설정(lease 300초 + 여유 60초)에 자동 재시도를 켠 설정과 끈 설정(기본).
RETRY_POLICY = DEFAULT_SYSTEM_SETTINGS.documents.model_copy(update={"auto_retry": True})
NO_RETRY_POLICY = DEFAULT_SYSTEM_SETTINGS.documents

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


@pytest.mark.asyncio
async def test_claim_lease_cancellation_retry_limit_and_upload_recovery() -> None:
    """
    실제 row lock·만료 인계·취소 후 CAS 거부·S3 실패 3회·중간 업로드 복구를 검증한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()

    if (
        settings.db_name != "folqena_documents_test"
        or settings.db_host != "postgres-test"
        or settings.s3_bucket != "folqena-documents-test"
    ):
        raise RuntimeError("DOCUMENT_QUEUE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    storage = ObjectStorage(settings)
    project = await insert_project(engine)
    ids = [uuid4() for _ in range(4)]
    content = make_docx()
    checksum = hashlib.sha256(content).hexdigest()
    old = datetime(2000, 1, 1, tzinfo=UTC)

    try:
        async with engine.begin() as connection:
            for number, document_id in enumerate(ids):
                await connection.execute(
                    insert(Document).values(
                        id=document_id,
                        job_id=uuid4(),
                        project_id=project,
                        idempotency_key=uuid4(),
                        filename="contract.docx",
                        checksum=checksum,
                        size_bytes=len(content),
                        object_key=f"projects/{project}/documents/{document_id}/original.docx",
                        status="queued" if number < 2 else "uploading",
                        attempts=0,
                        created_at=old + timedelta(seconds=number),
                        updated_at=old,
                    )
                )

        claims = await asyncio.gather(
            claim_document(engine, RETRY_POLICY),
            claim_document(engine, RETRY_POLICY),
        )
        first, second = claims
        assert first is not None and second is not None
        assert {first.id, second.id} == set(ids[:2])
        assert first.claim_token != second.claim_token

        async with engine.begin() as connection:
            await connection.execute(
                update(Document).where(Document.id == first.id).values(lease_until=old)
            )

        replacement = await claim_document(engine, RETRY_POLICY)
        assert replacement is not None and replacement.id == first.id
        assert replacement.claim_token != first.claim_token and replacement.attempts == 2
        key = f"projects/{project}/documents/{first.id}/results/late.json"
        assert not await publish_result(engine, first, key)

        async with engine.begin() as connection:
            await connection.execute(
                update(Document)
                .where(Document.id == replacement.id)
                .values(status="cancelled", claim_token=None, lease_until=None)
            )

        assert not await publish_result(engine, replacement, key)

        # 실제 lease/token으로만 검토 필요 결과를 게시하고 같은 시도의 늦은 덮어쓰기를 차단한다.
        async with engine.begin() as connection:
            await connection.execute(
                update(Document)
                .where(Document.id == replacement.id)
                .values(
                    status="running",
                    claim_token=replacement.claim_token,
                    lease_until=datetime.now(UTC) + timedelta(seconds=60),
                )
            )

        assert await publish_result(engine, replacement, key, needs_review=True)
        assert not await publish_result(engine, replacement, key)
        async with engine.connect() as connection:
            state = await connection.execute(
                select(Document.status, Document.error_code).where(Document.id == replacement.id)
            )
            assert state.one() == ("needs_review", "OCR_REVIEW_REQUIRED")

        # 존재하지 않는 원본에 실제 GET을 보내며 세 번 안에서 실패해야 한다.
        await process_document(engine, storage, second, settings, RETRY_POLICY, ParserStandby())

        for attempt in (2, 3):
            async with engine.begin() as connection:
                await connection.execute(
                    update(Document).where(Document.id == second.id).values(next_attempt_at=old)
                )

            retry = await claim_document(engine, RETRY_POLICY)
            assert retry is not None and retry.id == second.id and retry.attempts == attempt
            await process_document(engine, storage, retry, settings, RETRY_POLICY, ParserStandby())

        async with engine.connect() as connection:
            status = await connection.execute(
                select(Document.status, Document.attempts).where(Document.id == second.id)
            )
            assert status.one() == ("failed", 3)

        recovered_key = f"projects/{project}/documents/{ids[2]}/original.docx"
        await storage.request("PUT", recovered_key, content)
        await recover_upload(engine, storage)
        await recover_upload(engine, storage)

        async with engine.connect() as connection:
            statuses = dict(
                (
                    await connection.execute(
                        select(Document.id, Document.status).where(Document.id.in_(ids[2:]))
                    )
                ).all()
            )
            assert statuses[ids[2]] == "queued"
            assert statuses[ids[3]] == "failed"
    finally:
        for document_id in ids[2:]:
            await storage.request(
                "DELETE", f"projects/{project}/documents/{document_id}/original.docx"
            )

        async with engine.begin() as connection:
            await connection.execute(
                delete(Document).where(Document.id.in_(ids), Document.project_id == project)
            )

        await engine.dispose()


@pytest.mark.asyncio
async def test_failures_are_final_without_auto_retry() -> None:
    """
    자동 재시도를 끄면(기본) lease가 끝난 분석 중 문서는 WORKER_INTERRUPTED로, 저장소 오류 문서는
    첫 시도에서 바로 실패로 남고 다시 가져가지 않는지 검증한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()

    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("DOCUMENT_QUEUE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    storage = ObjectStorage(settings)
    project = await insert_project(engine)
    ids = [uuid4() for _ in range(2)]
    old = datetime(2000, 1, 1, tzinfo=UTC)

    try:
        async with engine.begin() as connection:
            for number, document_id in enumerate(ids):
                await connection.execute(
                    insert(Document).values(
                        id=document_id,
                        job_id=uuid4(),
                        project_id=project,
                        idempotency_key=uuid4(),
                        filename="missing.docx",
                        checksum="0" * 64,
                        size_bytes=1,
                        # 올리지 않은 원본이라 GET이 404로 실패한다(저장소 오류 경로).
                        object_key=f"projects/{project}/documents/{document_id}/original.docx",
                        status="queued",
                        attempts=0,
                        created_at=old + timedelta(seconds=number),
                        updated_at=old,
                    )
                )

        interrupted = await claim_document(engine, NO_RETRY_POLICY)
        assert interrupted is not None and interrupted.id == ids[0]
        async with engine.begin() as connection:
            await connection.execute(
                update(Document).where(Document.id == interrupted.id).values(lease_until=old)
            )

        storage_failure = await claim_document(engine, NO_RETRY_POLICY)
        assert storage_failure is not None and storage_failure.id == ids[1]
        await process_document(
            engine, storage, storage_failure, settings, NO_RETRY_POLICY, ParserStandby()
        )

        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    select(
                        Document.id, Document.status, Document.error_code, Document.attempts
                    ).where(Document.id.in_(ids))
                )
            ).all()

        states = {row.id: (row.status, row.error_code, row.attempts) for row in rows}
        assert states == {
            ids[0]: ("failed", "WORKER_INTERRUPTED", 1),
            ids[1]: ("failed", "OBJECT_STORAGE_UNAVAILABLE", 1),
        }
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                delete(Document).where(Document.id.in_(ids), Document.project_id == project)
            )

        await engine.dispose()
