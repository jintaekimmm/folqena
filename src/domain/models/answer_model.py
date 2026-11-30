"""
웹에서 고른 답변 모델·답변 방식 설정(한 행)과 변경 이력을 저장한다.

행이 없거나 source가 default이면 Gateway env의 기본 모델(`local-chat`)을 쓴다. custom이면 Gateway에
등록한 사용자 지정 모델(`custom-chat`)을 쓴다. 접속 키 값은 저장하지 않고 유무만 남긴다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class AnswerModelSetting(Base):
    """
    현재 답변 모델 선택이다. id는 항상 1이다.
    """

    __tablename__ = "answer_model_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="answer_model_settings_singleton"),
        CheckConstraint("source IN ('default','custom')", name="answer_model_settings_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str | None] = mapped_column(String(32))
    scope: Mapped[str | None] = mapped_column(String(16))
    endpoint: Mapped[str | None] = mapped_column(String(512))
    model: Mapped[str | None] = mapped_column(String(128))
    has_api_key: Mapped[bool] = mapped_column(Boolean)
    # 답변 방식(rag·agentic). 비어 있으면 env 기본(ANSWER_MODE).
    answer_mode: Mapped[str | None] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AnswerModelChange(Base):
    """
    답변 모델 선택을 바꾼 기록 한 건이다(접속 키 값 없음).
    """

    __tablename__ = "answer_model_changes"
    __table_args__ = (Index("ix_answer_model_changes_changed", "changed_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str | None] = mapped_column(String(32))
    scope: Mapped[str | None] = mapped_column(String(16))
    endpoint: Mapped[str | None] = mapped_column(String(512))
    model: Mapped[str | None] = mapped_column(String(128))
    has_api_key: Mapped[bool] = mapped_column(Boolean)
    answer_mode: Mapped[str | None] = mapped_column(String(16))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
