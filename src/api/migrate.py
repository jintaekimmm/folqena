"""
PostgreSQL schema를 Alembic 최신 revision으로 올리는 명시적 배포 명령(`python -m api.migrate`).

advisory lock으로 동시 실행을 한 번에 하나로 줄이고, 실패하면 transaction을 되돌리고
종료 코드 1로 끝난다. API·worker 시작 때는 실행하지 않는다.
DB가 이 코드에 없는 revision(더 새 버전에서 올린 schema)이면 아무것도 바꾸지 않고
DATABASE_NEWER_THAN_CODE 로그와 함께 종료 코드 1로 끝난다.
"""

import asyncio
import logging

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection

from api.config import load_settings
from domain.common.database import create_database_engine
from domain.common.logging import exception_fields

MIGRATION_LOCK_ID = 724019183
SCRIPT_LOCATION = "api:migrations"


class DatabaseNewerThanCode(Exception):
    """
    DB의 schema revision이 이 코드의 migration 목록에 없다.

    더 새 버전으로 올린 DB를 이전 버전 코드로 열었을 때 생긴다.
    """

    def __init__(self, revisions: list[str]) -> None:
        """
        코드가 모르는 DB revision을 보관한다.

        :param revisions: DB에 기록돼 있지만 이 코드에 없는 revision ID 목록.
        :return: 없음.
        """

        super().__init__(", ".join(revisions))
        self.revisions = revisions


def migration_config(connection: Connection | None = None) -> Config:
    """
    이 패키지의 migration 위치를 가리키는 Alembic 설정을 만든다.

    :param connection: migration을 적용할 DB 연결. revision 목록만 읽을 때는 None.
    :return: Alembic 설정.
    """

    config = Config()
    config.set_main_option("script_location", SCRIPT_LOCATION)

    if connection is not None:
        config.attributes["connection"] = connection

    return config


def known_revisions(config: Config) -> set[str]:
    """
    이 코드에 들어 있는 migration revision ID를 모두 읽는다.

    :param config: migration 위치를 가리키는 Alembic 설정.
    :return: revision ID 집합.
    """

    script = ScriptDirectory.from_config(config)

    return {revision.revision for revision in script.walk_revisions()}


def unknown_revisions(current: tuple[str, ...], known: set[str]) -> list[str]:
    """
    DB에 기록된 revision 중 이 코드가 모르는 것을 고른다.

    :param current: DB의 alembic_version에 기록된 revision ID들(빈 DB면 빈 tuple).
    :param known: 이 코드의 revision ID 집합.
    :return: 코드에 없는 revision ID 목록(정렬).
    """

    return sorted(revision for revision in current if revision not in known)


def upgrade(connection: Connection) -> None:
    """
    전달받은 연결과 transaction에서 Alembic의 최신 revision을 적용한다.

    :param connection: migration을 적용할 기존 DB 연결.
    :return: 없음.
    :raises DatabaseNewerThanCode: DB revision이 이 코드에 없는 경우(schema를 바꾸지 않는다).
    """

    config = migration_config(connection)
    current = MigrationContext.configure(connection).get_current_heads()
    newer = unknown_revisions(current, known_revisions(config))

    if newer:
        raise DatabaseNewerThanCode(newer)

    command.upgrade(config, "head")


async def migrate() -> None:
    """
    동시 배포를 잠금으로 직렬화하고 실패한 migration transaction을 롤백한다.

    API 시작 시 자동 실행하지 않고 명시적 배포 명령에서 호출한다.

    :return: 없음.
    :raises DatabaseNewerThanCode: DB revision이 이 코드에 없는 경우.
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
    migration 명령을 실행하고 실패하면 고정 로그와 종료 코드 1을 남긴다.

    DB가 더 새 버전이면 DATABASE_NEWER_THAN_CODE와 되돌리는 방법을, 그 밖의 실패는
    MIGRATION_FAILED와 예외 종류·위치를 남긴다. 예외 메시지는 남기지 않는다.

    :return: 없음.
    :raises SystemExit: migration 실행에 실패하면 종료 코드 1을 반환한다.
    """

    try:
        asyncio.run(migrate())
    except DatabaseNewerThanCode as error:
        # revision ID는 migration 파일 이름에서 온 값이라 그대로 남긴다.
        logging.error(
            "DATABASE_NEWER_THAN_CODE database revision %s is not part of this version; "
            "nothing was changed. To go back to an earlier version, restore the backup taken "
            "before the upgrade (docs/operations.md, '이전 버전으로 되돌리기')",
            ", ".join(error.revisions),
        )
        raise SystemExit(1) from None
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
