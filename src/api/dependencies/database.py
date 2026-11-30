"""
FastAPI Depends로 주입하는 DB 엔진(프로세스당 하나)과 요청별 비동기 세션을 만든다.
"""

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.dependencies.settings import get_settings
from domain.common.database import create_database_engine


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """
    프로세스에서 공유할 DB 엔진을 한 번 생성하고 재사용한다.

    :return: 프로세스에서 공유하는 비동기 DB 엔진.
    """

    return create_database_engine(get_settings())


async def get_session(
    engine: Annotated[AsyncEngine, Depends(get_engine)],
) -> AsyncIterator[AsyncSession]:
    """
    요청별 세션을 제공하고 요청 성공·예외 모두에서 세션을 닫는다.

    같은 요청에서는 세션을 재사용한다. 자동 commit은 하지 않는다.
    미완료 transaction은 세션을 닫을 때 롤백한다.

    :param engine: 연결 풀을 공유하는 비동기 DB 엔진.
    :return: 요청에 사용할 세션을 yield하고 종료 시 닫는 비동기 이터레이터.
    """

    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
