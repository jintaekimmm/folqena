"""
문서 하나를 검색 인덱스 세대 하나에 색인하는 작업의 상태·lease·시도·결과를 저장한다.

파싱 결과를 게시할 때 API와 같은 트랜잭션에서 작업을 만들거나 다시 대기시키고, worker가 처리한다.
(문서, 세대)마다 한 행이며, 같은 문서를 다시 파싱하면 같은 행이 새 결과 위치로 다시 대기한다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base

SEARCH_INDEX_MAX_ATTEMPTS = 3


class SearchIndexJob(Base):
    """
    색인 작업 하나의 대상 결과 위치·상태·claim token·lease·시도 수·chunk 수를 보관한다.
    """

    __tablename__ = "search_index_jobs"
    __table_args__ = (
        Index("ix_search_index_jobs_status", "status", "next_attempt_at"),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="search_index_jobs_status_check",
        ),
        CheckConstraint(
            f"attempts >= 0 AND attempts <= {SEARCH_INDEX_MAX_ATTEMPTS}",
            name="search_index_jobs_attempts_check",
        ),
    )

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    generation: Mapped[int] = mapped_column(Integer, primary_key=True)
    result_key: Mapped[str] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claim_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
