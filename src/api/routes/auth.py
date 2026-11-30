"""
로그인·로그아웃·현재 사용자·본인 비밀번호 변경 API를 제공한다.

- `POST /api/auth/login`: JSON 본문의 로그인 ID·비밀번호를 확인하고 HttpOnly 세션 쿠키를 준다.
  응답의 csrf_token은 이후 상태 변경 요청의 `X-CSRF-Token` 헤더에 넣는다.
- `POST /api/auth/logout`: 현재 세션을 지우고 쿠키를 지운다.
- `GET /api/auth/me`: 현재 사용자와 CSRF 토큰(새로고침 뒤 화면이 다시 읽음).
- `POST /api/auth/password`: 현재 비밀번호 확인 뒤 변경. 다른 세션은 모두 지운다.
- `PATCH /api/auth/me`: 본인 표시 이름 변경. 감사 기록 user.updated를 남긴다.

비밀번호·토큰은 로그에 남기지 않는다.
"""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.auth import Auth, AuthContext, session_cookie_name
from api.dependencies.database import get_session
from api.dependencies.settings import get_settings
from api.routes.account_errors import account_http_error
from api.services.accounts import (
    AccountError,
    authenticate,
    create_session,
    revoke_session,
    set_password,
    update_user,
    verify_password_in_thread,
)
from domain.common.logging import log_event
from domain.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger("folqena.api.auth")
Session = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


class LoginRequest(BaseModel):
    """
    로그인 요청이다. 정의 밖 필드는 거부한다.
    """

    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeRequest(BaseModel):
    """
    본인 비밀번호 변경 요청이다.
    """

    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class ProfileChangeRequest(BaseModel):
    """
    본인 표시 이름 변경 요청이다. 앞뒤 공백을 지운 뒤 저장한다.
    """

    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=100, pattern=r"\S")


class CurrentUser(BaseModel):
    """
    로그인한 사용자 정보다.
    """

    id: UUID
    login: str
    display_name: str
    is_system_admin: bool


class SessionView(BaseModel):
    """
    로그인 결과·현재 사용자 응답이다. csrf_token은 상태 변경 요청 헤더에 넣는다.
    """

    user: CurrentUser
    csrf_token: str


def session_view(auth: AuthContext) -> SessionView:
    """
    인증 정보를 응답 형식으로 바꾼다.

    :param auth: 인증 정보.
    :return: 현재 사용자와 CSRF 토큰.
    """

    return SessionView(
        user=CurrentUser(
            id=auth.user_id,
            login=auth.login,
            display_name=auth.display_name,
            is_system_admin=auth.is_system_admin,
        ),
        csrf_token=auth.csrf_token,
    )


@router.post("/login", response_model=SessionView)
async def login(
    payload: LoginRequest,
    session: Session,
    settings: AppSettings,
    request: Request,
    response: Response,
) -> SessionView:
    """
    로그인 ID·비밀번호를 확인하고 세션 쿠키를 설정한다.

    JSON 본문만 받으므로 다른 사이트의 일반 form 전송으로는 로그인시킬 수 없다.

    :param payload: 로그인 ID·비밀번호.
    :param session: 요청별 DB 세션.
    :param settings: 쿠키 Secure 설정.
    :param request: 요청 ID를 읽을 요청.
    :param response: 쿠키를 설정할 응답.
    :return: 사용자와 CSRF 토큰.
    :raises HTTPException: 틀린 ID·비밀번호·비활성(401 INVALID_CREDENTIALS), 잠김(423).
    """

    request_id = UUID(request.headers["x-request-id"])
    try:
        user = await authenticate(session, payload.login, payload.password)
    except AccountError as error:
        log_event(logger, "LOGIN_FAILED", request_id=request_id, error_code=error.code)
        raise account_http_error(error) from None

    created = await create_session(session, user.id)
    response.set_cookie(
        session_cookie_name(settings),
        created.token,
        max_age=int((created.expires_at - datetime.now(UTC)).total_seconds()),
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )
    log_event(logger, "LOGIN_SUCCEEDED", request_id=request_id)

    return SessionView(
        user=CurrentUser(
            id=user.id,
            login=user.login,
            display_name=user.display_name,
            is_system_admin=user.is_system_admin,
        ),
        csrf_token=created.csrf_token,
    )


@router.post("/logout", status_code=204)
async def logout(
    auth: Auth, session: Session, settings: AppSettings, response: Response
) -> Response:
    """
    현재 세션을 지우고 쿠키를 지운다.

    :param auth: 인증 정보(CSRF 확인 포함).
    :param session: 요청별 DB 세션.
    :param settings: 쿠키 설정.
    :param response: 쿠키를 지울 응답.
    :return: 빈 204 응답.
    """

    await revoke_session(session, auth.session_id)
    response.status_code = 204
    response.delete_cookie(
        session_cookie_name(settings),
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )

    return response


@router.get("/me", response_model=SessionView)
async def me(auth: Auth) -> SessionView:
    """
    현재 사용자와 CSRF 토큰을 돌려준다.

    :param auth: 인증 정보.
    :return: 사용자와 CSRF 토큰.
    """

    return session_view(auth)


@router.patch("/me", response_model=SessionView)
async def change_profile(
    payload: ProfileChangeRequest, auth: Auth, session: Session
) -> SessionView:
    """
    본인 표시 이름을 바꾸고 바뀐 현재 사용자를 돌려준다.

    로그인 ID·역할·시스템 관리자 여부는 이 경로로 바꿀 수 없다.

    :param payload: 새 표시 이름.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :return: 바뀐 이름을 담은 사용자와 기존 CSRF 토큰.
    """

    user = await session.get_one(User, auth.user_id)
    updated = await update_user(session, user, auth.user_id, payload.display_name, None, None)

    view = session_view(auth)
    view.user.display_name = updated.display_name

    return view


@router.post("/password", status_code=204)
async def change_password(
    payload: PasswordChangeRequest, auth: Auth, session: Session, request: Request
) -> Response:
    """
    현재 비밀번호를 확인하고 새 비밀번호로 바꾼다. 현재 세션 외 세션은 지운다.

    :param payload: 현재·새 비밀번호.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param request: 요청 ID를 읽을 요청.
    :return: 빈 204 응답.
    :raises HTTPException: 현재 비밀번호가 틀림(403 INVALID_CREDENTIALS), 정책 위반(422).
    """

    user = await session.get_one(User, auth.user_id)
    if not await verify_password_in_thread(payload.current_password, user.password_hash):
        raise HTTPException(403, detail={"code": "INVALID_CREDENTIALS"})

    try:
        await set_password(session, user, payload.new_password, auth.user_id, auth.session_id)
    except AccountError as error:
        raise account_http_error(error) from None

    log_event(logger, "PASSWORD_CHANGED", request_id=UUID(request.headers["x-request-id"]))

    return Response(status_code=204)
