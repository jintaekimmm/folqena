"""
API 실행과 모델 호출 사용량을 기록하고, 인증된 프로젝트의 기간별 사용량을 집계한다.

- 기록: 라우터가 `track_run`으로 요청 처리를 감싸면, 끝날 때(성공·HTTP 오류·그 밖의 예외 모두)
  실행 한 건과 그 안의 모델 호출 시도를 요청 세션과 별도 트랜잭션으로 저장한다.
  요청이 실패해 롤백돼도 실패 기록은 남는다. 기록 저장이 DB 오류로 실패하면
  USAGE_RECORD_FAILED 로그만 남기고 사용자 응답은 바꾸지 않는다.
- 저장하는 것: 실행 ID(=요청 ID)·프로젝트·종류·결과·오류 코드·소요 시간,
  모델 호출의 Gateway 공개 모델 이름·Gateway 호출 ID·토큰·추정 비용·지연·결과.
  질의·본문·답변 원문은 저장하지 않는다.
- 집계: 토큰·비용을 관측하지 못한 호출은 합계에 0으로 넣지 않고 따로 센다.
  기간 합계는 같은 길이의 바로 앞 기간과 비교할 수 있게 [시작, 끝) 구간으로 센다.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import Date, case, cast, func, insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from api.services.answer_model import CUSTOM_MODEL_NAME as CUSTOM_MODEL_ALIAS
from api.services.gateway import ChatResult
from api.services.model_catalog import CATALOG_PREFIX as CATALOG_ALIAS_PREFIX
from domain.common.logging import log_event
from domain.models import AnswerModelSetting, CatalogModel, UsageModelCall, UsageRun, User

logger = logging.getLogger("folqena.api.usage")
RECENT_RUNS = 20
UNKNOWN_ERROR_CODE = "INTERNAL_ERROR"
CANCELLED_ERROR_CODE = "REQUEST_CANCELLED"


@dataclass
class ModelCallRecord:
    """
    실행 안의 모델 호출 시도 하나다. 실패한 시도는 토큰·비용·호출 ID가 None이다.
    """

    model: str
    status: str
    error_code: str | None
    gateway_call_id: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: Decimal | None
    latency_ms: int


@dataclass
class RunTracker:
    """
    처리 중인 실행 한 건의 정보와 모델 호출 시도 목록이다.
    """

    run_id: UUID
    project_id: UUID
    kind: str
    user_id: UUID | None
    calls: list[ModelCallRecord] = field(default_factory=list)

    def add_call(self, result: ChatResult) -> None:
        """
        성공한 모델 호출 시도를 더한다.

        :param result: Gateway 응답 사용량.
        :return: 없음.
        """

        self.calls.append(
            ModelCallRecord(
                model=result.model,
                status="succeeded",
                error_code=None,
                gateway_call_id=result.gateway_call_id,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                cost_usd=result.cost_usd,
                latency_ms=result.latency_ms,
            )
        )

    def add_failed_call(self, model: str, error_code: str, latency_ms: int) -> None:
        """
        실패한 모델 호출 시도를 더한다. 토큰·비용은 미확인(None)이다.

        :param model: Gateway 공개 모델 이름.
        :param error_code: 호출 오류 코드.
        :param latency_ms: 실패까지 걸린 시간.
        :return: 없음.
        """

        self.calls.append(
            ModelCallRecord(
                model=model,
                status="failed",
                error_code=error_code,
                gateway_call_id=None,
                prompt_tokens=None,
                completion_tokens=None,
                cost_usd=None,
                latency_ms=latency_ms,
            )
        )


def error_code_of(error: Exception) -> str:
    """
    HTTP 오류의 detail에서 고정 오류 코드를 읽는다. 없으면 상태 코드로 만든다.

    :param error: 처리 중 발생한 예외.
    :return: 오류 코드(최대 64자).
    """

    if isinstance(error, HTTPException):
        detail = error.detail
        if isinstance(detail, dict) and isinstance(detail.get("code"), str):
            return str(detail["code"])[:64]

        return f"HTTP_{error.status_code}"

    return UNKNOWN_ERROR_CODE


async def model_display_names(connection: AsyncConnection, aliases: set[str]) -> dict[str, str]:
    """
    Gateway 공개 이름(별칭)을 기록할 실제 모델 이름으로 바꾼다.

    관리자가 고른 시스템 기본(`custom-chat`)은 답변 모델 설정의 모델 이름, 카탈로그(`catalog-…`)는
    그 항목의 모델 이름이다. 기록하는 순간의 이름을 저장하므로
    나중에 모델을 바꿔도 지난 기록은 그대로다.
    env 기본(`local-chat`)처럼 알 수 없는 별칭은 그대로 둔다.

    :param connection: 사용량 저장 트랜잭션의 DB 연결.
    :param aliases: 이번 실행의 모델 호출 별칭들.
    :return: 별칭 → 실제 모델 이름(찾은 것만).
    """

    names: dict[str, str] = {}
    if CUSTOM_MODEL_ALIAS in aliases:
        custom = await connection.scalar(
            select(AnswerModelSetting.model).where(AnswerModelSetting.source == "custom")
        )
        if custom:
            names[CUSTOM_MODEL_ALIAS] = custom

    catalog = [alias for alias in aliases if alias.startswith(CATALOG_ALIAS_PREFIX)]
    if catalog:
        rows = await connection.execute(
            select(CatalogModel.gateway_name, CatalogModel.model).where(
                CatalogModel.gateway_name.in_(catalog)
            )
        )
        names.update({alias: model for alias, model in rows.tuples()})

    return names


async def save_run(
    engine: AsyncEngine,
    tracker: RunTracker,
    started_at: datetime,
    elapsed_ms: int,
    error_code: str | None,
) -> None:
    """
    실행과 모델 호출 시도를 한 트랜잭션으로 저장한다.

    :param engine: 비동기 DB 엔진(요청 세션과 별도 연결).
    :param tracker: 실행 정보와 호출 시도.
    :param started_at: 실행 시작 시각.
    :param elapsed_ms: 실행 소요 시간.
    :param error_code: 실패면 오류 코드, 성공이면 None.
    :return: 없음.
    :raises SQLAlchemyError: 저장에 실패한 경우.
    """

    async with engine.begin() as connection:
        names = await model_display_names(connection, {call.model for call in tracker.calls})
        await connection.execute(
            insert(UsageRun).values(
                id=tracker.run_id,
                project_id=tracker.project_id,
                user_id=tracker.user_id,
                kind=tracker.kind,
                status="failed" if error_code else "succeeded",
                error_code=error_code,
                elapsed_ms=elapsed_ms,
                started_at=started_at,
            )
        )
        for attempt, call in enumerate(tracker.calls, start=1):
            await connection.execute(
                insert(UsageModelCall).values(
                    id=uuid4(),
                    run_id=tracker.run_id,
                    attempt=attempt,
                    model=names.get(call.model, call.model)[:128],
                    gateway_call_id=call.gateway_call_id[:128] if call.gateway_call_id else None,
                    status=call.status,
                    error_code=call.error_code,
                    prompt_tokens=call.prompt_tokens,
                    completion_tokens=call.completion_tokens,
                    cost_usd=call.cost_usd,
                    latency_ms=call.latency_ms,
                    created_at=started_at,
                )
            )


@asynccontextmanager
async def track_run(
    engine: AsyncEngine, project_id: UUID, run_id: UUID, kind: str, user_id: UUID | None
) -> AsyncIterator[RunTracker]:
    """
    요청 처리를 감싸 끝날 때 실행 기록을 저장한다. 처리 중 예외는 기록한 뒤 그대로 다시 던진다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param run_id: 실행 ID(요청 ID).
    :param kind: 실행 종류(search, answer, keywords, keyword_suggestions, chat).
    :param user_id: 요청한 로그인 사용자(관리 명령 등 사용자가 없으면 None).
    :return: 모델 호출을 더할 추적기를 yield한다. 저장은 이 함수가 끝낼 때 한다.
    """

    tracker = RunTracker(run_id=run_id, project_id=project_id, kind=kind, user_id=user_id)
    started_at = datetime.now(UTC)
    started = time.monotonic()
    error_code: str | None = None

    try:
        yield tracker
    except asyncio.CancelledError:
        # 클라이언트 연결 종료 등으로 처리가 취소된 경우다. 저장도 취소될 수 있다.
        error_code = CANCELLED_ERROR_CODE
        raise
    except Exception as error:
        error_code = error_code_of(error)
        raise
    finally:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        try:
            await save_run(engine, tracker, started_at, elapsed_ms, error_code)
        except SQLAlchemyError:
            log_event(logger, "USAGE_RECORD_FAILED", request_id=run_id, stage=kind)


def period_start(days: int) -> datetime:
    """
    오늘(UTC)을 포함한 최근 days일의 시작 시각을 구한다.

    :param days: 기간 일수(1 이상).
    :return: 기간 시작 시각(UTC 자정).
    """

    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=days - 1)


async def run_summary(
    engine: AsyncEngine, project_id: UUID, since: datetime
) -> list[dict[str, Any]]:
    """
    실행 종류별 실행 수·실패 수·소요 시간 중앙값/95분위를 구한다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param since: 기간 시작 시각.
    :return: 종류별 집계 행.
    """

    query = (
        select(
            UsageRun.kind,
            func.count().label("runs"),
            func.count().filter(UsageRun.status == "failed").label("failed"),
            func.percentile_cont(0.5).within_group(UsageRun.elapsed_ms).label("p50_ms"),
            func.percentile_cont(0.95).within_group(UsageRun.elapsed_ms).label("p95_ms"),
        )
        .where(UsageRun.project_id == project_id, UsageRun.started_at >= since)
        .group_by(UsageRun.kind)
        .order_by(UsageRun.kind)
    )
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    return [dict(row) for row in rows]


async def model_summary(
    engine: AsyncEngine, project_id: UUID, since: datetime
) -> list[dict[str, Any]]:
    """
    모델별 호출 수·실패 수·토큰 합(관측한 것만)·미확인 수·추정 비용 합·지연 중앙값을 구한다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param since: 기간 시작 시각.
    :return: 모델별 집계 행.
    """

    unknown_tokens = (UsageModelCall.prompt_tokens.is_(None)) | (
        UsageModelCall.completion_tokens.is_(None)
    )
    query = (
        select(
            UsageModelCall.model,
            func.count().label("calls"),
            func.count().filter(UsageModelCall.status == "failed").label("failed"),
            func.sum(UsageModelCall.prompt_tokens).label("prompt_tokens"),
            func.sum(UsageModelCall.completion_tokens).label("completion_tokens"),
            func.count().filter(unknown_tokens).label("unknown_token_calls"),
            func.sum(UsageModelCall.cost_usd).label("cost_usd"),
            func.count().filter(UsageModelCall.cost_usd.is_(None)).label("unknown_cost_calls"),
            func.percentile_cont(0.5).within_group(UsageModelCall.latency_ms).label("p50_ms"),
        )
        .join(UsageRun, UsageRun.id == UsageModelCall.run_id)
        .where(UsageRun.project_id == project_id, UsageRun.started_at >= since)
        .group_by(UsageModelCall.model)
        .order_by(UsageModelCall.model)
    )

    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    return [dict(row) for row in rows]


async def daily_summary(
    engine: AsyncEngine, project_id: UUID, since: datetime
) -> list[dict[str, Any]]:
    """
    날짜(UTC)별 실행 수·실패 수·모델 호출 수·관측한 토큰 합을 구한다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param since: 기간 시작 시각.
    :return: 날짜 순 집계 행.
    """

    day = cast(func.timezone("UTC", UsageRun.started_at), Date).label("day")
    tokens = func.coalesce(UsageModelCall.prompt_tokens, 0) + func.coalesce(
        UsageModelCall.completion_tokens, 0
    )
    query = (
        select(
            day,
            func.count(func.distinct(UsageRun.id)).label("runs"),
            func.count(func.distinct(case((UsageRun.status == "failed", UsageRun.id)))).label(
                "failed"
            ),
            func.count(UsageModelCall.id).label("model_calls"),
            func.sum(tokens).label("tokens"),
        )
        .outerjoin(UsageModelCall, UsageModelCall.run_id == UsageRun.id)
        .where(UsageRun.project_id == project_id, UsageRun.started_at >= since)
        .group_by(day)
        .order_by(day)
    )

    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    return [dict(row) for row in rows]


async def recent_runs(engine: AsyncEngine, project_id: UUID) -> list[dict[str, Any]]:
    """
    최근 실행을 요청한 사용자 이름·모델 호출 수·토큰 합과 함께 읽는다.

    토큰을 모르는 호출이 있으면 토큰 합은 None이다. 사용자가 없거나 지워졌으면 이름은 None이다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :return: 최근 RECENT_RUNS개 실행(최신 순).
    """

    unknown = func.count().filter(
        UsageModelCall.id.is_not(None)
        & (UsageModelCall.prompt_tokens.is_(None) | UsageModelCall.completion_tokens.is_(None))
    )
    tokens = func.sum(UsageModelCall.prompt_tokens + UsageModelCall.completion_tokens)
    query = (
        select(
            UsageRun.id,
            UsageRun.kind,
            UsageRun.status,
            UsageRun.error_code,
            UsageRun.elapsed_ms,
            UsageRun.started_at,
            User.display_name.label("user_display_name"),
            func.count(UsageModelCall.id).label("model_calls"),
            case((unknown > 0, None), else_=tokens).label("tokens"),
        )
        .outerjoin(UsageModelCall, UsageModelCall.run_id == UsageRun.id)
        .outerjoin(User, User.id == UsageRun.user_id)
        .where(UsageRun.project_id == project_id)
        .group_by(UsageRun.id, User.display_name)
        .order_by(UsageRun.started_at.desc())
        .limit(RECENT_RUNS)
    )

    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    return [dict(row) for row in rows]


def utc_day(column: Any) -> Any:
    """
    시각 열을 UTC 날짜로 바꾸는 SQL 식을 만든다.

    :param column: timezone 있는 시각 열.
    :return: UTC 기준 날짜 식(label "day").
    """

    return cast(func.timezone("UTC", column), Date).label("day")


async def daily_kind_summary(
    engine: AsyncEngine, project_id: UUID, since: datetime
) -> list[dict[str, Any]]:
    """
    날짜(UTC)·실행 종류별 실행 수·실패 수·소요 시간 중앙값/95분위를 구한다.

    화면의 일별 종류 쌓기 막대와 종류별 응답 시간 추이에 쓴다. 실행이 없는 날은 행이 없다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param since: 기간 시작 시각.
    :return: 날짜·종류 순 집계 행.
    """

    day = utc_day(UsageRun.started_at)
    query = (
        select(
            day,
            UsageRun.kind,
            func.count().label("runs"),
            func.count().filter(UsageRun.status == "failed").label("failed"),
            func.percentile_cont(0.5).within_group(UsageRun.elapsed_ms).label("p50_ms"),
            func.percentile_cont(0.95).within_group(UsageRun.elapsed_ms).label("p95_ms"),
        )
        .where(UsageRun.project_id == project_id, UsageRun.started_at >= since)
        .group_by(day, UsageRun.kind)
        .order_by(day, UsageRun.kind)
    )

    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    return [dict(row) for row in rows]


async def user_summary(
    engine: AsyncEngine, project_id: UUID, since: datetime
) -> list[dict[str, Any]]:
    """
    요청한 사용자별 실행 수·실패 수·모델 호출 수·관측한 토큰 합·마지막 실행 시각을 구한다.

    사용자가 없는 실행(관리 명령 등)과 지워진 사용자의 실행은
    user_id·이름이 None인 한 행으로 모인다.
    실행 수가 많은 순이다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param since: 기간 시작 시각.
    :return: 사용자별 집계 행.
    """

    calls = (
        select(
            UsageModelCall.run_id,
            func.count().label("model_calls"),
            func.sum(UsageModelCall.prompt_tokens + UsageModelCall.completion_tokens).label(
                "tokens"
            ),
        )
        .group_by(UsageModelCall.run_id)
        .subquery()
    )
    runs = func.count(UsageRun.id)
    query = (
        select(
            UsageRun.user_id,
            User.display_name,
            User.login,
            runs.label("runs"),
            func.count().filter(UsageRun.status == "failed").label("failed"),
            func.coalesce(func.sum(calls.c.model_calls), 0).label("model_calls"),
            func.sum(calls.c.tokens).label("tokens"),
            func.max(UsageRun.started_at).label("last_at"),
        )
        .outerjoin(User, User.id == UsageRun.user_id)
        .outerjoin(calls, calls.c.run_id == UsageRun.id)
        .where(UsageRun.project_id == project_id, UsageRun.started_at >= since)
        .group_by(UsageRun.user_id, User.display_name, User.login)
        .order_by(runs.desc(), User.login)
    )

    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    return [dict(row) for row in rows]


async def period_totals(
    engine: AsyncEngine, project_id: UUID, start: datetime, end: datetime
) -> dict[str, Any]:
    """
    [start, end) 구간의 실행 수·실패 수·모델 호출 수·관측한 토큰 합·미확인 토큰 호출 수를 구한다.

    지금 기간과 바로 앞 같은 길이 기간을 같은 방식으로 세어 비교하는 데 쓴다.

    :param engine: 비동기 DB 엔진.
    :param project_id: 인증된 프로젝트.
    :param start: 구간 시작(포함).
    :param end: 구간 끝(제외).
    :return: 합계 한 행. 모델 호출이 없으면 tokens는 None이다.
    """

    in_period = (
        (UsageRun.project_id == project_id)
        & (UsageRun.started_at >= start)
        & (UsageRun.started_at < end)
    )
    run_query = select(
        func.count().label("runs"),
        func.count().filter(UsageRun.status == "failed").label("failed"),
    ).where(in_period)
    unknown_tokens = UsageModelCall.prompt_tokens.is_(None) | UsageModelCall.completion_tokens.is_(
        None
    )
    call_query = (
        select(
            func.count(UsageModelCall.id).label("model_calls"),
            func.sum(UsageModelCall.prompt_tokens + UsageModelCall.completion_tokens).label(
                "tokens"
            ),
            func.count(UsageModelCall.id).filter(unknown_tokens).label("unknown_token_calls"),
        )
        .join(UsageRun, UsageRun.id == UsageModelCall.run_id)
        .where(in_period)
    )

    async with engine.connect() as connection:
        run_row = (await connection.execute(run_query)).mappings().one()
        call_row = (await connection.execute(call_query)).mappings().one()

    return {**dict(run_row), **dict(call_row)}
