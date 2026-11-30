"""
v0.1의 PostgreSQL schema 전체를 만드는 첫 Alembic revision이다.

만드는 표(외래 키 순서):
- 계정·프로젝트: users, user_sessions, projects, project_members, project_pins, audit_events,
  project_api_keys
- 문서·색인·작업: worker_heartbeats, documents, search_index_jobs
- 사용량: usage_runs, usage_model_calls
- 답변 모델·설정: answer_model_settings, answer_model_changes, model_catalog, project_settings,
  system_settings(기본값 행 하나를 만든다)
- 채팅: conversations, conversation_messages

값 범위·상태 목록은 CHECK 제약으로 DB에서도 지킨다. downgrade는 모든 표를 지운다(데이터도 사라진다).
"""

from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

# 답변 방식 CHECK(답변 모델 설정·변경 이력·프로젝트 설정이 같은 목록을 쓴다).
ANSWER_MODE_CHECK = "answer_mode IS NULL OR answer_mode IN ('rag','agentic')"

# system_settings 정수 항목: (열 이름, 기본값, 최소, 최대, CHECK 이름).
# 범위는 domain.common.system_settings의 SettingRange와 같다.
SYSTEM_SETTING_COLUMNS = (
    ("document_max_upload_bytes", 5 * 1024 * 1024, 1024 * 1024, 10 * 1024 * 1024),
    ("document_pdf_max_pages", 50, 1, 300),
    ("document_pptx_max_slides", 300, 1, 1000),
    ("document_office_max_images", 64, 0, 512),
    ("usage_retention_days", 0, 0, 3650),
    ("login_max_failures", 5, 3, 20),
    ("login_lock_minutes", 15, 1, 1440),
    ("session_idle_hours", 8, 1, 24),
    ("session_max_days", 7, 1, 30),
)


def timestamp(name: str, nullable: bool = False, now: bool = False) -> sa.Column[datetime]:
    """
    시간대가 있는 시각 열을 만든다.

    :param name: 열 이름.
    :param nullable: NULL을 허용할지.
    :param now: 서버 기본값을 now()로 둘지.
    :return: 열 정의.
    """

    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if now else None,
    )


def create_account_tables() -> None:
    """
    사용자·세션·프로젝트·구성원·즐겨찾기·감사 기록·프로젝트 API 키 표를 만든다.

    :return: 없음.
    """

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("login", sa.String(64), nullable=False, unique=True),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_system_admin", sa.Boolean(), nullable=False),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        timestamp("locked_until", nullable=True),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.CheckConstraint("failed_logins >= 0", name="users_failed_logins_check"),
        sa.CheckConstraint("login = lower(login)", name="users_login_lowercase"),
    )

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("csrf_token", sa.String(64), nullable=False),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        timestamp("created_at"),
        timestamp("last_seen_at"),
        timestamp("expires_at"),
    )
    op.create_index("ix_user_sessions_user", "user_sessions", ["user_id"])

    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.Column("description", sa.String(300), nullable=False, server_default=""),
        sa.Column("icon", sa.String(32), nullable=False, server_default="folder"),
        sa.Column("color", sa.String(16), nullable=False, server_default="indigo"),
        timestamp("archived_at", nullable=True),
        timestamp("deleted_at", nullable=True),
        timestamp("purged_at", nullable=True),
        sa.CheckConstraint(
            "purged_at IS NULL OR deleted_at IS NOT NULL",
            name="projects_purged_after_deleted_check",
        ),
    )
    op.create_index(
        "ix_projects_pending_purge",
        "projects",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NOT NULL AND purged_at IS NULL"),
    )

    op.create_table(
        "project_members",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("role", sa.String(16), nullable=False),
        timestamp("created_at"),
        sa.CheckConstraint(
            "role IN ('admin','member','viewer')", name="project_members_role_check"
        ),
    )
    op.create_index("ix_project_members_user", "project_members", ["user_id"])

    op.create_table(
        "project_pins",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        timestamp("created_at"),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_user_id", sa.Uuid()),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("target_user_id", sa.Uuid()),
        sa.Column("detail", postgresql.JSONB(), nullable=False),
        timestamp("created_at"),
    )
    op.create_index("ix_audit_events_created", "audit_events", ["created_at"])

    op.create_table(
        "project_api_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        timestamp("created_at"),
        timestamp("expires_at", nullable=True),
        timestamp("last_used_at", nullable=True),
        timestamp("revoked_at", nullable=True),
        sa.CheckConstraint("role IN ('viewer','member')", name="project_api_keys_role_check"),
    )
    op.create_index("ix_project_api_keys_project", "project_api_keys", ["project_id", "created_at"])


