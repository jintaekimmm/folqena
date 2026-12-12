"""
release_connection이 읽기만 한 세션은 transaction을 끝내 연결을 돌려주고,
저장하지 않은 변경이 있는 세션은 commit하지 않고 PendingWritesError로 거부하는지 검사한다.
DB에 접속하지 않도록 연결 없는 AsyncSession과 commit 기록용 대체 함수를 쓴다.
"""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.db_session import PendingWritesError, release_connection
from domain.models.account import User


def record_commits(monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> list[bool]:
    """
    세션의 commit을 DB 없이 호출 횟수만 기록하는 함수로 바꾼다.

    :param monkeypatch: 테스트 동안 세션 메서드를 바꾸고 복원할 pytest fixture.
    :param session: commit을 기록할 세션.
    :return: commit이 불릴 때마다 True가 하나씩 더해지는 목록.
    """

    commits: list[bool] = []

    async def fake_commit() -> None:
        """
        commit 호출을 기록한다.

        :return: 없음.
        """

        commits.append(True)

    monkeypatch.setattr(session, "commit", fake_commit)
    return commits


async def test_release_connection_commits_read_only_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    대기 중인 변경이 없으면 commit으로 transaction을 끝낸다.

    :param monkeypatch: commit 대체용 pytest fixture.
    :return: 없음.
    """

    async with AsyncSession(expire_on_commit=False) as session:
        commits = record_commits(monkeypatch, session)

        await release_connection(session)

    assert commits == [True]


async def test_release_connection_refuses_pending_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    추가 대기 중인 객체가 있으면 commit하지 않고 PendingWritesError를 낸다.

    :param monkeypatch: commit 대체용 pytest fixture.
    :return: 없음.
    """

    async with AsyncSession(expire_on_commit=False) as session:
        commits = record_commits(monkeypatch, session)
        session.add(User(id=uuid4()))

        with pytest.raises(PendingWritesError):
            await release_connection(session)

    assert commits == []
