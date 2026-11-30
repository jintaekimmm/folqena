"""
worker가 주기적으로 갱신하는 생존 기록 표(worker_heartbeats). 준비 상태 검사가 마지막 시각을 본다.
"""

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class WorkerHeartbeat(Base):
    """
    worker 한 개의 마지막 생존 시각이다. worker_id는 호스트 이름이다.
    """

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
