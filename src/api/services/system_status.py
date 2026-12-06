"""
관리 화면의 시스템 상태(worker 응답, 문서·색인 작업 대기와 실패, 검색 엔진 디스크)를 모은다.

PostgreSQL에서 worker heartbeat·documents·search_index_jobs를 읽고, 검색이 켜져 있으면
OpenSearch 노드 통계(`_nodes/stats/fs`)로 데이터 디스크 사용률을 잰다. 값을 바꾸지 않는다.
문서 이름·본문은 읽지 않고 상태별 개수·오류 코드·시각만 돌려준다.
OpenSearch에 연결하지 못하면 검색 항목만 `available=false`로 돌려주고 나머지는 그대로 보여 준다.
"""

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domain.search.client import SearchClient, SearchRejected, SearchUnavailable

Level = Literal["ok", "warn", "fail"]

# 최근 결과·실패율을 세는 기간.
RECENT_HOURS = 24
# 실패 원인으로 보여 줄 오류 코드 수(많은 순).
TOP_ERROR_CODES = 5
# 처리할 차례가 된 작업이 이만큼 기다리면 경고한다(worker가 밀리거나 멈춘 신호).
QUEUE_WAIT_WARN_SECONDS = 30 * 60
# OpenSearch는 데이터 디스크 90%(high watermark)부터 샤드를 옮기려 하고 95%에서 색인을 막는다.
# docker/doctor와 같은 기준으로 80% 이상은 경고, 90% 이상은 실패로 보여 준다.
SEARCH_DISK_WARN_PERCENT = 80
SEARCH_DISK_FAIL_PERCENT = 90


class WorkerView(BaseModel):
    """
    최근 heartbeat를 보낸 worker 하나다. worker_id는 컨테이너 호스트 이름이다.
    """

    worker_id: str
    last_seen_at: datetime


class WorkersView(BaseModel):
    """
    응답 중인 worker 목록과 가장 최근 heartbeat 시각이다.
    """

    level: Level
    responding: list[WorkerView]
    last_seen_at: datetime | None
    max_age_seconds: int


class ErrorCount(BaseModel):
    """
    오류 코드 하나와 그 개수다.
    """

    code: str
    count: int


class QueueView(BaseModel):
    """
    작업 표 하나(문서 분석 또는 검색 색인)의 상태별 개수와 대기·최근 결과다.

    waiting은 처리할 차례가 된 queued 작업 수, oldest_wait_seconds는 그중 가장 오래 기다린 시간이다.
    stalled는 running인데 lease가 지난 작업 수(worker가 처리 중 멈춘 경우)다.
    recent_*는 최근 RECENT_HOURS 시간 안에 끝난 작업이며, failure_rate는 그중 실패 비율이다.
    enabled=false면 이 설치에서 그 작업을 처리하지 않으므로(검색을 쓰지 않는 설치의 색인 작업)
    개수는 그대로 보여 주되 판정은 ok다.
    """

    level: Level
    enabled: bool
    counts: dict[str, int]
    waiting: int
    oldest_wait_seconds: int | None
    running: int
    stalled: int
    recent_finished: int
    recent_failed: int
    failure_rate: float | None
    recent_errors: list[ErrorCount]


class SearchView(BaseModel):
    """
    검색 엔진 상태다. enabled=false면 이 설치에서 검색을 쓰지 않는다.

    available=false면 OpenSearch에 연결하지 못한 것이고 디스크 값은 None이다.
    """

    level: Level
    enabled: bool
    available: bool
    disk_used_percent: float | None
    disk_free_bytes: int | None
    disk_total_bytes: int | None


class SystemStatusView(BaseModel):
    """
    관리 화면에 보여 줄 시스템 상태 전체와 판정 기준이다.
    """

    checked_at: datetime
    level: Level
    recent_hours: int
    queue_wait_warn_seconds: int
    search_disk_warn_percent: int
    search_disk_fail_percent: int
    workers: WorkersView
    documents: QueueView
    search_index: QueueView
    search: SearchView


def worst_level(levels: list[Level]) -> Level:
    """
    판정 여러 개 중 가장 나쁜 것을 고른다.

    :param levels: 판정 목록.
    :return: fail이 있으면 fail, 아니면 warn이 있으면 warn, 둘 다 없으면 ok.
    """

    if "fail" in levels:
        return "fail"

    if "warn" in levels:
        return "warn"

    return "ok"


async def database_now(session: AsyncSession) -> datetime:
    """
    DB 시계로 지금 시각을 읽는다. 대기 시간·heartbeat 판정을 DB 시각 하나로 맞춘다.

    :param session: 요청 DB 세션.
    :return: DB의 현재 시각(시간대 포함).
    :raises RuntimeError: DB가 시각을 돌려주지 않은 경우(DATABASE_CLOCK_UNAVAILABLE).
    """

    now = await session.scalar(text("SELECT clock_timestamp()"))

    if not isinstance(now, datetime):
        raise RuntimeError("DATABASE_CLOCK_UNAVAILABLE")

    return now


