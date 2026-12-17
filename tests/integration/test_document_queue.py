"""
실제 PostgreSQL·Garage에서 문서 claim 경쟁·lease fencing·재시도 상한·업로드 복구를 검사한다.

별도 문서 테스트 DB/bucket만 허용하며 테스트가 만든 행/객체만 정리한다.
"""

import asyncio
import hashlib
import json
import logging
import os
from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.common.logging import EventFormatter
from domain.common.storage import ObjectStorage
from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from domain.models import Document
from tests.fixtures.accounts import insert_project
from tests.fixtures.documents import make_docx
from tests.fixtures.pdf import make_pdf
from tests.fixtures.recognition import recognition_fixture
from worker.documents import (
    claim_document,
    extend_lease,
    process_document,
    publish_result,
    recover_upload,
    save_page_progress,
)
from worker.parser_process import ParserStandby
from worker.result_view import (
    RESULT_VIEW_INVALID,
    RESULT_VIEW_VERSION,
    add_stored_view,
    results_without_view,
    save_view_version,
)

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


@pytest.mark.asyncio
async def test_lease_extension_only_grows_and_requires_current_claim() -> None:
    """
    쪽수 보고 뒤 lease 연장이 현재 claim에서만 되고, 더 짧은 연장은 lease를 줄이지 않는지 검증한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()

    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("DOCUMENT_QUEUE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    project = await insert_project(engine)
    document_id = uuid4()
    old = datetime(2000, 1, 1, tzinfo=UTC)

    try:
        async with engine.begin() as connection:
            await connection.execute(
                insert(Document).values(
                    id=document_id,
                    job_id=uuid4(),
                    project_id=project,
                    idempotency_key=uuid4(),
                    filename="pages.pdf",
                    checksum="0" * 64,
                    size_bytes=1,
                    object_key=f"projects/{project}/documents/{document_id}/original.pdf",
                    status="queued",
                    attempts=0,
                    created_at=old,
                    updated_at=old,
                )
            )

        claimed = await claim_document(engine, NO_RETRY_POLICY)
        assert claimed is not None and claimed.id == document_id
        assert claimed.lease_until is not None
        first_lease = claimed.lease_until

        assert await extend_lease(engine, claimed, 3600)
        async with engine.connect() as connection:
            extended = await connection.scalar(
                select(Document.lease_until).where(Document.id == document_id)
            )

        assert extended is not None
        assert extended - first_lease > timedelta(seconds=3000)

        # 더 짧은 연장은 이미 늘린 lease를 줄이지 않는다.
        assert await extend_lease(engine, claimed, 10)
        async with engine.connect() as connection:
            unchanged = await connection.scalar(
                select(Document.lease_until).where(Document.id == document_id)
            )

        assert unchanged == extended

        # 다른 worker가 가져간 뒤(토큰이 바뀜)에는 늘리지 않는다.
        async with engine.begin() as connection:
            await connection.execute(
                update(Document).where(Document.id == document_id).values(claim_token=uuid4())
            )

        assert not await extend_lease(engine, claimed, 3600)
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                delete(Document).where(Document.id == document_id, Document.project_id == project)
            )

        await engine.dispose()


@pytest.mark.asyncio
async def test_page_progress_needs_current_claim_and_resets_on_next_claim() -> None:
    """
    진행 쪽수는 현재 claim에서만 쓰이고, 다른 claim·범위 밖 값은 거부되며, 다음 시도를 가져가면
    지워지는지 검증한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()

    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("DOCUMENT_QUEUE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    project = await insert_project(engine)
    document_id = uuid4()
    old = datetime(2000, 1, 1, tzinfo=UTC)

    try:
        async with engine.begin() as connection:
            await connection.execute(
                insert(Document).values(
                    id=document_id,
                    job_id=uuid4(),
                    project_id=project,
                    idempotency_key=uuid4(),
                    filename="pages.pdf",
                    checksum="0" * 64,
                    size_bytes=1,
                    object_key=f"projects/{project}/documents/{document_id}/original.pdf",
                    status="queued",
                    attempts=0,
                    created_at=old,
                    updated_at=old,
                )
            )

        claimed = await claim_document(engine, NO_RETRY_POLICY)
        assert claimed is not None and claimed.id == document_id

        await save_page_progress(engine, claimed, 3, 12)
        async with engine.connect() as connection:
            saved = (
                await connection.execute(
                    select(Document.parse_pages_done, Document.parse_pages_total).where(
                        Document.id == document_id
                    )
                )
            ).one()

        assert tuple(saved) == (3, 12)

        # 마친 쪽수가 전체 쪽수를 넘으면 DB CHECK 제약이 거부한다.
        with pytest.raises(IntegrityError):
            await save_page_progress(engine, claimed, 13, 12)

        # 다른 worker가 가져간 뒤(토큰이 바뀜)에는 쓰지 않는다.
        async with engine.begin() as connection:
            await connection.execute(
                update(Document).where(Document.id == document_id).values(claim_token=uuid4())
            )

        await save_page_progress(engine, claimed, 5, 12)
        async with engine.connect() as connection:
            unchanged = await connection.scalar(
                select(Document.parse_pages_done).where(Document.id == document_id)
            )

        assert unchanged == 3

        # 다음 시도를 가져가면 이전 시도의 진행 쪽수를 지운다.
        async with engine.begin() as connection:
            await connection.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(status="queued", lease_until=None, next_attempt_at=old)
            )

        again = await claim_document(engine, NO_RETRY_POLICY)
        assert again is not None and again.id == document_id
        async with engine.connect() as connection:
            reset = (
                await connection.execute(
                    select(Document.parse_pages_done, Document.parse_pages_total).where(
                        Document.id == document_id
                    )
                )
            ).one()

        assert tuple(reset) == (None, None)
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                delete(Document).where(Document.id == document_id, Document.project_id == project)
            )

        await engine.dispose()


