"""
관리자가 답변 모델(답변·LLM 제안에 쓰는 모델)을 웹에서 보고 바꾸는 API를 제공한다.

- `GET /api/admin/answer-model`: 현재 선택(env 기본 또는 사용자 지정)·배포 정책·최근 변경 5건.
- `PUT /api/admin/answer-model`: 사용자 지정 모델을 Gateway에 등록하고
  짧은 시험 호출이 성공하면 선택한다. 시험이 실패하면 사용자 지정 등록을 지우고
  env 기본으로 되돌린 뒤 원인별 코드(모델 없음 422 ANSWER_MODEL_NOT_FOUND, 키 오류 422
  ANSWER_MODEL_AUTH_FAILED, 요청 거부·연결 불가 502)로 알린다.
- `POST /api/admin/answer-model/reset`: 사용자 지정 등록을 지우고 env 기본으로 되돌린다.
- `PUT /api/admin/answer-mode`: 답변 방식(rag·agentic)을 고른다. null이면 env 기본(ANSWER_MODE)으로.
- `GET|POST /api/admin/models`, `DELETE /api/admin/models/{model_id}`: 프로젝트가 고를 수 있는
  답변 모델 목록(카탈로그). 등록은 Gateway 등록·시험 호출이 성공해야 저장한다.

위의 기본 답변 모델·방식은 프로젝트가 따로 고르지 않았을 때 쓰는 시스템 기본값이다.

시스템 관리자 로그인과 Gateway 관리자 키가 있어야 한다.
접속 키 값은 응답·로그·플랫폼 DB에 남기지 않는다.
"""

import logging
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.admin import require_model_admin
from api.dependencies.answers import get_gateway_client
from api.dependencies.auth import AuthContext
from api.dependencies.database import get_session
from api.dependencies.settings import get_settings
from api.services.accounts import add_audit
from api.services.answer_model import (
    CUSTOM_MODEL_NAME,
    AnswerMode,
    AnswerModelError,
    CustomModelConfig,
    GatewayAdmin,
    active_answer_mode,
    check_policy,
    current_setting,
    litellm_params,
    save_answer_mode,
    save_setting,
    test_model,
)
from api.services.gateway import GatewayClient
from api.services.model_catalog import add_catalog_model, list_catalog, remove_catalog_model
from domain.common.logging import log_event
from domain.models import AnswerModelChange, AnswerModelSetting, CatalogModel

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_model_admin)])
logger = logging.getLogger("folqena.api.admin")
Session = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Gateway = Annotated[GatewayClient, Depends(get_gateway_client)]
ModelAdmin = Annotated[AuthContext, Depends(require_model_admin)]


class AnswerModelChangeView(BaseModel):
    """
    변경 이력 한 건(접속 키 값 없음)이다.
    """

    source: Literal["default", "custom"]
    kind: str | None
    scope: str | None
    endpoint: str | None
    model: str | None
    has_api_key: bool
    answer_mode: AnswerMode | None
    changed_at: datetime


class AnswerModeRequest(BaseModel):
    """
    답변 방식 선택이다. null이면 env 기본으로 되돌린다. 정의 밖 필드는 거부한다.
    """

    model_config = ConfigDict(extra="forbid")
    mode: AnswerMode | None


class AnswerModelView(BaseModel):
    """
    현재 답변 모델 선택과 배포 정책이다.
    """

    model_config = ConfigDict(extra="forbid")
    source: Literal["default", "custom"]
    # 답변 모델이 아직 없으면 None(관리자가 고를 때까지 채팅은 근거 문단만 보여 준다).
    gateway_model: str | None
    default_gateway_model: str | None
    kind: str | None
    scope: str | None
    endpoint: str | None
    model: str | None
    has_api_key: bool
    updated_at: datetime | None
    external_allowed: bool
    answer_mode: AnswerMode
    answer_mode_is_default: bool
    default_answer_mode: AnswerMode
    recent_changes: list[AnswerModelChangeView]


def stored_mode(value: str | None) -> AnswerMode | None:
    """
    DB에 저장된 답변 방식 문자열을 응답 형식으로 읽는다(CHECK 제약으로 rag·agentic·NULL만 있다).

    :param value: 저장된 값.
    :return: rag·agentic 또는 None.
    """

    if value == "agentic":
        return "agentic"

    if value == "rag":
        return "rag"

    return None


