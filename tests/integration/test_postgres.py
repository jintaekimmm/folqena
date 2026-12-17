"""
migration을 적용한 별도 PostgreSQL에서 worker의 버전 확인·heartbeat·모델 정의를 검사한다.

DB 연결 전에 APP_ENV=LOCAL, 호스트 postgres-test, DB 이름 folqena_test 조건을 확인한다.
하나라도 다르면 검사를 중단해 다른 DB에서 테스트용 DDL이나 데이터 변경을 실행하지 않는다.
"""

import socket

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from domain.common.config import Environment, Settings, load_settings
from domain.common.database import SCHEMA_VERSION, create_database_engine
from domain.models import Base
from worker.healthcheck import worker_healthy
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


async def test_schema_version_heartbeat_and_rollback() -> None:
    """
    배포 명령이 올린 DB에서 worker의 버전 확인·heartbeat·상태 검사와 transaction 롤백을 검증한다.

    :return: 없음.
    """

    settings = isolated_settings()
    engine = create_database_engine(settings)

    try:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM worker_heartbeats"))

        assert not await worker_healthy()
        await heartbeat(engine, socket.gethostname())
        assert await worker_healthy()

        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE worker_heartbeats "
                    "SET last_seen_at = clock_timestamp() - interval '1 hour'"
                )
            )

        assert not await worker_healthy()

        # 모르는 버전의 DB에서는 heartbeat를 남기지 않고 멈춘다.
        async with engine.begin() as connection:
            await connection.execute(
                text("INSERT INTO goose_db_version (version_id, is_applied) VALUES (:v, true)"),
                {"v": SCHEMA_VERSION + 1},
            )
        try:
            with pytest.raises(RuntimeError, match="SCHEMA_VERSION_MISMATCH"):
                await heartbeat(engine, socket.gethostname())
        finally:
            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM goose_db_version WHERE version_id = :v"),
                    {"v": SCHEMA_VERSION + 1},
                )

        with pytest.raises(SQLAlchemyError):
            async with engine.begin() as connection:
                await connection.execute(text("CREATE TABLE rollback_probe (id integer)"))
                await connection.execute(text("SELECT 1 / 0"))

        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT to_regclass('rollback_probe')")) is None
    finally:
        await engine.dispose()


async def test_models_match_the_migrated_schema() -> None:
    """
    worker가 쓰는 SQLAlchemy 모델의 표·열·타입·NULL 허용이 migration이 만든 DB와 같은지 확인한다.

    DB에만 있는 표와 열은 허용한다(HTTP 서버만 쓰는 표).

    :return: 없음.
    """

    engine = create_database_engine(isolated_settings())
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text(
                    "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),"
                    " a.attnotnull FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
                    " WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'"
                    " AND a.attnum > 0 AND NOT a.attisdropped"
                )
            )
            actual = {(row[0], row[1]): (row[2], row[3]) for row in rows}
    finally:
        await engine.dispose()

    dialect = engine.dialect
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            found = actual[table.name, column.name]
            declared = column.type.compile(dialect=dialect).lower()
            assert found[1] == (not column.nullable), (table.name, column.name)
            assert normalized_type(found[0]) == normalized_type(declared), (
                table.name,
                column.name,
            )


def normalized_type(name: str) -> str:
    """
    PostgreSQL이 표시하는 타입 이름과 SQLAlchemy가 만드는 타입 이름을 같은 표기로 바꾼다.

    :param name: 소문자 타입 이름.
    :return: 공백을 뺀 공통 표기.
    """

    return name.replace("character varying", "varchar").replace(" ", "")