def create_document_tables() -> None:
    """
    worker heartbeat·문서 처리 작업·검색 색인 작업 표를 만든다.

    :return: 없음.
    """

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(128), primary_key=True),
        timestamp("last_seen_at"),
    )
    op.create_index("ix_worker_heartbeats_last_seen_at", "worker_heartbeats", ["last_seen_at"])

    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("claim_token", sa.Uuid()),
        timestamp("lease_until", nullable=True),
        timestamp("next_attempt_at", now=True),
        sa.Column("result_key", sa.String(512)),
        sa.Column("error_code", sa.String(64)),
        timestamp("created_at", now=True),
        timestamp("updated_at", now=True),
        timestamp("deleted_at", nullable=True),
        sa.Column("search_data_removed", sa.Boolean()),
        sa.UniqueConstraint(
            "project_id", "idempotency_key", name="uq_documents_project_idempotency"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name="documents_project_fk"),
        sa.CheckConstraint(
            "status IN ('uploading','queued','running','succeeded','needs_review','failed',"
            "'cancelled')",
            name="documents_status_check",
        ),
        sa.CheckConstraint("attempts >= 0 AND attempts <= 3", name="documents_attempts_check"),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (search_data_removed IS NULL)",
            name="documents_deletion_check",
        ),
    )
    op.create_index("ix_documents_project_id", "documents", ["project_id"])
    op.create_index("ix_documents_status", "documents", ["status", "next_attempt_at"])
    op.create_index("ix_documents_project_checksum", "documents", ["project_id", "checksum"])

    op.create_table(
        "search_index_jobs",
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("generation", sa.Integer(), primary_key=True),
        sa.Column("result_key", sa.String(512), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("claim_token", sa.Uuid()),
        timestamp("lease_until", nullable=True),
        timestamp("next_attempt_at", now=True),
        sa.Column("chunk_count", sa.Integer()),
        sa.Column("error_code", sa.String(64)),
        timestamp("indexed_at", nullable=True),
        timestamp("created_at", now=True),
        timestamp("updated_at", now=True),
        sa.CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="search_index_jobs_status_check",
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND attempts <= 3", name="search_index_jobs_attempts_check"
        ),
    )
    op.create_index(
        "ix_search_index_jobs_status", "search_index_jobs", ["status", "next_attempt_at"]
    )


