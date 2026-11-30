"""
프로젝트 채팅의 대화(사용자별)와 질문·답변 기록을 저장한다.

대화는 만든 사용자만 본다. 답변 근거는 메시지마다 문서에서 다시 찾으며, 인용은 응답 형식 그대로
(문서 ID·파일 이름·위치) 저장한다. 출처 본문은 저장하지 않는다.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from domain.models.base import Base


class Conversation(Base):
    """
    한 사용자가 한 프로젝트에서 이어 가는 대화다.
    """

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_owner", "project_id", "user_id", "updated_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ConversationMessage(Base):
    """
    대화 안의 질문 한 개와 그 답변이다. position은 0부터 늘어난다.
    """

    __tablename__ = "conversation_messages"
    __table_args__ = (
        Index("ux_conversation_messages_position", "conversation_id", "position", unique=True),
        CheckConstraint(
            "status IN ('answered','insufficient_evidence','sources_only','conversation')",
            name="conversation_messages_status_check",
        ),
        CheckConstraint("mode IN ('rag','agentic')", name="conversation_messages_mode_check"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    position: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    # 이전 대화를 참고해 다시 쓴 검색용 질문. 첫 질문이거나 다시 쓰지 않았으면 None.
    search_question: Mapped[str | None] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(16))
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    source_count: Mapped[int] = mapped_column(Integer)
    searches: Mapped[list[str]] = mapped_column(JSONB)
    # 동의어 사전·검색어 확장으로 키워드 검색에 덧붙인 말.
    expanded_terms: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    usage_run_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
