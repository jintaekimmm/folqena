"""
PostgreSQL schema를 Alembic 최신 revision으로 올리는 명시적 배포 명령(`python -m api.migrate`).

advisory lock으로 동시 실행을 한 번에 하나로 줄이고, 실패하면 transaction을 되돌리고
종료 코드 1로 끝난다. API·worker 시작 때는 실행하지 않는다.
"""

import asyncio
import logging

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection

from api.config import load_settings
from domain.common.database import create_database_engine
from domain.common.logging import exception_fields

MIGRATION_LOCK_ID = 724019183


def upgrade(connection: Connection) -> None:
    """
    전달받은 연결과 transaction에서 Alembic의 최신 revision을 적용한다.

    :param connection: migration을 적용할 기존 DB 연결.
    :return: 없음.
    """

    config = Config()
    config.set_main_option("script_location", "api:migrations")
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


async def migrate() -> None:
    """
    동시 배포를 잠금으로 직렬화하고 실패한 migration transaction을 롤백한다.

    API 시작 시 자동 실행하지 않고 명시적 배포 명령에서 호출한다.

    :return: 없음.
    """

    engine = create_database_engine(load_settings())

    try:
        async with engine.connect() as connection:
            # transaction 잠금으로 동시 배포를 직렬화하고 실패·연결 종료 시 잠금을 해제한다.
            async with connection.begin():
                await connection.execute(text("SET LOCAL lock_timeout = '30s'"))
                await connection.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": MIGRATION_LOCK_ID}
                )
                await connection.run_sync(upgrade)
    finally:
        await engine.dispose()


def main() -> None:
    """
    migration 명령을 실행하고 실패하면 MIGRATION_FAILED 로그와 종료 코드 1을 남긴다.

    :return: 없음.
    :raises SystemExit: migration 실행에 실패하면 종료 코드 1을 반환한다.
    """

    try:
        asyncio.run(migrate())
    except Exception as error:
        # 예외 메시지(SQL 파라미터가 섞일 수 있음)는 기본으로 남기지 않고 종류·위치만 남긴다.
        details = exception_fields(error)
        logging.error(
            "MIGRATION_FAILED %s at %s; inspect database health and deployed schema revision",
            details["exception_type"],
            details["exception_location"],
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
