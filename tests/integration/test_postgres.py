"""
별도 PostgreSQL에서 migration 재실행·워커 heartbeat·transaction 롤백을 검사한다.

DB 연결 전에 APP_ENV=LOCAL, 호스트 postgres-test, DB 이름 folqena_test 조건을 확인한다.
하나라도 다르면 검사를 중단해 다른 DB에서 테스트용 DDL이나 데이터 변경을 실행하지 않는다.
"""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.migrate import migrate
from api.services.health import Readiness, check_readiness
from domain.common.config import Environment, Settings, load_settings
from domain.common.database import SCHEMA_REVISION, create_database_engine
from worker.main import heartbeat

pytestmark = pytest.mark.integration


def isolated_settings() -> Settings:
    """
    운영 대상 연결을 막기 위해 고정된 테스트 환경·호스트·DB 이름을 검사한다.

    :return: 테스트 대상임을 확인한 DB 설정.
    :raises RuntimeError: LOCAL·테스트 호스트·테스트 DB 조건을 충족하지 않는 경우.
    """

    settings = load_settings()

    if (
        settings.environment != Environment.LOCAL
        or settings.db_name != "folqena_test"
        or settings.db_host != "postgres-test"
    ):
        raise RuntimeError("INTEGRATION_TARGET_REFUSED")

    return settings


async def readiness_from_session(engine: AsyncEngine, settings: Settings) -> Readiness:
    """
    실제 DB 세션을 열어 준비 상태를 확인하고 세션을 닫는다.

    :param engine: 연결 풀을 공유하는 비동기 DB 엔진.
    :param settings: 현재 실행 환경의 검증된 설정.
    :return: 실제 DB 세션으로 확인한 준비 상태.
    """

    async with AsyncSession(engine, expire_on_commit=False) as session:
        return await check_readiness(session, settings)


@pytest.mark.asyncio
async def test_migration_reentry_worker_status_and_rollback() -> None:
    """
    실제 PostgreSQL에서 동시 migration·재실행·heartbeat·transaction 롤백을 검증한다.

    :return: 없음.
    """

    settings = isolated_settings()
    await asyncio.gather(migrate(), migrate())
    engine = create_database_engine(settings)

    try:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM worker_heartbeats"))

        assert not (await readiness_from_session(engine, settings)).worker
        await heartbeat(engine, "integration-worker")

        assert (await readiness_from_session(engine, settings)).ready

        await migrate()

        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                SCHEMA_REVISION
            )
            assert await connection.scalar(text("SELECT count(*) FROM worker_heartbeats")) == 1

        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE worker_heartbeats "
                    "SET last_seen_at = clock_timestamp() - interval '1 hour'"
                )
            )

        assert not (await readiness_from_session(engine, settings)).ready

        # DDL·데이터 처리 실패는 롤백되고 다음 migration 실행을 막지 않아야 한다.

        with pytest.raises(SQLAlchemyError):
            async with engine.begin() as connection:
                await connection.execute(text("CREATE TABLE rollback_probe (id integer)"))
                await connection.execute(text("SELECT 1 / 0"))

        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT to_regclass('rollback_probe')")) is None

        await migrate()
    finally:
        await engine.dispose()
