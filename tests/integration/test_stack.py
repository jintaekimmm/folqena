"""
테스트 전용 API·worker·HTTPS proxy·PostgreSQL을 연결하고 재시작 전후 데이터를 검사한다.

TEST_STACK=1일 때만 실행하며 기존 운영/개발 인스턴스에는 접속하지 않는다.
"""

import json
import os
import ssl
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from sqlalchemy import text

from domain.common.config import Environment, load_settings
from domain.common.database import create_database_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_STACK") != "1", reason="full test stack is not started"
    ),
]


def test_proxy_health_contract() -> None:
    """
    테스트 CA를 검증하는 HTTPS 연결로 최소 health 응답과 삭제된 경로를 확인한다.

    :return: 없음.
    """

    context = ssl.create_default_context(cafile=os.environ["TEST_PROXY_CA_FILE"])
    request = Request("https://proxy-test:8443/health")

    with urlopen(request, context=context, timeout=10) as response:
        assert response.status == 200
        assert json.load(response) == {"status": "ok"}

    for path in ("/health/ready", "/health/live"):
        with pytest.raises(HTTPError) as removed:
            urlopen(f"https://proxy-test:8443{path}", context=context, timeout=10)

        assert removed.value.code == 404


@pytest.mark.asyncio
async def test_stack_persistence_and_worker() -> None:
    """
    실제 비동기 worker의 heartbeat와 PostgreSQL 재시작 전후 데이터 유지를 확인한다.

    :return: 없음.
    :raises RuntimeError: 연결 대상이 고정된 테스트 DB가 아닌 경우.
    """

    settings = load_settings()

    if (
        settings.environment != Environment.LOCAL
        or settings.db_host != "postgres-test"
        or settings.db_name != "folqena_test"
    ):
        raise RuntimeError("FULL_STACK_TEST_TARGET_REFUSED")

    engine = create_database_engine(settings)

    try:
        async with engine.begin() as connection:
            active = await connection.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM worker_heartbeats "
                    "WHERE worker_id = 'folqena-test-worker' "
                    "AND last_seen_at > clock_timestamp() - interval '45 seconds')"
                )
            )
            assert active is True

            if os.environ.get("TEST_PERSISTENCE_PHASE", "create") == "create":
                await connection.execute(
                    text(
                        "CREATE TABLE IF NOT EXISTS test_infra_persistence "
                        "(id integer PRIMARY KEY, value text NOT NULL)"
                    )
                )
                await connection.execute(
                    text(
                        "INSERT INTO test_infra_persistence (id, value) "
                        "VALUES (1, 'restart-check') "
                        "ON CONFLICT (id) DO UPDATE SET value = EXCLUDED.value"
                    )
                )

            value = await connection.scalar(
                text("SELECT value FROM test_infra_persistence WHERE id = 1")
            )
            assert value == "restart-check"
    finally:
        await engine.dispose()