@pytest.mark.asyncio
async def test_parser_reports_pdf_page_count_to_worker() -> None:
    """
    실제 파서 자식이 3쪽 PDF의 쪽수를 PDF_PAGES_COUNTED로 알리고,
    worker가 받아 문서를 정상 게시하는지 검증한다.

    이 PDF는 0.5초 안에 끝나 worker의 확인 주기 전에 자식이 끝나므로 제한 시간 연장은 일어나지
    않을 수 있다(끝난 문서는 늘릴 필요가 없다). 연장 계산은 단위 검사(test_parse_deadline)가 맡는다.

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

    policy = NO_RETRY_POLICY.model_copy(
        update={"parse_timeout_seconds": 60, "parse_timeout_per_page_seconds": 30}
    )
    engine = create_database_engine(settings)
    storage = ObjectStorage(settings)
    project = await insert_project(engine)
    document_id = uuid4()
    content = make_pdf(pages=3)
    object_key = f"projects/{project}/documents/{document_id}/original.pdf"
    old = datetime(2000, 1, 1, tzinfo=UTC)
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(EventFormatter())
    logger = logging.getLogger("folqena")
    original_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    try:
        await storage.request("PUT", object_key, content)
        async with engine.begin() as connection:
            await connection.execute(
                insert(Document).values(
                    id=document_id,
                    job_id=uuid4(),
                    project_id=project,
                    idempotency_key=uuid4(),
                    filename="pages.pdf",
                    checksum=hashlib.sha256(content).hexdigest(),
                    size_bytes=len(content),
                    object_key=object_key,
                    status="queued",
                    attempts=0,
                    created_at=old,
                    updated_at=old,
                )
            )

        claimed = await claim_document(engine, policy)
        assert claimed is not None and claimed.id == document_id
        await process_document(engine, storage, claimed, settings, policy, ParserStandby())

        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    select(Document.status, Document.result_key).where(Document.id == document_id)
                )
            ).one()

        assert row.status == "succeeded"
        records = [json.loads(line) for line in stream.getvalue().splitlines()]
        counted = [record for record in records if record["event"] == "PDF_PAGES_COUNTED"]
        assert len(counted) == 1
        assert counted[0]["total_pages"] == 3
    finally:
        logger.removeHandler(handler)
        logger.setLevel(original_level)
        handler.close()
        await storage.request("DELETE", object_key)

        async with engine.connect() as connection:
            result_key = await connection.scalar(
                select(Document.result_key).where(Document.id == document_id)
            )

        if result_key is not None:
            await storage.request("DELETE", result_key)

        async with engine.begin() as connection:
            await connection.execute(
                delete(Document).where(Document.id == document_id, Document.project_id == project)
            )

        await engine.dispose()


@pytest.mark.asyncio
async def test_stored_results_receive_view_fields_once() -> None:
    """
    예전 결과에 화면용 항목을 채우고, 잘못됐거나 없는 결과는 다시 시도하지 않는지 확인한다.

    정상 결과·깨진 결과·객체 없는 결과를 만든다. 그사이 다시 분석돼 결과 위치가 바뀐 문서에는
    버전을 기록하지 않아야 한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()
    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("DOCUMENT_QUEUE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    storage = ObjectStorage(settings)
    project = await insert_project(engine)
    valid, broken, missing = (uuid4() for _ in range(3))
    keys = {
        document_id: f"projects/{project}/documents/{document_id}/results/old.json"
        for document_id in (valid, broken, missing)
    }
    document, recognition = recognition_fixture()
    payload = {
        "schema_version": 3,
        "quality": {"status": "needs_review"},
        "document": document.export_to_dict(),
        "recognition": recognition.model_dump(mode="json"),
    }
    now = datetime.now(UTC)

    try:
        async with engine.begin() as connection:
            for document_id, result_key in keys.items():
                await connection.execute(
                    insert(Document).values(
                        id=document_id,
                        job_id=uuid4(),
                        project_id=project,
                        idempotency_key=uuid4(),
                        filename="old.pdf",
                        checksum="0" * 64,
                        size_bytes=1,
                        object_key=f"projects/{project}/documents/{document_id}/original.pdf",
                        result_key=result_key,
                        status="needs_review",
                        attempts=1,
                        created_at=now,
                        updated_at=now,
                    )
                )

        await storage.request("PUT", keys[valid], json.dumps(payload).encode())
        await storage.request("PUT", keys[broken], b'{"schema_version": 3}')
        assert set(keys.items()) <= set(await results_without_view(engine))
        assert not await save_view_version(engine, valid, "projects/other.json", 1)

        for document_id, result_key in keys.items():
            await add_stored_view(engine, storage, document_id, result_key)

        async with engine.connect() as connection:
            rows = await connection.execute(
                select(Document.id, Document.result_view_version).where(Document.id.in_(keys))
            )
            assert {document_id: version for document_id, version in rows} == {
                valid: RESULT_VIEW_VERSION,
                broken: RESULT_VIEW_INVALID,
                missing: RESULT_VIEW_INVALID,
            }

        assert not set(keys.items()) & set(await results_without_view(engine))
        stored = json.loads(await storage.request("GET", keys[valid]))
        assert stored["reading_source"] == "derived"
        assert "unlocated_review" in stored
        assert {name: stored[name] for name in payload} == payload
    finally:
        for result_key in (keys[valid], keys[broken]):
            await storage.request("DELETE", result_key)

        async with engine.begin() as connection:
            await connection.execute(delete(Document).where(Document.project_id == project))

        await engine.dispose()
