"""
PostgreSQL 작업을 SKIP LOCKED로 가져와 원본 검증·Docling 격리 실행·결과 게시를 비동기로 처리한다.

분석 제한 시간과 실패 문서 자동 재시도 여부는 관리 화면의 시스템 설정(system_settings)을 문서를
가져갈 때마다 읽어 정한다. PDF는 파서 자식이 쪽수를 알려 오면 쪽당 추가 시간만큼 제한 시간과
lease를 한 번 늘린다. 자동 재시도를 켜면 일시 오류·worker 중단으로 끊긴 문서를 최대 3번까지
다시 처리하고, 끄면(기본) 그 문서를 바로 실패로 남긴다.
lease/token이 다른 작업과 취소한 작업에는 늦은 결과를 게시하지 않는다.
"""

import asyncio
import hashlib
import logging
import re
import resource
import signal
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path, PurePath
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

import httpx
from docling_core.types.doc.document import DoclingDocument
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from domain.common.config import Settings
from domain.common.logging import log_event
from domain.common.reading import ReadingResult
from domain.common.recognition import RecognitionResult
from domain.common.storage import ObjectStorage
from domain.common.system_settings import (
    DOCUMENT_MAX_ATTEMPTS,
    DocumentSettings,
    load_system_settings,
)
from domain.models import Document, SearchIndexJob
from domain.search.chunk_index import CHUNK_INDEX_GENERATION
from worker.loop_guard import TRANSIENT_ERRORS, TransientFailures
from worker.parse_limits import parse_limits_of, parse_timeout_for_pages
from worker.parser_process import ParserRequest, ParserStandby, stop_parser
from worker.progress import PREFIX, ParserProgress
from worker.result_view import RESULT_VIEW_VERSION, add_view_fields

logger = logging.getLogger("folqena.worker.documents")
# 원본 내려받기·결과 올리기에 쓰는 시간(초).
# 문서 하나의 전체 처리 제한 시간 = 분석 제한 시간 + 이 값.
DOCUMENT_TRANSFER_SECONDS = 25
# 문서 작업 lease에서 분석 제한 시간 외에 더하는 여유(초). 전송 시간과 결과 게시를 덮는다.
# lease가 끝나기 전에 처리가 끝나야 결과를 게시할 수 있고,
# worker가 비정상 종료하면 lease가 끝난 뒤 다른 worker가 그 문서를 다시 가져간다.
DOCUMENT_LEASE_MARGIN_SECONDS = 60
UPLOAD_RECOVERY_SECONDS = 30
# 분석 진행 쪽수를 DB에 쓰는 최소 간격(초). 쪽이 빨리 끝나도 이보다 자주 쓰지 않는다.
PARSE_PROGRESS_SAVE_SECONDS = 1.0
# cgroup v2 메모리 이벤트 파일.
# oom_kill 수가 늘면 컨테이너 메모리 한도로 프로세스가 강제 종료된 것이다.
MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")
# faulthandler 출력의 프레임 줄: File "/app/src/worker/ocr.py", line 12 in run
FAULT_FRAME = re.compile(r'File "([^"]+)", line (\d+) in ([A-Za-z0-9_<>.]+)')


def document_lease_seconds(policy: DocumentSettings) -> int:
    """
    문서 하나를 worker가 처음 점유하는 lease 시간(초)을 계산한다.

    PDF는 파서 자식이 쪽수를 알려 오면 extend_parse_deadline이 쪽수만큼 늘린다.

    :param policy: 그 문서를 가져갈 때 읽은 문서 분석 설정.
    :return: 분석 제한 시간 + DOCUMENT_LEASE_MARGIN_SECONDS.
    """

    return policy.parse_timeout_seconds + DOCUMENT_LEASE_MARGIN_SECONDS


class ProcessingFailure(Exception):
    """
    고정 오류 코드로 파일 처리 실패를 전달한다. 원문과 드라이버 예외는 포함하지 않는다.
    """


class ParseQuality(BaseModel):
    """
    파서 자식이 반환한 품질 상태를 지정된 두 값으로 제한한다.
    """

    model_config = ConfigDict(extra="ignore")
    status: Literal["passed", "needs_review"]


class OfficeSummary(BaseModel):
    """
    PPTX·XLSX 결과의 형식 표시만 읽는다(검토 사유 코드를 고를 때 쓴다).
    """

    model_config = ConfigDict(extra="ignore")
    format: Literal["pptx", "xlsx"]


