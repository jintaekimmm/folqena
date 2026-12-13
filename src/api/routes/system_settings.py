"""
시스템 관리자가 관리 화면에서 시스템 설정을 구역별로 보고 바꾸는 API를 제공한다.

- `GET /api/admin/system-settings`: 세 구역의 현재 값·기본값·허용 범위·마지막 변경 시각.
- `PUT /api/admin/system-settings/documents`: 문서 분석(제한 시간·자동 재시도·업로드 크기·PDF 쪽수·
  PPTX 슬라이드·Office 그림 OCR 수).
- `PUT /api/admin/system-settings/usage`: 사용량 기록 보관 일수.
- `PUT /api/admin/system-settings/security`: 로그인 실패 잠금 횟수·잠금 시간·유휴 로그아웃·
  최대 로그인 유지.

PUT은 그 구역의 모든 항목이 있어야 하고, 범위 밖·형식 다름·정의하지 않은 항목은 422로 거부한다.
바꾸면 감사 기록(system_settings.<구역>_changed)을 남긴다. 시스템 관리자 로그인이 필요하다.
"""

import logging
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies.auth import SystemAdmin, require_system_admin
from api.dependencies.database import get_session
from api.services.accounts import add_audit
from api.services.system_settings import save_section
from domain.common import system_settings as policy
from domain.common.logging import log_event
from domain.common.system_settings import (
    DEFAULT_SYSTEM_SETTINGS,
    DOCUMENT_COLUMNS,
    DOCUMENT_MAX_ATTEMPTS,
    SECURITY_COLUMNS,
    USAGE_COLUMNS,
    DocumentSettings,
    SecuritySettings,
    SystemSettingsValues,
    UsageSettings,
    load_system_settings,
)

router = APIRouter(
    prefix="/api/admin", tags=["system-settings"], dependencies=[Depends(require_system_admin)]
)
logger = logging.getLogger("folqena.api.system_settings")
Session = Annotated[AsyncSession, Depends(get_session)]
Section = Literal["documents", "usage", "security"]


class SettingRangeView(BaseModel):
    """
    정수 설정 하나의 허용 범위다.
    """

    minimum: int
    maximum: int


class SystemSettingsView(BaseModel):
    """
    관리 화면에 보여 줄 시스템 설정이다. ranges는 구역 → 필드 → 범위.
    """

    current: SystemSettingsValues
    defaults: SystemSettingsValues
    ranges: dict[str, dict[str, SettingRangeView]]
    document_max_attempts: int
    updated_at: datetime | None


def range_view(setting: policy.SettingRange) -> SettingRangeView:
    """
    범위 정의에서 화면에 보낼 최소·최대만 꺼낸다.

    :param setting: 허용 범위와 기본값.
    :return: 최소·최대.
    """

    return SettingRangeView(minimum=setting.minimum, maximum=setting.maximum)


RANGES = {
    "documents": {
        "parse_timeout_seconds": range_view(policy.PARSE_TIMEOUT_SECONDS),
        "parse_timeout_per_page_seconds": range_view(policy.PARSE_TIMEOUT_PER_PAGE_SECONDS),
        "max_upload_bytes": range_view(policy.MAX_UPLOAD_BYTES),
        "pdf_max_pages": range_view(policy.PDF_MAX_PAGES),
        "pptx_max_slides": range_view(policy.PPTX_MAX_SLIDES),
        "office_max_images": range_view(policy.OFFICE_MAX_IMAGES),
    },
    "usage": {"retention_days": range_view(policy.USAGE_RETENTION_DAYS)},
    "security": {
        "login_max_failures": range_view(policy.LOGIN_MAX_FAILURES),
        "login_lock_minutes": range_view(policy.LOGIN_LOCK_MINUTES),
        "session_idle_hours": range_view(policy.SESSION_IDLE_HOURS),
        "session_max_days": range_view(policy.SESSION_MAX_DAYS),
    },
}


