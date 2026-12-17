-- +goose Up
-- v0.1의 DB 구조 전체: 계정·프로젝트, 문서·색인·작업, 사용량, 답변 모델·설정, 채팅.
-- 값 범위와 상태 목록은 CHECK 제약으로 DB에서도 지킨다. system_settings는 기본값 행 하나를 만든다.

CREATE TABLE users (
    id UUID NOT NULL,
    login VARCHAR(64) NOT NULL,
    display_name VARCHAR(100) NOT NULL,
    password_hash VARCHAR(256) NOT NULL,
    is_active BOOLEAN NOT NULL,
    is_system_admin BOOLEAN NOT NULL,
    failed_logins INTEGER NOT NULL,
    locked_until TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT users_failed_logins_check CHECK (failed_logins >= 0),
    CONSTRAINT users_login_lowercase CHECK (login = lower(login)),
    UNIQUE (login)
);

CREATE TABLE user_sessions (
    id UUID NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    csrf_token VARCHAR(64) NOT NULL,
    user_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (token_hash),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_user_sessions_user ON user_sessions (user_id);

CREATE TABLE projects (
    id UUID NOT NULL,
    name VARCHAR(100) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    description VARCHAR(300) DEFAULT '' NOT NULL,
    icon VARCHAR(32) DEFAULT 'folder' NOT NULL,
    color VARCHAR(16) DEFAULT 'indigo' NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE,
    deleted_at TIMESTAMP WITH TIME ZONE,
    purged_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT projects_purged_after_deleted_check CHECK (purged_at IS NULL OR deleted_at IS NOT NULL)
);

CREATE INDEX ix_projects_pending_purge ON projects (deleted_at) WHERE deleted_at IS NOT NULL AND purged_at IS NULL;

CREATE TABLE project_members (
    project_id UUID NOT NULL,
    user_id UUID NOT NULL,
    role VARCHAR(16) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (project_id, user_id),
    CONSTRAINT project_members_role_check CHECK (role IN ('admin','member','viewer')),
    FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_project_members_user ON project_members (user_id);

CREATE TABLE project_pins (
    user_id UUID NOT NULL,
    project_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (user_id, project_id),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE
);

CREATE TABLE audit_events (
    id UUID NOT NULL,
    actor_user_id UUID,
    action VARCHAR(64) NOT NULL,
    project_id UUID,
    target_user_id UUID,
    detail JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_audit_events_created ON audit_events (created_at);

CREATE TABLE project_api_keys (
    id UUID NOT NULL,
    project_id UUID NOT NULL,
    name VARCHAR(100) NOT NULL,
    prefix VARCHAR(16) NOT NULL,
    key_hash VARCHAR(64) NOT NULL,
    role VARCHAR(16) NOT NULL,
    created_by UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE,
    last_used_at TIMESTAMP WITH TIME ZONE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT project_api_keys_role_check CHECK (role IN ('viewer','member')),
    FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE,
    UNIQUE (key_hash),
    FOREIGN KEY (created_by) REFERENCES users (id)
);

CREATE INDEX ix_project_api_keys_project ON project_api_keys (project_id, created_at);

CREATE TABLE worker_heartbeats (
    worker_id VARCHAR(128) NOT NULL,
    last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (worker_id)
);

CREATE INDEX ix_worker_heartbeats_last_seen_at ON worker_heartbeats (last_seen_at);

CREATE TABLE documents (
    id UUID NOT NULL,
    job_id UUID NOT NULL,
    project_id UUID NOT NULL,
    idempotency_key UUID NOT NULL,
    filename VARCHAR(255) NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    size_bytes BIGINT NOT NULL,
    object_key VARCHAR(512) NOT NULL,
    status VARCHAR(16) NOT NULL,
    attempts INTEGER DEFAULT '0' NOT NULL,
    claim_token UUID,
    lease_until TIMESTAMP WITH TIME ZONE,
    next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    result_key VARCHAR(512),
    error_code VARCHAR(64),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    search_data_removed BOOLEAN,
    PRIMARY KEY (id),
    CONSTRAINT uq_documents_project_idempotency UNIQUE (project_id, idempotency_key),
    CONSTRAINT documents_project_fk FOREIGN KEY (project_id) REFERENCES projects (id),
    CONSTRAINT documents_status_check CHECK (status IN ('uploading','queued','running','succeeded','needs_review','failed','cancelled')),
    CONSTRAINT documents_attempts_check CHECK (attempts >= 0 AND attempts <= 3),
    CONSTRAINT documents_deletion_check CHECK ((deleted_at IS NULL) = (search_data_removed IS NULL)),
    UNIQUE (job_id)
);

CREATE INDEX ix_documents_project_id ON documents (project_id);

CREATE INDEX ix_documents_status ON documents (status, next_attempt_at);

CREATE INDEX ix_documents_project_checksum ON documents (project_id, checksum);

CREATE TABLE search_index_jobs (
    document_id UUID NOT NULL,
    generation INTEGER NOT NULL,
    result_key VARCHAR(512) NOT NULL,
    status VARCHAR(16) NOT NULL,
    attempts INTEGER DEFAULT '0' NOT NULL,
    claim_token UUID,
    lease_until TIMESTAMP WITH TIME ZONE,
    next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    chunk_count INTEGER,
    error_code VARCHAR(64),
    indexed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (document_id, generation),
    CONSTRAINT search_index_jobs_status_check CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
    CONSTRAINT search_index_jobs_attempts_check CHECK (attempts >= 0 AND attempts <= 3),
    FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE
);

CREATE INDEX ix_search_index_jobs_status ON search_index_jobs (status, next_attempt_at);

CREATE TABLE usage_runs (
    id UUID NOT NULL,
    project_id UUID NOT NULL,
    user_id UUID,
    kind VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL,
    error_code VARCHAR(64),
    elapsed_ms INTEGER NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT usage_runs_project_fk FOREIGN KEY (project_id) REFERENCES projects (id),
    CONSTRAINT usage_runs_user_fk FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT usage_runs_kind_check CHECK (kind IN ('search','answer','keywords','keyword_suggestions','chat')),
    CONSTRAINT usage_runs_status_check CHECK (status IN ('succeeded','failed')),
    CONSTRAINT usage_runs_elapsed_check CHECK (elapsed_ms >= 0)
);

CREATE INDEX ix_usage_runs_project_started ON usage_runs (project_id, started_at);

CREATE TABLE usage_model_calls (
    id UUID NOT NULL,
    run_id UUID NOT NULL,
    attempt INTEGER NOT NULL,
    model VARCHAR(128) NOT NULL,
    gateway_call_id VARCHAR(128),
    status VARCHAR(16) NOT NULL,
    error_code VARCHAR(64),
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    cost_usd NUMERIC(18, 8),
    latency_ms INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT usage_model_calls_attempt_key UNIQUE (run_id, attempt),
    CONSTRAINT usage_model_calls_attempt_check CHECK (attempt >= 1),
    CONSTRAINT usage_model_calls_status_check CHECK (status IN ('succeeded','failed')),
    CONSTRAINT usage_model_calls_values_check CHECK ((prompt_tokens IS NULL OR prompt_tokens >= 0) AND (completion_tokens IS NULL OR completion_tokens >= 0) AND (cost_usd IS NULL OR cost_usd >= 0) AND latency_ms >= 0),
    FOREIGN KEY (run_id) REFERENCES usage_runs (id) ON DELETE CASCADE
);

CREATE INDEX ix_usage_model_calls_run ON usage_model_calls (run_id);

CREATE TABLE answer_model_settings (
    id SERIAL NOT NULL,
    source VARCHAR(16) NOT NULL,
    kind VARCHAR(32),
    scope VARCHAR(16),
    endpoint VARCHAR(512),
    model VARCHAR(128),
    has_api_key BOOLEAN NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    answer_mode VARCHAR(16),
    PRIMARY KEY (id),
    CONSTRAINT answer_model_settings_singleton CHECK (id = 1),
    CONSTRAINT answer_model_settings_source CHECK (source IN ('default','custom')),
    CONSTRAINT answer_model_settings_custom_fields CHECK (source = 'default' OR (kind IS NOT NULL AND scope IS NOT NULL AND endpoint IS NOT NULL AND model IS NOT NULL)),
    CONSTRAINT answer_model_settings_answer_mode CHECK (answer_mode IS NULL OR answer_mode IN ('rag','agentic'))
);

CREATE TABLE answer_model_changes (
    id UUID NOT NULL,
    source VARCHAR(16) NOT NULL,
    kind VARCHAR(32),
    scope VARCHAR(16),
    endpoint VARCHAR(512),
    model VARCHAR(128),
    has_api_key BOOLEAN NOT NULL,
    changed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    answer_mode VARCHAR(16),
    PRIMARY KEY (id),
    CONSTRAINT answer_model_changes_answer_mode CHECK (answer_mode IS NULL OR answer_mode IN ('rag','agentic'))
);

CREATE INDEX ix_answer_model_changes_changed ON answer_model_changes (changed_at);

CREATE TABLE model_catalog (
    id UUID NOT NULL,
    display_name VARCHAR(100) NOT NULL,
    gateway_name VARCHAR(64) NOT NULL,
    kind VARCHAR(32) NOT NULL,
    scope VARCHAR(16) NOT NULL,
    endpoint VARCHAR(512) NOT NULL,
    model VARCHAR(128) NOT NULL,
    has_api_key BOOLEAN NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (gateway_name)
);

CREATE TABLE project_settings (
    project_id UUID NOT NULL,
    catalog_model_id UUID,
    answer_mode VARCHAR(16),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    synonyms JSONB DEFAULT '[]' NOT NULL,
    query_expansion BOOLEAN DEFAULT false NOT NULL,
    PRIMARY KEY (project_id),
    CONSTRAINT project_settings_answer_mode CHECK (answer_mode IS NULL OR answer_mode IN ('rag','agentic')),
    FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE,
    FOREIGN KEY (catalog_model_id) REFERENCES model_catalog (id) ON DELETE SET NULL
);

CREATE TABLE system_settings (
    id SERIAL NOT NULL,
    document_parse_timeout_seconds INTEGER DEFAULT '300' NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE,
    document_auto_retry BOOLEAN DEFAULT false NOT NULL,
    document_max_upload_bytes INTEGER DEFAULT '5242880' NOT NULL,
    document_pdf_max_pages INTEGER DEFAULT '50' NOT NULL,
    document_pptx_max_slides INTEGER DEFAULT '300' NOT NULL,
    document_office_max_images INTEGER DEFAULT '64' NOT NULL,
    usage_retention_days INTEGER DEFAULT '0' NOT NULL,
    login_max_failures INTEGER DEFAULT '5' NOT NULL,
    login_lock_minutes INTEGER DEFAULT '15' NOT NULL,
    session_idle_hours INTEGER DEFAULT '8' NOT NULL,
    session_max_days INTEGER DEFAULT '7' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT system_settings_singleton CHECK (id = 1),
    CONSTRAINT system_settings_parse_timeout CHECK (document_parse_timeout_seconds BETWEEN 60 AND 3600),
    CONSTRAINT system_settings_document_max_upload_bytes_range CHECK (document_max_upload_bytes BETWEEN 1048576 AND 10485760),
    CONSTRAINT system_settings_document_pdf_max_pages_range CHECK (document_pdf_max_pages BETWEEN 1 AND 300),
    CONSTRAINT system_settings_document_pptx_max_slides_range CHECK (document_pptx_max_slides BETWEEN 1 AND 1000),
    CONSTRAINT system_settings_document_office_max_images_range CHECK (document_office_max_images BETWEEN 0 AND 512),
    CONSTRAINT system_settings_usage_retention_days_range CHECK (usage_retention_days BETWEEN 0 AND 3650),
    CONSTRAINT system_settings_login_max_failures_range CHECK (login_max_failures BETWEEN 3 AND 20),
    CONSTRAINT system_settings_login_lock_minutes_range CHECK (login_lock_minutes BETWEEN 1 AND 1440),
    CONSTRAINT system_settings_session_idle_hours_range CHECK (session_idle_hours BETWEEN 1 AND 24),
    CONSTRAINT system_settings_session_max_days_range CHECK (session_max_days BETWEEN 1 AND 30)
);

INSERT INTO system_settings (id) VALUES (1);

CREATE TABLE conversations (
    id UUID NOT NULL,
    project_id UUID NOT NULL,
    user_id UUID NOT NULL,
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_conversations_owner ON conversations (project_id, user_id, updated_at);

CREATE TABLE conversation_messages (
    id UUID NOT NULL,
    conversation_id UUID NOT NULL,
    position INTEGER NOT NULL,
    question TEXT NOT NULL,
    search_question TEXT,
    answer TEXT NOT NULL,
    status VARCHAR(32) NOT NULL,
    mode VARCHAR(16) NOT NULL,
    citations JSONB NOT NULL,
    source_count INTEGER NOT NULL,
    searches JSONB NOT NULL,
    usage_run_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expanded_terms JSONB DEFAULT '[]' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT conversation_messages_status_check CHECK (status IN ('answered','insufficient_evidence','sources_only','conversation')),
    CONSTRAINT conversation_messages_mode_check CHECK (mode IN ('rag','agentic')),
    FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ux_conversation_messages_position ON conversation_messages (conversation_id, position);