class ParsedResultGate(BaseModel):
    """
    현재 결과 버전과 품질 상태가 없는 결과를 일반 완료로 게시하지 않는다.
    """

    model_config = ConfigDict(extra="ignore")
    schema_version: Literal[2, 3]
    quality: ParseQuality
    recognition: RecognitionResult | None = None
    reading: ReadingResult | None = None
    document: DoclingDocument | None = None
    office: OfficeSummary | None = None

    @model_validator(mode="after")
    def validate_recognition_contract(self) -> "ParsedResultGate":
        """
        결과를 게시하기 전에 인식 결과·구조 문서와 본문 참조가 서로 맞는지 확인한다.

        버전 3은 인식 결과와 구조 문서가 모두 있어야 하고,
        인식 줄과 위치 없음 목록이 구조 문서의 본문·셀을 누락 없이 같은 문구로 가리켜야 한다.
        읽기 순서 결과가 있으면 구조 문서와 인식 결과로 다시 조립한 결과와 같아야 한다.

        :return: 검증을 마친 결과 객체.
        :raises ValueError: 버전 3에 인식 결과·구조 문서가 없거나, 인식 줄 참조·문구가 다르거나,
            읽기 순서 결과가 다시 조립한 결과와 다른 경우.
        """

        if self.schema_version == 3:
            if self.recognition is None or self.document is None:
                raise ValueError("RECOGNITION_RESULT_REQUIRED")

            self.recognition.validate_document(self.document)

        if self.reading is not None:
            if self.document is None:
                raise ValueError("READING_DOCUMENT_REQUIRED")

            self.reading.validate_document(self.document, self.recognition)

        return self


class ClaimLost(Exception):
    """
    작업 취소·lease 만료·다른 시도 인계로 현재 시도의 게시 권한이 없어졌음을 나타낸다.
    """


@dataclass
class PageProgress:
    """
    파서 자식이 알려 온 PDF 분석 진행: 전체 쪽수와 글자 인식(PAGE_FINISHED)을 마친 쪽 번호.

    read_parser_progress가 채우고 run_parser가 바뀐 값만 DB에 쓴다. 쪽수를 모르면 total은 None이다.
    """

    total: int | None = None
    finished_pages: set[int] = field(default_factory=set)

    @property
    def done(self) -> int:
        """
        마친 쪽 수를 센다.

        :return: 서로 다른 마친 쪽 번호의 수.
        """

        return len(self.finished_pages)

    def record_finished(self, page_no: int | None) -> None:
        """
        마친 쪽 번호를 더한다. 전체 쪽수를 아직 모르거나 1~전체 쪽수 밖의 번호는 무시한다.

        :param page_no: PAGE_FINISHED 이벤트의 쪽 번호.
        :return: 없음.
        """

        if self.total is None or page_no is None:
            return
        if 1 <= page_no <= self.total:
            self.finished_pages.add(page_no)


async def read_parser_progress(
    stream: asyncio.StreamReader,
    document: Document,
    pages_counted: asyncio.Future[int],
    max_pages: int,
    page_progress: PageProgress,
) -> None:
    """
    자식 stdout에서 접두사와 스키마를 통과한 진행 수치만 작업 ID와 연결해 기록한다.

    그 밖의 라이브러리 출력은 버리며 긴 줄·잘못된 진행 JSON은 고정 오류로 처리한다.
    PDF_PAGES_COUNTED 이벤트의 쪽수는 pages_counted에 넣는다(부모가 제한 시간을 늘리는 데 쓴다).
    전체 쪽수와 PAGE_FINISHED 쪽 번호는 page_progress에 모은다(부모가 화면용 진행으로 DB에 쓴다).

    :param stream: 크기가 제한된 자식 표준 출력 스트림.
    :param document: 로그에 연결할 현재 문서·작업·시도 ID.
    :param pages_counted: 자식이 센 PDF 쪽수를 받을 Future. 한 번만 채운다.
    :param max_pages: 문서를 가져갈 때 읽은 PDF 최대 쪽수. 이를 넘는 쪽수 보고는 거부한다.
    :param page_progress: 전체 쪽수와 마친 쪽 번호를 모을 곳.
    :return: 없음.
    :raises ProcessingFailure: 진행 이벤트 형식·출력 건수 상한을 위반하거나, 쪽수 보고가 두 번이거나
        범위(1~max_pages)를 벗어난 경우.
    """

    page_no = None
    count = 0

    while True:
        try:
            line = await stream.readline()
        except ValueError:
            raise ProcessingFailure("PARSE_PROGRESS_INVALID") from None

        if not line:
            return

        count += 1
        if count > 10000:
            raise ProcessingFailure("PARSE_PROGRESS_INVALID")

        if not line.startswith(PREFIX):
            continue

        try:
            event = ParserProgress.model_validate_json(line[len(PREFIX) :])
        except ValidationError:
            raise ProcessingFailure("PARSE_PROGRESS_INVALID") from None

        if event.event == "PDF_PAGES_COUNTED":
            record_page_count(event, pages_counted, max_pages)
            page_progress.total = pages_counted.result()

        if event.event == "PAGE_FINISHED":
            page_progress.record_finished(event.page_no)

        if event.page_no is not None:
            page_no = event.page_no

        log_event(
            logger,
            event.event,
            level=logging.ERROR if event.event == "PARSER_FAILED" else logging.INFO,
            document_id=document.id,
            job_id=document.job_id,
            attempt=document.attempts,
            page_no=page_no,
            total_pages=event.total_pages,
            completed=event.completed,
            total=event.total,
            lines=event.lines,
            characters=event.characters,
            elapsed_ms=event.elapsed_ms,
            error_code=event.error_code,
            exception_type=event.exception_type,
            exception_location=event.exception_location,
            traceback=event.traceback,
            cause_type=event.cause_type,
            exception_message=event.exception_message,
        )


