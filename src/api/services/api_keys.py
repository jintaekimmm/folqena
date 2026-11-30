"""
프로젝트 API 키를 만들고, 목록을 읽고, 폐기하고, 요청의 키를 확인한다.

키 형식은 `fq_` + URL 안전 무작위 32바이트다. 원문은 만들 때 한 번만 돌려주고, DB에는 SHA-256 해시와
화면 표시용 앞부분만 저장한다. 키는 만든 프로젝트 하나에서만 쓸 수 있고 역할은 viewer·member다.
폐기·만료된 키, 삭제된 프로젝트의 키는 인증에 실패한다. 마지막 사용 시각은 1분에 한 번만 갱신한다.
생성·폐기는 감사 기록에 남긴다.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.accounts import add_audit
from domain.models import Project, ProjectApiKey

KEY_PREFIX = "fq_"
KEY_RANDOM_BYTES = 32
DISPLAY_PREFIX_LENGTH = 10
MAX_KEYS_PER_PROJECT = 50
LAST_USED_INTERVAL = timedelta(minutes=1)
ApiKeyRole = Literal["viewer", "member"]


class ApiKeyError(Exception):
    """
    키 관리 요청을 고정 코드와 HTTP 상태로 거부한다.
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


@dataclass(frozen=True)
class VerifiedKey:
    """
    확인한 키의 ID·프로젝트·역할과 키를 만든 사용자다.
    """

    key_id: UUID
    project_id: UUID
    role: ApiKeyRole
    created_by: UUID


def hash_key(raw_key: str) -> str:
    """
    키 원문을 저장·조회용 SHA-256 16진 문자열로 바꾼다.

    :param raw_key: 키 원문.
    :return: 64자 16진 해시.
    """

    return hashlib.sha256(raw_key.encode()).hexdigest()


def as_key_role(value: str) -> ApiKeyRole:
    """
    저장된 역할 값을 읽는다(CHECK 제약으로 두 값만 있다).

    :param value: 저장된 값.
    :return: viewer 또는 member.
    """

    if value == "member":
        return "member"

    return "viewer"


async def create_api_key(
    session: AsyncSession,
    project_id: UUID,
    actor_user_id: UUID,
    name: str,
    role: ApiKeyRole,
    expires_in_days: int | None,
) -> tuple[ProjectApiKey, str]:
    """
    새 키를 만들어 저장하고 원문과 함께 돌려준다. 감사 기록을 남기고 commit한다.

    :param session: 요청별 DB 세션.
    :param project_id: 키를 쓸 프로젝트.
    :param actor_user_id: 키를 만든 프로젝트 관리자.
    :param name: 구분용 이름.
    :param role: viewer 또는 member.
    :param expires_in_days: 만료까지 일수. None이면 만료 없음.
    :return: 저장한 키 행과 키 원문(이 응답에서만 돌려준다).
    :raises ApiKeyError: 폐기하지 않은 키가 이미 상한만큼 있는 경우(409 API_KEY_LIMIT).
    """

    active = await session.scalars(
        select(ProjectApiKey.id).where(
            ProjectApiKey.project_id == project_id, ProjectApiKey.revoked_at.is_(None)
        )
    )
    if len(active.all()) >= MAX_KEYS_PER_PROJECT:
        raise ApiKeyError("API_KEY_LIMIT", 409)

    raw_key = KEY_PREFIX + secrets.token_urlsafe(KEY_RANDOM_BYTES)
    now = datetime.now(UTC)
    key = ProjectApiKey(
        id=uuid4(),
        project_id=project_id,
        name=name,
        prefix=raw_key[:DISPLAY_PREFIX_LENGTH],
        key_hash=hash_key(raw_key),
        role=role,
        created_by=actor_user_id,
        created_at=now,
        expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
    )
    session.add(key)
    add_audit(
        session,
        actor_user_id,
        "project.api_key_created",
        project_id=project_id,
        detail={"key_id": str(key.id), "name": name, "role": role},
    )
    await session.commit()

    return key, raw_key


async def list_api_keys(session: AsyncSession, project_id: UUID) -> list[ProjectApiKey]:
    """
    프로젝트의 키를 최근 순으로 읽는다(폐기한 키 포함).

    :param session: 요청별 DB 세션.
    :param project_id: 프로젝트.
    :return: 키 행 목록.
    """

    rows = await session.scalars(
        select(ProjectApiKey)
        .where(ProjectApiKey.project_id == project_id)
        .order_by(ProjectApiKey.created_at.desc())
    )
    return list(rows.all())


async def revoke_api_key(
    session: AsyncSession, project_id: UUID, key_id: UUID, actor_user_id: UUID
) -> None:
    """
    키를 폐기한다. 이미 폐기했으면 그대로 둔다. 감사 기록을 남기고 commit한다.

    :param session: 요청별 DB 세션.
    :param project_id: 경로의 프로젝트.
    :param key_id: 폐기할 키.
    :param actor_user_id: 폐기한 프로젝트 관리자.
    :return: 없음.
    :raises ApiKeyError: 다른 프로젝트이거나 없는 키(404 API_KEY_NOT_FOUND).
    """

    key = await session.scalar(
        select(ProjectApiKey).where(
            ProjectApiKey.id == key_id, ProjectApiKey.project_id == project_id
        )
    )
    if key is None:
        raise ApiKeyError("API_KEY_NOT_FOUND", 404)

    if key.revoked_at is not None:
        return

    key.revoked_at = datetime.now(UTC)
    add_audit(
        session,
        actor_user_id,
        "project.api_key_revoked",
        project_id=project_id,
        detail={"key_id": str(key_id), "name": key.name},
    )
    await session.commit()


async def verify_api_key(session: AsyncSession, raw_key: str) -> VerifiedKey | None:
    """
    요청의 키 원문을 확인하고, 쓸 수 있으면 마지막 사용 시각을 갱신한다(1분에 한 번, commit).

    :param session: 요청별 DB 세션.
    :param raw_key: Authorization 헤더의 키 원문.
    :return: 확인한 키, 형식이 틀리거나 없거나 폐기·만료됐거나 프로젝트가 삭제됐으면 None.
    """

    if not raw_key.startswith(KEY_PREFIX) or len(raw_key) > 128:
        return None

    now = datetime.now(UTC)
    key = await session.scalar(
        select(ProjectApiKey)
        .join(Project, Project.id == ProjectApiKey.project_id)
        .where(
            ProjectApiKey.key_hash == hash_key(raw_key),
            ProjectApiKey.revoked_at.is_(None),
            or_(ProjectApiKey.expires_at.is_(None), ProjectApiKey.expires_at > now),
            Project.deleted_at.is_(None),
        )
    )

    if key is None:
        return None

    stale = key.last_used_at is None or key.last_used_at < now - LAST_USED_INTERVAL
    if stale:
        await session.execute(
            update(ProjectApiKey).where(ProjectApiKey.id == key.id).values(last_used_at=now)
        )
        await session.commit()

    return VerifiedKey(
        key_id=key.id,
        project_id=key.project_id,
        role=as_key_role(key.role),
        created_by=key.created_by,
    )
