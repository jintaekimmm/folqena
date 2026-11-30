"""
worker 반복 작업의 일시 장애 처리(worker.loop_guard)가 다시 시도·회복·상한을 지키는지 검사한다.
"""

import asyncio
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from domain.common.config import Settings
from worker import loop_guard, project_purge
from worker.loop_guard import TransientFailures


async def test_failures_retry_then_recover_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    실패는 횟수를 늘리고 기다린 뒤 돌아오며, 성공하면 횟수가 0으로 돌아가는지 확인한다.

    :param monkeypatch: 대기 시간을 0으로 줄일 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(loop_guard, "RETRY_SECONDS", 0.0)
    failures = TransientFailures("documents")
    stop = asyncio.Event()

    await failures.record_failure(ConnectionRefusedError(), stop)
    await failures.record_failure(TimeoutError(), stop)
    assert failures.count == 2

    failures.record_success()
    assert failures.count == 0


async def test_failures_stop_worker_at_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    연속 실패가 상한에 닿으면 WORKER_DEPENDENCY_UNAVAILABLE로 멈추는지 확인한다(무한 재시도 금지).

    :param monkeypatch: 대기 시간을 0으로 줄일 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(loop_guard, "RETRY_SECONDS", 0.0)
    failures = TransientFailures("indexing")
    stop = asyncio.Event()

    for _ in range(loop_guard.MAX_CONSECUTIVE_FAILURES - 1):
        await failures.record_failure(OSError(), stop)

    with pytest.raises(RuntimeError, match="WORKER_DEPENDENCY_UNAVAILABLE"):
        await failures.record_failure(OSError(), stop)


def test_program_errors_are_not_treated_as_transient() -> None:
    """
    프로그램 오류(ValueError·KeyError)는 일시 장애로 보지 않아 worker를 멈추게 두는지 확인한다.

    :return: 없음.
    """

    assert not issubclass(ValueError, loop_guard.TRANSIENT_ERRORS)
    assert not issubclass(KeyError, loop_guard.TRANSIENT_ERRORS)
    assert issubclass(ConnectionRefusedError, loop_guard.TRANSIENT_ERRORS)


async def test_project_purge_retries_database_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    삭제 대상 조회가 DB 시간 초과로 한 번 실패해도 정리 루프가 멈추지 않고 다시 조회하는지 확인한다.

    복원 직후 worker가 이 오류로 종료된 경우를 재현한다. 실제 DB·저장소에는 접속하지 않는다.

    :param monkeypatch: 조회 함수·저장소·대기 시간을 바꿀 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(loop_guard, "RETRY_SECONDS", 0.0)
    stop = asyncio.Event()
    calls: list[int] = []

    async def flaky_next_project(engine: AsyncEngine, delay_seconds: int) -> UUID | None:
        """
        첫 호출은 TimeoutError를 내고, 두 번째 호출은 종료 신호를 켠 뒤 대상 없음을 돌려준다.

        :param engine: 쓰지 않는 DB 엔진(원래 함수와 인자를 맞춘다).
        :param delay_seconds: 삭제 유예 시간.
        :return: 항상 None.
        :raises TimeoutError: 첫 호출에서.
        """

        calls.append(delay_seconds)
        if len(calls) == 1:
            raise TimeoutError

        stop.set()

        return None

    monkeypatch.setattr(project_purge, "next_project_to_purge", flaky_next_project)
    monkeypatch.setattr(project_purge, "ObjectStorage", lambda settings: None)
    settings = Settings(
        db_host="postgres",
        db_password=SecretStr("long-test-password-for-testing"),
        allowed_hosts=["example.test"],
        search_indexing_enabled=False,
    )
    engine = create_async_engine("postgresql+asyncpg://test:test@localhost/test")

    await project_purge.run_project_purge(engine, settings, stop)
    await engine.dispose()

    assert len(calls) == 2