def record_page_count(
    event: ParserProgress, pages_counted: asyncio.Future[int], max_pages: int
) -> None:
    """
    PDF_PAGES_COUNTED 이벤트의 쪽수를 검증해 Future에 넣는다.

    :param event: 검증한 PDF_PAGES_COUNTED 진행 이벤트.
    :param pages_counted: 쪽수를 받을 Future.
    :param max_pages: 문서를 가져갈 때 읽은 PDF 최대 쪽수.
    :return: 없음.
    :raises ProcessingFailure: 이미 쪽수를 받았거나 쪽수가 없거나 1~max_pages 밖이면
        PARSE_PROGRESS_INVALID.
    """

    pages = event.total_pages
    already_counted = pages_counted.done()
    out_of_range = pages is None or not 1 <= pages <= max_pages

    if already_counted or out_of_range or pages is None:
        raise ProcessingFailure("PARSE_PROGRESS_INVALID")

    pages_counted.set_result(pages)


async def extend_lease(engine: AsyncEngine, document: Document, seconds: float) -> bool:
    """
    현재 소유권이 유지된 작업의 lease를 지금부터 seconds초 뒤까지 늘린다. 이미 더 길면 그대로 둔다.

    :param engine: 비동기 DB 엔진.
    :param document: 현재 claim.
    :param seconds: 남은 분석 시간 + lease 여유(초).
    :return: 바꿨으면 True. 취소·만료·인계로 소유권을 잃었으면 False.
    """

    async with engine.begin() as connection:
        result = await connection.execute(
            update(Document)
            .where(
                Document.id == document.id,
                Document.status == "running",
                Document.claim_token == document.claim_token,
                Document.lease_until > func.clock_timestamp(),
            )
            .values(
                lease_until=func.greatest(
                    Document.lease_until, func.clock_timestamp() + timedelta(seconds=seconds)
                )
            )
            .returning(Document.id)
        )
        return result.scalar_one_or_none() is not None


async def save_page_progress(
    engine: AsyncEngine, document: Document, done: int, total: int
) -> None:
    """
    현재 소유권이 유지된 분석 중 문서에 진행 쪽수를 쓴다. 소유권을 잃었으면 아무것도 바꾸지 않는다.

    소유권 상실은 run_parser의 owns_claim 확인이 따로 처리하므로 여기서는 결과를 돌려주지 않는다.

    :param engine: 비동기 DB 엔진.
    :param document: 현재 claim.
    :param done: 글자 인식을 마친 쪽 수(0~total).
    :param total: 전체 쪽수.
    :return: 없음.
    """

    async with engine.begin() as connection:
        await connection.execute(
            update(Document)
            .where(
                Document.id == document.id,
                Document.status == "running",
                Document.claim_token == document.claim_token,
            )
            .values(parse_pages_done=done, parse_pages_total=total)
        )


async def extend_parse_deadline(
    engine: AsyncEngine,
    document: Document,
    policy: DocumentSettings,
    pages: int,
    parse_deadline: asyncio.Timeout,
    document_deadline: asyncio.Timeout,
    parse_started: float,
) -> None:
    """
    PDF 쪽수에 맞춰 분석 제한 시간·문서 전체 제한 시간·lease를 함께 늘린다.

    늘어나는 시간이 없으면(쪽당 추가 시간 0) 아무것도 바꾸지 않는다.

    :param engine: 비동기 DB 엔진.
    :param document: 현재 claim.
    :param policy: 문서를 가져갈 때 읽은 문서 분석 설정.
    :param pages: 파서 자식이 센 PDF 쪽수.
    :param parse_deadline: 파서 자식 실행을 감싼 시간 제한.
    :param document_deadline: 내려받기·분석·게시 전체를 감싼 시간 제한.
    :param parse_started: 파서 자식을 시작한 event loop 시각.
    :return: 없음.
    :raises ClaimLost: lease를 늘리기 전에 소유권을 잃은 경우.
    """

    timeout_seconds = parse_timeout_for_pages(parse_limits_of(policy), pages)
    added_seconds = timeout_seconds - policy.parse_timeout_seconds
    if added_seconds <= 0:
        return

    loop = asyncio.get_running_loop()
    remaining_seconds = parse_started + timeout_seconds - loop.time()
    lease_seconds = remaining_seconds + DOCUMENT_LEASE_MARGIN_SECONDS

    if not await extend_lease(engine, document, lease_seconds):
        raise ClaimLost

    parse_deadline.reschedule(parse_started + timeout_seconds)

    document_when = document_deadline.when()
    if document_when is not None:
        document_deadline.reschedule(document_when + added_seconds)

    log_event(
        logger,
        "PARSE_TIMEOUT_EXTENDED",
        document_id=document.id,
        job_id=document.job_id,
        attempt=document.attempts,
        total_pages=pages,
        timeout_seconds=timeout_seconds,
    )


