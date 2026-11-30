"""
사용자 계정·프로젝트·프로젝트 구성원(역할)·즐겨찾기·로그인 세션·감사 기록을 저장한다.

비밀번호는 scrypt 해시만, 세션 토큰은 SHA-256 해시만 저장한다. 감사 기록 detail에는 비밀번호·
토큰·접속 키를 넣지 않는다.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class User(Base):
    """
    로그인 계정 한 개다. login은 소문자로 저장한다.
    """

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("failed_logins >= 0", name="users_failed_logins_check"),
        CheckConstraint("login = lower(login)", name="users_login_lowercase"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(256))
    is_active: Mapped[bool] = mapped_column(Boolean)
    is_system_admin: Mapped[bool] = mapped_column(Boolean)
    failed_logins: Mapped[int] = mapped_column(Integer)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Project(Base):
    """
    문서·검색·채팅·사용량을 묶는 단위다.
    """

    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint(
            "purged_at IS NULL OR deleted_at IS NOT NULL",
            name="projects_purged_after_deleted_check",
        ),
        Index(
            "ix_projects_pending_purge",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL AND purged_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(300), server_default="")
    icon: Mapped[str] = mapped_column(String(32), server_default="folder")
    color: Mapped[str] = mapped_column(String(16), server_default="indigo")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # 보관 시각. 보관한 프로젝트는 열람만 되고 내용을 바꾸는 요청은 409(PROJECT_ARCHIVED)다.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 삭제 시각. 삭제한 프로젝트는 모든 경로에서 404다.
    # worker가 유예 시간 뒤 파일·색인·문서를 지운다.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # worker가 정리를 끝낸 시각. 행은 사용량 기록 연결을 위해 남긴다.
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectMember(Base):
    """
    사용자의 프로젝트 역할(admin·member·viewer)이다.
    """

    __tablename__ = "project_members"
    __table_args__ = (
        CheckConstraint("role IN ('admin','member','viewer')", name="project_members_role_check"),
        Index("ix_project_members_user", "user_id"),
    )

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectPin(Base):
    """
    사용자가 즐겨찾기로 고정한 프로젝트다. 화면의 사이드바 즐겨찾기와 목록 정렬에 쓴다.

    구성원이 아닌 시스템 관리자도 고정할 수 있도록 구성원 행과 따로 둔다.
    """

    __tablename__ = "project_pins"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UserSession(Base):
    """
    로그인 세션 한 개다. 쿠키 토큰은 SHA-256 해시로만 찾는다.

    csrf_token은 쿠키와 함께 있어야 의미가 있는 값이라 원문을 저장하고, 화면이 다시 읽을 수 있다.
    """

    __tablename__ = "user_sessions"
    __table_args__ = (Index("ix_user_sessions_user", "user_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    """
    계정·프로젝트·구성원·설정 변경과 로그인 결과 한 건이다.
    """

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_created", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_user_id: Mapped[UUID | None]
    action: Mapped[str] = mapped_column(String(64))
    project_id: Mapped[UUID | None]
    target_user_id: Mapped[UUID | None]
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectApiKey(Base):
    """
    프로젝트 하나에 묶인 기계 접근용 API 키다. 원문은 저장하지 않고 SHA-256 해시만 둔다.

    역할은 viewer 또는 member다. 폐기(revoked_at)하거나 만료(expires_at)되면 쓸 수 없다.
    """

    __tablename__ = "project_api_keys"
    __table_args__ = (
        CheckConstraint("role IN ('viewer','member')", name="project_api_keys_role_check"),
        Index("ix_project_api_keys_project", "project_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    # 화면에서 키를 구분하는 앞부분(예: fq_AbC123x). 인증에는 쓰지 않는다.
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