async def view(session: AsyncSession, settings: Settings) -> AnswerModelView:
    """
    현재 설정·정책·최근 변경을 응답 형식으로 만든다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 현재 답변 모델 선택.
    """

    setting: AnswerModelSetting | None = await current_setting(session)
    changes = await session.scalars(
        select(AnswerModelChange).order_by(AnswerModelChange.changed_at.desc()).limit(5)
    )
    custom = setting is not None and setting.source == "custom"

    return AnswerModelView(
        source="custom" if custom else "default",
        gateway_model=CUSTOM_MODEL_NAME if custom else settings.gateway_model or None,
        default_gateway_model=settings.gateway_model or None,
        kind=setting.kind if custom and setting else None,
        scope=setting.scope if custom and setting else None,
        endpoint=setting.endpoint if custom and setting else None,
        model=setting.model if custom and setting else None,
        has_api_key=bool(setting and custom and setting.has_api_key),
        updated_at=setting.updated_at if setting else None,
        external_allowed=settings.gateway_allow_external_upstream,
        answer_mode=await active_answer_mode(session, settings),
        answer_mode_is_default=setting is None or setting.answer_mode is None,
        default_answer_mode=settings.answer_mode,
        recent_changes=[
            AnswerModelChangeView(
                source="custom" if change.source == "custom" else "default",
                kind=change.kind,
                scope=change.scope,
                endpoint=change.endpoint,
                model=change.model,
                has_api_key=change.has_api_key,
                answer_mode=stored_mode(change.answer_mode),
                changed_at=change.changed_at,
            )
            for change in changes
        ],
    )


@router.get("/answer-model", response_model=AnswerModelView)
async def get_answer_model(session: Session, settings: AppSettings) -> AnswerModelView:
    """
    현재 답변 모델 선택을 돌려준다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 현재 선택·정책·최근 변경.
    """

    return await view(session, settings)


@router.put("/answer-model", response_model=AnswerModelView)
async def set_answer_model(
    payload: CustomModelConfig,
    auth: ModelAdmin,
    session: Session,
    settings: AppSettings,
    gateway: Gateway,
    request: Request,
) -> AnswerModelView:
    """
    사용자 지정 답변 모델을 Gateway에 등록하고, 시험 호출이 성공하면 선택한다.

    :param payload: 검증한 사용자 지정 설정.
    :param auth: 시스템 관리자(감사 기록).
    :param session: 요청별 DB 세션.
    :param settings: API 설정(배포 정책·Gateway 관리자 키).
    :param gateway: 공유 모델 Gateway 클라이언트.
    :param request: 요청 ID를 읽을 요청. 본문(접속 키 포함)은 기록하지 않는다.
    :return: 바뀐 선택.
    :raises HTTPException: 정책 위반(403·422), Gateway 등록 실패(502 GATEWAY_ADMIN_FAILED),
        시험 실패(원인별 422·502 코드, 이때 env 기본으로 되돌림).
    """

    request_id = UUID(request.headers["x-request-id"])
    admin = GatewayAdmin(settings)

    try:
        check_policy(payload, settings)
        await admin.replace_custom_model(litellm_params(payload))
        try:
            await test_model(gateway, CUSTOM_MODEL_NAME, request_id)
        except AnswerModelError:
            await admin.replace_custom_model(None)
            await save_setting(session, None, has_api_key=False)
            raise

        add_audit(
            session,
            auth.user_id,
            "system_model.changed",
            detail={"kind": payload.kind, "scope": payload.scope, "model": payload.model},
        )
        await save_setting(session, payload, has_api_key=payload.api_key is not None)
    except AnswerModelError as error:
        log_event(logger, "ANSWER_MODEL_CHANGE_FAILED", request_id=request_id, stage=error.code)
        raise HTTPException(error.status, detail={"code": error.code}) from None

    log_event(
        logger,
        "ANSWER_MODEL_CHANGED",
        request_id=request_id,
        stage=f"custom:{payload.kind}:{payload.scope}",
    )

    return await view(session, settings)


@router.post("/answer-model/reset", response_model=AnswerModelView)
async def reset_answer_model(
    auth: ModelAdmin, session: Session, settings: AppSettings, request: Request
) -> AnswerModelView:
    """
    사용자 지정 등록을 지우고 env 기본 답변 모델로 되돌린다.

    :param auth: 시스템 관리자(감사 기록).
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :param request: 요청 ID를 읽을 요청.
    :return: 바뀐 선택(env 기본).
    :raises HTTPException: Gateway 관리 요청 실패(502 GATEWAY_ADMIN_FAILED).
    """

    request_id = UUID(request.headers["x-request-id"])
    try:
        await GatewayAdmin(settings).replace_custom_model(None)
    except AnswerModelError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    add_audit(session, auth.user_id, "system_model.reset")
    await save_setting(session, None, has_api_key=False)
    log_event(logger, "ANSWER_MODEL_CHANGED", request_id=request_id, stage="default")

    return await view(session, settings)