async def view(session: AsyncSession) -> SystemSettingsView:
    """
    저장된 값(없으면 기본값)·기본값·허용 범위를 응답 모델로 만든다.

    :param session: 요청별 DB 세션.
    :return: 현재 시스템 설정.
    """

    current, updated_at = await load_system_settings(session)

    return SystemSettingsView(
        current=current,
        defaults=DEFAULT_SYSTEM_SETTINGS,
        ranges=RANGES,
        document_max_attempts=DOCUMENT_MAX_ATTEMPTS,
        updated_at=updated_at,
    )


async def save(
    session: AsyncSession,
    auth: SystemAdmin,
    request: Request,
    section: Section,
    values: BaseModel,
    columns: dict[str, str],
) -> SystemSettingsView:
    """
    검증한 한 구역의 값을 감사 기록과 함께 저장하고 바뀐 설정을 돌려준다.

    :param session: 요청별 DB 세션.
    :param auth: 바꾼 시스템 관리자(감사 기록).
    :param request: 요청 ID를 읽을 요청.
    :param section: 구역 이름(감사 기록 동작 이름과 로그 stage에 쓴다).
    :param values: 검증한 구역 값.
    :param columns: 구역 필드 → 열 이름.
    :return: 저장 뒤 시스템 설정.
    """

    fields = values.model_dump()
    add_audit(session, auth.user_id, f"system_settings.{section}_changed", detail=fields)
    await save_section(session, {columns[field]: value for field, value in fields.items()})
    log_event(
        logger,
        "SYSTEM_SETTINGS_CHANGED",
        request_id=UUID(request.headers["x-request-id"]),
        stage=section,
    )

    return await view(session)


@router.get("/system-settings", response_model=SystemSettingsView)
async def get_system_settings(session: Session) -> SystemSettingsView:
    """
    현재 시스템 설정을 돌려준다.

    :param session: 요청별 DB 세션.
    :return: 현재 값·기본값·허용 범위.
    """

    return await view(session)


@router.put("/system-settings/documents", response_model=SystemSettingsView)
async def set_document_settings(
    payload: DocumentSettings, auth: SystemAdmin, session: Session, request: Request
) -> SystemSettingsView:
    """
    문서 분석 설정을 바꾼다. worker는 다음에 가져가는 문서부터, 업로드는 다음 요청부터 적용한다.

    :param payload: 문서 분석 구역의 모든 값.
    :param auth: 바꾼 시스템 관리자.
    :param session: 요청별 DB 세션.
    :param request: 요청 ID를 읽을 요청.
    :return: 바뀐 시스템 설정.
    """

    return await save(session, auth, request, "documents", payload, DOCUMENT_COLUMNS)


@router.put("/system-settings/usage", response_model=SystemSettingsView)
async def set_usage_settings(
    payload: UsageSettings, auth: SystemAdmin, session: Session, request: Request
) -> SystemSettingsView:
    """
    사용량 기록 보관 일수를 바꾼다. worker가 1시간 안에 다음 정리부터 적용한다.

    :param payload: 사용량 구역의 모든 값.
    :param auth: 바꾼 시스템 관리자.
    :param session: 요청별 DB 세션.
    :param request: 요청 ID를 읽을 요청.
    :return: 바뀐 시스템 설정.
    """

    return await save(session, auth, request, "usage", payload, USAGE_COLUMNS)


@router.put("/system-settings/security", response_model=SystemSettingsView)
async def set_security_settings(
    payload: SecuritySettings, auth: SystemAdmin, session: Session, request: Request
) -> SystemSettingsView:
    """
    로그인 잠금·세션 유지 설정을 바꾼다. 다음 로그인·요청부터 적용한다.

    최대 로그인 유지 기간은 새로 로그인한 세션부터 적용한다(이미 만든 세션의 만료 시각은 그대로).

    :param payload: 보안 구역의 모든 값.
    :param auth: 바꾼 시스템 관리자.
    :param session: 요청별 DB 세션.
    :param request: 요청 ID를 읽을 요청.
    :return: 바뀐 시스템 설정.
    """

    return await save(session, auth, request, "security", payload, SECURITY_COLUMNS)
