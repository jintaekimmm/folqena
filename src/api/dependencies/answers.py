"""
답변 API가 쓰는 모델 Gateway 클라이언트를 프로세스에서 하나만 만들어 재사용한다.

답변이 꺼진 인스턴스에서는 클라이언트를 만들지 않는다. 답변 API는 404(ANSWERS_DISABLED)로 거부하고,
채팅 API는 None을 받아 모델 없이 근거 문단만 돌려준다.
연결 정리는 앱 종료 시 close_gateway_client가 한다.
"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException

from api.config import Settings
from api.dependencies.settings import get_settings
from api.services.gateway import GatewayClient


@lru_cache(maxsize=1)
def shared_gateway_client() -> GatewayClient:
    """
    현재 설정으로 Gateway 클라이언트를 한 번 만든다.

    :return: 프로세스에서 재사용하는 클라이언트.
    """

    return GatewayClient(get_settings())


def get_gateway_client(settings: Annotated[Settings, Depends(get_settings)]) -> GatewayClient:
    """
    답변이 켜진 경우에만 공유 Gateway 클라이언트를 제공한다.

    :param settings: 해당 API 인스턴스의 설정.
    :return: 공유 Gateway 클라이언트.
    :raises HTTPException: 답변이 꺼진 경우(404, ANSWERS_DISABLED).
    """

    if not settings.answers_enabled:
        raise HTTPException(404, detail={"code": "ANSWERS_DISABLED"})

    return shared_gateway_client()


def get_optional_gateway_client(
    settings: Annotated[Settings, Depends(get_settings)],
) -> GatewayClient | None:
    """
    답변이 켜졌으면 공유 Gateway 클라이언트를, 꺼졌으면 None을 제공한다.

    채팅처럼 답변 모델 없이도 근거 문단만 돌려줄 수 있는 API가 쓴다. None이면 호출자는 모델을
    부르지 않아야 한다.

    :param settings: 해당 API 인스턴스의 설정.
    :return: 공유 Gateway 클라이언트, 또는 답변이 꺼진 경우 None.
    """

    if not settings.answers_enabled:
        return None

    return shared_gateway_client()


async def close_gateway_client() -> None:
    """
    공유 클라이언트를 만든 적이 있으면 연결을 닫고 캐시를 비운다.

    :return: 없음.
    """

    if shared_gateway_client.cache_info().currsize:
        await shared_gateway_client().close()

    shared_gateway_client.cache_clear()