async def recover_upload(engine: AsyncEngine, storage: ObjectStorage) -> None:
    """
    오래된 uploading 행 한 개를 잠그고 원본 존재/checksum에 따라 공개 또는 실패 처리한다.

    :param engine: 비동기 DB 엔진.
    :param storage: 업로드 대상과 같은 제한된 S3 도구.
    :return: 없음.
    """

    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            document = await session.scalar(
                select(Document)
                .where(
                    Document.status == "uploading",
                    Document.updated_at
                    < func.clock_timestamp() - timedelta(seconds=UPLOAD_RECOVERY_SECONDS),
                )
                .with_for_update(skip_locked=True)
                .limit(1)
            )

            if document is None:
                return

            try:
                content = await storage.request("GET", document.object_key)
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    document.status = "failed"
                    document.error_code = "UPLOAD_INTERRUPTED"
                else:
                    document.attempts += 1
            except (httpx.RequestError, ValueError):
                document.attempts += 1
            else:
                if hashlib.sha256(content).hexdigest() == document.checksum:
                    document.status = "queued"
                    document.attempts = 0
                else:
                    document.status = "failed"
                    document.error_code = "ORIGINAL_CHECKSUM_MISMATCH"

            if document.attempts >= 3:
                document.status = "failed"
                document.error_code = "OBJECT_STORAGE_UNAVAILABLE"

            now = await session.scalar(select(func.clock_timestamp()))
            assert now is not None
            document.updated_at = now

        log_event(
            logger,
            "UPLOAD_RECOVERED",
            document_id=document.id,
            job_id=document.job_id,
            status=document.status,
            error_code=document.error_code,
        )


async def load_document_policy(engine: AsyncEngine) -> DocumentSettings:
    """
    관리 화면에서 정한 문서 분석 설정(제한 시간·자동 재시도·분석 범위 상한)을 읽는다.

    :param engine: 비동기 DB 엔진.
    :return: system_settings의 문서 분석 값. 행이 없으면 기본값.
    """

    async with engine.connect() as connection:
        values, _ = await load_system_settings(connection)

    return values.documents


async def fail_interrupted_documents(session: AsyncSession) -> None:
    """
    lease가 끝난 running 문서(worker가 처리 도중 중단됨)를 WORKER_INTERRUPTED 실패로 바꾼다.

    자동 재시도를 끈 경우에만 claim_document가 호출한다. commit은 호출자의 트랜잭션이 한다.

    :param session: claim_document의 트랜잭션 세션.
    :return: 없음.
    """

    interrupted = await session.execute(
        update(Document)
        .where(Document.status == "running", Document.lease_until < func.clock_timestamp())
        .values(
            status="failed",
            error_code="WORKER_INTERRUPTED",
            claim_token=None,
            lease_until=None,
            updated_at=func.clock_timestamp(),
        )
        .returning(Document.id, Document.job_id, Document.attempts)
    )

    for document_id, job_id, attempts in interrupted.all():
        log_event(
            logger,
            "DOCUMENT_FAILED",
            level=logging.ERROR,
            document_id=document_id,
            job_id=job_id,
            attempt=attempts,
            status="failed",
            error_code="WORKER_INTERRUPTED",
        )


