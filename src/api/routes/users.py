"""
시스템 관리자의 사용자 계정 관리와 감사 기록 조회 API를 제공한다.

- `GET /api/admin/users`: 계정 목록(잠김 여부 포함, 비밀번호 해시 없음).
- `POST /api/admin/users`: 계정 생성(초기 비밀번호는 관리자가 정해 전달한다).
- `PATCH /api/admin/users/{user_id}`: 표시 이름·활성·시스템 관리자 변경. 본인 비활성화와 마지막
  시스템 관리자 해제는 거부한다. 비활성화하면 그 사용자의 세션을 지운다.
- `POST /api/admin/users/{user_id}/password`: 비밀번호 재설정(잠금 해제, 세션 모두 지움).
- `GET /api/admin/audit`: 감사 기록 한 쪽(새것부터, 분류·검색어 거르기, offset·limit).
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.dependencies.auth import SystemAdmin, require_system_admin
from api.dependencies.database import get_session
from api.routes.account_errors import account_http_error
from api.routes.paging import LIKE_ESCAPE, MAX_LIMIT, Offset, Page, SearchText, like_pattern
from api.services.accounts import AccountError, create_user, set_password, update_user
from domain.models import AuditEvent, Project, User

router = APIRouter(
    prefix="/api/admin", tags=["users"], dependencies=[Depends(require_system_admin)]
)
Session = Annotated[AsyncSession, Depends(get_session)]


AuditCategory = Literal["login", "login_failed", "account", "project", "member", "model", "system"]
AUDIT_CATEGORY_PREFIXES: dict[str, tuple[str, ...]] = {
    "login": ("login.",),
    "account": ("user.", "password."),
    "project": ("project.",),
    "member": ("member.",),
    "model": ("model.", "system_model.", "system_answer_mode."),
    "system": ("system_settings.",),
}
DEFAULT_AUDIT_PAGE = 50


class UserView(BaseModel):
    """
    관리 화면의 계정 한 개다(비밀번호 해시 없음).
    """

    id: UUID
    login: str
    display_name: str
    is_active: bool
    is_system_admin: bool
    locked: bool
    created_at: datetime


class UserCreateRequest(BaseModel):
    """
    계정 생성 요청이다. 비밀번호 정책(12~128자)은 서비스가 확인한다.
    """

    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=128)
    is_system_admin: bool = False


class UserUpdateRequest(BaseModel):
    """
    계정 변경 요청이다. 보내지 않은 항목(null)은 바꾸지 않는다.
    """

    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None
    is_system_admin: bool | None = None


class PasswordResetRequest(BaseModel):
    """
    관리자 비밀번호 재설정 요청이다.
    """

    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=128)


class AuditView(BaseModel):
    """
    감사 기록 한 건이다. 사용자·프로젝트는 현재 이름으로 보여 준다(지워졌으면 null).
    """

    action: str
    actor_login: str | None
    target_login: str | None
    project_name: str | None
    detail: dict[str, Any]
    created_at: datetime


def user_view(user: User) -> UserView:
    """
    계정을 응답 형식으로 바꾼다.

    :param user: 계정.
    :return: 응답 형식 계정.
    """

    locked = user.locked_until is not None and user.locked_until > datetime.now(UTC)
    return UserView(
        id=user.id,
        login=user.login,
        display_name=user.display_name,
        is_active=user.is_active,
        is_system_admin=user.is_system_admin,
        locked=locked,
        created_at=user.created_at,
    )


async def find_user(session: AsyncSession, user_id: UUID) -> User:
    """
    계정을 찾는다.

    :param session: 요청별 DB 세션.
    :param user_id: 대상 계정.
    :return: 계정.
    :raises HTTPException: 없는 경우(404 USER_NOT_FOUND).
    """

    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(404, detail={"code": "USER_NOT_FOUND"})

    return user


@router.get("/users", response_model=list[UserView])
async def list_users(session: Session) -> list[UserView]:
    """
    계정 목록을 로그인 ID 순으로 돌려준다.

    :param session: 요청별 DB 세션.
    :return: 계정 목록.
    """

    users = await session.scalars(select(User).order_by(User.login))
    return [user_view(user) for user in users]


@router.post("/users", response_model=UserView, status_code=201)
async def add_user(payload: UserCreateRequest, auth: SystemAdmin, session: Session) -> UserView:
    """
    계정을 만든다.

    :param payload: 로그인 ID·이름·초기 비밀번호·관리자 여부.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :return: 만든 계정.
    :raises HTTPException: 형식·정책 위반(422), 중복(409 LOGIN_TAKEN).
    """

    try:
        user = await create_user(
            session,
            payload.login,
            payload.display_name,
            payload.password,
            payload.is_system_admin,
            auth.user_id,
        )
    except AccountError as error:
        raise account_http_error(error) from None

    return user_view(user)


@router.patch("/users/{user_id}", response_model=UserView)
async def change_user(
    user_id: UUID, payload: UserUpdateRequest, auth: SystemAdmin, session: Session
) -> UserView:
    """
    계정의 이름·활성·관리자 여부를 바꾼다.

    :param user_id: 대상 계정.
    :param payload: 바꿀 항목.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :return: 바뀐 계정.
    :raises HTTPException: 없는 계정(404), 본인 비활성화(409 SELF_DEACTIVATION), 마지막 관리자
        해제(409 LAST_SYSTEM_ADMIN).
    """

    user = await find_user(session, user_id)
    try:
        if user.id == auth.user_id and payload.is_active is False:
            raise AccountError("SELF_DEACTIVATION")

        updated = await update_user(
            session,
            user,
            auth.user_id,
            payload.display_name,
            payload.is_active,
            payload.is_system_admin,
        )
    except AccountError as error:
        raise account_http_error(error) from None

    return user_view(updated)


@router.post("/users/{user_id}/password", status_code=204)
async def reset_password(
    user_id: UUID, payload: PasswordResetRequest, auth: SystemAdmin, session: Session
) -> Response:
    """
    비밀번호를 재설정하고 잠금을 풀며 그 사용자의 세션을 모두 지운다.

    :param user_id: 대상 계정.
    :param payload: 새 비밀번호.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    :raises HTTPException: 없는 계정(404), 정책 위반(422 WEAK_PASSWORD).
    """

    user = await find_user(session, user_id)
    try:
        await set_password(session, user, payload.password, auth.user_id, None)
    except AccountError as error:
        raise account_http_error(error) from None

    return Response(status_code=204)


@router.get("/audit", response_model=Page[AuditView])
async def audit_events(
    session: Session,
    offset: Offset = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_AUDIT_PAGE,
    category: Annotated[AuditCategory | None, Query()] = None,
    q: SearchText = None,
) -> Page[AuditView]:
    """
    감사 기록을 새것부터 한 쪽씩 돌려준다.

    category는 동작 분류(로그인·로그인 실패·계정·프로젝트·구성원·모델)다.
    q는 한 사람·대상의 로그인 ID, 프로젝트 이름, 동작 이름(영문 키)에 들어 있는 글자
    (대소문자 무시)다.

    :param session: 요청별 DB 세션.
    :param offset: 건너뛸 기록 수.
    :param limit: 이번 쪽 최대 기록 수(1~100).
    :param category: 동작 분류.
    :param q: 검색어(1~100자).
    :return: 감사 기록 한 쪽과 거르기를 적용한 전체 수.
    """

    actor = aliased(User)
    target = aliased(User)
    conditions: list[ColumnElement[bool]] = []

    if category is not None:
        conditions.append(audit_category_condition(category))

    if q is not None and q.strip():
        pattern = like_pattern(q)
        conditions.append(
            or_(
                actor.login.ilike(pattern, escape=LIKE_ESCAPE),
                target.login.ilike(pattern, escape=LIKE_ESCAPE),
                Project.name.ilike(pattern, escape=LIKE_ESCAPE),
                AuditEvent.action.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )

    joined = (
        select(AuditEvent, actor.login, target.login, Project.name)
        .outerjoin(actor, actor.id == AuditEvent.actor_user_id)
        .outerjoin(target, target.id == AuditEvent.target_user_id)
        .outerjoin(Project, Project.id == AuditEvent.project_id)
        .where(*conditions)
    )
    total = await session.scalar(select(func.count()).select_from(joined.subquery()))
    rows = await session.execute(
        joined.order_by(AuditEvent.created_at.desc(), AuditEvent.id).offset(offset).limit(limit)
    )

    views: list[AuditView] = []

    for event, actor_login, target_login, project_name in rows.tuples():
        views.append(
            AuditView(
                action=event.action,
                actor_login=actor_login,
                target_login=target_login,
                project_name=project_name,
                detail=event.detail,
                created_at=event.created_at,
            )
        )

    return Page[AuditView](items=views, total=total or 0, offset=offset, limit=limit)


def audit_category_condition(category: AuditCategory) -> ColumnElement[bool]:
    """
    감사 기록 분류를 동작 이름 조건으로 바꾼다.

    :param category: 분류 이름.
    :return: AuditEvent.action 조건 식.
    """

    if category == "login_failed":
        return AuditEvent.action == "login.failed"

    prefixes = AUDIT_CATEGORY_PREFIXES[category]

    return or_(*(AuditEvent.action.startswith(prefix) for prefix in prefixes))
