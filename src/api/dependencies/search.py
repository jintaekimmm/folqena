"""
검색 API가 쓰는 OpenSearch 클라이언트를 프로세스에서 하나만 만들어 재사용한다.

검색이 꺼진 인스턴스에서는 클라이언트를 만들지 않고 404(SEARCH_DISABLED)로 거부한다.
연결 정리는 앱 종료 시 close_search_client가 한다.
"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException

from api.config import Settings
from api.dependencies.settings import get_settings
from api.services.query_search import ApiSearchClient
from domain.search.client import SearchClient


@lru_cache(maxsize=1)
def shared_search_client() -> ApiSearchClient:
    """
    현재 설정으로 OpenSearch 클라이언트(질의 임베딩 캐시 포함)를 한 번 만든다.

    :return: 프로세스에서 재사용하는 클라이언트.
    """

    return ApiSearchClient(get_settings())


def get_search_client(settings: Annotated[Settings, Depends(get_settings)]) -> ApiSearchClient:
    """
    검색이 켜진 경우에만 공유 OpenSearch 클라이언트를 제공한다.

    :param settings: 해당 API 인스턴스의 설정.
    :return: 공유 OpenSearch 클라이언트.
    :raises HTTPException: 검색이 꺼진 경우(404, SEARCH_DISABLED).
    """

    if not settings.search_enabled:
        raise HTTPException(404, detail={"code": "SEARCH_DISABLED"})

    return shared_search_client()


def get_optional_search_client(
    settings: Annotated[Settings, Depends(get_settings)],
) -> SearchClient | None:
    """
    검색이 켜진 경우 공유 OpenSearch 클라이언트를, 꺼진 경우 None을 제공한다.

    검색이 꺼져 있어도 동작해야 하는 관리 화면(시스템 상태)이 쓴다.

    :param settings: 해당 API 인스턴스의 설정.
    :return: 공유 OpenSearch 클라이언트 또는 None.
    """

    if not settings.search_enabled:
        return None

    return shared_search_client()


async def close_search_client() -> None:
    """
    공유 클라이언트를 만든 적이 있으면 연결을 닫고 캐시를 비운다.

    :return: 없음.
    """

    if shared_search_client.cache_info().currsize:
        await shared_search_client().close()

    shared_search_client.cache_clear()
