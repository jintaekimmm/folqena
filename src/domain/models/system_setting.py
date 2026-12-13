"""
관리 화면에서 바꾸는 시스템 설정(한 행)을 저장한다.

값의 뜻·허용 범위·기본값과 읽는 함수는 domain.common.system_settings에 있다. 범위 CHECK 제약은
첫 migration(0001_initial)이 만들고 기본값 행도 그 migration이 넣는다.
쪽당 추가 분석 시간 열은 0002_parse_timeout_per_page가 더한다.
updated_at은 관리자가 한 번이라도 바꾸면 채워진다(바꾼 적 없으면 NULL).
"""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base

# 설정 행은 하나뿐이고 id는 항상 이 값이다.
SYSTEM_SETTING_ID = 1


class SystemSetting(Base):
    """
    시스템 전체 설정이다. id는 항상 1이다.
    """

    __tablename__ = "system_settings"
    __table_args__ = (CheckConstraint("id = 1", name="system_settings_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_parse_timeout_seconds: Mapped[int] = mapped_column(Integer)
    document_parse_timeout_per_page_seconds: Mapped[int] = mapped_column(Integer)
    document_auto_retry: Mapped[bool] = mapped_column(Boolean)
    document_max_upload_bytes: Mapped[int] = mapped_column(Integer)
    document_pdf_max_pages: Mapped[int] = mapped_column(Integer)
    document_pptx_max_slides: Mapped[int] = mapped_column(Integer)
    document_office_max_images: Mapped[int] = mapped_column(Integer)
    usage_retention_days: Mapped[int] = mapped_column(Integer)
    login_max_failures: Mapped[int] = mapped_column(Integer)
    login_lock_minutes: Mapped[int] = mapped_column(Integer)
    session_idle_hours: Mapped[int] = mapped_column(Integer)
    session_max_days: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
