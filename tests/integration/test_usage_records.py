"""
실제 PostgreSQL에서 사용량 실행 기록 저장(성공·HTTP 오류)과
기간 집계(미확인 토큰·비용 구분, 프로젝트 격리)를 검사한다.

OpenSearch·Gateway·Garage에 접속하지 않는다. 별도 문서 테스트 DB만 허용한다.
테스트용 프로젝트 ID를 새로 만들어 집계가 다른 테스트 행과 섞이지 않게 하고, 끝나면 그 행만 지운다.
"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from api.services.gateway import ChatResult
from api.services.usage import (
    CANCELLED_ERROR_CODE,
    daily_kind_summary,
    daily_summary,
    model_summary,
    period_start,
    period_totals,
    recent_runs,
    run_summary,
    track_run,
    user_summary,
)
from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import UsageModelCall, UsageRun
from tests.fixtures.accounts import insert_project
from worker.usage_retention import delete_expired_runs

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


def chat_result(prompt: int | None, completion: int | None, cost: Decimal | None) -> ChatResult:
    """
    사용량만 다른 합성 Gateway 응답을 만든다.

    :param prompt: 입력 토큰(None이면 미확인).
    :param completion: 출력 토큰(None이면 미확인).
    :param cost: 추정 비용(None이면 미확인).
    :return: 합성 응답.
    """

    return ChatResult(
        content="",
        model="local-chat",
        gateway_call_id=f"call-{uuid4()}",
        prompt_tokens=prompt,
        completion_tokens=completion,
        cost_usd=cost,
        latency_ms=1000,
    )


@pytest.mark.asyncio
async def test_runs_are_recorded_and_summarized_without_zeroing_unknowns() -> None:
    """
    성공 실행·HTTP 오류 실행이 모두 저장되고(오류 코드 포함), 모델별 합계가 관측한 토큰만 더하며
    미확인 수를 따로 세고, 다른 프로젝트 기록이 섞이지 않는지 확인한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()
    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("USAGE_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)
    project = await insert_project(engine)
    other = await insert_project(engine)
    run_ids: list[UUID] = [uuid4(), uuid4(), uuid4(), uuid4()]

    try:
        async with track_run(engine, project, run_ids[0], "answer", None) as run:
            run.add_call(chat_result(100, 20, Decimal(0)))

        with pytest.raises(HTTPException):
            async with track_run(engine, project, run_ids[1], "keyword_suggestions", None) as run:
                run.add_call(chat_result(None, None, None))
                run.add_failed_call("local-chat", "KEYWORD_MODEL_UNAVAILABLE", 5)
                raise HTTPException(503, detail={"code": "KEYWORD_MODEL_UNAVAILABLE"})

        async with track_run(engine, project, run_ids[2], "search", None):
            pass

        async with track_run(engine, other, run_ids[3], "answer", None) as run:
            run.add_call(chat_result(999, 999, Decimal(1)))

        async with engine.connect() as connection:
            failed = (
                await connection.execute(
                    select(UsageRun.status, UsageRun.error_code).where(UsageRun.id == run_ids[1])
                )
            ).one()
            attempts = (
                await connection.execute(
                    select(UsageModelCall.attempt, UsageModelCall.status)
                    .where(UsageModelCall.run_id == run_ids[1])
                    .order_by(UsageModelCall.attempt)
                )
            ).all()

        assert tuple(failed) == ("failed", "KEYWORD_MODEL_UNAVAILABLE")
        assert [tuple(row) for row in attempts] == [(1, "succeeded"), (2, "failed")]

        since = period_start(1)
        kinds = {row["kind"]: row for row in await run_summary(engine, project, since)}
        assert set(kinds) == {"answer", "keyword_suggestions", "search"}
        assert kinds["keyword_suggestions"]["failed"] == 1

        (model,) = await model_summary(engine, project, since)
        assert model["calls"] == 3 and model["failed"] == 1
        assert model["prompt_tokens"] == 100 and model["completion_tokens"] == 20
        assert model["unknown_token_calls"] == 2
        assert model["cost_usd"] == Decimal(0) and model["unknown_cost_calls"] == 2

        (day,) = await daily_summary(engine, project, since)
        assert (day["runs"], day["failed"], day["model_calls"], day["tokens"]) == (3, 1, 3, 120)

        kinds_by_day = await daily_kind_summary(engine, project, since)
        assert [(row["kind"], row["runs"], row["failed"]) for row in kinds_by_day] == [
            ("answer", 1, 0),
            ("keyword_suggestions", 1, 1),
            ("search", 1, 0),
        ]

        (no_user,) = await user_summary(engine, project, since)
        assert no_user["user_id"] is None and no_user["display_name"] is None
        assert (no_user["runs"], no_user["failed"], no_user["model_calls"]) == (3, 1, 3)
        assert no_user["tokens"] == 120

        totals = await period_totals(engine, project, since, datetime.now(UTC))
        assert (totals["runs"], totals["failed"], totals["model_calls"]) == (3, 1, 3)
        assert (totals["tokens"], totals["unknown_token_calls"]) == (120, 2)
        before = await period_totals(engine, project, since - timedelta(days=1), since)
        assert (before["runs"], before["model_calls"], before["tokens"]) == (0, 0, None)

        recent = {row["id"]: row for row in await recent_runs(engine, project)}
        assert set(recent) == set(run_ids[:3])
        assert recent[run_ids[0]]["user_display_name"] is None
        assert recent[run_ids[0]]["tokens"] == 120
        assert recent[run_ids[1]]["tokens"] is None
        assert recent[run_ids[2]]["model_calls"] == 0
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete(UsageRun).where(UsageRun.id.in_(run_ids)))

        await engine.dispose()


