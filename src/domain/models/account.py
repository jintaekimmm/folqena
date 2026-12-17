"""
사용자 계정·프로젝트·프로젝트 API 키를 저장한다. HTTP 서버만 쓰는 계정 표는 여기에 두지 않는다.

비밀번호는 scrypt 해시만, API 키는 SHA-256 해시만 저장한다.
"""

from datetime import datetime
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
