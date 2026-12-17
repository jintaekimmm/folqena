"""
시스템 관리자가 등록한 답변 모델 목록(카탈로그)이다. HTTP 서버가 기록하고 검사 코드가 읽는다.

카탈로그 모델은 Gateway에 `gateway_name`(catalog-…)으로 등록돼 있다. 접속 키 값은 저장하지 않고
유무만 남긴다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, String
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