async def claim_document(engine: AsyncEngine, policy: DocumentSettings) -> Document | None:
    """
    대기 작업 하나를 원자적으로 가져오고 새 token과 lease를 부여한다.

    lease가 끝난 running 작업(worker가 처리 도중 중단됨)은 자동 재시도를 켰으면 다시 가져갈 후보로,
    껐으면 WORKER_INTERRUPTED 실패로 바꾼다.
    시도 수가 DOCUMENT_MAX_ATTEMPTS에 이른 작업은 RETRY_LIMIT 실패로 바꾼다.

    :param engine: 비동기 DB 엔진.
    :param policy: 이번에 읽은 문서 분석 설정(lease 시간·자동 재시도 여부).
    :return: 소유권을 얻은 작업. 후보가 없으면 None.
    """

    lease_expired = (Document.status == "running") & (Document.lease_until < func.clock_timestamp())
    queued_due = (Document.status == "queued") & (
        Document.next_attempt_at <= func.clock_timestamp()
    )

    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            if not policy.auto_retry:
                await fail_interrupted_documents(session)

            await session.execute(
                update(Document)
                .where(
                    Document.attempts >= DOCUMENT_MAX_ATTEMPTS,
                    or_(
                        Document.status == "queued",
                        (Document.status == "running")
                        & (Document.lease_until < func.clock_timestamp()),
                    ),
                )
                .values(
                    status="failed", error_code="RETRY_LIMIT", claim_token=None, lease_until=None
                )
            )
            candidate = or_(queued_due, lease_expired) if policy.auto_retry else queued_due
            document = await session.scalar(
                select(Document)
                .where(Document.attempts < DOCUMENT_MAX_ATTEMPTS, candidate)
                .order_by(Document.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )

            if document is None:
                return None

            document.status = "running"
            document.attempts += 1
            document.claim_token = uuid4()
            # 이전 시도의 진행 쪽수는 새 시도와 섞이지 않게 지운다.
            document.parse_pages_done = None
            document.parse_pages_total = None
            document.lease_until = await session.scalar(
                select(func.clock_timestamp() + timedelta(seconds=document_lease_seconds(policy)))
            )
            document.error_code = None

        return document


async def owns_claim(engine: AsyncEngine, document: Document) -> bool:
    """
    현재 token·running 상태·미만료 lease가 모두 일치하는지 확인한다.

    :param engine: 비동기 DB 엔진.
    :param document: 현재 worker가 처리 중인 작업.
    :return: 결과를 계속 계산/게시할 수 있으면 True.
    """

    async with engine.connect() as connection:
        return (
            await connection.scalar(
                select(Document.id).where(
                    Document.id == document.id,
                    Document.status == "running",
                    Document.claim_token == document.claim_token,
                    Document.lease_until > func.clock_timestamp(),
                )
            )
            is not None
        )


def cgroup_oom_kills() -> int | None:
    """
    이 컨테이너(cgroup v2)에서 메모리 한도 때문에 강제 종료된 프로세스 수를 읽는다.

    :return: 누적 oom_kill 수. cgroup v2 파일이 없거나 읽을 수 없으면 None.
    """

    try:
        for line in MEMORY_EVENTS.read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == "oom_kill":
                return int(value)
    except (OSError, ValueError):
        return None

    return None


def children_cpu_seconds() -> float:
    """
    이 프로세스가 기다려 끝난 자식 프로세스들의 누적 CPU 시간(사용자+시스템)을 초로 돌려준다.

    파서는 한 번에 하나만 돌므로 실행 전후 차이가 그 파서의 CPU 시간이다.
    미리 띄운 자식이면 문서를 받기 전 모듈 준비에 쓴 CPU 시간도 포함한다.

    :return: 누적 CPU 초.
    """

    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def signal_name(returncode: int | None) -> str | None:
    """
    음수 종료 코드(신호로 종료)를 SIGKILL 같은 신호 이름으로 바꾼다.

    :param returncode: 자식 프로세스 종료 코드.
    :return: 신호 이름. 신호로 끝나지 않았으면 None.
    """

    if returncode is None or returncode >= 0:
        return None

    try:
        return signal.Signals(-returncode).name
    except ValueError:
        return f"SIG{-returncode}"


def parser_exit_code(returncode: int | None, reported: str | None, oom_increase: int | None) -> str:
    """
    파서 자식이 실패했을 때 남길 고정 오류 코드를 고른다.

    자식이 .error 파일로 알린 코드가 있으면 그것을 쓴다. 없으면 종료 방식으로 원인을 나눈다.
    메모리 한도(cgroup oom_kill 증가) → PARSE_MEMORY_LIMIT, 그 밖의 SIGKILL → PARSE_KILLED,
    SIGSEGV·SIGABRT·SIGBUS·SIGILL·SIGFPE(네이티브 라이브러리 비정상 종료) → PARSE_CRASHED.

    :param returncode: 자식 프로세스 종료 코드.
    :param reported: 자식이 .error 파일에 쓴 코드(없으면 None).
    :param oom_increase: 실행 중 늘어난 oom_kill 수(알 수 없으면 None).
    :return: 고정 오류 코드.
    """

    if reported:
        return reported

    if oom_increase:
        return "PARSE_MEMORY_LIMIT"

    name = signal_name(returncode)
    if name == "SIGKILL":
        return "PARSE_KILLED"

    if name in {"SIGSEGV", "SIGABRT", "SIGBUS", "SIGILL", "SIGFPE"}:
        return "PARSE_CRASHED"

    return "DOCUMENT_PARSE_FAILED"


def fault_frames(path: Path) -> str | None:
    """
    faulthandler 출력에서 프레임 위치만 읽어 "모듈:함수:줄"을 바깥→안쪽 순서로 잇는다.

    네이티브 라이브러리가 비정상 종료했을 때만 내용이 있다. 코드 줄·값은 출력에 없다.

    :param path: 자식이 쓴 .fault 파일.
    :return: 호출 경로. 파일이 없거나 프레임이 없으면 None.
    """

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    frames = []
    for file_name, line, function in FAULT_FRAME.findall(text):
        module = file_name
        for marker in ("/site-packages/", "/src/", "/lib/python"):
            if marker in module:
                module = module.split(marker, 1)[1]
                break
        frames.append(f"{module.removesuffix('.py').replace('/', '.')}:{function}:{line}")

    # faulthandler는 가장 안쪽 호출부터 쓰므로 뒤집어 다른 로그와 같은 바깥→안쪽 순서로 맞춘다.
    return " > ".join(reversed(frames[:12])) or None


async def run_parser(
    engine: AsyncEngine,
    document: Document,
    content: bytes,
    settings: Settings,
    policy: DocumentSettings,
    standby: ParserStandby,
    document_deadline: asyncio.Timeout,
) -> bytes:
    """
    별도 프로세스로 DOCX/PPTX/XLSX/PDF/이미지를 변환하며 취소·lease 상실·시간 초과 시 자식
    프로세스를 정리한다.

    PDF는 자식이 쪽수를 알려 오면 extend_parse_deadline으로 제한 시간과 lease를 한 번 늘린다.

    :param engine: 소유권 확인에 사용할 엔진.
    :param document: 현재 claim.
    :param content: checksum을 확인한 원본 bytes.
    :param settings: 결과 크기 상한 등 실행 설정.
    :param policy: 가져갈 때 읽은 문서 분석 설정. 분석 제한 시간(넘으면 PARSE_TIMEOUT)과
        분석 범위 상한(파서 자식에 limits.json으로 넘김)을 쓴다.
    :param standby: 미리 띄운 파서 자식을 넘겨받을 곳. 없으면 새 자식을 띄운다.
    :param document_deadline: 호출자의 문서 전체 시간 제한. 분석 제한 시간을 늘리면 같이 늘린다.
    :return: 완전 성공한 구조화 JSON bytes.
    :raises ProcessingFailure: 변환 실패·시간/출력 상한 초과.
    :raises ClaimLost: 취소 또는 lease/token 상실.
    """

    with TemporaryDirectory(prefix="folqena-document-") as directory:
        extension = PurePath(document.filename).suffix.lower()
        input_path = Path(directory) / f"original{extension}"
        output_path = Path(directory) / "result.json"
        limits_path = Path(directory) / "limits.json"
        await asyncio.to_thread(input_path.write_bytes, content)
        await asyncio.to_thread(
            limits_path.write_text, parse_limits_of(policy).model_dump_json(), "utf-8"
        )
        oom_kills_before = cgroup_oom_kills()
        cpu_before = children_cpu_seconds()
        started = time.monotonic()
        loop = asyncio.get_running_loop()
        parse_started = loop.time()
        run = await standby.start(
            ParserRequest(input_path=input_path, output_path=output_path, limits_path=limits_path)
        )
        process = run.process
        assert process.stdout is not None
        pages_counted: asyncio.Future[int] = loop.create_future()
        deadline_extended = False
        page_progress = PageProgress()
        saved_progress: tuple[int, int] | None = None
        progress_saved_at = 0.0
        progress = asyncio.create_task(
            read_parser_progress(
                process.stdout, document, pages_counted, policy.pdf_max_pages, page_progress
            )
        )

        try:
            async with asyncio.timeout(policy.parse_timeout_seconds) as parse_deadline:
                while process.returncode is None:
                    if progress.done():
                        await progress

                    if pages_counted.done() and not deadline_extended:
                        deadline_extended = True
                        await extend_parse_deadline(
                            engine,
                            document,
                            policy,
                            pages_counted.result(),
                            parse_deadline,
                            document_deadline,
                            parse_started,
                        )

                    # 진행 쪽수가 바뀌었고 마지막 저장에서 충분히 지났으면 화면용으로 DB에 쓴다.
                    current_progress = (
                        (page_progress.done, page_progress.total)
                        if page_progress.total is not None
                        else None
                    )
                    progress_changed = current_progress != saved_progress
                    save_due = loop.time() - progress_saved_at >= PARSE_PROGRESS_SAVE_SECONDS
                    if current_progress is not None and progress_changed and save_due:
                        await save_page_progress(engine, document, *current_progress)
                        saved_progress = current_progress
                        progress_saved_at = loop.time()

                    try:
                        await asyncio.wait_for(process.wait(), timeout=0.5)
                    except TimeoutError:
                        if not await owns_claim(engine, document):
                            raise ClaimLost from None

                await progress
        except TimeoutError:
            raise ProcessingFailure("PARSE_TIMEOUT") from None
        finally:
            await stop_parser(process)
            # 자식 작업 폴더(구조 분석 근거)를 지운다. 결과 파일은 문서 임시 폴더에 있다.
            run.close()

            if not progress.done():
                progress.cancel()

            await asyncio.gather(progress, return_exceptions=True)

        if process.returncode != 0 or not output_path.is_file():
            error_path = output_path.with_suffix(".error")
            reported = error_path.read_text() if error_path.is_file() else None
            oom_before, oom_after = oom_kills_before, cgroup_oom_kills()
            oom_increase = (
                oom_after - oom_before if oom_before is not None and oom_after is not None else None
            )
            code = parser_exit_code(process.returncode, reported, oom_increase)
            log_event(
                logger,
                "PARSER_EXITED",
                level=logging.ERROR,
                document_id=document.id,
                job_id=document.job_id,
                attempt=document.attempts,
                error_code=code,
                exit_code=process.returncode,
                signal=signal_name(process.returncode),
                elapsed_ms=round((time.monotonic() - started) * 1000),
                cpu_seconds=round(children_cpu_seconds() - cpu_before, 1),
                oom_kills=oom_increase,
                traceback=fault_frames(output_path.with_suffix(".fault")),
            )
            raise ProcessingFailure(code)

        if output_path.stat().st_size > settings.document_result_max_bytes:
            raise ProcessingFailure("PARSED_RESULT_SIZE_LIMIT")

        return await asyncio.to_thread(output_path.read_bytes)


async def publish_result(
    engine: AsyncEngine,
    document: Document,
    key: str,
    needs_review: bool = False,
    review_code: str = "OCR_REVIEW_REQUIRED",
) -> bool:
    """
    현재 소유권이 유지된 작업만 성공 상태와 결과 객체 키를 공개한다.

    같은 트랜잭션에서 현재 세대의 검색 색인 작업을 새 결과 위치로 대기시킨다. 이미 있던 작업
    (이전 결과)은 시도 수·오류를 초기화해 다시 대기한다.

    :param engine: 비동기 DB 엔진.
    :param document: 현재 claim.
    :param key: 이번 시도에만 사용하는 결과 객체 키. 화면용 항목(add_view_fields)까지 저장한 객체다.
    :param needs_review: 저신뢰도/누락 의심 결과를 일반 완료와 구분할지 여부.
    :param review_code: 검토 필요일 때 기록할 사유 코드(OCR 결과는 OCR_REVIEW_REQUIRED,
        PPTX·XLSX는 OFFICE_REVIEW_REQUIRED).
    :return: 게시했으면 True. 취소/만료/인계됐으면 False.
    """

    async with engine.begin() as connection:
        result = await connection.execute(
            update(Document)
            .where(
                Document.id == document.id,
                Document.status == "running",
                Document.claim_token == document.claim_token,
                Document.lease_until > func.clock_timestamp(),
            )
            .values(
                status="needs_review" if needs_review else "succeeded",
                error_code=review_code if needs_review else None,
                result_key=key,
                result_view_version=RESULT_VIEW_VERSION,
                claim_token=None,
                lease_until=None,
                updated_at=func.clock_timestamp(),
            )
            .returning(Document.id)
        )
        if result.scalar_one_or_none() is None:
            return False

        queued = {
            "result_key": key,
            "status": "queued",
            "attempts": 0,
            "claim_token": None,
            "lease_until": None,
            "next_attempt_at": func.clock_timestamp(),
            "chunk_count": None,
            "error_code": None,
            "updated_at": func.clock_timestamp(),
        }
        await connection.execute(
            insert(SearchIndexJob)
            .values(document_id=document.id, generation=CHUNK_INDEX_GENERATION, **queued)
            .on_conflict_do_update(
                index_elements=[SearchIndexJob.document_id, SearchIndexJob.generation],
                set_=queued,
            )
        )
        return True


async def fail_attempt(
    engine: AsyncEngine,
    document: Document,
    code: str,
    retry: bool,
    error: BaseException | None = None,
) -> None:
    """
    유효한 claim의 실패만 기록한다.

    retry이면 DOCUMENT_MAX_ATTEMPTS 안에서 5초 뒤 다시 대기열에 넣는다.

    :param engine: 비동기 DB 엔진.
    :param document: 실패한 claim.
    :param code: 고정 오류 코드.
    :param retry: 일시 오류이고 자동 재시도가 켜져 있으면 True.
    :param error: 실패를 일으킨 예외. 주면 종류·위치·호출 경로를 로그에 더한다.
    :return: 없음.
    """

    status = "queued" if retry and document.attempts < DOCUMENT_MAX_ATTEMPTS else "failed"

    async with engine.begin() as connection:
        result = await connection.execute(
            update(Document)
            .where(
                Document.id == document.id,
                Document.status == "running",
                Document.claim_token == document.claim_token,
                Document.lease_until > func.clock_timestamp(),
            )
            .values(
                status=status,
                error_code=code,
                claim_token=None,
                lease_until=None,
                next_attempt_at=func.clock_timestamp() + timedelta(seconds=5),
                updated_at=func.clock_timestamp(),
            )
            .returning(Document.id)
        )
        changed = result.scalar_one_or_none() is not None

    event = "DOCUMENT_CLAIM_LOST"
    if changed:
        event = "DOCUMENT_RETRY_SCHEDULED" if status == "queued" else "DOCUMENT_FAILED"

    log_event(
        logger,
        event,
        level=logging.WARNING if status == "queued" else logging.ERROR,
        document_id=document.id,
        job_id=document.job_id,
        attempt=document.attempts,
        status=status if changed else "claim_lost",
        error_code=code,
        retry_seconds=5 if changed and status == "queued" else None,
        error=error,
    )


async def process_document(
    engine: AsyncEngine,
    storage: ObjectStorage,
    document: Document,
    settings: Settings,
    policy: DocumentSettings,
    standby: ParserStandby,
) -> None:
    """
    원본을 검증해 파싱하고 이번 시도 결과만 저장한 뒤 token 조건으로 공개한다.

    :param engine: 비동기 DB 엔진.
    :param storage: 원본/결과 bucket 접근 도구.
    :param document: 현재 claim.
    :param settings: 자원 제한.
    :param policy: 이 작업을 가져갈 때 읽은 문서 분석 설정(제한 시간·자동 재시도·분석 범위).
        lease도 이 값으로 정했다.
    :param standby: 미리 띄운 파서 자식을 넘겨받을 곳(run_parser로 넘긴다).
    :return: 없음.
    """

    result_key = (
        f"projects/{document.project_id}/documents/{document.id}/"
        f"results/{document.claim_token}.json"
    )
    result_written = False
    published = False
    publication_uncertain = False
    started = time.monotonic()
    log_event(
        logger,
        "DOCUMENT_STARTED",
        document_id=document.id,
        job_id=document.job_id,
        attempt=document.attempts,
        stage="download",
        timeout_seconds=policy.parse_timeout_seconds,
        auto_retry=policy.auto_retry,
    )

    try:
        # PDF 쪽수를 알게 되면 run_parser가 이 제한도 분석 제한 시간과 같이 늘린다.
        document_timeout = policy.parse_timeout_seconds + DOCUMENT_TRANSFER_SECONDS
        async with asyncio.timeout(document_timeout) as document_deadline:
            content = await storage.request("GET", document.object_key)

            if hashlib.sha256(content).hexdigest() != document.checksum:
                raise ProcessingFailure("ORIGINAL_CHECKSUM_MISMATCH")

            log_event(
                logger,
                "DOCUMENT_ORIGINAL_VERIFIED",
                document_id=document.id,
                job_id=document.job_id,
                attempt=document.attempts,
                bytes=len(content),
            )

            result = await run_parser(
                engine, document, content, settings, policy, standby, document_deadline
            )
            try:
                gate = ParsedResultGate.model_validate_json(result)
            except ValidationError:
                raise ProcessingFailure("PARSE_QUALITY_INVALID") from None

            needs_review = gate.quality.status == "needs_review"

            try:
                result = await asyncio.to_thread(add_view_fields, result)
            except ValueError:
                raise ProcessingFailure("PARSE_QUALITY_INVALID") from None

            if len(result) > storage.max_object_bytes:
                raise ProcessingFailure("PARSED_RESULT_SIZE_LIMIT")

            if not await owns_claim(engine, document):
                raise ClaimLost from None

            result_written = True
            log_event(
                logger,
                "DOCUMENT_RESULT_WRITING",
                document_id=document.id,
                job_id=document.job_id,
                attempt=document.attempts,
                bytes=len(result),
            )
            await storage.request("PUT", result_key, result)
            publication_uncertain = True
            review_code = "OFFICE_REVIEW_REQUIRED" if gate.office else "OCR_REVIEW_REQUIRED"
            published = await publish_result(
                engine, document, result_key, needs_review=needs_review, review_code=review_code
            )
            publication_uncertain = False
            status = "needs_review" if needs_review else "succeeded"
            log_event(
                logger,
                "DOCUMENT_FINISHED" if published else "DOCUMENT_CLAIM_LOST",
                document_id=document.id,
                job_id=document.job_id,
                attempt=document.attempts,
                status=status if published else "claim_lost",
                needs_review=needs_review,
                elapsed_ms=round((time.monotonic() - started) * 1000, 2),
            )
    except TimeoutError:
        await fail_attempt(engine, document, "DOCUMENT_PROCESSING_TIMEOUT", retry=False)
    except ClaimLost:
        log_event(
            logger,
            "DOCUMENT_CLAIM_LOST",
            document_id=document.id,
            job_id=document.job_id,
            attempt=document.attempts,
        )
    except asyncio.CancelledError:
        log_event(
            logger,
            "DOCUMENT_INTERRUPTED",
            document_id=document.id,
            job_id=document.job_id,
            attempt=document.attempts,
            error_code="WORKER_SHUTDOWN",
        )
        raise
    except ProcessingFailure as error:
        transient = str(error) in {"OCR_BUSY"}
        await fail_attempt(engine, document, str(error), retry=transient and policy.auto_retry)
    except (httpx.HTTPError, ValueError) as error:
        await fail_attempt(
            engine,
            document,
            "OBJECT_STORAGE_UNAVAILABLE",
            retry=policy.auto_retry,
            error=error,
        )
    finally:
        if publication_uncertain:
            log_event(
                logger,
                "RESULT_PUBLICATION_UNCONFIRMED",
                level=logging.ERROR,
                document_id=document.id,
                job_id=document.job_id,
                attempt=document.attempts,
            )

        if result_written and not published and not publication_uncertain:
            try:
                await storage.request("DELETE", result_key)
            except (httpx.HTTPError, ValueError) as error:
                log_event(
                    logger,
                    "RESULT_CLEANUP_FAILED",
                    level=logging.ERROR,
                    error=error,
                    document_id=document.id,
                    job_id=document.job_id,
                    attempt=document.attempts,
                )


async def run_documents(engine: AsyncEngine, settings: Settings, stop: asyncio.Event) -> None:
    """
    한 번에 작업 하나만 처리하고 종료 신호를 받으면 반복을 멈춘다.

    처리할 문서가 없으면 다음 문서용 파서 자식을 하나 미리 띄워 두고, 끝날 때 정리한다.

    :param engine: heartbeat와 공유하는 DB 엔진.
    :param settings: 문서/S3 실행 설정.
    :param stop: 프로세스 종료 신호.
    :return: 없음.
    """

    storage = ObjectStorage(settings)
    last_idle = 0.0
    failures = TransientFailures("documents")
    # 기다리는 동안 다음 문서용 파서 자식을 미리 띄워 둔다. 종료할 때 정리한다.
    standby = ParserStandby()

    try:
        while not stop.is_set():
            # DB·Garage가 잠깐 응답하지 않으면(백업·복원·재부팅 중)
            # worker를 멈추지 않고 다시 시도한다.
            try:
                await recover_upload(engine, storage)
                # 가져갈 때 읽은 설정 하나로 lease·분석 제한 시간·자동 재시도를 함께 정한다.
                # 관리 화면에서 바꾼 값은 다음에 가져가는 문서부터 적용된다.
                policy = await load_document_policy(engine)
                document = await claim_document(engine, policy)
                if document is not None:
                    await process_document(engine, storage, document, settings, policy, standby)
            except TRANSIENT_ERRORS as error:
                await failures.record_failure(error, stop)
                continue

            failures.record_success()

            if document is not None:
                continue

            # 처리할 문서가 없을 때만 띄운다. 처리 중인 파서와 메모리·CPU를 나눠 쓰지 않는다.
            await standby.prepare()

            if time.monotonic() - last_idle >= 60:
                log_event(logger, "WORKER_IDLE", stage="waiting_for_job")
                last_idle = time.monotonic()

            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass
    finally:
        await standby.close()
