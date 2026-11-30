"""
프로젝트 목록·생성·정보 변경·즐겨찾기와 구성원(역할) 관리 API를 제공한다.

- `GET /api/projects`: 내가 볼 수 있는 프로젝트와 내 역할·즐겨찾기·문서 수·구성원 수
  (시스템 관리자는 전체).
- `POST /api/projects`: 시스템 관리자만 만든다. 만든 사람은 admin 구성원이 된다.
- `GET /api/projects/{project_id}`: 프로젝트와 내 역할(viewer 이상).
- `PATCH /api/projects/{project_id}`: 이름·설명·아이콘·색 변경(admin, 보관 중 불가). 보내지 않은
  항목은 유지한다.
- `PUT|DELETE /api/projects/{project_id}/pin`: 내 즐겨찾기 고정·해제(viewer 이상).
- `POST /api/projects/{project_id}/archive|unarchive`: 보관·보관 해제(admin). 보관하면 열람만 된다.
- `DELETE /api/projects/{project_id}`: 삭제(시스템 관리자, 본문 `confirm_name`에 프로젝트 이름).
- `GET|POST /api/projects/{project_id}/members`, `PATCH|DELETE .../members/{user_id}`: 구성원
  관리(admin). 마지막 admin 구성원은 낮추거나 뺄 수 없다.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies.auth import (
    Auth,
    ProjectAccess,
    ProjectAdmin,
    ProjectAdminWritable,
    ProjectViewer,
    SystemAdmin,
)
from api.dependencies.database import get_session
from api.routes.account_errors import account_http_error
from api.services.accounts import AccountError
from api.services.projects import (
    DEFAULT_PROJECT_COLOR,
    DEFAULT_PROJECT_ICON,
    MemberRow,
    ProjectAppearance,
    ProjectColor,
    ProjectIconName,
    ProjectLifecycleError,
    ProjectRole,
    ProjectWithRole,
    add_member,
    change_member_role,
    create_project,
    delete_project,
    list_members,
    list_projects,
    project_summary,
    remove_member,
    set_archived,
    set_project_pin,
    update_project,
)
from domain.models import Project

router = APIRouter(prefix="/api/projects", tags=["projects"])
Session = Annotated[AsyncSession, Depends(get_session)]
ICON_ADAPTER: TypeAdapter[ProjectIconName] = TypeAdapter(ProjectIconName)
COLOR_ADAPTER: TypeAdapter[ProjectColor] = TypeAdapter(ProjectColor)


class ProjectView(BaseModel):
    """
    프로젝트와 요청한 사용자의 역할이다.
    """

    id: UUID
    name: str
    description: str
    icon: ProjectIconName
    color: ProjectColor
    role: ProjectRole
    pinned: bool
    document_count: int
    member_count: int
    created_at: datetime
    updated_at: datetime
    # 보관 시각. 보관한 프로젝트는 열람만 된다(내용을 바꾸는 요청은 409 PROJECT_ARCHIVED).
    archived_at: datetime | None


class ProjectDeleteRequest(BaseModel):
    """
    프로젝트 삭제 확인이다. 실수로 지우지 않도록 프로젝트 이름을 정확히 다시 입력받는다.
    """

    model_config = ConfigDict(extra="forbid")
    confirm_name: str = Field(min_length=1, max_length=100)


class ProjectCreateRequest(BaseModel):
    """
    프로젝트 생성 요청이다. 설명·아이콘·색을 빼면 빈 설명·기본 아이콘·기본 색이 된다.
    """

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    description: str = Field(default="", max_length=300)
    icon: ProjectIconName = DEFAULT_PROJECT_ICON
    color: ProjectColor = DEFAULT_PROJECT_COLOR


class ProjectUpdateRequest(BaseModel):
    """
    프로젝트 정보 변경 요청이다. null이거나 빠진 항목은 바꾸지 않는다.
    """

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"\S")
    description: str | None = Field(default=None, max_length=300)
    icon: ProjectIconName | None = None
    color: ProjectColor | None = None


class MemberView(BaseModel):
    """
    구성원 한 명이다.
    """

    user_id: UUID
    login: str
    display_name: str
    is_active: bool
    role: ProjectRole


class MemberAddRequest(BaseModel):
    """
    구성원 추가 요청이다. 사용자는 로그인 ID로 찾는다.
    """

    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=3, max_length=64)
    role: ProjectRole


class MemberRoleRequest(BaseModel):
    """
    구성원 역할 변경 요청이다.
    """

    model_config = ConfigDict(extra="forbid")
    role: ProjectRole


def project_view(summary: ProjectWithRole) -> ProjectView:
    """
    프로젝트 요약을 응답 형식으로 바꾼다.

    아이콘·색은 API 입력 모델이 검사해 저장한 값이라 Literal 검증을 그대로 통과한다.

    :param summary: 프로젝트와 역할·즐겨찾기·문서 수·구성원 수.
    :return: 응답 형식 프로젝트.
    """

    project = summary.project
    return ProjectView.model_validate(
        {
            "id": project.id,
            "name": project.name,
            "description": project.description,
            "icon": project.icon,
            "color": project.color,
            "role": summary.role,
            "pinned": summary.pinned,
            "document_count": summary.document_count,
            "archived_at": project.archived_at,
            "member_count": summary.member_count,
            "created_at": project.created_at,
            "updated_at": project.updated_at,
        }
    )


def merged_appearance(project: Project, payload: ProjectUpdateRequest) -> ProjectAppearance:
    """
    현재 프로젝트 값에 변경 요청에서 보낸 항목만 덮어쓴 새 값을 만든다.

    :param project: 현재 프로젝트.
    :param payload: 변경 요청(빠진 항목은 유지).
    :return: 저장할 이름·설명·아이콘·색.
    :raises ValidationError: 저장된 아이콘·색이 허용 목록 밖인 경우(정상 경로에서는 생기지 않는다).
    """

    name = project.name
    if payload.name is not None:
        name = payload.name

    description = project.description
    if payload.description is not None:
        description = payload.description

    icon = ICON_ADAPTER.validate_python(project.icon)
    if payload.icon is not None:
        icon = payload.icon

    color = COLOR_ADAPTER.validate_python(project.color)
    if payload.color is not None:
        color = payload.color

    return ProjectAppearance(name=name, description=description, icon=icon, color=color)


def member_view(row: MemberRow) -> MemberView:
    """
    구성원을 응답 형식으로 바꾼다.

    :param row: 구성원 계정과 역할.
    :return: 응답 형식 구성원.
    """

    return MemberView(
        user_id=row.user.id,
        login=row.user.login,
        display_name=row.user.display_name,
        is_active=row.user.is_active,
        role=row.role,
    )


@router.get("", response_model=list[ProjectView])
async def my_projects(auth: Auth, session: Session) -> list[ProjectView]:
    """
    내가 볼 수 있는 프로젝트를 돌려준다.

    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :return: 프로젝트와 내 역할 목록.
    """

    rows = await list_projects(session, auth.user_id, auth.is_system_admin)
    return [project_view(row) for row in rows]


@router.post("", response_model=ProjectView, status_code=201)
async def new_project(
    payload: ProjectCreateRequest, auth: SystemAdmin, session: Session
) -> ProjectView:
    """
    프로젝트를 만든다(시스템 관리자).

    :param payload: 프로젝트 이름·설명·아이콘·색.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :return: 만든 프로젝트.
    """

    appearance = ProjectAppearance(
        name=payload.name, description=payload.description, icon=payload.icon, color=payload.color
    )
    project = await create_project(session, appearance, auth.user_id)

    return project_view(await project_summary(session, auth.user_id, project.id, "admin"))


@router.get("/{project_id}", response_model=ProjectView)
async def project_detail(access: ProjectViewer, session: Session) -> ProjectView:
    """
    프로젝트와 내 역할을 돌려준다.

    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param session: 요청별 DB 세션.
    :return: 프로젝트.
    """

    summary = await project_summary(session, access.user_id, access.project_id, access.role)
    return project_view(summary)


@router.patch("/{project_id}", response_model=ProjectView)
async def change_project(
    payload: ProjectUpdateRequest, access: ProjectAdminWritable, session: Session
) -> ProjectView:
    """
    프로젝트 이름·설명·아이콘·색 중 보낸 항목을 바꾼다.

    :param payload: 바꿀 항목.
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 바뀐 프로젝트.
    """

    project = await session.get_one(Project, access.project_id)
    appearance = merged_appearance(project, payload)
    await update_project(session, access.project_id, appearance, access.user_id)

    summary = await project_summary(session, access.user_id, access.project_id, access.role)

    return project_view(summary)


async def change_archived(
    access: ProjectAccess, session: AsyncSession, archived: bool
) -> ProjectView:
    """
    보관 상태를 바꾸고 바뀐 프로젝트를 돌려준다.

    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :param archived: True면 보관, False면 보관 해제.
    :return: 바뀐 프로젝트.
    :raises HTTPException: 프로젝트가 없거나 삭제된 경우(404 PROJECT_NOT_FOUND).
    """

    try:
        await set_archived(session, access.project_id, access.user_id, archived)
    except ProjectLifecycleError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    summary = await project_summary(session, access.user_id, access.project_id, access.role)

    return project_view(summary)


@router.post("/{project_id}/archive", response_model=ProjectView)
async def archive_project(access: ProjectAdmin, session: Session) -> ProjectView:
    """
    프로젝트를 보관한다. 이미 보관했으면 그대로 돌려준다.

    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 보관한 프로젝트.
    """

    return await change_archived(access, session, archived=True)


@router.post("/{project_id}/unarchive", response_model=ProjectView)
async def unarchive_project(access: ProjectAdmin, session: Session) -> ProjectView:
    """
    프로젝트 보관을 푼다. 보관하지 않았으면 그대로 돌려준다.

    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 보관을 푼 프로젝트.
    """

    return await change_archived(access, session, archived=False)


@router.delete("/{project_id}", status_code=204)
async def remove_project(
    project_id: UUID, payload: ProjectDeleteRequest, auth: SystemAdmin, session: Session
) -> Response:
    """
    프로젝트를 삭제한다(시스템 관리자). 되돌릴 수 없다.

    응답 직후 모든 경로에서 404가 되고, 문서·대화는 바로 보이지 않는다. 원본·결과 파일과 검색 색인은
    worker가 유예 시간 뒤 지운다.

    :param project_id: 경로의 프로젝트.
    :param payload: 다시 입력한 프로젝트 이름.
    :param auth: 시스템 관리자.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    :raises HTTPException: 없거나 이미 삭제한 프로젝트(404 PROJECT_NOT_FOUND),
        이름 불일치(422 PROJECT_NAME_MISMATCH).
    """

    try:
        await delete_project(session, project_id, auth.user_id, payload.confirm_name)
    except ProjectLifecycleError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    return Response(status_code=204)


@router.put("/{project_id}/pin", status_code=204)
async def pin_project(access: ProjectViewer, session: Session) -> Response:
    """
    프로젝트를 내 즐겨찾기에 고정한다. 이미 고정했으면 그대로 둔다.

    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    """

    await set_project_pin(session, access.user_id, access.project_id, pinned=True)
    return Response(status_code=204)


@router.delete("/{project_id}/pin", status_code=204)
async def unpin_project(access: ProjectViewer, session: Session) -> Response:
    """
    프로젝트를 내 즐겨찾기에서 뺀다. 고정하지 않았으면 그대로 둔다.

    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    """

    await set_project_pin(session, access.user_id, access.project_id, pinned=False)
    return Response(status_code=204)


@router.get("/{project_id}/members", response_model=list[MemberView])
async def project_members(access: ProjectAdmin, session: Session) -> list[MemberView]:
    """
    구성원 목록을 돌려준다.

    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 구성원 목록.
    """

    return [member_view(row) for row in await list_members(session, access.project_id)]


@router.post("/{project_id}/members", response_model=MemberView, status_code=201)
async def add_project_member(
    payload: MemberAddRequest, access: ProjectAdmin, session: Session
) -> MemberView:
    """
    로그인 ID로 찾은 사용자를 구성원으로 더한다.

    :param payload: 로그인 ID와 역할.
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 더한 구성원.
    :raises HTTPException: 없는 사용자(404 USER_NOT_FOUND), 이미 구성원(409 ALREADY_MEMBER).
    """

    try:
        row = await add_member(
            session, access.project_id, payload.login, payload.role, access.user_id
        )
    except AccountError as error:
        raise account_http_error(error) from None

    return member_view(row)


@router.patch("/{project_id}/members/{user_id}", response_model=MemberView)
async def change_project_member(
    user_id: UUID, payload: MemberRoleRequest, access: ProjectAdmin, session: Session
) -> MemberView:
    """
    구성원 역할을 바꾼다.

    :param user_id: 대상 사용자.
    :param payload: 새 역할.
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 바뀐 구성원.
    :raises HTTPException: 구성원 아님(404), 마지막 admin 낮춤(409 LAST_PROJECT_ADMIN).
    """

    try:
        row = await change_member_role(
            session, access.project_id, user_id, payload.role, access.user_id
        )
    except AccountError as error:
        raise account_http_error(error) from None

    return member_view(row)


@router.delete("/{project_id}/members/{user_id}", status_code=204)
async def remove_project_member(user_id: UUID, access: ProjectAdmin, session: Session) -> Response:
    """
    구성원을 뺀다.

    :param user_id: 뺄 사용자.
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    :raises HTTPException: 구성원 아님(404), 마지막 admin(409 LAST_PROJECT_ADMIN).
    """

    try:
        await remove_member(session, access.project_id, user_id, access.user_id)
    except AccountError as error:
        raise account_http_error(error) from None

    return Response(status_code=204)
