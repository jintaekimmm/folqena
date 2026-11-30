"""
세션 쿠키로 로그인 사용자를 확인하고, 경로의 프로젝트에서 사용자의 역할을 확인한다.

- 쿠키가 없거나 세션이 만료·비활성이면 401(AUTHENTICATION_REQUIRED).
- 상태를 바꾸는 요청(POST·PUT·PATCH·DELETE)은 `X-CSRF-Token` 헤더가 세션의 CSRF 토큰과 같아야
  한다. 다르면 403(CSRF_TOKEN_INVALID).
- 프로젝트가 없거나 삭제됐거나 구성원이 아니면 404(PROJECT_NOT_FOUND)로 존재를 숨긴다. 역할이
  모자라면 403(PROJECT_ROLE_REQUIRED). 요청 본문의 프로젝트·사용자 ID는 쓰지 않는다.
- 내용을 바꾸는 경로는 `…Writable` 의존성을 쓴다. 보관한 프로젝트면 409(PROJECT_ARCHIVED)다.
- `…OrKey` 의존성을 쓰는 경로(문서 조회·업로드, 검색, 답변, 연관 키워드)는 세션 대신
  `Authorization: Bearer fq_…` 프로젝트 API 키도 받는다.
  헤더가 있으면 키로만 확인한다(CSRF 검사 없음). 틀리거나 폐기·만료된 키는 401(API_KEY_INVALID),
  다른 프로젝트 경로는 404(PROJECT_NOT_FOUND)다.
  키로 한 요청의 사용자(user_id)는 키를 만든 관리자다.
"""

from dataclasses import dataclass
from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.database import get_session
from api.dependencies.settings import get_settings
from api.services.accounts import find_session
from api.services.api_keys import verify_api_key
from api.services.projects import (
    ProjectRole,
    project_is_archived,
    project_role,
    role_allows,
)

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "x-csrf-token"
BEARER_PREFIX = "Bearer "


@dataclass(frozen=True)
class AuthContext:
    """
    인증된 요청의 사용자와 세션이다.
    """

    user_id: UUID
    login: str
    display_name: str
    is_system_admin: bool
    session_id: UUID
    csrf_token: str


@dataclass(frozen=True)
class ProjectAccess:
    """
    경로의 프로젝트에 대해 확인한 사용자 역할이다.
    """

    project_id: UUID
    user_id: UUID
    role: ProjectRole
    # 보관한 프로젝트인지(열람은 되고 내용을 바꾸는 요청은 막힌다).
    archived: bool = False
    # 프로젝트 API 키로 한 요청이면 그 키의 ID(세션 요청은 None).
    api_key_id: UUID | None = None


def session_cookie_name(settings: Settings) -> str:
    """
    세션 쿠키 이름을 정한다. Secure 쿠키는 `__Host-` 접두어로 도메인·경로를 고정한다.

    :param settings: API 설정.
    :return: 쿠키 이름.
    """

    if settings.session_cookie_secure:
        return "__Host-folqena_session"

    return "folqena_session"


