"""
문서 원본·프로젝트·멱등성 키와 단일 파싱 작업의 lease/시도/결과 위치를 저장한다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class Document(Base):
    """
    한 원본 업로드와 비동기 파싱 작업의 상태를 보관한다. 본문은 Garage에만 저장한다.
    """

    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_status", "status", "next_attempt_at"),
        Index("ix_documents_project_checksum", "project_id", "checksum"),
        UniqueConstraint("project_id", "idempotency_key", name="uq_documents_project_idempotency"),
        CheckConstraint(
            "status IN ('uploading','queued','running','succeeded',"
            "'needs_review','failed','cancelled')"
        ),
        CheckConstraint("attempts >= 0 AND attempts <= 3"),
        CheckConstraint(
            "(deleted_at IS NULL) = (search_data_removed IS NULL)",
            name="documents_deletion_check",
        ),
        CheckConstraint(
            "parse_pages_done IS NULL OR (parse_pages_total IS NOT NULL"
            " AND parse_pages_done BETWEEN 0 AND parse_pages_total)",
            name="documents_parse_progress_check",
        ),
        CheckConstraint("result_view_version >= 0", name="documents_result_view_version_check"),
        CheckConstraint("cardinality(tags) <= 10", name="documents_tags_check"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    job_id: Mapped[UUID] = mapped_column(unique=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    idempotency_key: Mapped[UUID]
    filename: Mapped[str] = mapped_column(String(255))
    checksum: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    object_key: Mapped[str] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claim_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    result_key: Mapped[str | None] = mapped_column(String(512))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # 삭제 시각. 값이 있으면 목록·조회·검색에서 빠진다. 원본과 파싱 결과는 Garage에 보존한다.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 삭제할 때 사용자가 고른 검색 데이터 처리. True면 chunk를 지우고, False면 삭제 표시만 한다.
    search_data_removed: Mapped[bool | None] = mapped_column(Boolean)
    # 분석 중인 PDF의 전체 쪽수와 글자 인식을 마친 쪽수. 모르는 형식·분석 전이면 NULL이다.
    parse_pages_done: Mapped[int | None] = mapped_column(Integer)
    parse_pages_total: Mapped[int | None] = mapped_column(Integer)
    # 결과 파일에 저장한 화면용 항목의 버전. NULL이면 아직 없고, 0이면 결과가 잘못되어 만들 수 없다.
    result_view_version: Mapped[int | None] = mapped_column(Integer)
    # 사용자가 붙인 태그. 검색 범위를 좁힐 때 쓴다.
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
