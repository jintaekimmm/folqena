"""
asyncio 루프에서 현재 컨테이너의 heartbeat 시각을 PostgreSQL에 주기적으로 기록한다.

기록 간격은 HEARTBEAT_INTERVAL_SECONDS 설정을 사용한다.
SIGTERM·SIGINT를 받으면 반복을 멈추고 DB 엔진의 연결 풀을 정리한다.
DOCUMENTS_ENABLED=true이면 문서 작업을 별도 비동기 루프에서 처리한다. 색인은 아직 없다.
"""

import asyncio
import logging
import os
import signal
import socket
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from domain.common.config import Settings, load_settings
from domain.common.database import SCHEMA_VERSION, create_database_engine
from domain.common.logging import configure_logging, log_event
from domain.common.ooxml import InvalidDocument
from worker.documents import run_documents
from worker.indexing import run_indexing
from worker.project_purge import run_project_purge
from worker.result_view import run_result_views
from worker.usage_retention import run_usage_retention

logger = logging.getLogger("folqena.worker")


async def heartbeat(engine: AsyncEngine, worker_id: str) -> None:
    """
    스키마 버전을 확인한 뒤 heartbeat를 갱신하고 오래된 기록을 정리한다.

    :param engine: 연결 풀을 공유하는 비동기 DB 엔진.
    :param worker_id: heartbeat를 갱신할 워커의 고유 식별자.
    :return: 없음.
    :raises RuntimeError: DB schema 버전이 코드에서 기대하는 버전과 다른 경우.
    """

    async with engine.begin() as connection:
        version = await connection.scalar(
            text("SELECT max(version_id) FROM goose_db_version WHERE is_applied")
        )

        if version != SCHEMA_VERSION:
            raise RuntimeError("SCHEMA_VERSION_MISMATCH")

        await connection.execute(
            text(
                "INSERT INTO worker_heartbeats (worker_id, last_seen_at) "
                "VALUES (:worker_id, clock_timestamp()) ON CONFLICT (worker_id) "
                "DO UPDATE SET last_seen_at = EXCLUDED.last_seen_at"
            ),
            {"worker_id": worker_id},
        )
        await connection.execute(
            text(
                "DELETE FROM worker_heartbeats "
                "WHERE last_seen_at < clock_timestamp() - interval '1 day'"
            )
        )


async def run_heartbeats(engine: AsyncEngine, settings: Settings, stop: asyncio.Event) -> None:
    """
    문서 처리와 독립적으로 heartbeat를 갱신하고 DB 연속 실패 상한을 적용한다.

    :param engine: 공유 엔진.
    :param settings: heartbeat 간격.
    :param stop: 종료 신호.
    :return: 없음.
    :raises RuntimeError: 연속 DB 실패 상한을 넘으면 종료한다.
    """

    consecutive_failures = 0
    worker_id = socket.gethostname()

    while not stop.is_set():
        try:
            await heartbeat(engine, worker_id)
            if consecutive_failures:
                log_event(logger, "WORKER_HEARTBEAT_RECOVERED", worker_id=worker_id)

            consecutive_failures = 0
        except (SQLAlchemyError, OSError, TimeoutError):
            consecutive_failures += 1
            log_event(
                logger,
                "WORKER_HEARTBEAT_FAILED",
                level=logging.ERROR,
                worker_id=worker_id,
                attempt=consecutive_failures,
            )

            if consecutive_failures >= 5:
                raise RuntimeError("WORKER_DATABASE_UNAVAILABLE") from None

        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.heartbeat_interval_seconds)
        except TimeoutError:
            pass


async def run_worker(settings: Settings) -> None:
    """
    heartbeat와 선택한 문서 루프를 실행하고 종료 시 자식 작업·프로세스·DB 연결을 정리한다.

    :param settings: 검증된 공통 실행 설정.
    :return: 없음.
    """

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(stop_signal, stop.set)

    engine = create_database_engine(settings)
    log_event(
        logger,
        "WORKER_STARTED",
        worker_id=socket.gethostname(),
        environment=settings.environment.value,
        documents_enabled=settings.documents_enabled,
        search_indexing_enabled=settings.search_indexing_enabled,
        ocr_device=os.environ.get("OCR_DEVICE", "cpu"),
    )
    tasks = [asyncio.create_task(run_heartbeats(engine, settings, stop), name="heartbeat")]

    if settings.documents_enabled:
        tasks.append(asyncio.create_task(run_documents(engine, settings, stop), name="documents"))
        tasks.append(
            asyncio.create_task(run_project_purge(engine, settings, stop), name="project_purge")
        )
        tasks.append(
            asyncio.create_task(run_result_views(engine, settings, stop), name="result_views")
        )

    if settings.search_indexing_enabled:
        tasks.append(asyncio.create_task(run_indexing(engine, settings, stop), name="indexing"))

    # 보관 기간은 관리 화면에서 바뀌므로 루프는 항상 돌고, 0(지우지 않음)이면 주기마다 건너뛴다.
    tasks.append(asyncio.create_task(run_usage_retention(engine, stop), name="usage_retention"))

    try:
        completed, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        for task in completed:
            # 어느 작업이 어떤 종류의 예외로 끝났는지만 남긴다.
            # 예외 메시지·스택 트레이스는 남기지 않는다.
            error = None if task.cancelled() else task.exception()
            if error is not None:
                log_event(
                    logger,
                    "WORKER_TASK_FAILED",
                    level=logging.ERROR,
                    stage=task.get_name(),
                    error_code=type(error).__name__,
                )

            await task
    finally:
        stop.set()

        for task in tasks:
            task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)
        await engine.dispose()
        log_event(logger, "WORKER_STOPPED", worker_id=socket.gethostname())


def main() -> None:
    """
    비동기 워커를 실행하고 처리되지 않은 예외가 발생하면 고정 로그를 남긴 뒤 종료한다.

    OCR 옵션이 켜져 있으면 모델 checksum과 명시한 실행 설정를 루프 시작 전에 검사한다.
    실패 로그는 WORKER_STOPPED_WITH_ERROR이며 예외 메시지·스택 트레이스는 출력하지 않는다.

    :return: 없음.
    :raises SystemExit: 워커 실행에 실패하면 종료 코드 1로 프로세스를 종료한다.
    """

    configure_logging()

    try:
        pdf_parser = os.environ.get("PDF_PARSER", "pdfium")
        if pdf_parser not in ("pdfium", "docling"):
            raise InvalidDocument("PDF_PARSER_INVALID")

        if pdf_parser == "docling":
            from worker.structure import verify_structure_models

            if os.environ.get("OCR_ENABLED") != "true":
                raise InvalidDocument("STRUCTURE_OCR_REQUIRED")

            verify_structure_models(
                Path(os.environ.get("STRUCTURE_MODELS_PATH", "/structure-models"))
            )

        if os.environ.get("OCR_ENABLED") == "true":
            # OCR 패키지(cv2·onnxruntime)는 OCR worker 이미지에만 있으므로 켤 때만 불러온다.
            from worker.ocr import PDFOCR

            PDFOCR().verify_models()

        asyncio.run(run_worker(load_settings()))
    except Exception as error:
        # 예외 메시지(드라이버 오류에 문서·인증 정보가 섞일 수 있음)는 기본으로 남기지 않고
        # 종류·위치만 남긴다.
        log_event(logger, "WORKER_STOPPED_WITH_ERROR", level=logging.ERROR, error=error)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
