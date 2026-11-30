"""
격리 PostgreSQL에서 Gateway 전용 DB 생성·동시 재실행·데이터 보존·권한 거부를 확인한다.
"""

import asyncio
import runpy
import uuid
from pathlib import Path

import asyncpg
import pytest

from domain.common.config import Environment, load_settings

PREPARE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "docker/prepare-gateway-database.py")
)["prepare_database"]
pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_shared_database_preserves_data_and_refuses_wrong_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    생성한 테스트 DB/계정만 정리하며 동시 준비·기존 데이터·계정 권한·잘못된 암호를 검사한다.

    :param monkeypatch: 테스트 이후 환경 변수를 복원하는 pytest 도구.
    :return: 없음.
    :raises RuntimeError: 환경·호스트·DB가 고정된 격리 대상이 아닌 경우.
    """

    settings = load_settings()
    if (
        settings.environment != Environment.LOCAL
        or settings.db_host != "postgres-test"
        or settings.db_name != "folqena_test"
    ):
        raise RuntimeError("GATEWAY_DATABASE_TEST_TARGET_REFUSED")

    suffix = uuid.uuid4().hex[:12]
    database = f"gateway_test_{suffix}"
    username = f"gateway_role_{suffix}"
    password = uuid.uuid4().hex
    probe = f"gateway_probe_{suffix}"
    monkeypatch.setenv("GATEWAY_DB_NAME", database)
    monkeypatch.setenv("GATEWAY_DB_USERNAME", username)
    monkeypatch.setenv("GATEWAY_DB_PASSWORD", password)
    connection_options = {
        "host": settings.db_host,
        "port": settings.db_port,
        "timeout": 10,
    }
    admin = await asyncpg.connect(
        **connection_options,
        database=settings.db_name,
        user=settings.db_username,
        password=settings.db_password.get_secret_value(),
    )

    try:
        await asyncio.gather(PREPARE(), PREPARE())
        gateway = await asyncpg.connect(
            **connection_options, database=database, user=username, password=password
        )
        try:
            await gateway.execute("CREATE TABLE preservation (id integer PRIMARY KEY)")
            await gateway.execute("INSERT INTO preservation VALUES (42)")
            await PREPARE()
            assert await gateway.fetchval("SELECT id FROM preservation") == 42
            role = await gateway.fetchrow(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            )
            assert role is not None and not any(role.values())
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await gateway.execute("CREATE DATABASE forbidden_database")
        finally:
            await gateway.close()

        await admin.execute(f'CREATE TABLE "{probe}" (id integer)')
        other_database = await asyncpg.connect(
            **connection_options, database=settings.db_name, user=username, password=password
        )
        try:
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await other_database.fetch(f'SELECT * FROM "{probe}"')
        finally:
            await other_database.close()

        monkeypatch.setenv("GATEWAY_DB_PASSWORD", "incorrect-test-password")
        with pytest.raises(asyncpg.InvalidPasswordError):
            await PREPARE()

        monkeypatch.setenv("GATEWAY_DB_PASSWORD", password)
        await PREPARE()

        monkeypatch.setenv("GATEWAY_DB_NAME", settings.db_name)
        with pytest.raises(ValueError, match="MUST_BE_SEPARATE"):
            await PREPARE()

        monkeypatch.setenv("GATEWAY_DB_NAME", database)
        monkeypatch.setenv("GATEWAY_DB_USERNAME", settings.db_username)
        with pytest.raises(ValueError, match="MUST_BE_SEPARATE"):
            await PREPARE()
    finally:
        await admin.execute(f'DROP TABLE IF EXISTS "{probe}"')
        await admin.execute(f'DROP DATABASE IF EXISTS "{database}"')
        await admin.execute(f'DROP ROLE IF EXISTS "{username}"')
        await admin.close()
