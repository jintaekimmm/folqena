"""
FastAPI Depends로 주입하는 DB 엔진(프로세스당 하나)과 요청별 비동기 세션을 만든다.

사용량 기록은 요청 세션과 다른 작은 연결 풀(get_usage_engine)을 쓴다. 요청 세션이 연결을 쥔 채
같은 풀에서 연결을 하나 더 기다리면, 동시 요청이 풀 크기만큼 모였을 때 모두 pool_timeout까지 멈추고
사용량 기록이 실패하기 때문이다.
"""

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.dependencies.settings import get_settings
from domain.common.database import create_database_engine

# 사용량 기록은 실행이 끝날 때 짧은 INSERT 몇 개만 하므로 연결 2개면 충분하다.
USAGE_POOL_SIZE = 2


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """
    프로세스에서 공유할 DB 엔진을 한 번 생성하고 재사용한다.

    :return: 프로세스에서 공유하는 비동기 DB 엔진.
    """

    return create_database_engine(get_settings())


@lru_cache(maxsize=1)
def get_usage_engine() -> AsyncEngine:
    """
    사용량 기록 전용 DB 엔진(연결 USAGE_POOL_SIZE개)을 한 번 생성하고 재사용한다.

    :return: 프로세스에서 공유하는 사용량 기록용 비동기 DB 엔진.
    """

    return create_database_engine(get_settings(), pool_size=USAGE_POOL_SIZE)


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
