"""
공용 PostgreSQL에 Gateway 전용 로그인과 DB를 만들고 기존 계정·DB의 설정을 확인한다.

기존 비밀번호·소유자를 변경하거나 migration·데이터 복원·삭제를 실행하지 않는다.
"""

import asyncio
import os
import re
import sys

import asyncpg

PROVISION_LOCK = 61702018


def database_identifier(name: str) -> str:
    """
    환경 파일의 DB·계정 이름을 PostgreSQL 식별자 한도와 허용 문자로 검증한다.

    :param name: 환경 파일에서 읽은 DB 또는 계정 이름.
    :return: 검증한 이름.
    :raises ValueError: ASCII 영문/숫자/밑줄 이름이 아니거나 63바이트를 넘는 경우.
    """

    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,62}", name):
        raise ValueError("GATEWAY_DATABASE_IDENTIFIER_INVALID")

    return name


async def prepare_database() -> None:
    """
    생성 경쟁을 잠그고 전용 비관리자 계정·DB를 준비한 뒤 실제 로그인 가능 여부를 확인한다.

    기존 DB 소유자나 계정 권한이 예상과 다르면 수정하지 않고 실패한다.
    생성한 객체는 후속 단계 실패 시에도 삭제하지 않으며 재실행으로 확인한다.

    :return: 없음. 모든 DB 연결과 advisory lock은 함수 종료 시 해제한다.
    :raises ValueError: 앱과 Gateway DB/계정이 같거나 기존 소유자·권한이 다른 경우.
    :raises asyncpg.PostgresError: 접속·계정 생성·DB 생성·로그인 검증이 실패한 경우.
    """

    database = database_identifier(os.environ["GATEWAY_DB_NAME"])
    username = database_identifier(os.environ["GATEWAY_DB_USERNAME"])

    if database == os.environ["DB_NAME"] or username == os.environ["DB_USERNAME"]:
        raise ValueError("GATEWAY_DATABASE_AND_ROLE_MUST_BE_SEPARATE")

    connection = await asyncpg.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ["DB_PORT"]),
        database=os.environ["DB_NAME"],
        user=os.environ["DB_USERNAME"],
        password=os.environ["DB_PASSWORD"],
        timeout=10,
        command_timeout=15,
    )
    try:
        await connection.execute("SELECT pg_advisory_lock($1)", PROVISION_LOCK)
        role = await connection.fetchrow(
            "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
            "rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname = $1",
            username,
        )
        if role is not None:
            if not role["rolcanlogin"] or any(
                role[field]
                for field in (
                    "rolsuper",
                    "rolcreatedb",
                    "rolcreaterole",
                    "rolreplication",
                    "rolbypassrls",
                )
            ):
                raise ValueError("EXISTING_GATEWAY_ROLE_PRIVILEGES_REFUSED")
        else:
            statement = await connection.fetchval(
                "SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                "NOREPLICATION NOBYPASSRLS PASSWORD %L', $1::text, $2::text)",
                username,
                os.environ["GATEWAY_DB_PASSWORD"],
            )
            await connection.execute(statement)

        owner = await connection.fetchval(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = $1",
            database,
        )
        if owner is None:
            statement = await connection.fetchval(
                "SELECT format('CREATE DATABASE %I OWNER %I', $1::text, $2::text)",
                database,
                username,
            )
            await connection.execute(statement)
        elif owner != username:
            raise ValueError("EXISTING_GATEWAY_DATABASE_OWNER_REFUSED")

        statement = await connection.fetchval(
            "SELECT format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', $1::text)",
            database,
        )
        await connection.execute(statement)
    finally:
        await connection.close()

    gateway = await asyncpg.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ["DB_PORT"]),
        database=database,
        user=username,
        password=os.environ["GATEWAY_DB_PASSWORD"],
        timeout=10,
        command_timeout=15,
    )
    await gateway.close()


def main() -> None:
    """
    전용 DB 준비를 한 번 실행하며 실패 시 SQL·비밀번호·예외 원문 없이 종료 1을 반환한다.

    :return: 없음.
    """

    try:
        asyncio.run(prepare_database())
    except (asyncpg.PostgresError, OSError, ValueError, TimeoutError):
        print("GATEWAY_DATABASE_PREPARATION_FAILED", file=sys.stderr)
        raise SystemExit(1) from None

    print("Gateway database prepared; existing credentials and data preserved.")


if __name__ == "__main__":
    main()
