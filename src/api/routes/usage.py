"""
인증된 프로젝트의 기간별 실행·모델 호출 사용량을 보여 주는 API를 제공한다.

토큰·비용을 관측하지 못한 호출은 합계에 0으로 넣지 않고 미확인 수로 따로 돌려준다.
추정 비용은 Gateway 설정 단가(로컬 모델은 0) 기준이며 실제 지출이 아니다.
질의·본문 원문은 기록하지 않으므로 응답에도 없다.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine

from api.dependencies.auth import ProjectAdmin
from api.dependencies.database import get_engine
from api.services.usage import (
    daily_kind_summary,
    daily_summary,
    model_summary,
    period_start,
    period_totals,
    recent_runs,
    run_summary,
    user_summary,
)

router = APIRouter(prefix="/api/projects/{project_id}", tags=["usage"])
Engine = Annotated[AsyncEngine, Depends(get_engine)]
MAX_DAYS = 90


class RunKindUsage(BaseModel):
    """
    실행 종류 하나의 실행 수·실패 수·소요 시간 중앙값/95분위다.
    """

    kind: str
    runs: int
    failed: int
    p50_ms: float
    p95_ms: float


class ModelUsage(BaseModel):
    """
    모델 하나의 호출 수·실패 수·관측한 토큰 합·미확인 수·추정 비용·지연 중앙값이다.

    토큰 합은 관측한 호출만 더한 값이고, 하나도 관측하지 못했으면 None이다.
    """

    model: str
    calls: int
    failed: int
    prompt_tokens: int | None
    completion_tokens: int | None
    unknown_token_calls: int
    estimated_cost_usd: Decimal | None
    unknown_cost_calls: int
    p50_ms: float


class DailyUsage(BaseModel):
    """
    날짜(UTC) 하나의 실행 수·실패 수·모델 호출 수·관측한 토큰 합이다.
    """

    day: date
    runs: int
    failed: int
    model_calls: int
    tokens: int | None


class DailyKindUsage(BaseModel):
    """
    날짜(UTC)·실행 종류 하나의 실행 수·실패 수·소요 시간 중앙값/95분위다.
    """

    day: date
    kind: str
    runs: int
    failed: int
    p50_ms: float
    p95_ms: float


class UserUsage(BaseModel):
    """
    요청한 사용자 한 명의 기간 사용량이다.

    user_id가 None이면 사용자가 없는 실행(관리 명령 등)이나 지워진 사용자의 실행을 모은 행이다.
    tokens는 관측한 토큰만 더한 값이고, 모델 호출이 없으면 None이다.
    """

    user_id: UUID | None
    display_name: str | None
    login: str | None
    runs: int
    failed: int
    model_calls: int
    tokens: int | None
    last_at: datetime


class PeriodTotals(BaseModel):
    """
    한 구간의 실행·실패·모델 호출 수와 관측한 토큰 합, 토큰을 모르는 호출 수다.
    """

    start: datetime
    end: datetime
    runs: int
    failed: int
    model_calls: int
    tokens: int | None
    unknown_token_calls: int


class RecentRun(BaseModel):
    """
    최근 실행 하나다. tokens는 모델 호출이 없거나 토큰을 모르는 호출이 있으면 None이다.

    user_display_name은 요청한 사용자 이름이며, 사용자가 없거나 지워졌으면 None이다.
    """

    id: UUID
    kind: str
    status: str
    error_code: str | None
    elapsed_ms: int
    started_at: datetime
    user_display_name: str | None
    model_calls: int
    tokens: int | None


class UsageResponse(BaseModel):
    """
    기간 사용량 요약이다.
    """

    model_config = ConfigDict(extra="forbid")
    days: int
    since: datetime
    user_scope: str
    totals: PeriodTotals
    previous: PeriodTotals
    runs: list[RunKindUsage]
    models: list[ModelUsage]
    daily: list[DailyUsage]
    daily_kinds: list[DailyKindUsage]
    users: list[UserUsage]
    recent: list[RecentRun]


@router.get("/usage", response_model=UsageResponse)
async def project_usage(
    engine: Engine,
    access: ProjectAdmin,
    days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = 7,
) -> UsageResponse:
    """
    인증된 프로젝트의 최근 days일 사용량을 종류별·모델별·날짜별·사용자별로 요약한다.

    최근 실행 목록도 함께 돌려준다.

    합계는 지금 기간과 바로 앞 같은 길이 기간(비교용)을 함께 돌려준다.

    :param engine: 비동기 DB 엔진.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param days: 오늘(UTC)을 포함한 기간 일수(1~90).
    :return: 사용량 요약.
    """

    project = access.project_id
    since = period_start(days)
    now = datetime.now(UTC)
    previous_start = since - timedelta(days=days)

    model_rows = await model_summary(engine, project, since)
    totals = await period_totals(engine, project, since, now)
    previous = await period_totals(engine, project, previous_start, since)

    return UsageResponse(
        days=days,
        since=since,
        user_scope="project",
        totals=PeriodTotals(start=since, end=now, **totals),
        previous=PeriodTotals(start=previous_start, end=since, **previous),
        runs=[RunKindUsage(**row) for row in await run_summary(engine, project, since)],
        models=[
            ModelUsage(
                model=row["model"],
                calls=row["calls"],
                failed=row["failed"],
                prompt_tokens=row["prompt_tokens"],
                completion_tokens=row["completion_tokens"],
                unknown_token_calls=row["unknown_token_calls"],
                estimated_cost_usd=row["cost_usd"],
                unknown_cost_calls=row["unknown_cost_calls"],
                p50_ms=row["p50_ms"],
            )
            for row in model_rows
        ],
        daily=[DailyUsage(**row) for row in await daily_summary(engine, project, since)],
        daily_kinds=[
            DailyKindUsage(**row) for row in await daily_kind_summary(engine, project, since)
        ],
        users=[UserUsage(**row) for row in await user_summary(engine, project, since)],
        recent=[RecentRun(**row) for row in await recent_runs(engine, project)],
    )