@pytest.mark.asyncio
async def test_retention_deletes_only_runs_older_than_the_period_with_their_calls() -> None:
    """
    보관 기간보다 오래된 실행과 그 모델 호출만 지우고, 기간 안의 실행은 남기는지 확인한다.

    :return: 없음.
    """

    settings = load_settings()
    engine = create_database_engine(settings)
    project = await insert_project(engine)
    old_run, recent_run = uuid4(), uuid4()

    try:
        async with track_run(engine, project, old_run, "answer", None) as run:
            run.add_call(chat_result(10, 2, Decimal(0)))

        async with track_run(engine, project, recent_run, "answer", None) as run:
            run.add_call(chat_result(10, 2, Decimal(0)))

        async with engine.begin() as connection:
            await connection.execute(
                update(UsageRun)
                .where(UsageRun.id == old_run)
                .values(started_at=datetime.now(UTC) - timedelta(days=31))
            )

        removed = await delete_expired_runs(engine, retention_days=30)

        async with engine.connect() as connection:
            remaining = set(
                (
                    await connection.execute(
                        select(UsageRun.id).where(UsageRun.id.in_([old_run, recent_run]))
                    )
                ).scalars()
            )
            old_calls = (
                await connection.execute(
                    select(UsageModelCall.id).where(UsageModelCall.run_id == old_run)
                )
            ).all()

        assert removed >= 1
        assert remaining == {recent_run}
        assert old_calls == []
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete(UsageRun).where(UsageRun.project_id == project))

        await engine.dispose()


@pytest.mark.asyncio
async def test_cancelled_run_is_recorded_as_cancelled() -> None:
    """
    처리 중에 취소된 실행(답변 멈춤)도 지금까지의 모델 호출과 함께 취소 코드로 저장되는지 확인한다.

    :return: 없음.
    """

    settings = load_settings()
    engine = create_database_engine(settings)
    project = await insert_project(engine)
    run_id = uuid4()
    started = asyncio.Event()

    async def answer_until_cancelled() -> None:
        """
        모델 호출 하나를 더한 뒤 취소될 때까지 기다리는 답변 흉내.

        :return: 없음.
        :raises asyncio.CancelledError: 취소될 때.
        """

        async with track_run(engine, project, run_id, "chat", None) as run:
            run.add_call(chat_result(10, 2, Decimal(0)))
            started.set()
            await asyncio.Event().wait()

    try:
        work = asyncio.create_task(answer_until_cancelled())
        await started.wait()
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work

        async with engine.connect() as connection:
            saved = (await connection.execute(select(UsageRun).where(UsageRun.id == run_id))).one()
            calls = (
                await connection.execute(
                    select(UsageModelCall).where(UsageModelCall.run_id == run_id)
                )
            ).all()

        assert saved.status == "failed"
        assert saved.error_code == CANCELLED_ERROR_CODE
        assert len(calls) == 1
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete(UsageRun).where(UsageRun.project_id == project))
        await engine.dispose()
