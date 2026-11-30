"""
worker의 반복 작업(문서 처리·색인)이 DB·Garage·OpenSearch의 일시 장애를 견디게 한다.

백업·복원·재부팅처럼 의존 서비스가 다시 켜지는 동안에는 연결 실패·시간 초과가 잠깐 난다.
이때 worker 전체를 멈추지 않고 5초 뒤 같은 반복을 다시 시도한다. 연속 30번(약 2분 30초) 실패하면
예외로 worker를 멈춰 컨테이너 재시작에 맡긴다(무한 재시도하지 않는다).
로그에는 단계 이름·예외 종류·시도 횟수만 남기고 예외 메시지와 스택 트레이스는 남기지 않는다.
"""

import asyncio
import logging

import httpx
from sqlalchemy.exc import SQLAlchemyError

from domain.common.logging import log_event
from domain.search.client import SearchUnavailable

# 의존 서비스가 잠깐 응답하지 않을 때 나는 예외.
# 그 밖의 예외(프로그램 오류)는 그대로 worker를 멈춘다.
TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    SQLAlchemyError,
    OSError,
    TimeoutError,
    httpx.HTTPError,
    SearchUnavailable,
)
MAX_CONSECUTIVE_FAILURES = 30
RETRY_SECONDS = 5.0

logger = logging.getLogger("folqena.worker")


class TransientFailures:
    """
    한 반복 작업의 연속 일시 실패 횟수를 세고, 다시 시도할지 멈출지 정한다.
    """

    def __init__(self, stage: str) -> None:
        """
        단계 이름과 실패 횟수를 준비한다.

        :param stage: 로그에 남길 반복 작업 이름(documents·indexing).
        :return: 없음.
        """

        self.stage = stage
        self.count = 0

    async def record_failure(self, error: BaseException, stop: asyncio.Event) -> None:
        """
        실패를 기록하고 RETRY_SECONDS 동안(또는 종료 신호까지) 기다린다.

        :param error: 일시 장애로 본 예외.
        :param stop: 프로세스 종료 신호.
        :return: 없음.
        :raises RuntimeError: 연속 실패가 상한에 닿은 경우(WORKER_DEPENDENCY_UNAVAILABLE).
        """

        self.count += 1
        log_event(
            logger,
            "WORKER_LOOP_RETRY",
            level=logging.WARNING,
            stage=self.stage,
            error_code=type(error).__name__,
            attempt=self.count,
            retry_seconds=RETRY_SECONDS,
        )

        if self.count >= MAX_CONSECUTIVE_FAILURES:
            raise RuntimeError("WORKER_DEPENDENCY_UNAVAILABLE") from None

        try:
            await asyncio.wait_for(stop.wait(), timeout=RETRY_SECONDS)
        except TimeoutError:
            pass

    def record_success(self) -> None:
        """
        한 번이라도 실패한 뒤 성공하면 회복을 기록하고 횟수를 0으로 되돌린다.

        :return: 없음.
        """

        if self.count:
            log_event(logger, "WORKER_LOOP_RECOVERED", stage=self.stage, attempt=self.count)

        self.count = 0