async def worker_status(session: AsyncSession, now: datetime, max_age_seconds: int) -> WorkersView:
    """
    max_age_seconds 안에 heartbeat를 보낸 worker를 모은다.

    컨테이너를 다시 만들면 호스트 이름이 바뀌어 예전 행이 남으므로, 오래된 행은 목록에 넣지 않고
    가장 최근 heartbeat 시각만 따로 돌려준다.

    :param session: 요청 DB 세션.
    :param now: 판정 기준 시각(DB 시계).
    :param max_age_seconds: 응답 중으로 볼 heartbeat 최대 나이(초).
    :return: 응답 중인 worker가 없으면 fail인 worker 상태.
    """

    rows = await session.execute(
        text(
            "SELECT worker_id, last_seen_at FROM worker_heartbeats "
            "WHERE last_seen_at > :cutoff ORDER BY worker_id"
        ),
        {"cutoff": now - timedelta(seconds=max_age_seconds)},
    )
    responding = [
        WorkerView(worker_id=row.worker_id, last_seen_at=row.last_seen_at) for row in rows
    ]
    last_seen_at = await session.scalar(text("SELECT max(last_seen_at) FROM worker_heartbeats"))

    level: Level = "ok" if responding else "fail"

    return WorkersView(
        level=level,
        responding=responding,
        last_seen_at=last_seen_at,
        max_age_seconds=max_age_seconds,
    )


async def queue_status(
    session: AsyncSession, table: str, now: datetime, enabled: bool = True
) -> QueueView:
    """
    작업 표 하나의 상태별 개수·대기·멈춘 작업·최근 결과를 센다.

    documents는 삭제한 문서(deleted_at)를 빼고, 끝난 상태는 succeeded·needs_review·failed로 본다.
    search_index_jobs는 succeeded·failed를 끝난 상태로 본다. 취소는 실패율에 넣지 않는다.

    :param session: 요청 DB 세션.
    :param table: "documents" 또는 "search_index_jobs"(고정 이름만 받는다).
    :param now: 판정 기준 시각(DB 시계).
    :param enabled: 이 설치가 그 작업을 처리하는지. False면 판정을 ok로 둔다.
    :return: 처리하는 작업에 실패가 있거나 대기·멈춘 작업이 기준을 넘으면 warn인 작업 상태.
    :raises ValueError: 정해진 표 이름이 아닌 경우.
    """

    if table == "documents":
        scope = "deleted_at IS NULL"
        finished = "('succeeded', 'needs_review', 'failed')"
    elif table == "search_index_jobs":
        scope = "TRUE"
        finished = "('succeeded', 'failed')"
    else:
        raise ValueError("UNKNOWN_QUEUE_TABLE")

    # table·scope·finished는 위의 고정 문자열에서만 오므로 SQL에 직접 넣어도 된다.
    count_rows = await session.execute(
        text(f"SELECT status, count(*) AS total FROM {table} WHERE {scope} GROUP BY status")
    )
    counts = {row.status: int(row.total) for row in count_rows}

    waiting_row = (
        await session.execute(
            text(
                f"SELECT count(*) AS waiting, min(next_attempt_at) AS oldest FROM {table} "
                f"WHERE {scope} AND status = 'queued' AND next_attempt_at <= :now"
            ),
            {"now": now},
        )
    ).one()
    stalled = await session.scalar(
        text(
            f"SELECT count(*) FROM {table} "
            f"WHERE {scope} AND status = 'running' AND lease_until < :now"
        ),
        {"now": now},
    )
    recent_rows = await session.execute(
        text(
            f"SELECT status, error_code, count(*) AS total FROM {table} "
            f"WHERE {scope} AND status IN {finished} "
            "AND updated_at >= :since GROUP BY status, error_code"
        ),
        {"since": now - timedelta(hours=RECENT_HOURS)},
    )

    recent_finished = 0
    recent_failed = 0
    error_counts: dict[str, int] = {}

    for row in recent_rows:
        total = int(row.total)
        recent_finished += total

        if row.status == "failed":
            recent_failed += total
            code = row.error_code or "UNKNOWN"
            error_counts[code] = error_counts.get(code, 0) + total

    ranked = sorted(error_counts.items(), key=lambda item: (-item[1], item[0]))
    recent_errors = [ErrorCount(code=code, count=count) for code, count in ranked[:TOP_ERROR_CODES]]

    oldest_wait_seconds = None

    if waiting_row.oldest is not None:
        oldest_wait_seconds = max(0, int((now - waiting_row.oldest).total_seconds()))

    failure_rate = None

    if recent_finished:
        failure_rate = recent_failed / recent_finished

    long_wait = oldest_wait_seconds is not None and oldest_wait_seconds >= QUEUE_WAIT_WARN_SECONDS
    needs_attention = recent_failed > 0 or bool(stalled) or long_wait
    level: Level = "warn" if enabled and needs_attention else "ok"

    return QueueView(
        level=level,
        enabled=enabled,
        counts=counts,
        waiting=int(waiting_row.waiting),
        oldest_wait_seconds=oldest_wait_seconds,
        running=counts.get("running", 0),
        stalled=int(stalled or 0),
        recent_finished=recent_finished,
        recent_failed=recent_failed,
        failure_rate=failure_rate,
        recent_errors=recent_errors,
    )