async def current_user(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """
    세션 쿠키로 로그인 사용자를 확인하고, 상태를 바꾸는 요청이면 CSRF 토큰을 확인한다.

    :param request: 쿠키·메서드·헤더를 읽을 요청.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 인증 정보.
    :raises HTTPException: 로그인 필요(401), CSRF 토큰 불일치(403).
    """

    token = request.cookies.get(session_cookie_name(settings))
    if not token or len(token) > 128:
        raise HTTPException(401, detail={"code": "AUTHENTICATION_REQUIRED"})

    found = await find_session(session, token)
    if found is None:
        raise HTTPException(401, detail={"code": "AUTHENTICATION_REQUIRED"})

    record, user = found

    if request.method in UNSAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not compare_digest(sent.encode(), record.csrf_token.encode()):
            raise HTTPException(403, detail={"code": "CSRF_TOKEN_INVALID"})

    return AuthContext(
        user_id=user.id,
        login=user.login,
        display_name=user.display_name,
        is_system_admin=user.is_system_admin,
        session_id=record.id,
        csrf_token=record.csrf_token,
    )


Auth = Annotated[AuthContext, Depends(current_user)]


def require_system_admin(auth: Auth) -> AuthContext:
    """
    시스템 관리자만 허용한다.

    :param auth: 인증 정보.
    :return: 인증 정보.
    :raises HTTPException: 시스템 관리자가 아닌 경우(403 ADMIN_REQUIRED).
    """

    if not auth.is_system_admin:
        raise HTTPException(403, detail={"code": "ADMIN_REQUIRED"})

    return auth


SystemAdmin = Annotated[AuthContext, Depends(require_system_admin)]


async def check_project_access(
    session: AsyncSession,
    settings: Settings,
    auth: AuthContext,
    project_id: UUID,
    minimum: ProjectRole,
    writable: bool = False,
) -> ProjectAccess:
    """
    문서 기능이 켜져 있고 사용자가 프로젝트에서 최소 역할 이상인지 확인한다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :param auth: 인증 정보.
    :param project_id: 경로의 프로젝트.
    :param minimum: 필요한 최소 역할.
    :param writable: True면 내용을 바꾸는 요청이라 보관한 프로젝트를 거부한다.
    :return: 확인한 역할과 보관 여부.
    :raises HTTPException: 문서 기능 꺼짐(404 DOCUMENTS_DISABLED), 프로젝트 없음·삭제·비구성원(404
        PROJECT_NOT_FOUND), 역할 부족(403 PROJECT_ROLE_REQUIRED), 보관한 프로젝트에 쓰기(409
        PROJECT_ARCHIVED).
    """

    if not settings.documents_enabled:
        raise HTTPException(404, detail={"code": "DOCUMENTS_DISABLED"})

    role = await project_role(session, auth.user_id, auth.is_system_admin, project_id)
    if role is None:
        raise HTTPException(404, detail={"code": "PROJECT_NOT_FOUND"})

    if not role_allows(role, minimum):
        raise HTTPException(403, detail={"code": "PROJECT_ROLE_REQUIRED"})

    archived = await project_is_archived(session, project_id)
    if writable and archived:
        raise HTTPException(409, detail={"code": "PROJECT_ARCHIVED"})

    return ProjectAccess(project_id=project_id, user_id=auth.user_id, role=role, archived=archived)


async def project_viewer(
    project_id: UUID,
    auth: Auth,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    프로젝트 열람(viewer 이상)을 허용한다.

    :param project_id: 경로의 프로젝트.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await check_project_access(session, settings, auth, project_id, "viewer")


async def project_member(
    project_id: UUID,
    auth: Auth,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    업로드·다시 처리 등 변경(member 이상)을 허용한다.

    :param project_id: 경로의 프로젝트.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await check_project_access(session, settings, auth, project_id, "member")


async def project_admin(
    project_id: UUID,
    auth: Auth,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    구성원·설정·삭제(admin)를 허용한다.

    :param project_id: 경로의 프로젝트.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await check_project_access(session, settings, auth, project_id, "admin")


async def project_viewer_writable(
    project_id: UUID,
    auth: Auth,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    조회자도 할 수 있지만 내용을 만드는 요청(새 대화·질문·답변)을 허용한다.

    보관한 프로젝트는 409로 거부한다.

    :param project_id: 경로의 프로젝트.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await check_project_access(session, settings, auth, project_id, "viewer", writable=True)


async def project_member_writable(
    project_id: UUID,
    auth: Auth,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    업로드·다시 처리(member 이상)를 허용한다.

    보관한 프로젝트는 409로 거부한다.

    :param project_id: 경로의 프로젝트.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await check_project_access(session, settings, auth, project_id, "member", writable=True)


async def project_admin_writable(
    project_id: UUID,
    auth: Auth,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    문서 삭제·복원·설정·동의어·이름 변경(admin)을 허용한다.

    보관한 프로젝트는 409로 거부한다.

    :param project_id: 경로의 프로젝트.
    :param auth: 인증 정보.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await check_project_access(session, settings, auth, project_id, "admin", writable=True)


async def key_or_session_access(
    request: Request,
    session: AsyncSession,
    settings: Settings,
    project_id: UUID,
    minimum: ProjectRole,
    writable: bool,
) -> ProjectAccess:
    """
    Bearer 프로젝트 API 키가 있으면 키로, 없으면 로그인 세션으로 프로젝트 접근을 확인한다.

    :param request: 헤더·쿠키를 읽을 요청.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :param project_id: 경로의 프로젝트.
    :param minimum: 필요한 최소 역할.
    :param writable: True면 보관한 프로젝트를 거부한다.
    :return: 확인한 역할(키 요청이면 api_key_id가 있다).
    :raises HTTPException: 문서 기능 꺼짐(404), 키 오류(401 API_KEY_INVALID),
        다른 프로젝트·삭제(404), 역할 부족(403), 보관한 프로젝트에 쓰기(409),
        세션 없음(401)·CSRF 불일치(403).
    """

    header = request.headers.get("authorization", "")
    if not header.startswith(BEARER_PREFIX):
        auth = await current_user(request, session, settings)
        return await check_project_access(session, settings, auth, project_id, minimum, writable)

    if not settings.documents_enabled:
        raise HTTPException(404, detail={"code": "DOCUMENTS_DISABLED"})

    key = await verify_api_key(session, header[len(BEARER_PREFIX) :].strip())
    if key is None:
        raise HTTPException(401, detail={"code": "API_KEY_INVALID"})

    if key.project_id != project_id:
        raise HTTPException(404, detail={"code": "PROJECT_NOT_FOUND"})

    if not role_allows(key.role, minimum):
        raise HTTPException(403, detail={"code": "PROJECT_ROLE_REQUIRED"})

    archived = await project_is_archived(session, project_id)
    if writable and archived:
        raise HTTPException(409, detail={"code": "PROJECT_ARCHIVED"})

    return ProjectAccess(
        project_id=project_id,
        user_id=key.created_by,
        role=key.role,
        archived=archived,
        api_key_id=key.key_id,
    )


async def project_viewer_or_key(
    project_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    문서 조회·검색·연관 키워드(viewer 이상)를 세션 또는 API 키로 허용한다.

    :param project_id: 경로의 프로젝트.
    :param request: 헤더·쿠키를 읽을 요청.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await key_or_session_access(request, session, settings, project_id, "viewer", False)


async def project_viewer_writable_or_key(
    project_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    답변(viewer 이상, 보관 중 불가)을 세션 또는 API 키로 허용한다.

    :param project_id: 경로의 프로젝트.
    :param request: 헤더·쿠키를 읽을 요청.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await key_or_session_access(request, session, settings, project_id, "viewer", True)


async def project_member_writable_or_key(
    project_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    업로드(member 이상, 보관 중 불가)를 세션 또는 API 키로 허용한다.

    :param project_id: 경로의 프로젝트.
    :param request: 헤더·쿠키를 읽을 요청.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 확인한 역할.
    """

    return await key_or_session_access(request, session, settings, project_id, "member", True)


async def mcp_key_access(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProjectAccess:
    """
    MCP 요청을 프로젝트 API 키(Bearer)로만 인증한다. 키가 속한 프로젝트에서 조회 권한으로 동작한다.

    MCP는 읽기 도구만 주므로 키의 역할(조회자 이상)과 보관 여부와 상관없이 허용한다.

    :param request: 인증 헤더를 읽을 요청.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 키의 프로젝트·발급자·역할.
    :raises HTTPException: 문서 기능 꺼짐(404 DOCUMENTS_DISABLED), 키 없음(401 API_KEY_REQUIRED)·
        잘못된 키(401 API_KEY_INVALID). 401에는 `WWW-Authenticate: Bearer`를 붙인다.
    """

    if not settings.documents_enabled:
        raise HTTPException(404, detail={"code": "DOCUMENTS_DISABLED"})

    header = request.headers.get("authorization", "")
    challenge = {"WWW-Authenticate": "Bearer"}

    if not header.startswith(BEARER_PREFIX):
        raise HTTPException(401, detail={"code": "API_KEY_REQUIRED"}, headers=challenge)

    key = await verify_api_key(session, header[len(BEARER_PREFIX) :].strip())
    if key is None:
        raise HTTPException(401, detail={"code": "API_KEY_INVALID"}, headers=challenge)

    archived = await project_is_archived(session, key.project_id)

    return ProjectAccess(
        project_id=key.project_id,
        user_id=key.created_by,
        role=key.role,
        archived=archived,
        api_key_id=key.key_id,
    )


ProjectViewer = Annotated[ProjectAccess, Depends(project_viewer)]
ProjectViewerOrKey = Annotated[ProjectAccess, Depends(project_viewer_or_key)]
ProjectViewerWritableOrKey = Annotated[ProjectAccess, Depends(project_viewer_writable_or_key)]
ProjectMemberWritableOrKey = Annotated[ProjectAccess, Depends(project_member_writable_or_key)]
ProjectViewerWritable = Annotated[ProjectAccess, Depends(project_viewer_writable)]
ProjectMemberWritable = Annotated[ProjectAccess, Depends(project_member_writable)]
ProjectAdminWritable = Annotated[ProjectAccess, Depends(project_admin_writable)]
ProjectMemberAccess = Annotated[ProjectAccess, Depends(project_member)]
ProjectAdmin = Annotated[ProjectAccess, Depends(project_admin)]
McpKeyAccess = Annotated[ProjectAccess, Depends(mcp_key_access)]