@router.put("/answer-mode", response_model=AnswerModelView)
async def set_answer_mode(
    payload: AnswerModeRequest,
    auth: ModelAdmin,
    session: Session,
    settings: AppSettings,
    request: Request,
) -> AnswerModelView:
    """
    답변 방식을 고른다. 모델 선택과 별개이며, 모델 능력과 관계없이 사용자가 고를 수 있다.

    :param payload: 고른 방식(rag·agentic) 또는 null(env 기본).
    :param auth: 시스템 관리자(감사 기록).
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :param request: 요청 ID를 읽을 요청.
    :return: 바뀐 선택.
    """

    add_audit(session, auth.user_id, "system_answer_mode.changed", detail={"mode": payload.mode})
    await save_answer_mode(session, payload.mode)
    log_event(
        logger,
        "ANSWER_MODE_CHANGED",
        request_id=UUID(request.headers["x-request-id"]),
        stage=payload.mode or "default",
    )

    return await view(session, settings)


class CatalogModelRequest(BaseModel):
    """
    카탈로그 모델 등록 요청이다. 접속 설정은 사용자 지정 모델과 같은 검증을 거친다.
    """

    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    config: CustomModelConfig


class CatalogModelView(BaseModel):
    """
    카탈로그 모델 한 개다(접속 키 값 없음).
    """

    id: UUID
    display_name: str
    kind: str
    scope: str
    endpoint: str
    model: str
    has_api_key: bool
    created_at: datetime


def catalog_view(entry: CatalogModel) -> CatalogModelView:
    """
    카탈로그 항목을 응답 형식으로 바꾼다.

    :param entry: 카탈로그 항목.
    :return: 응답 형식 항목.
    """

    return CatalogModelView(
        id=entry.id,
        display_name=entry.display_name,
        kind=entry.kind,
        scope=entry.scope,
        endpoint=entry.endpoint,
        model=entry.model,
        has_api_key=entry.has_api_key,
        created_at=entry.created_at,
    )


@router.get("/models", response_model=list[CatalogModelView])
async def catalog_models(session: Session) -> list[CatalogModelView]:
    """
    카탈로그 모델 목록을 돌려준다.

    :param session: 요청별 DB 세션.
    :return: 카탈로그 목록.
    """

    return [catalog_view(entry) for entry in await list_catalog(session)]


@router.post("/models", response_model=CatalogModelView, status_code=201)
async def add_model(
    payload: CatalogModelRequest,
    auth: ModelAdmin,
    session: Session,
    settings: AppSettings,
    gateway: Gateway,
    request: Request,
) -> CatalogModelView:
    """
    모델을 Gateway에 등록하고 시험 호출이 성공하면 카탈로그에 더한다.

    :param payload: 표시 이름과 접속 설정.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :param gateway: 공유 Gateway 클라이언트.
    :param request: 요청 ID를 읽을 요청. 본문(접속 키 포함)은 기록하지 않는다.
    :return: 더한 항목.
    :raises HTTPException: 정책 위반(403·422), Gateway 관리 실패·시험 실패(502).
    """

    request_id = UUID(request.headers["x-request-id"])
    try:
        entry = await add_catalog_model(
            session,
            settings,
            gateway,
            payload.display_name,
            payload.config,
            auth.user_id,
            request_id,
        )
    except AnswerModelError as error:
        log_event(logger, "CATALOG_MODEL_ADD_FAILED", request_id=request_id, stage=error.code)
        raise HTTPException(error.status, detail={"code": error.code}) from None

    log_event(logger, "CATALOG_MODEL_ADDED", request_id=request_id, stage=entry.scope)

    return catalog_view(entry)


@router.delete("/models/{model_id}", status_code=204)
async def delete_model(
    model_id: UUID, auth: ModelAdmin, session: Session, settings: AppSettings
) -> Response:
    """
    카탈로그 모델을 지운다. 이 모델을 고른 프로젝트는 시스템 기본으로 돌아간다.

    :param model_id: 지울 항목.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 빈 204 응답.
    :raises HTTPException: 없는 항목(404 MODEL_NOT_FOUND), Gateway 관리 실패(502).
    """

    try:
        removed = await remove_catalog_model(session, settings, model_id, auth.user_id)
    except AnswerModelError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    if not removed:
        raise HTTPException(404, detail={"code": "MODEL_NOT_FOUND"})

    return Response(status_code=204)
