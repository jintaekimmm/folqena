"""
API 실행(검색·답변·연관 키워드 등) 한 건과 그 안의 모델 호출 시도의 사용량을 저장한다.

질의·본문·답변 원문은 저장하지 않는다. 토큰·비용을 관측하지 못하면 NULL이며 0과 구분한다.
임베딩처럼 Gateway를 거치지 않는 처리는 실행(소요 시간)으로만 남는다.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class UsageRun(Base):
    """
    API 요청 한 건의 프로젝트·사용자·종류·결과·소요 시간이다. ID는 요청 ID와 같다.
    """

    __tablename__ = "usage_runs"
    __table_args__ = (
        Index("ix_usage_runs_project_started", "project_id", "started_at"),
        CheckConstraint(
            "kind IN ('search','answer','keywords','keyword_suggestions','chat')",
            name="usage_runs_kind_check",
        ),
        CheckConstraint("status IN ('succeeded','failed')", name="usage_runs_status_check"),
        CheckConstraint("elapsed_ms >= 0", name="usage_runs_elapsed_check"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    # 요청한 로그인 사용자. 사용자가 지워지면 비운다(기록은 남긴다).
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    elapsed_ms: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UsageModelCall(Base):
    """
    실행 안에서 Gateway로 모델을 부른 시도 하나의 모델·Gateway 호출 ID·토큰·비용·지연·결과다.
    """

    __tablename__ = "usage_model_calls"
    __table_args__ = (Index("ix_usage_model_calls_run", "run_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("usage_runs.id", ondelete="CASCADE"))
    attempt: Mapped[int] = mapped_column(Integer)
    model: Mapped[str] = mapped_column(String(128))
    gateway_call_id: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    latency_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
