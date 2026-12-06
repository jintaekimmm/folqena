"""
시스템 상태의 판정 규칙(가장 나쁜 판정, 검색 디스크 기준, OpenSearch 노드 통계 합산·연결 실패)을
DB·OpenSearch 없이 확인한다.
"""

from typing import Any

import pytest

from api.services.system_status import (
    SEARCH_DISK_FAIL_PERCENT,
    SEARCH_DISK_WARN_PERCENT,
    disk_level,
    disk_totals,
    search_status,
    worst_level,
)
from domain.search.client import SearchClient, SearchUnavailable

GIGABYTE = 1024**3


class FakeSearchClient(SearchClient):
    """
    `_nodes/stats/fs` 응답 또는 연결 실패를 흉내 내는 검색 클라이언트다(연결을 만들지 않는다).
    """

    def __init__(self, response: dict[str, Any] | None) -> None:
        """
        돌려줄 응답을 보관한다.

        :param response: 돌려줄 응답 JSON. None이면 SearchUnavailable을 일으킨다.
        :return: 없음.
        """

        self.response = response

    async def send(self, method: str, path: str, **options: Any) -> dict[str, Any]:
        """
        노드 통계 요청에만 정해 둔 응답을 돌려준다.

        :param method: HTTP 메서드(GET이어야 한다).
        :param path: 요청 경로(`/_nodes/stats/fs`여야 한다).
        :param options: 쓰지 않는 요청 인자.
        :return: 정해 둔 응답 JSON.
        :raises SearchUnavailable: 응답을 None으로 정한 경우.
        """

        assert (method, path) == ("GET", "/_nodes/stats/fs")

        if self.response is None:
            raise SearchUnavailable("SEARCH_UNAVAILABLE")

        return self.response


def node(total_bytes: int, available_bytes: int) -> dict[str, Any]:
    """
    노드 하나의 fs 통계를 만든다.

    :param total_bytes: 전체 바이트.
    :param available_bytes: 남은 바이트.
    :return: `_nodes/stats/fs`의 노드 항목 모양 사전.
    """

    return {"fs": {"total": {"total_in_bytes": total_bytes, "available_in_bytes": available_bytes}}}


def test_worst_level_prefers_fail_then_warn() -> None:
    """
    여러 판정 중 fail, warn, ok 순으로 나쁜 것을 고르는지 확인한다.

    :return: 없음.
    """

    assert worst_level(["ok", "warn", "fail"]) == "fail"
    assert worst_level(["ok", "warn"]) == "warn"
    assert worst_level(["ok", "ok"]) == "ok"


def test_disk_level_uses_warn_and_fail_thresholds() -> None:
    """
    검색 데이터 디스크 사용률을 80% 경고, 90% 실패 기준으로 판정하는지 확인한다.

    :return: 없음.
    """

    assert disk_level(SEARCH_DISK_WARN_PERCENT - 0.1) == "ok"
    assert disk_level(SEARCH_DISK_WARN_PERCENT) == "warn"
    assert disk_level(SEARCH_DISK_FAIL_PERCENT) == "fail"


def test_disk_totals_sum_nodes_and_reject_missing_values() -> None:
    """
    노드별 전체·남은 용량을 더하고, 노드나 값이 없으면 None을 돌려주는지 확인한다.

    :return: 없음.
    """

    stats = {"nodes": {"a": node(100, 40), "b": node(50, 10)}}

    assert disk_totals(stats) == (150, 50)
    assert disk_totals({"nodes": {}}) is None
    assert disk_totals({"nodes": {"a": {"fs": {}}}}) is None


@pytest.mark.asyncio
async def test_search_status_reports_disabled_unavailable_and_usage() -> None:
    """
    검색이 꺼졌을 때, 연결하지 못했을 때, 사용률을 잰 때의 검색 상태를 확인한다.

    :return: 없음.
    """

    disabled = await search_status(None)
    assert (disabled.level, disabled.enabled, disabled.available) == ("ok", False, False)

    unavailable = await search_status(FakeSearchClient(None))
    assert (unavailable.level, unavailable.available) == ("fail", False)
    assert unavailable.disk_used_percent is None

    measured = await search_status(
        FakeSearchClient({"nodes": {"a": node(100 * GIGABYTE, 15 * GIGABYTE)}})
    )
    assert (measured.level, measured.available) == ("warn", True)
    assert measured.disk_used_percent == 85.0
    assert measured.disk_free_bytes == 15 * GIGABYTE
