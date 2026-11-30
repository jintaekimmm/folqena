"""
운영자가 명시적으로 실행하는 계정 관리 명령이다. 현재는 시스템 관리자 계정 생성만 제공한다.

    python -m api.manage create-admin --login admin --display-name 관리자

비밀번호는 표준 입력으로 받는다(터미널이면 두 번 입력해 확인, 아니면 첫 줄). env·명령 인자로
받지 않는다. 성공하면 종료 코드 0, 거부(형식·정책·중복)나 입력 불일치는 오류 코드만 출력하고 1이다.
DB migration은 하지 않는다(api.migrate를 먼저 실행한다).
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from api.config import load_settings
from api.services.accounts import AccountError, create_user
from domain.common.database import create_database_engine


def read_password() -> str:
    """
    표준 입력에서 비밀번호를 읽는다. 터미널이면 화면에 표시하지 않고 두 번 받아 비교한다.

    :return: 입력한 비밀번호(끝 줄바꿈 제외).
    :raises ValueError: 두 입력이 다른 경우(PASSWORD_MISMATCH).
    """

    if sys.stdin.isatty():
        first = getpass.getpass("비밀번호: ")
        second = getpass.getpass("비밀번호 확인: ")
        if first != second:
            raise ValueError("PASSWORD_MISMATCH")

        return first

    return sys.stdin.readline().rstrip("\n")


async def create_admin(login: str, display_name: str, password: str) -> None:
    """
    시스템 관리자 계정을 만든다. 엔진은 끝날 때 정리한다.

    :param login: 로그인 ID.
    :param display_name: 표시 이름.
    :param password: 비밀번호.
    :return: 없음.
    :raises AccountError: 형식·정책 위반, 중복.
    """

    engine = create_database_engine(load_settings())
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await create_user(session, login, display_name, password, True, None)
    finally:
        await engine.dispose()


def main() -> int:
    """
    명령 인자를 읽어 실행한다.

    :return: 종료 코드(성공 0, 거부 1).
    """

    parser = argparse.ArgumentParser(prog="python -m api.manage")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="시스템 관리자 계정을 만든다")
    admin.add_argument("--login", required=True)
    admin.add_argument("--display-name", required=True)
    arguments = parser.parse_args()

    try:
        password = read_password()
        asyncio.run(create_admin(arguments.login, arguments.display_name, password))
    except (AccountError, ValueError) as error:
        print(f"실패: {error}", file=sys.stderr)
        return 1

    print("시스템 관리자 계정을 만들었습니다.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
