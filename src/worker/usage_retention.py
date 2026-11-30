"""
보관 기간(관리 화면의 사용량 기록 설정)이 지난 사용량 기록을 지운다.

시작 시각(usage_runs.started_at)이 보관 기간보다 오래된 실행을 DELETE_BATCH_SIZE건씩 지운다.
모델 호출 기록(usage_model_calls)은 CASCADE로 함께 지워진다.
한 번에 많이 지워 잠금이 길어지지 않도록 묶음마다 트랜잭션을 나눈다.
보관 기간은 주기마다 DB에서 다시 읽고, 0이면 그 주기에는 지우지 않는다.
Gateway(LiteLLM) DB의 자체 기록은 대상이 아니다.
"""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from domain.common.logging import log_event
from domain.common.system_settings import load_system_settings
from domain.models import UsageRun

logger = logging.getLogger("folqena.worker.usage_retention")
RETENTION_INTERVAL_SECONDS = 3600
DELETE_BATCH_SIZE = 5000


async def delete_expired_runs(engine: AsyncEngine, retention_days: int) -> int:
    """
    보관 기간이 지난 실행 기록을 묶음 단위로 모두 지운다.

    :param engine: DB 엔진.
    :param retention_days: 보관 일수(1 이상).
    :return: 지운 실행 기록 수.
    """

    removed = 0
    cutoff = func.clock_timestamp() - timedelta(days=retention_days)

    while True:
        async with engine.begin() as connection:
            batch = (
                select(UsageRun.id)
                .where(UsageRun.started_at < cutoff)
                .limit(DELETE_BATCH_SIZE)
                .scalar_subquery()
            )
            result = await connection.execute(delete(UsageRun).where(UsageRun.id.in_(batch)))

        removed += result.rowcount
        if result.rowcount < DELETE_BATCH_SIZE:
            return removed


async def run_usage_retention(engine: AsyncEngine, stop: asyncio.Event) -> None:
    """
    RETENTION_INTERVAL_SECONDS마다 보관 기간을 읽어 지난 사용량 기록을 지운다.

    종료 신호를 받으면 멈춘다.

    보관 기간이 0(지우지 않음)이면 그 주기는 건너뛴다.
    DB 오류·연결 실패·시간 초과는 고정 코드만 로그에 남기고 다음 주기에 다시 한다.

    :param engine: DB 엔진.
    :param stop: 프로세스 종료 신호.
    :return: 없음.
    """

    while not stop.is_set():
        try:
            async with engine.connect() as connection:
                values, _ = await load_system_settings(connection)

            retention_days = values.usage.retention_days
            removed = await delete_expired_runs(engine, retention_days) if retention_days else 0
            if removed:
                log_event(
                    logger,
                    "USAGE_RECORDS_EXPIRED",
                    total=removed,
                    retention_days=retention_days,
                )
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            log_event(
                logger,
                "USAGE_RETENTION_FAILED",
                stage="delete_expired_runs",
                error_code=type(error).__name__,
            )

        try:
            await asyncio.wait_for(stop.wait(), timeout=RETENTION_INTERVAL_SECONDS)
        except TimeoutError:
            pass
