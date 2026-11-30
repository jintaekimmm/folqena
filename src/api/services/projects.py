"""
프로젝트 조회·생성·정보 변경(이름·설명·아이콘·색)·즐겨찾기와 구성원(역할) 추가·변경·제거,
사용자의 프로젝트 역할 계산을 처리한다.

시스템 관리자는 구성원이 아니어도 모든 프로젝트에서 admin 역할을 가진다. 프로젝트에는 admin
구성원이 최소 한 명 남아야 한다. 변경은 감사 기록과 함께 commit한다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Select, exists, func, select, update
from sqlalchemy import delete as sql_delete
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.accounts import AccountError, add_audit, normalize_login
from api.services.documents import UNFINISHED_STATUSES
from domain.models import (
    Conversation,
    Document,
    Project,
    ProjectApiKey,
    ProjectMember,
    ProjectPin,
    User,
)

ProjectRole = Literal["admin", "member", "viewer"]
ROLE_RANK: dict[str, int] = {"viewer": 1, "member": 2, "admin": 3}

# 화면이 그릴 수 있는 아이콘·색 이름이다.
# 화면(frontend/src/components/ProjectIcon.tsx)과 같은 목록이다.
ProjectIconName = Literal[
    "folder",
    "book",
    "briefcase",
    "building",
    "scale",
    "chart",
    "shield",
    "flask",
    "cube",
    "people",
    "globe",
    "megaphone",
]
ProjectColor = Literal["slate", "blue", "indigo", "violet", "rose", "orange", "emerald", "teal"]
DEFAULT_PROJECT_ICON: ProjectIconName = "folder"
DEFAULT_PROJECT_COLOR: ProjectColor = "indigo"


@dataclass(frozen=True)
class ProjectAppearance:
    """
    프로젝트를 만들거나 바꿀 때 받는 이름·설명·아이콘·색이다. 값 검증은 API 입력 모델이 한다.
    """

    name: str
    description: str
    icon: ProjectIconName
    color: ProjectColor


@dataclass(frozen=True)
class ProjectWithRole:
    """
    사용자가 볼 수 있는 프로젝트와 그 사용자의 역할, 즐겨찾기 여부, 문서·구성원 수다.

    문서 수는 지우지 않은 문서만 센다(처리 상태와 무관).
    """

    project: Project
    role: ProjectRole
    pinned: bool
    document_count: int
    member_count: int


@dataclass(frozen=True)
class MemberRow:
    """
    프로젝트 구성원 한 명의 계정 정보와 역할이다.
    """

    user: User
    role: ProjectRole


def as_role(value: str) -> ProjectRole:
    """
    DB에 저장된 역할 문자열을 역할 형식으로 읽는다(CHECK 제약으로 세 값만 있다).

    :param value: 저장된 역할.
    :return: admin·member·viewer.
    :raises ValueError: 정의 밖 값인 경우.
    """

    if value == "admin":
        return "admin"

    if value == "member":
        return "member"

    if value == "viewer":
        return "viewer"

    raise ValueError("UNKNOWN_PROJECT_ROLE")


def role_allows(role: ProjectRole, minimum: ProjectRole) -> bool:
    """
    역할이 필요한 최소 역할 이상인지 판단한다(viewer < member < admin).

    :param role: 사용자의 역할.
    :param minimum: 필요한 최소 역할.
    :return: 허용이면 참.
    """

    return ROLE_RANK[role] >= ROLE_RANK[minimum]


async def project_role(
    session: AsyncSession, user_id: UUID, is_system_admin: bool, project_id: UUID
) -> ProjectRole | None:
    """
    사용자의 프로젝트 역할을 구한다. 프로젝트가 없거나 삭제됐거나 구성원이 아니면 None이다.

    :param session: 요청별 DB 세션.
    :param user_id: 로그인 사용자.
    :param is_system_admin: 시스템 관리자 여부(모든 프로젝트에서 admin).
    :param project_id: 대상 프로젝트.
    :return: 역할 또는 None.
    """

    exists = await session.scalar(
        select(Project.id).where(Project.id == project_id, Project.deleted_at.is_(None))
    )
    if exists is None:
        return None

    if is_system_admin:
        return "admin"

    role = await session.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user_id
        )
    )
    if role is None:
        return None

    return as_role(role)


def project_summary_query(user_id: UUID) -> Select[Project, bool, int, int]:
    """
    삭제하지 않은 프로젝트와 사용자의 즐겨찾기 여부, 지우지 않은 문서 수, 구성원 수를 함께 읽는
    조회를 만든다. 보관한 프로젝트도 포함한다(화면이 거른다).

    :param user_id: 즐겨찾기 여부를 볼 사용자.
    :return: 이름·ID 순으로 정렬한 조회(호출자가 조건을 더한다).
    """

    pinned = exists().where(ProjectPin.project_id == Project.id, ProjectPin.user_id == user_id)
    document_count = (
        select(func.count())
        .select_from(Document)
        .where(Document.project_id == Project.id, Document.deleted_at.is_(None))
        .scalar_subquery()
    )
    member_count = (
        select(func.count())
        .select_from(ProjectMember)
        .where(ProjectMember.project_id == Project.id)
        .scalar_subquery()
    )

    return (
        select(Project, pinned, document_count, member_count)
        .where(Project.deleted_at.is_(None))
        .order_by(Project.name, Project.id)
    )


async def list_projects(
    session: AsyncSession, user_id: UUID, is_system_admin: bool
) -> list[ProjectWithRole]:
    """
    사용자가 볼 수 있는 프로젝트를 이름순으로 돌려준다. 시스템 관리자는 전체를 admin으로 본다.

    :param session: 요청별 DB 세션.
    :param user_id: 로그인 사용자.
    :param is_system_admin: 시스템 관리자 여부.
    :return: 프로젝트와 역할·즐겨찾기·문서 수·구성원 수 목록.
    """

    query = project_summary_query(user_id)

    if is_system_admin:
        rows = await session.execute(query)
        return [
            ProjectWithRole(
                project=project,
                role="admin",
                pinned=pinned,
                document_count=documents,
                member_count=members,
            )
            for project, pinned, documents, members in rows.tuples()
        ]

    my_role = (
        select(ProjectMember.role)
        .where(ProjectMember.project_id == Project.id, ProjectMember.user_id == user_id)
        .scalar_subquery()
    )
    member_rows = await session.execute(query.add_columns(my_role).where(my_role.is_not(None)))

    return [
        ProjectWithRole(
            project=project,
            role=as_role(role),
            pinned=pinned,
            document_count=documents,
            member_count=members,
        )
        for project, pinned, documents, members, role in member_rows.tuples()
    ]


async def project_summary(
    session: AsyncSession, user_id: UUID, project_id: UUID, role: ProjectRole
) -> ProjectWithRole:
    """
    권한을 확인한 프로젝트 한 개를 즐겨찾기 여부·문서 수·구성원 수와 함께 읽는다.

    :param session: 요청별 DB 세션.
    :param user_id: 로그인 사용자.
    :param project_id: 대상 프로젝트(권한 확인 완료).
    :param role: 이미 계산한 사용자의 역할.
    :return: 프로젝트 요약.
    """

    row = await session.execute(project_summary_query(user_id).where(Project.id == project_id))
    project, pinned, documents, members = row.tuples().one()

    return ProjectWithRole(
        project=project,
        role=role,
        pinned=pinned,
        document_count=documents,
        member_count=members,
    )


async def set_project_pin(
    session: AsyncSession, user_id: UUID, project_id: UUID, pinned: bool
) -> None:
    """
    사용자의 프로젝트 즐겨찾기를 켜거나 끄고 commit한다. 이미 같은 상태면 바꾸지 않는다.

    :param session: 요청별 DB 세션.
    :param user_id: 로그인 사용자.
    :param project_id: 대상 프로젝트(권한 확인 완료).
    :param pinned: 참이면 고정, 거짓이면 해제.
    :return: 없음.
    """

    existing = await session.get(ProjectPin, (user_id, project_id))

    if pinned and existing is None:
        session.add(
            ProjectPin(user_id=user_id, project_id=project_id, created_at=datetime.now(UTC))
        )

    if not pinned and existing is not None:
        await session.delete(existing)

    await session.commit()


async def create_project(
    session: AsyncSession, appearance: ProjectAppearance, actor_user_id: UUID
) -> Project:
    """
    프로젝트를 만들고 만든 사용자를 admin 구성원으로 더한 뒤 commit한다.

    :param session: 요청별 DB 세션.
    :param appearance: 이름·설명·아이콘·색(이름·설명은 앞뒤 공백 제거).
    :param actor_user_id: 만든 사용자.
    :return: 만든 프로젝트.
    """

    now = datetime.now(UTC)
    project = Project(
        id=uuid4(),
        name=appearance.name.strip(),
        description=appearance.description.strip(),
        icon=appearance.icon,
        color=appearance.color,
        created_at=now,
        updated_at=now,
    )
    session.add(project)
    await session.flush()
    session.add(
        ProjectMember(project_id=project.id, user_id=actor_user_id, role="admin", created_at=now)
    )
    add_audit(
        session,
        actor_user_id,
        "project.created",
        project_id=project.id,
        detail={"name": project.name},
    )
    await session.commit()

    return project


async def update_project(
    session: AsyncSession, project_id: UUID, appearance: ProjectAppearance, actor_user_id: UUID
) -> Project:
    """
    프로젝트 이름·설명·아이콘·색을 바꾸고 commit한다.

    감사 기록에는 바뀐 항목 이름과 새 이름을 남긴다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트(권한 확인 완료).
    :param appearance: 새 이름·설명·아이콘·색.
    :param actor_user_id: 바꾼 사용자.
    :return: 바뀐 프로젝트.
    """

    project = await session.get_one(Project, project_id)
    new_values = {
        "name": appearance.name.strip(),
        "description": appearance.description.strip(),
        "icon": appearance.icon,
        "color": appearance.color,
    }
    changed_fields = [
        field for field, value in new_values.items() if getattr(project, field) != value
    ]

    project.name = new_values["name"]
    project.description = new_values["description"]
    project.icon = new_values["icon"]
    project.color = new_values["color"]
    project.updated_at = datetime.now(UTC)

    add_audit(
        session,
        actor_user_id,
        "project.updated",
        project_id=project_id,
        detail={"name": project.name, "fields": changed_fields},
    )
    await session.commit()

    return project


async def list_members(session: AsyncSession, project_id: UUID) -> list[MemberRow]:
    """
    프로젝트 구성원을 역할·로그인 ID 순으로 돌려준다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :return: 구성원 목록.
    """

    rows = await session.execute(
        select(User, ProjectMember.role)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project_id)
        .order_by(User.login)
    )
    return [MemberRow(user=user, role=as_role(role)) for user, role in rows.tuples()]


async def admin_member_count(session: AsyncSession, project_id: UUID) -> int:
    """
    프로젝트의 admin 구성원 수를 센다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :return: admin 구성원 수.
    """

    count = await session.scalar(
        select(func.count())
        .select_from(ProjectMember)
        .where(ProjectMember.project_id == project_id, ProjectMember.role == "admin")
    )
    return count or 0


async def add_member(
    session: AsyncSession,
    project_id: UUID,
    raw_login: str,
    role: ProjectRole,
    actor_user_id: UUID,
) -> MemberRow:
    """
    로그인 ID로 찾은 활성 사용자를 구성원으로 더하고 commit한다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param raw_login: 더할 사용자의 로그인 ID.
    :param role: 줄 역할.
    :param actor_user_id: 더한 사용자.
    :return: 더한 구성원.
    :raises AccountError: 사용자가 없거나 비활성(USER_NOT_FOUND), 이미 구성원(ALREADY_MEMBER).
    """

    login = normalize_login(raw_login)
    user = await session.scalar(select(User).where(User.login == login))

    if user is None or not user.is_active:
        raise AccountError("USER_NOT_FOUND")

    existing = await session.get(ProjectMember, (project_id, user.id))
    if existing is not None:
        raise AccountError("ALREADY_MEMBER")

    session.add(
        ProjectMember(
            project_id=project_id, user_id=user.id, role=role, created_at=datetime.now(UTC)
        )
    )
    add_audit(
        session,
        actor_user_id,
        "member.added",
        project_id=project_id,
        target_user_id=user.id,
        detail={"role": role},
    )
    await session.commit()

    return MemberRow(user=user, role=role)


async def change_member_role(
    session: AsyncSession,
    project_id: UUID,
    user_id: UUID,
    role: ProjectRole,
    actor_user_id: UUID,
) -> MemberRow:
    """
    구성원의 역할을 바꾸고 commit한다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param user_id: 대상 사용자.
    :param role: 새 역할.
    :param actor_user_id: 바꾼 사용자.
    :return: 바뀐 구성원.
    :raises AccountError: 구성원이 아님(MEMBER_NOT_FOUND), 마지막 admin을 낮춤(LAST_PROJECT_ADMIN).
    """

    member = await session.get(ProjectMember, (project_id, user_id))
    if member is None:
        raise AccountError("MEMBER_NOT_FOUND")

    if member.role == "admin" and role != "admin":
        if await admin_member_count(session, project_id) <= 1:
            raise AccountError("LAST_PROJECT_ADMIN")

    member.role = role
    add_audit(
        session,
        actor_user_id,
        "member.role_changed",
        project_id=project_id,
        target_user_id=user_id,
        detail={"role": role},
    )
    await session.commit()
    user = await session.get_one(User, user_id)

    return MemberRow(user=user, role=role)


async def remove_member(
    session: AsyncSession, project_id: UUID, user_id: UUID, actor_user_id: UUID
) -> None:
    """
    구성원을 빼고 commit한다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param user_id: 뺄 사용자.
    :param actor_user_id: 뺀 사용자.
    :return: 없음.
    :raises AccountError: 구성원이 아님(MEMBER_NOT_FOUND), 마지막 admin(LAST_PROJECT_ADMIN).
    """

    member = await session.get(ProjectMember, (project_id, user_id))
    if member is None:
        raise AccountError("MEMBER_NOT_FOUND")

    if member.role == "admin" and await admin_member_count(session, project_id) <= 1:
        raise AccountError("LAST_PROJECT_ADMIN")

    await session.delete(member)
    add_audit(
        session, actor_user_id, "member.removed", project_id=project_id, target_user_id=user_id
    )
    await session.commit()


class ProjectLifecycleError(Exception):
    """
    보관·삭제 요청을 고정 코드와 HTTP 상태로 거부한다.
    """

    def __init__(self, code: str, status: int) -> None:
        """
        오류 코드와 HTTP 상태를 담는다.

        :param code: 고정 오류 코드.
        :param status: 응답 HTTP 상태.
        :return: 없음.
        """

        super().__init__(code)
        self.code = code
        self.status = status


async def project_is_archived(session: AsyncSession, project_id: UUID) -> bool:
    """
    프로젝트가 보관 상태인지 읽는다.

    :param session: 요청별 DB 세션.
    :param project_id: 확인한 프로젝트.
    :return: 보관 시각이 있으면 True.
    """

    archived_at = await session.scalar(select(Project.archived_at).where(Project.id == project_id))
    return archived_at is not None


async def set_archived(
    session: AsyncSession, project_id: UUID, actor_user_id: UUID, archived: bool
) -> Project:
    """
    프로젝트를 보관하거나 보관을 푼다.

    이미 그 상태면 바꾸지 않고 그대로 돌려준다. 바꿨으면 감사 기록을 남기고 commit한다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트(삭제되지 않은 것).
    :param actor_user_id: 변경한 사용자.
    :param archived: True면 보관, False면 보관 해제.
    :return: 바뀐 프로젝트.
    :raises ProjectLifecycleError: 프로젝트가 없거나 삭제된 경우(404 PROJECT_NOT_FOUND).
    """

    project = await session.scalar(
        select(Project)
        .where(Project.id == project_id, Project.deleted_at.is_(None))
        .with_for_update()
    )
    if project is None:
        raise ProjectLifecycleError("PROJECT_NOT_FOUND", 404)

    if (project.archived_at is not None) == archived:
        return project

    now = datetime.now(UTC)
    project.archived_at = now if archived else None
    project.updated_at = now
    add_audit(
        session,
        actor_user_id,
        "project.archived" if archived else "project.unarchived",
        project_id=project_id,
    )
    await session.commit()

    return project


async def delete_project(
    session: AsyncSession, project_id: UUID, actor_user_id: UUID, confirm_name: str
) -> None:
    """
    프로젝트를 삭제한다. 확인 이름이 프로젝트 이름과 정확히 같아야 한다.

    한 트랜잭션에서 다음을 한다.
    - 프로젝트에 삭제 시각을 기록한다(이후 모든 경로에서 404).
    - 끝나지 않은 파싱은 cancelled로 바꿔 늦은 결과 게시를 막는다.
    - 지우지 않은 문서에 삭제 시각과 검색 데이터 삭제 표시를 한다.
    - 대화·구성원·즐겨찾기 행을 지우고 API 키를 폐기한다(설정은 프로젝트 행과 함께 남는다).
    - 감사 기록을 남긴다.

    원본·결과 파일·색인·문서 행은 worker가 유예 시간 뒤 지운다(worker.project_purge).
    사용량 기록은 남긴다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param actor_user_id: 삭제한 사용자.
    :param confirm_name: 사용자가 다시 입력한 프로젝트 이름.
    :return: 없음.
    :raises ProjectLifecycleError: 프로젝트가 없거나 이미 삭제된 경우(404 PROJECT_NOT_FOUND),
        이름이 다른 경우(422 PROJECT_NAME_MISMATCH).
    """

    project = await session.scalar(
        select(Project)
        .where(Project.id == project_id, Project.deleted_at.is_(None))
        .with_for_update()
    )
    if project is None:
        raise ProjectLifecycleError("PROJECT_NOT_FOUND", 404)

    if confirm_name != project.name:
        raise ProjectLifecycleError("PROJECT_NAME_MISMATCH", 422)

    now = datetime.now(UTC)
    project.deleted_at = now
    project.updated_at = now
    await session.execute(
        update(Document)
        .where(Document.project_id == project_id, Document.status.in_(UNFINISHED_STATUSES))
        .values(status="cancelled", claim_token=None, lease_until=None, updated_at=now)
    )
    await session.execute(
        update(Document)
        .where(Document.project_id == project_id, Document.deleted_at.is_(None))
        .values(deleted_at=now, search_data_removed=True, updated_at=now)
    )
    await session.execute(sql_delete(Conversation).where(Conversation.project_id == project_id))
    await session.execute(sql_delete(ProjectPin).where(ProjectPin.project_id == project_id))
    await session.execute(sql_delete(ProjectMember).where(ProjectMember.project_id == project_id))
    await session.execute(
        update(ProjectApiKey)
        .where(ProjectApiKey.project_id == project_id, ProjectApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    add_audit(
        session,
        actor_user_id,
        "project.deleted",
        project_id=project_id,
        detail={"name": project.name},
    )
    await session.commit()
