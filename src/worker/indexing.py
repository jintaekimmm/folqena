"""
색인 작업 큐(search_index_jobs)를 SKIP LOCKED로 가져와 파싱 결과를 청킹하고 OpenSearch에 색인한다.

작업 하나의 처리 순서:

1. 삭제한 문서면 검색 데이터 삭제 선택(chunk 삭제 또는 삭제 표시)을 반영하고 끝낸다.
   삭제하지 않은 문서는 완료·검토 필요 상태이고
   작업의 결과 위치가 문서의 현재 결과와 같은지 확인한다.
   다르면 작업을 취소한다(다시 파싱하면 결과 게시 때 같은 행이 새 결과로 다시 대기한다).
   삭제 표시만 했던 문서를 복원했고 chunk가 그대로 남아 있으면 표시만 풀고 끝낸다.
2. Garage에서 파싱 결과를 읽어 BGE-M3 토큰 기준 정책으로 청킹한다. 청킹은 스레드에서 실행한다.
3. 같은 문서의 이전 결과로 만든 chunk를 지우고, 이번 chunk를 결정적 ID로 묶음 색인한다.
   묶음마다 lease를 연장하며, 소유권을 잃으면 멈춘다.
4. 소유권이 유지된 경우에만 완료와 chunk 수를 기록한다.

시도는 최대 3번이다. OpenSearch 연결 실패·429·임베딩 모델 미준비는 잠시 뒤 다시 시도하고,
결과 형식 오류나 색인 거부는 바로 실패로 기록한다. 로그에 문서 본문을 남기지 않는다.
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from docling_core.types.doc.document import DoclingDocument
from pydantic import ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from domain.common.config import Settings
from domain.common.logging import log_event
from domain.common.reading import ReadingResult, build_reading_result
from domain.common.recognition import RecognitionResult
from domain.common.storage import ObjectStorage
from domain.models import Document, SearchIndexJob
from domain.models.search_index_job import SEARCH_INDEX_MAX_ATTEMPTS
from domain.search.chunk_index import (
    chunk_document_id,
    chunk_index_name,
    embedding_pipeline_name,
)
from domain.search.client import SearchClient, SearchRejected, SearchUnavailable
from worker.chunk_length import load_token_measure
from worker.chunking import CHUNKING_POLICY, LengthMeasure, ReviewIssue, build_chunks
from worker.loop_guard import TRANSIENT_ERRORS, TransientFailures

logger = logging.getLogger("folqena.worker.indexing")
INDEX_LEASE_SECONDS = 300
BULK_BATCH_SIZE = 16
# OpenSearch 재시작 직후 모델 자동 재배포(약 1분)를 기다릴 수 있는 간격.
RETRY_DELAY_SECONDS = 60
INDEXABLE_DOCUMENT_STATUSES = ("succeeded", "needs_review")

IndexDocuments = list[tuple[str, dict[str, Any]]]


class IndexingFailure(Exception):
    """
    고정 오류 코드로 색인 실패를 전달한다. retry가 True이면 다시 시도할 수 있다.
    """

    def __init__(self, code: str, retry: bool) -> None:
        """
        오류 코드와 재시도 여부를 저장한다.

        :param code: 고정 오류 코드.
        :param retry: 다시 시도할 수 있으면 True.
        :return: 없음.
        """

        super().__init__(code)
        self.code = code
        self.retry = retry


class IndexClaimLost(Exception):
    """
    작업 취소·lease 만료·다른 시도 인계로 현재 시도의 완료 기록 권한이 없어졌음을 나타낸다.
    """


def read_order(data: dict[str, Any], docling: DoclingDocument) -> ReadingResult:
    """
    파싱 결과의 읽기 순서를 읽는다. 읽기 순서를 저장하기 전에 만든 결과는 같은 규칙으로 다시 만든다.

    파서가 결과를 만들 때 쓰는 build_reading_result를 저장된 문서·인식 결과에 그대로 적용하므로,
    OCR을 다시 하지 않는다.

    :param data: 파싱 결과 JSON.
    :param docling: 같은 결과의 Docling 문서.
    :return: 읽기 순서.
    :raises ValidationError: 저장된 읽기 순서나 인식 결과 형식이 잘못된 경우.
    """

    if "reading" in data:
        return ReadingResult.model_validate(data["reading"])

    recognition = None
    if data.get("recognition") is not None:
        recognition = RecognitionResult.model_validate(data["recognition"])

    return build_reading_result(docling, recognition)


def linkable_issues(data: dict[str, Any]) -> list[ReviewIssue]:
    """
    chunk에 연결할 수 있는 검토 사유(식별자·분류가 있는 것)만 읽는다.

    품질 정보가 없거나(schema 1) 사유에 식별자가 없는 예전 결과는 chunk에 사유를 연결하지 않는다.
    문서의 검토 필요 상태는 DB에 그대로 남는다.

    :param data: 파싱 결과 JSON.
    :return: chunk에 연결할 검토 사유 목록.
    :raises ValidationError: 식별자가 있는 사유의 형식이 잘못된 경우.
    """

    quality = data.get("quality") or {}
    return [
        ReviewIssue.model_validate(issue)
        for issue in quality.get("issues", [])
        if "id" in issue and "category" in issue
    ]


def build_index_documents(
    payload: bytes,
    document: Document,
    result_key: str,
    measure: LengthMeasure,
    indexed_at: datetime,
) -> IndexDocuments:
    """
    파싱 결과 JSON을 청킹해 chunk 인덱스에 넣을 (문서 ID, 필드) 목록을 만든다.

    파일·네트워크를 사용하지 않는다. 임베딩 필드는 인덱스의 기본 pipeline이 채운다.

    :param payload: Garage에서 읽은 파싱 결과 JSON.
    :param document: 결과의 원래 문서 행(프로젝트·문서 ID).
    :param result_key: 이 결과의 저장 위치. 이전 결과의 chunk를 지울 때 기준이 된다.
    :param measure: 청킹 정책 단위(BGE-M3 토큰)로 길이를 재는 함수.
    :param indexed_at: 색인 시각.
    :return: chunk 순서대로의 (문서 ID, 필드) 목록.
    :raises IndexingFailure: 결과에 문서·읽기 순서·품질 정보가 없거나 형식이 잘못된 경우
        (CHUNK_SOURCE_INVALID, 재시도하지 않음).
    """

    try:
        data = json.loads(payload)
        docling = DoclingDocument.model_validate(data["document"])
        reading = read_order(data, docling)
        issues = linkable_issues(data)
    except (ValueError, KeyError, TypeError, ValidationError):
        raise IndexingFailure("CHUNK_SOURCE_INVALID", retry=False) from None

    result = build_chunks(docling, reading, issues, CHUNKING_POLICY, measure)
    timestamp = indexed_at.isoformat()
    documents: IndexDocuments = []

    for chunk in result.chunks:
        source = {
            "project_id": str(document.project_id),
            "document_id": str(document.id),
            "result_key": result_key,
            "deleted": False,
            "chunk_index": chunk.index,
            "kind": chunk.kind,
            "text": chunk.text,
            "body": chunk.body,
            "heading_path": chunk.heading_path,
            "source_refs": chunk.source_refs,
            "page_nos": chunk.page_nos,
            "review_issue_ids": chunk.review_issue_ids,
            "content_sha256": chunk.content_sha256,
            "indexed_at": timestamp,
        }
        documents.append((chunk_document_id(document.id, chunk.index), source))

    return documents


def job_condition(job: SearchIndexJob) -> list[Any]:
    """
    현재 시도가 작업을 소유하고 있는지 나타내는 조건 목록을 만든다.

    :param job: 현재 claim한 작업.
    :return: 상태·token·lease 조건.
    """

    return [
        SearchIndexJob.document_id == job.document_id,
        SearchIndexJob.generation == job.generation,
        SearchIndexJob.status == "running",
        SearchIndexJob.claim_token == job.claim_token,
        SearchIndexJob.lease_until > func.clock_timestamp(),
    ]


async def claim_index_job(engine: AsyncEngine) -> SearchIndexJob | None:
    """
    대기·만료 작업 하나를 원자적으로 가져오고 새 token과 lease를 부여한다.

    시도 상한에 이른 대기·만료 작업은 먼저 실패(RETRY_LIMIT)로 바꾼다.

    :param engine: 비동기 DB 엔진.
    :return: 소유권을 얻은 작업. 후보가 없으면 None.
    """

    available = or_(
        (SearchIndexJob.status == "queued")
        & (SearchIndexJob.next_attempt_at <= func.clock_timestamp()),
        (SearchIndexJob.status == "running")
        & (SearchIndexJob.lease_until < func.clock_timestamp()),
    )
    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            await session.execute(
                update(SearchIndexJob)
                .where(SearchIndexJob.attempts >= SEARCH_INDEX_MAX_ATTEMPTS, available)
                .values(
                    status="failed",
                    error_code="RETRY_LIMIT",
                    claim_token=None,
                    lease_until=None,
                    updated_at=func.clock_timestamp(),
                )
            )
            job = await session.scalar(
                select(SearchIndexJob)
                .where(SearchIndexJob.attempts < SEARCH_INDEX_MAX_ATTEMPTS, available)
                .order_by(SearchIndexJob.next_attempt_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if job is None:
                return None

            job.status = "running"
            job.attempts += 1
            job.claim_token = uuid4()
            job.lease_until = await session.scalar(
                select(func.clock_timestamp() + timedelta(seconds=INDEX_LEASE_SECONDS))
            )
            job.error_code = None
            job.updated_at = func.clock_timestamp()

        return job


async def extend_lease(engine: AsyncEngine, job: SearchIndexJob) -> None:
    """
    소유권이 유지된 작업의 lease를 연장한다.

    :param engine: 비동기 DB 엔진.
    :param job: 현재 claim한 작업.
    :return: 없음.
    :raises IndexClaimLost: 취소·만료·인계로 소유권이 없는 경우.
    """

    async with engine.begin() as connection:
        result = await connection.execute(
            update(SearchIndexJob)
            .where(*job_condition(job))
            .values(lease_until=func.clock_timestamp() + timedelta(seconds=INDEX_LEASE_SECONDS))
            .returning(SearchIndexJob.document_id)
        )
        if result.scalar_one_or_none() is None:
            raise IndexClaimLost


async def finish_job(
    engine: AsyncEngine, job: SearchIndexJob, status: str, chunk_count: int | None, code: str | None
) -> bool:
    """
    소유권이 유지된 작업만 완료·취소 상태와 chunk 수·오류 코드를 기록한다.

    :param engine: 비동기 DB 엔진.
    :param job: 현재 claim한 작업.
    :param status: "succeeded" 또는 "cancelled".
    :param chunk_count: 색인한 chunk 수. 취소면 None.
    :param code: 취소 사유 코드. 완료면 None.
    :return: 기록했으면 True. 소유권이 없으면 False.
    """

    async with engine.begin() as connection:
        result = await connection.execute(
            update(SearchIndexJob)
            .where(*job_condition(job))
            .values(
                status=status,
                chunk_count=chunk_count,
                error_code=code,
                claim_token=None,
                lease_until=None,
                indexed_at=func.clock_timestamp() if status == "succeeded" else None,
                updated_at=func.clock_timestamp(),
            )
            .returning(SearchIndexJob.document_id)
        )
        return result.scalar_one_or_none() is not None


async def fail_job(engine: AsyncEngine, job: SearchIndexJob, code: str, retry: bool) -> None:
    """
    소유권이 유지된 작업의 실패를 기록한다. 다시 시도할 수 있으면 시도 상한 안에서 대기시킨다.

    :param engine: 비동기 DB 엔진.
    :param job: 실패한 작업.
    :param code: 고정 오류 코드.
    :param retry: 다시 시도할 수 있으면 True.
    :return: 없음.
    """

    status = "queued" if retry and job.attempts < SEARCH_INDEX_MAX_ATTEMPTS else "failed"
    async with engine.begin() as connection:
        result = await connection.execute(
            update(SearchIndexJob)
            .where(*job_condition(job))
            .values(
                status=status,
                error_code=code,
                claim_token=None,
                lease_until=None,
                next_attempt_at=func.clock_timestamp() + timedelta(seconds=RETRY_DELAY_SECONDS),
                updated_at=func.clock_timestamp(),
            )
            .returning(SearchIndexJob.document_id)
        )
        changed = result.scalar_one_or_none() is not None

    event = "SEARCH_INDEX_CLAIM_LOST"
    if changed:
        event = "SEARCH_INDEX_RETRY_SCHEDULED" if status == "queued" else "SEARCH_INDEX_FAILED"

    log_event(
        logger,
        event,
        level=logging.WARNING if status == "queued" else logging.ERROR,
        document_id=job.document_id,
        generation=job.generation,
        attempt=job.attempts,
        error_code=code,
    )


async def load_document(engine: AsyncEngine, job: SearchIndexJob) -> Document | None:
    """
    작업의 문서 행을 읽는다.

    :param engine: 비동기 DB 엔진.
    :param job: 현재 claim한 작업.
    :return: 문서 행. 없으면 None.
    """

    async with AsyncSession(engine, expire_on_commit=False) as session:
        return await session.get(Document, job.document_id)


def is_current_source(document: Document, job: SearchIndexJob) -> bool:
    """
    작업이 가리키는 결과가 아직 문서의 현재 결과이고 문서가 색인 대상 상태인지 판단한다.

    :param document: 작업의 문서 행.
    :param job: 현재 claim한 작업.
    :return: 색인해야 하면 True.
    """

    return document.status in INDEXABLE_DOCUMENT_STATUSES and document.result_key == job.result_key


def document_query(job: SearchIndexJob) -> dict[str, Any]:
    """
    작업 문서의 모든 chunk를 고르는 조건을 만든다.

    :param job: 현재 claim한 작업.
    :return: OpenSearch 질의.
    """

    return {"term": {"document_id": str(job.document_id)}}


async def apply_deletion(search: SearchClient, job: SearchIndexJob, document: Document) -> int:
    """
    삭제한 문서의 검색 데이터를 사용자 선택대로 반영한다.

    검색 데이터 삭제를 골랐으면 chunk를 모두 지우고, 아니면 삭제 표시만 한다(임베딩 보존).

    :param search: OpenSearch 클라이언트.
    :param job: 현재 claim한 작업.
    :param document: 삭제 상태의 문서 행.
    :return: 작업에 기록할 chunk 수(지웠으면 0, 표시만 했으면 남은 chunk 수).
    """

    index = chunk_index_name(job.generation)
    if document.search_data_removed:
        await search.delete_by_query(index, document_query(job))
        return 0

    await search.set_deleted_flag(index, document_query(job), deleted=True)

    return await search.count(index, document_query(job))


async def restore_retained(search: SearchClient, job: SearchIndexJob) -> bool:
    """
    삭제 표시만 했던 chunk가 현재 결과 그대로 모두 남아 있으면 표시를 풀어 바로 되살린다.

    남은 chunk 수가 마지막으로 색인한 수와 다르면(검색 데이터를 지웠거나 일부만 남음) False를 돌려
    저장된 파싱 결과로 다시 색인하게 한다.

    :param search: OpenSearch 클라이언트.
    :param job: 현재 claim한 작업.
    :return: 표시를 풀어 복원했으면 True.
    """

    if not job.chunk_count:
        return False

    index = chunk_index_name(job.generation)
    hidden = {
        "bool": {
            "filter": [
                document_query(job),
                {"term": {"result_key": job.result_key}},
                {"term": {"deleted": True}},
            ]
        }
    }
    total = await search.count(index, document_query(job))

    if total != job.chunk_count or await search.count(index, hidden) != total:
        return False

    await search.set_deleted_flag(index, document_query(job), deleted=False)

    return True


async def index_result(
    engine: AsyncEngine,
    storage: ObjectStorage,
    search: SearchClient,
    measure: LengthMeasure,
    job: SearchIndexJob,
    document: Document,
) -> int:
    """
    저장된 파싱 결과를 읽어 청킹하고 색인한다.

    :param engine: 비동기 DB 엔진.
    :param storage: 파싱 결과를 읽을 객체 저장소.
    :param search: OpenSearch 클라이언트.
    :param measure: BGE-M3 토큰 수 측정 함수.
    :param job: 현재 claim한 작업.
    :param document: 색인할 문서 행.
    :return: 색인한 chunk 수.
    """

    payload = await storage.request("GET", job.result_key)
    documents = await asyncio.to_thread(
        build_index_documents,
        payload,
        document,
        job.result_key,
        measure,
        datetime.now().astimezone(),
    )
    await write_chunks(engine, search, job, documents)

    return len(documents)


async def write_chunks(
    engine: AsyncEngine,
    search: SearchClient,
    job: SearchIndexJob,
    documents: IndexDocuments,
) -> None:
    """
    같은 문서의 이전 결과 chunk를 지우고 이번 chunk를 묶음 색인한 뒤 refresh한다.

    묶음마다 lease를 연장한다. 같은 결과를 다시 색인하면 같은 ID를 덮어쓰므로 중복이 생기지 않는다.

    :param engine: 비동기 DB 엔진.
    :param search: OpenSearch 클라이언트.
    :param job: 현재 claim한 작업.
    :param documents: 색인할 (문서 ID, 필드) 목록.
    :return: 없음.
    :raises IndexClaimLost: 색인 도중 소유권을 잃은 경우.
    """

    index = chunk_index_name(job.generation)
    stale = {
        "bool": {
            "filter": [{"term": {"document_id": str(job.document_id)}}],
            "must_not": [{"term": {"result_key": job.result_key}}],
        }
    }
    await search.delete_by_query(index, stale)

    for start in range(0, len(documents), BULK_BATCH_SIZE):
        await extend_lease(engine, job)
        await search.bulk_index(
            index,
            embedding_pipeline_name(job.generation),
            documents[start : start + BULK_BATCH_SIZE],
        )

    await search.refresh(index)


async def process_index_job(
    engine: AsyncEngine,
    storage: ObjectStorage,
    search: SearchClient,
    measure: LengthMeasure,
    job: SearchIndexJob,
) -> None:
    """
    작업 하나를 문서 상태에 맞게 처리하고 결과를 기록한다. 예상 가능한 실패는 고정 코드로 기록한다.

    삭제한 문서는 검색 데이터 삭제 선택을 반영하고, 삭제 표시만 했던 문서를 복원하면 표시를 풀고,
    그 밖에는 현재 파싱 결과를 청킹해 색인한다.

    :param engine: 비동기 DB 엔진.
    :param storage: 파싱 결과를 읽을 객체 저장소.
    :param search: OpenSearch 클라이언트.
    :param measure: BGE-M3 토큰 수 측정 함수.
    :param job: 현재 claim한 작업.
    :return: 없음.
    """

    started = time.monotonic()
    document = await load_document(engine, job)

    if document is None or (document.deleted_at is None and not is_current_source(document, job)):
        await finish_job(engine, job, "cancelled", None, "SOURCE_CHANGED")
        log_event(
            logger,
            "SEARCH_INDEX_SKIPPED",
            document_id=job.document_id,
            generation=job.generation,
            error_code="SOURCE_CHANGED",
        )
        return

    try:
        if document.deleted_at is not None:
            event = "SEARCH_INDEX_DELETION_APPLIED"
            chunk_count = await apply_deletion(search, job, document)
        elif await restore_retained(search, job):
            event = "SEARCH_INDEX_RESTORED"
            chunk_count = job.chunk_count or 0
        else:
            event = "SEARCH_INDEX_SUCCEEDED"
            chunk_count = await index_result(engine, storage, search, measure, job, document)
    except IndexClaimLost:
        log_event(logger, "SEARCH_INDEX_CLAIM_LOST", document_id=job.document_id)
        return
    except IndexingFailure as failure:
        await fail_job(engine, job, failure.code, failure.retry)
        return
    except SearchUnavailable as error:
        await fail_job(engine, job, str(error), retry=True)
        return
    except SearchRejected as error:
        await fail_job(engine, job, str(error), retry=False)
        return
    except httpx.HTTPError:
        await fail_job(engine, job, "RESULT_READ_FAILED", retry=True)
        return
    except ValueError:
        await fail_job(engine, job, "RESULT_READ_REJECTED", retry=False)
        return

    finished = await finish_job(engine, job, "succeeded", chunk_count, None)
    log_event(
        logger,
        event if finished else "SEARCH_INDEX_CLAIM_LOST",
        document_id=job.document_id,
        generation=job.generation,
        attempt=job.attempts,
        chunks=chunk_count,
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )


async def run_indexing(engine: AsyncEngine, settings: Settings, stop: asyncio.Event) -> None:
    """
    한 번에 색인 작업 하나만 처리하고 종료 신호를 받으면 반복을 멈춘다.

    시작할 때 토크나이저 파일의 SHA256을 확인하고, 다르면 예외로 worker를 멈춘다.

    :param engine: heartbeat와 공유하는 DB 엔진.
    :param settings: 저장소·OpenSearch·토크나이저 설정.
    :param stop: 프로세스 종료 신호.
    :return: 없음.
    :raises TokenizerFileError: 토크나이저 파일이 없거나 SHA256이 다른 경우.
    """

    measure = load_token_measure(settings.search_tokenizer_path)
    storage = ObjectStorage(settings)
    search = SearchClient(settings)
    failures = TransientFailures("indexing")

    try:
        while not stop.is_set():
            # DB·Garage·OpenSearch가 잠깐 응답하지 않으면 worker를 멈추지 않고 다시 시도한다.
            try:
                job = await claim_index_job(engine)
                if job is not None:
                    await process_index_job(engine, storage, search, measure, job)
            except TRANSIENT_ERRORS as error:
                await failures.record_failure(error, stop)
                continue

            failures.record_success()
            if job is not None:
                continue

            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
            except TimeoutError:
                pass
    finally:
        await search.close()
