"""
PDF 쪽수 보고 뒤 worker가 분석 제한 시간·문서 전체 제한 시간·lease를 늘리는 계산을 DB 없이 검사한다.

lease 갱신(extend_lease)은 가짜 함수로 바꾸고, asyncio.Timeout의 마감 시각 변화만 확인한다.
실제 lease 갱신은 통합 검사(test_document_queue)가 확인한다.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from domain.models import Document
from worker import documents
from worker.documents import DOCUMENT_LEASE_MARGIN_SECONDS, ClaimLost, extend_parse_deadline

POLICY = DEFAULT_SYSTEM_SETTINGS.documents
# 연결하지 않는 엔진. 가짜 extend_lease가 받기만 하고 쓰지 않는다.
ENGINE = create_async_engine("postgresql+asyncpg://test:test@localhost/test")


class FakeLease:
    """
    extend_lease 대신 호출된 lease 초를 기록하고 정해 둔 성공 여부를 돌려준다.
    """

    def __init__(self, succeeds: bool) -> None:
        """
        돌려줄 성공 여부를 정한다.

        :param succeeds: lease 연장 성공 여부.
        :return: 없음.
        """

        self.succeeds = succeeds
        self.seconds: list[float] = []

    async def __call__(self, engine: AsyncEngine, document: Document, seconds: float) -> bool:
        """
        요청한 lease 초를 기록한다.

        :param engine: 쓰지 않는 DB 엔진 자리(실제 함수와 같은 인자).
        :param document: 쓰지 않는 현재 claim 자리.
        :param seconds: 요청한 lease 초.
        :return: 정해 둔 성공 여부.
        """

        self.seconds.append(seconds)

        return self.succeeds


async def test_page_count_extends_both_deadlines_and_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    12쪽이면 제한 시간이 300+30×12=660초가 되고, 문서 전체 제한도 360초 늘고,
    lease가 남은 시간+여유인지 확인한다.

    :param monkeypatch: extend_lease를 가짜로 바꾼다.
    :return: 없음.
    """

    lease = FakeLease(succeeds=True)
    monkeypatch.setattr(documents, "extend_lease", lease)
    loop = asyncio.get_running_loop()
    started = loop.time()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)

    async with asyncio.timeout(POLICY.parse_timeout_seconds + 25) as document_deadline:
        document_when = document_deadline.when()
        async with asyncio.timeout(POLICY.parse_timeout_seconds) as parse_deadline:
            await extend_parse_deadline(
                ENGINE,
                document,
                POLICY,
                12,
                parse_deadline,
                document_deadline,
                started,
            )

            assert parse_deadline.when() == started + 660
            assert document_when is not None
            assert document_deadline.when() == document_when + 360

    assert len(lease.seconds) == 1
    assert 660 + DOCUMENT_LEASE_MARGIN_SECONDS - 1 < lease.seconds[0]
    assert lease.seconds[0] <= 660 + DOCUMENT_LEASE_MARGIN_SECONDS


async def test_zero_per_page_time_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    쪽당 추가 시간이 0이면 제한 시간과 lease를 바꾸지 않는지 확인한다.

    :param monkeypatch: extend_lease를 가짜로 바꾼다.
    :return: 없음.
    """

    lease = FakeLease(succeeds=True)
    monkeypatch.setattr(documents, "extend_lease", lease)
    policy = POLICY.model_copy(update={"parse_timeout_per_page_seconds": 0})
    started = asyncio.get_running_loop().time()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)

    async with asyncio.timeout(325) as document_deadline:
        document_when = document_deadline.when()
        async with asyncio.timeout(300) as parse_deadline:
            parse_when = parse_deadline.when()
            await extend_parse_deadline(
                ENGINE,
                document,
                policy,
                12,
                parse_deadline,
                document_deadline,
                started,
            )

            assert parse_deadline.when() == parse_when
            assert document_deadline.when() == document_when

    assert lease.seconds == []


async def test_lost_claim_stops_extension(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    lease를 늘리지 못하면(소유권 상실) ClaimLost로 끝나고 제한 시간을 늘리지 않는지 확인한다.

    :param monkeypatch: extend_lease를 가짜로 바꾼다.
    :return: 없음.
    """

    monkeypatch.setattr(documents, "extend_lease", FakeLease(succeeds=False))
    started = asyncio.get_running_loop().time()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)

    async with asyncio.timeout(325) as document_deadline:
        async with asyncio.timeout(300) as parse_deadline:
            parse_when = parse_deadline.when()
            with pytest.raises(ClaimLost):
                await extend_parse_deadline(
                    ENGINE,
                    document,
                    POLICY,
                    12,
                    parse_deadline,
                    document_deadline,
                    started,
                )

            assert parse_deadline.when() == parse_when