def create_usage_tables() -> None:
    """
    실행 기록과 실행별 모델 호출 기록 표를 만든다.

    :return: 없음.
    """

    op.create_table(
        "usage_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid()),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        timestamp("started_at"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name="usage_runs_project_fk"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="usage_runs_user_fk", ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "kind IN ('search','answer','keywords','keyword_suggestions','chat')",
            name="usage_runs_kind_check",
        ),
        sa.CheckConstraint("status IN ('succeeded','failed')", name="usage_runs_status_check"),
        sa.CheckConstraint("elapsed_ms >= 0", name="usage_runs_elapsed_check"),
    )
    op.create_index("ix_usage_runs_project_started", "usage_runs", ["project_id", "started_at"])

    op.create_table(
        "usage_model_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(),
            sa.ForeignKey("usage_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("gateway_call_id", sa.String(128)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("prompt_tokens", sa.Integer()),
        sa.Column("completion_tokens", sa.Integer()),
        sa.Column("cost_usd", sa.Numeric(18, 8)),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        timestamp("created_at"),
        sa.UniqueConstraint("run_id", "attempt", name="usage_model_calls_attempt_key"),
        sa.CheckConstraint("attempt >= 1", name="usage_model_calls_attempt_check"),
        sa.CheckConstraint(
            "status IN ('succeeded','failed')", name="usage_model_calls_status_check"
        ),
        sa.CheckConstraint(
            "(prompt_tokens IS NULL OR prompt_tokens >= 0)"
            " AND (completion_tokens IS NULL OR completion_tokens >= 0)"
            " AND (cost_usd IS NULL OR cost_usd >= 0) AND latency_ms >= 0",
            name="usage_model_calls_values_check",
        ),
    )
    op.create_index("ix_usage_model_calls_run", "usage_model_calls", ["run_id"])


def create_model_tables() -> None:
    """
    시스템 기본 답변 모델(한 행)·변경 이력·프로젝트에서 쓸 모델 목록·프로젝트 설정 표를 만든다.

    :return: 없음.
    """

    op.create_table(
        "answer_model_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(32)),
        sa.Column("scope", sa.String(16)),
        sa.Column("endpoint", sa.String(512)),
        sa.Column("model", sa.String(128)),
        sa.Column("has_api_key", sa.Boolean(), nullable=False),
        timestamp("updated_at"),
        sa.Column("answer_mode", sa.String(16)),
        sa.CheckConstraint("id = 1", name="answer_model_settings_singleton"),
        sa.CheckConstraint("source IN ('default','custom')", name="answer_model_settings_source"),
        sa.CheckConstraint(
            "source = 'default' OR (kind IS NOT NULL AND scope IS NOT NULL"
            " AND endpoint IS NOT NULL AND model IS NOT NULL)",
            name="answer_model_settings_custom_fields",
        ),
        sa.CheckConstraint(ANSWER_MODE_CHECK, name="answer_model_settings_answer_mode"),
    )

    op.create_table(
        "answer_model_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(32)),
        sa.Column("scope", sa.String(16)),
        sa.Column("endpoint", sa.String(512)),
        sa.Column("model", sa.String(128)),
        sa.Column("has_api_key", sa.Boolean(), nullable=False),
        timestamp("changed_at"),
        sa.Column("answer_mode", sa.String(16)),
        sa.CheckConstraint(ANSWER_MODE_CHECK, name="answer_model_changes_answer_mode"),
    )
    op.create_index("ix_answer_model_changes_changed", "answer_model_changes", ["changed_at"])

    op.create_table(
        "model_catalog",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("gateway_name", sa.String(64), nullable=False, unique=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("endpoint", sa.String(512), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("has_api_key", sa.Boolean(), nullable=False),
        timestamp("created_at"),
    )

    op.create_table(
        "project_settings",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "catalog_model_id", sa.Uuid(), sa.ForeignKey("model_catalog.id", ondelete="SET NULL")
        ),
        sa.Column("answer_mode", sa.String(16)),
        timestamp("updated_at"),
        sa.Column("synonyms", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("query_expansion", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint(ANSWER_MODE_CHECK, name="project_settings_answer_mode"),
    )


def create_system_settings() -> None:
    """
    관리 화면의 시스템 설정 표(id=1 한 행)를 만들고 기본값 행을 넣는다.

    updated_at은 관리자가 한 번이라도 바꾸면 채워진다(바꾼 적 없으면 NULL).

    :return: 없음.
    """

    columns: list[sa.schema.SchemaItem] = [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "document_parse_timeout_seconds", sa.Integer(), nullable=False, server_default="300"
        ),
        timestamp("updated_at", nullable=True),
        sa.Column("document_auto_retry", sa.Boolean(), nullable=False, server_default=sa.false()),
    ]
    checks: list[sa.schema.SchemaItem] = [
        sa.CheckConstraint("id = 1", name="system_settings_singleton"),
        sa.CheckConstraint(
            "document_parse_timeout_seconds BETWEEN 60 AND 3600",
            name="system_settings_parse_timeout",
        ),
    ]

    for column, default, minimum, maximum in SYSTEM_SETTING_COLUMNS:
        columns.append(sa.Column(column, sa.Integer(), nullable=False, server_default=str(default)))
        checks.append(
            sa.CheckConstraint(
                f"{column} BETWEEN {minimum} AND {maximum}", name=f"system_settings_{column}_range"
            )
        )

    op.create_table("system_settings", *columns, *checks)
    op.execute("INSERT INTO system_settings (id) VALUES (1)")


def create_chat_tables() -> None:
    """
    사용자별 대화와 대화 메시지(질문·답변·인용) 표를 만든다.

    :return: 없음.
    """

    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("title", sa.String(200), nullable=False),
        timestamp("created_at"),
        timestamp("updated_at"),
    )
    op.create_index(
        "ix_conversations_owner", "conversations", ["project_id", "user_id", "updated_at"]
    )

    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("search_question", sa.Text()),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("citations", postgresql.JSONB(), nullable=False),
        sa.Column("source_count", sa.Integer(), nullable=False),
        sa.Column("searches", postgresql.JSONB(), nullable=False),
        sa.Column("usage_run_id", sa.Uuid(), nullable=False),
        timestamp("created_at"),
        sa.Column("expanded_terms", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.CheckConstraint(
            "status IN ('answered','insufficient_evidence','sources_only','conversation')",
            name="conversation_messages_status_check",
        ),
        sa.CheckConstraint("mode IN ('rag','agentic')", name="conversation_messages_mode_check"),
    )
    op.create_index(
        "ux_conversation_messages_position",
        "conversation_messages",
        ["conversation_id", "position"],
        unique=True,
    )


def upgrade() -> None:
    """
    v0.1 schema 전체를 외래 키 순서대로 만들고 시스템 설정 기본값 행을 넣는다.

    :return: 없음.
    """

    create_account_tables()
    create_document_tables()
    create_usage_tables()
    create_model_tables()
    create_system_settings()
    create_chat_tables()


def downgrade() -> None:
    """
    모든 표를 외래 키 역순으로 지운다. 저장된 계정·문서 상태·대화·설정이 모두 사라진다.

    :return: 없음.
    """

    for table in (
        "conversation_messages",
        "conversations",
        "system_settings",
        "project_settings",
        "model_catalog",
        "answer_model_changes",
        "answer_model_settings",
        "usage_model_calls",
        "usage_runs",
        "search_index_jobs",
        "documents",
        "worker_heartbeats",
        "project_api_keys",
        "audit_events",
        "project_pins",
        "project_members",
        "projects",
        "user_sessions",
        "users",
    ):
        op.drop_table(table)
