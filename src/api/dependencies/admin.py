"""
답변 모델 관리 API를 시스템 관리자 세션으로만 허용하고, Gateway 관리자 키가 없으면 끈다.

Gateway 관리자 키(`GATEWAY_MASTER_KEY`)가 없는 인스턴스에서는 404(ADMIN_DISABLED)로 거부한다.
키 값은 응답·로그에 남기지 않는다.
"""

from typing import Annotated

from fastapi import Depends, HTTPException

from api.config import Settings
from api.dependencies.auth import AuthContext, SystemAdmin
from api.dependencies.settings import get_settings


def require_model_admin(
    auth: SystemAdmin, settings: Annotated[Settings, Depends(get_settings)]
) -> AuthContext:
    """
    시스템 관리자이고, 답변이 켜져 있으며 Gateway 관리자 키가 설정돼 있는지 확인한다.

    :param auth: 시스템 관리자 인증 정보(아니면 403 ADMIN_REQUIRED).
    :param settings: 해당 API 인스턴스의 설정.
    :return: 인증 정보.
    :raises HTTPException: 답변이 꺼졌거나 Gateway 관리자 키가 없는 경우(404 ADMIN_DISABLED).
    """

    if not settings.answers_enabled or not settings.gateway_master_key.get_secret_value():
        raise HTTPException(404, detail={"code": "ADMIN_DISABLED"})

    return auth
