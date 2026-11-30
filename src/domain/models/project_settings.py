"""
시스템 관리자가 등록한 답변 모델 목록(카탈로그)과 프로젝트별 답변 모델·답변 방식 선택을 저장한다.

카탈로그 모델은 Gateway에 `gateway_name`(catalog-…)으로 등록돼 있다. 접속 키 값은 저장하지 않고
유무만 남긴다. 프로젝트 선택이 비어 있으면 시스템 기본(answer_model_settings·env)을 쓴다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class CatalogModel(Base):
    """
    프로젝트가 고를 수 있는 답변 모델 한 개다.
    """

    __tablename__ = "model_catalog"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100))
    gateway_name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(16))
    endpoint: Mapped[str] = mapped_column(String(512))
    model: Mapped[str] = mapped_column(String(128))
    has_api_key: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectSetting(Base):
    """
    프로젝트의 답변 모델(카탈로그 항목)과 답변 방식 선택이다. 비어 있으면 시스템 기본을 쓴다.
    """

    __tablename__ = "project_settings"
    __table_args__ = (
        CheckConstraint(
            "answer_mode IS NULL OR answer_mode IN ('rag','agentic')",
            name="project_settings_answer_mode",
        ),
    )

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    catalog_model_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("model_catalog.id", ondelete="SET NULL")
    )
    answer_mode: Mapped[str | None] = mapped_column(String(16))
    # 동의어 묶음 목록(예: [["월급", "급여", "임금"]]). 검색할 때 키워드 검색에만 덧붙인다.
    synonyms: Mapped[list[list[str]]] = mapped_column(JSONB, default=list, server_default="[]")
    # 답변·채팅 검색 전에 모델로 비슷한 검색어를 만들어 덧붙일지 여부.
    query_expansion: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
