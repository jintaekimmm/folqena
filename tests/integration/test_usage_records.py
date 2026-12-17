"""
사용량 기록의 HTTP 기간 집계(미확인 토큰·비용 구분, 프로젝트 격리)와
worker의 보관 기간 정리를 검사한다.

기록은 DB에 직접 만든다. 별도 문서 테스트 DB만 허용한다.
"""

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import UsageModelCall, UsageRun
from tests.fixtures.accounts import admin_client, create_project, insert_project
from worker.usage_retention import delete_expired_runs

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


async def add_run(
    engine: AsyncEngine,
    project: UUID,
    run_id: UUID,
    kind: str,
    started_at: datetime,
    calls: list[tuple[int | None, int | None]],
    error_code: str | None = None,
) -> None:
    """
    실행 한 건과 모델 호출들을 DB에 만든다. 토큰을 모르는 호출은 비용도 모르는 것으로 둔다.

    :param engine: 테스트 DB 엔진.
    :param project: 프로젝트 ID.
    :param run_id: 만들 실행 ID.
    :param kind: 실행 종류.
    :param started_at: 시작 시각.
    :param calls: 호출마다 (입력 토큰, 출력 토큰). 모르면 None.
    :param error_code: 실패한 실행의 오류 코드. 성공이면 None.
    :return: 없음.
    """

    async with AsyncSession(engine) as session:
        session.add(
            UsageRun(
                id=run_id,
                project_id=project,
                user_id=None,
                kind=kind,
                status="failed" if error_code else "succeeded",
                error_code=error_code,
                elapsed_ms=5,
                started_at=started_at,
            )
        )
        await session.flush()
        for attempt, (prompt, completion) in enumerate(calls, start=1):
            session.add(
                UsageModelCall(
                    id=uuid4(),
                    run_id=run_id,
                    attempt=attempt,
                    model="synthetic-model",
                    gateway_call_id=None,
                    status="succeeded",
                    error_code=None,
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    cost_usd=None if prompt is None else Decimal(0),
                    latency_ms=1000,
                    created_at=started_at,
                )
            )

        await session.commit()


@pytest.mark.asyncio
async def test_usage_is_summarized_without_zeroing_unknowns() -> None:
    """
    합계가 관측한 토큰만 더하고 미확인 수를 따로 세며,
    다른 프로젝트와 기간 밖 기록이 섞이지 않는지 확인한다.

    :return: 없음.
    """

    engine = create_database_engine(load_settings())
    answer, suggestion, search = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)

    try:
        async with admin_client() as admin:
            project = UUID(await create_project(admin, "usage"))
            other = UUID(await create_project(admin, "usage"))
            await add_run(engine, project, answer, "answer", now, [(100, 20)])
            await add_run(
                engine,
                project,
                suggestion,
                "keyword_suggestions",
                now,
                [(None, None), (None, None)],
                "KEYWORD_MODEL_UNAVAILABLE",
            )
            await add_run(engine, project, search, "search", now, [])
            yesterday = now - timedelta(days=1)
            await add_run(engine, project, uuid4(), "search", yesterday, [])
            await add_run(engine, other, uuid4(), "answer", now, [(999, 999)])

            response = await admin.get(f"/api/projects/{project}/usage", params={"days": 1})
    finally:
        await engine.dispose()

    assert response.status_code == 200
    usage = response.json()
    totals = usage["totals"]
    assert (totals["runs"], totals["failed"], totals["model_calls"]) == (3, 1, 3)
    assert (totals["tokens"], totals["unknown_token_calls"]) == (120, 2)
    previous = usage["previous"]
    assert (previous["runs"], previous["model_calls"], previous["tokens"]) == (1, 0, None)

    kinds = {row["kind"]: (row["runs"], row["failed"]) for row in usage["runs"]}
    assert kinds == {"answer": (1, 0), "keyword_suggestions": (1, 1), "search": (1, 0)}
    (model,) = usage["models"]
    assert (model["calls"], model["prompt_tokens"], model["completion_tokens"]) == (3, 100, 20)
    assert (model["unknown_token_calls"], model["unknown_cost_calls"]) == (2, 2)
    assert Decimal(model["estimated_cost_usd"]) == 0

    recent = {row["id"]: row for row in usage["recent"]}
    assert recent[str(answer)]["tokens"] == 120
    assert recent[str(suggestion)]["tokens"] is None
    assert recent[str(suggestion)]["error_code"] == "KEYWORD_MODEL_UNAVAILABLE"
    assert recent[str(search)]["model_calls"] == 0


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
        now = datetime.now(UTC)
        await add_run(engine, project, old_run, "answer", now - timedelta(days=31), [(10, 2)])
        await add_run(engine, project, recent_run, "answer", now, [(10, 2)])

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