def disk_totals(stats: dict[str, Any]) -> tuple[int, int] | None:
    """
    OpenSearch `_nodes/stats/fs` 응답에서 모든 노드의 데이터 디스크 전체·남은 용량을 더한다.

    :param stats: `_nodes/stats/fs` 응답 JSON.
    :return: (전체 바이트, 남은 바이트). 노드나 값이 없으면 None.
    """

    total = 0
    available = 0
    nodes = stats.get("nodes")

    if not isinstance(nodes, dict) or not nodes:
        return None

    for node in nodes.values():
        node_total = node.get("fs", {}).get("total", {})
        total_bytes = node_total.get("total_in_bytes")
        available_bytes = node_total.get("available_in_bytes")

        if not isinstance(total_bytes, int) or not isinstance(available_bytes, int):
            return None

        total += total_bytes
        available += available_bytes

    if total <= 0:
        return None

    return total, available


def disk_level(used_percent: float) -> Level:
    """
    검색 데이터 디스크 사용률을 판정한다.

    :param used_percent: 사용률(0~100).
    :return: 90% 이상 fail, 80% 이상 warn, 그 밖에는 ok.
    """

    if used_percent >= SEARCH_DISK_FAIL_PERCENT:
        return "fail"

    if used_percent >= SEARCH_DISK_WARN_PERCENT:
        return "warn"

    return "ok"


async def search_status(client: SearchClient | None) -> SearchView:
    """
    검색 엔진 데이터 디스크 사용률을 잰다.

    :param client: OpenSearch 클라이언트. 검색이 꺼진 설치면 None.
    :return: 꺼져 있으면 ok·enabled=false, 연결하지 못하면 fail·available=false인 검색 상태.
    """

    if client is None:
        return SearchView(
            level="ok",
            enabled=False,
            available=False,
            disk_used_percent=None,
            disk_free_bytes=None,
            disk_total_bytes=None,
        )

    unavailable = SearchView(
        level="fail",
        enabled=True,
        available=False,
        disk_used_percent=None,
        disk_free_bytes=None,
        disk_total_bytes=None,
    )

    try:
        stats = await client.send("GET", "/_nodes/stats/fs")
    except (SearchUnavailable, SearchRejected):
        return unavailable

    totals = disk_totals(stats)

    if totals is None:
        return unavailable

    total_bytes, free_bytes = totals
    used_percent = round((total_bytes - free_bytes) * 100 / total_bytes, 1)

    return SearchView(
        level=disk_level(used_percent),
        enabled=True,
        available=True,
        disk_used_percent=used_percent,
        disk_free_bytes=free_bytes,
        disk_total_bytes=total_bytes,
    )


async def system_status(
    session: AsyncSession, client: SearchClient | None, heartbeat_max_age_seconds: int
) -> SystemStatusView:
    """
    worker·문서 작업·색인 작업·검색 엔진 상태를 모아 전체 판정을 붙인다.

    :param session: 요청 DB 세션(읽기만 한다).
    :param client: OpenSearch 클라이언트. 검색이 꺼진 설치면 None.
    :param heartbeat_max_age_seconds: worker를 응답 중으로 볼 heartbeat 최대 나이(초).
    :return: 항목별 상태와 가장 나쁜 판정을 전체 판정으로 붙인 시스템 상태.
    """

    now = await database_now(session)
    workers = await worker_status(session, now, heartbeat_max_age_seconds)
    documents = await queue_status(session, "documents", now)
    # 검색을 쓰지 않는 설치에서도 문서를 게시하면 색인 작업 행이 생기지만 처리하지 않는다.
    search_index = await queue_status(session, "search_index_jobs", now, enabled=client is not None)
    search = await search_status(client)

    level = worst_level([workers.level, documents.level, search_index.level, search.level])

    return SystemStatusView(
        checked_at=now,
        level=level,
        recent_hours=RECENT_HOURS,
        queue_wait_warn_seconds=QUEUE_WAIT_WARN_SECONDS,
        search_disk_warn_percent=SEARCH_DISK_WARN_PERCENT,
        search_disk_fail_percent=SEARCH_DISK_FAIL_PERCENT,
        workers=workers,
        documents=documents,
        search_index=search_index,
        search=search,
    )
