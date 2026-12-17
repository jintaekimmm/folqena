-- docker/generate-queries가 Alembic migration을 적용한 DB에서 뽑은 구조다. 직접 고치지 않는다.
--
-- PostgreSQL database dump
--

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);

--
-- Name: answer_model_changes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.answer_model_changes (
    id uuid NOT NULL,
    source character varying(16) NOT NULL,
    kind character varying(32),
    scope character varying(16),
    endpoint character varying(512),
    model character varying(128),
    has_api_key boolean NOT NULL,
    changed_at timestamp with time zone NOT NULL,
    answer_mode character varying(16),
    CONSTRAINT answer_model_changes_answer_mode CHECK (((answer_mode IS NULL) OR ((answer_mode)::text = ANY ((ARRAY['rag'::character varying, 'agentic'::character varying])::text[]))))
);

--
-- Name: answer_model_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.answer_model_settings (
    id integer NOT NULL,
    source character varying(16) NOT NULL,
    kind character varying(32),
    scope character varying(16),
    endpoint character varying(512),
    model character varying(128),
    has_api_key boolean NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    answer_mode character varying(16),
    CONSTRAINT answer_model_settings_answer_mode CHECK (((answer_mode IS NULL) OR ((answer_mode)::text = ANY ((ARRAY['rag'::character varying, 'agentic'::character varying])::text[])))),
    CONSTRAINT answer_model_settings_custom_fields CHECK ((((source)::text = 'default'::text) OR ((kind IS NOT NULL) AND (scope IS NOT NULL) AND (endpoint IS NOT NULL) AND (model IS NOT NULL)))),
    CONSTRAINT answer_model_settings_singleton CHECK ((id = 1)),
    CONSTRAINT answer_model_settings_source CHECK (((source)::text = ANY ((ARRAY['default'::character varying, 'custom'::character varying])::text[])))
);

--
-- Name: answer_model_settings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.answer_model_settings_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: answer_model_settings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.answer_model_settings_id_seq OWNED BY public.answer_model_settings.id;

--
-- Name: audit_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_events (
    id uuid NOT NULL,
    actor_user_id uuid,
    action character varying(64) NOT NULL,
    project_id uuid,
    target_user_id uuid,
    detail jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL
);

--
-- Name: conversation_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.conversation_messages (
    id uuid NOT NULL,
    conversation_id uuid NOT NULL,
    "position" integer NOT NULL,
    question text NOT NULL,
    search_question text,
    answer text NOT NULL,
    status character varying(32) NOT NULL,
    mode character varying(16) NOT NULL,
    citations jsonb NOT NULL,
    source_count integer NOT NULL,
    searches jsonb NOT NULL,
    usage_run_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL,
    expanded_terms jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT conversation_messages_mode_check CHECK (((mode)::text = ANY ((ARRAY['rag'::character varying, 'agentic'::character varying])::text[]))),
    CONSTRAINT conversation_messages_status_check CHECK (((status)::text = ANY ((ARRAY['answered'::character varying, 'insufficient_evidence'::character varying, 'sources_only'::character varying, 'conversation'::character varying])::text[])))
);

--
-- Name: conversations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.conversations (
    id uuid NOT NULL,
    project_id uuid NOT NULL,
    user_id uuid NOT NULL,
    title character varying(200) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);

--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    id uuid NOT NULL,
    job_id uuid NOT NULL,
    project_id uuid NOT NULL,
    idempotency_key uuid NOT NULL,
    filename character varying(255) NOT NULL,
    checksum character varying(64) NOT NULL,
    size_bytes bigint NOT NULL,
    object_key character varying(512) NOT NULL,
    status character varying(16) NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    claim_token uuid,
    lease_until timestamp with time zone,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    result_key character varying(512),
    error_code character varying(64),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    search_data_removed boolean,
    parse_pages_done integer,
    parse_pages_total integer,
    result_view_version integer,
    CONSTRAINT documents_attempts_check CHECK (((attempts >= 0) AND (attempts <= 3))),
    CONSTRAINT documents_deletion_check CHECK (((deleted_at IS NULL) = (search_data_removed IS NULL))),
    CONSTRAINT documents_parse_progress_check CHECK (((parse_pages_done IS NULL) OR ((parse_pages_total IS NOT NULL) AND ((parse_pages_done >= 0) AND (parse_pages_done <= parse_pages_total))))),
    CONSTRAINT documents_result_view_version_check CHECK ((result_view_version >= 0)),
    CONSTRAINT documents_status_check CHECK (((status)::text = ANY ((ARRAY['uploading'::character varying, 'queued'::character varying, 'running'::character varying, 'succeeded'::character varying, 'needs_review'::character varying, 'failed'::character varying, 'cancelled'::character varying])::text[])))
);

--
-- Name: model_catalog; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.model_catalog (
    id uuid NOT NULL,
    display_name character varying(100) NOT NULL,
    gateway_name character varying(64) NOT NULL,
    kind character varying(32) NOT NULL,
    scope character varying(16) NOT NULL,
    endpoint character varying(512) NOT NULL,
    model character varying(128) NOT NULL,
    has_api_key boolean NOT NULL,
    created_at timestamp with time zone NOT NULL
);

--
-- Name: project_api_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_api_keys (
    id uuid NOT NULL,
    project_id uuid NOT NULL,
    name character varying(100) NOT NULL,
    prefix character varying(16) NOT NULL,
    key_hash character varying(64) NOT NULL,
    role character varying(16) NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone,
    last_used_at timestamp with time zone,
    revoked_at timestamp with time zone,
    CONSTRAINT project_api_keys_role_check CHECK (((role)::text = ANY ((ARRAY['viewer'::character varying, 'member'::character varying])::text[])))
);

--
-- Name: project_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_members (
    project_id uuid NOT NULL,
    user_id uuid NOT NULL,
    role character varying(16) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    CONSTRAINT project_members_role_check CHECK (((role)::text = ANY ((ARRAY['admin'::character varying, 'member'::character varying, 'viewer'::character varying])::text[])))
);

--
-- Name: project_pins; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_pins (
    user_id uuid NOT NULL,
    project_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL
);

--
-- Name: project_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_settings (
    project_id uuid NOT NULL,
    catalog_model_id uuid,
    answer_mode character varying(16),
    updated_at timestamp with time zone NOT NULL,
    synonyms jsonb DEFAULT '[]'::jsonb NOT NULL,
    query_expansion boolean DEFAULT false NOT NULL,
    CONSTRAINT project_settings_answer_mode CHECK (((answer_mode IS NULL) OR ((answer_mode)::text = ANY ((ARRAY['rag'::character varying, 'agentic'::character varying])::text[]))))
);

--
-- Name: projects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.projects (
    id uuid NOT NULL,
    name character varying(100) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    description character varying(300) DEFAULT ''::character varying NOT NULL,
    icon character varying(32) DEFAULT 'folder'::character varying NOT NULL,
    color character varying(16) DEFAULT 'indigo'::character varying NOT NULL,
    archived_at timestamp with time zone,
    deleted_at timestamp with time zone,
    purged_at timestamp with time zone,
    CONSTRAINT projects_purged_after_deleted_check CHECK (((purged_at IS NULL) OR (deleted_at IS NOT NULL)))
);

--
-- Name: search_index_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_index_jobs (
    document_id uuid NOT NULL,
    generation integer NOT NULL,
    result_key character varying(512) NOT NULL,
    status character varying(16) NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    claim_token uuid,
    lease_until timestamp with time zone,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    chunk_count integer,
    error_code character varying(64),
    indexed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT search_index_jobs_attempts_check CHECK (((attempts >= 0) AND (attempts <= 3))),
    CONSTRAINT search_index_jobs_status_check CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'succeeded'::character varying, 'failed'::character varying, 'cancelled'::character varying])::text[])))
);

--
-- Name: system_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.system_settings (
    id integer NOT NULL,
    document_parse_timeout_seconds integer DEFAULT 300 NOT NULL,
    updated_at timestamp with time zone,
    document_auto_retry boolean DEFAULT false NOT NULL,
    document_max_upload_bytes integer DEFAULT 5242880 NOT NULL,
    document_pdf_max_pages integer DEFAULT 50 NOT NULL,
    document_pptx_max_slides integer DEFAULT 300 NOT NULL,
    document_office_max_images integer DEFAULT 64 NOT NULL,
    usage_retention_days integer DEFAULT 0 NOT NULL,
    login_max_failures integer DEFAULT 5 NOT NULL,
    login_lock_minutes integer DEFAULT 15 NOT NULL,
    session_idle_hours integer DEFAULT 8 NOT NULL,
    session_max_days integer DEFAULT 7 NOT NULL,
    document_parse_timeout_per_page_seconds integer DEFAULT 30 NOT NULL,
    CONSTRAINT system_settings_document_max_upload_bytes_range CHECK (((document_max_upload_bytes >= 1048576) AND (document_max_upload_bytes <= 10485760))),
    CONSTRAINT system_settings_document_office_max_images_range CHECK (((document_office_max_images >= 0) AND (document_office_max_images <= 512))),
    CONSTRAINT system_settings_document_parse_timeout_per_page_seconds_range CHECK (((document_parse_timeout_per_page_seconds >= 0) AND (document_parse_timeout_per_page_seconds <= 600))),
    CONSTRAINT system_settings_document_pdf_max_pages_range CHECK (((document_pdf_max_pages >= 1) AND (document_pdf_max_pages <= 300))),
    CONSTRAINT system_settings_document_pptx_max_slides_range CHECK (((document_pptx_max_slides >= 1) AND (document_pptx_max_slides <= 1000))),
    CONSTRAINT system_settings_login_lock_minutes_range CHECK (((login_lock_minutes >= 1) AND (login_lock_minutes <= 1440))),
    CONSTRAINT system_settings_login_max_failures_range CHECK (((login_max_failures >= 3) AND (login_max_failures <= 20))),
    CONSTRAINT system_settings_parse_timeout CHECK (((document_parse_timeout_seconds >= 60) AND (document_parse_timeout_seconds <= 3600))),
    CONSTRAINT system_settings_session_idle_hours_range CHECK (((session_idle_hours >= 1) AND (session_idle_hours <= 24))),
    CONSTRAINT system_settings_session_max_days_range CHECK (((session_max_days >= 1) AND (session_max_days <= 30))),
    CONSTRAINT system_settings_singleton CHECK ((id = 1)),
    CONSTRAINT system_settings_usage_retention_days_range CHECK (((usage_retention_days >= 0) AND (usage_retention_days <= 3650)))
);

--
-- Name: system_settings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.system_settings_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: system_settings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.system_settings_id_seq OWNED BY public.system_settings.id;

--
-- Name: usage_model_calls; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.usage_model_calls (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    attempt integer NOT NULL,
    model character varying(128) NOT NULL,
    gateway_call_id character varying(128),
    status character varying(16) NOT NULL,
    error_code character varying(64),
    prompt_tokens integer,
    completion_tokens integer,
    cost_usd numeric(18,8),
    latency_ms integer NOT NULL,
    created_at timestamp with time zone NOT NULL,
    CONSTRAINT usage_model_calls_attempt_check CHECK ((attempt >= 1)),
    CONSTRAINT usage_model_calls_status_check CHECK (((status)::text = ANY ((ARRAY['succeeded'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT usage_model_calls_values_check CHECK ((((prompt_tokens IS NULL) OR (prompt_tokens >= 0)) AND ((completion_tokens IS NULL) OR (completion_tokens >= 0)) AND ((cost_usd IS NULL) OR (cost_usd >= (0)::numeric)) AND (latency_ms >= 0)))
);

--
-- Name: usage_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.usage_runs (
    id uuid NOT NULL,
    project_id uuid NOT NULL,
    user_id uuid,
    kind character varying(32) NOT NULL,
    status character varying(16) NOT NULL,
    error_code character varying(64),
    elapsed_ms integer NOT NULL,
    started_at timestamp with time zone NOT NULL,
    CONSTRAINT usage_runs_elapsed_check CHECK ((elapsed_ms >= 0)),
    CONSTRAINT usage_runs_kind_check CHECK (((kind)::text = ANY ((ARRAY['search'::character varying, 'answer'::character varying, 'keywords'::character varying, 'keyword_suggestions'::character varying, 'chat'::character varying])::text[]))),
    CONSTRAINT usage_runs_status_check CHECK (((status)::text = ANY ((ARRAY['succeeded'::character varying, 'failed'::character varying])::text[])))
);

--
-- Name: user_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_sessions (
    id uuid NOT NULL,
    token_hash character varying(64) NOT NULL,
    csrf_token character varying(64) NOT NULL,
    user_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL
);

--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id uuid NOT NULL,
    login character varying(64) NOT NULL,
    display_name character varying(100) NOT NULL,
    password_hash character varying(256) NOT NULL,
    is_active boolean NOT NULL,
    is_system_admin boolean NOT NULL,
    failed_logins integer NOT NULL,
    locked_until timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    CONSTRAINT users_failed_logins_check CHECK ((failed_logins >= 0)),
    CONSTRAINT users_login_lowercase CHECK (((login)::text = lower((login)::text)))
);

--
-- Name: worker_heartbeats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.worker_heartbeats (
    worker_id character varying(128) NOT NULL,
    last_seen_at timestamp with time zone NOT NULL
);

--
-- Name: answer_model_settings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.answer_model_settings ALTER COLUMN id SET DEFAULT nextval('public.answer_model_settings_id_seq'::regclass);

--
-- Name: system_settings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_settings ALTER COLUMN id SET DEFAULT nextval('public.system_settings_id_seq'::regclass);

--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);

--
-- Name: answer_model_changes answer_model_changes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.answer_model_changes
    ADD CONSTRAINT answer_model_changes_pkey PRIMARY KEY (id);

--
-- Name: answer_model_settings answer_model_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.answer_model_settings
    ADD CONSTRAINT answer_model_settings_pkey PRIMARY KEY (id);

--
-- Name: audit_events audit_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_events
    ADD CONSTRAINT audit_events_pkey PRIMARY KEY (id);

--
-- Name: conversation_messages conversation_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversation_messages
    ADD CONSTRAINT conversation_messages_pkey PRIMARY KEY (id);

--
-- Name: conversations conversations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversations
    ADD CONSTRAINT conversations_pkey PRIMARY KEY (id);

--
-- Name: documents documents_job_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_job_id_key UNIQUE (job_id);

--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);

--
-- Name: model_catalog model_catalog_gateway_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_catalog
    ADD CONSTRAINT model_catalog_gateway_name_key UNIQUE (gateway_name);

--
-- Name: model_catalog model_catalog_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_catalog
    ADD CONSTRAINT model_catalog_pkey PRIMARY KEY (id);

--
-- Name: project_api_keys project_api_keys_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_api_keys
    ADD CONSTRAINT project_api_keys_key_hash_key UNIQUE (key_hash);

--
-- Name: project_api_keys project_api_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_api_keys
    ADD CONSTRAINT project_api_keys_pkey PRIMARY KEY (id);

--
-- Name: project_members project_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_members
    ADD CONSTRAINT project_members_pkey PRIMARY KEY (project_id, user_id);

--
-- Name: project_pins project_pins_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_pins
    ADD CONSTRAINT project_pins_pkey PRIMARY KEY (user_id, project_id);

--
-- Name: project_settings project_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_settings
    ADD CONSTRAINT project_settings_pkey PRIMARY KEY (project_id);

--
-- Name: projects projects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.projects
    ADD CONSTRAINT projects_pkey PRIMARY KEY (id);

--
-- Name: search_index_jobs search_index_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_index_jobs
    ADD CONSTRAINT search_index_jobs_pkey PRIMARY KEY (document_id, generation);

--
-- Name: system_settings system_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_settings
    ADD CONSTRAINT system_settings_pkey PRIMARY KEY (id);

--
-- Name: documents uq_documents_project_idempotency; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT uq_documents_project_idempotency UNIQUE (project_id, idempotency_key);

--
-- Name: usage_model_calls usage_model_calls_attempt_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.usage_model_calls
    ADD CONSTRAINT usage_model_calls_attempt_key UNIQUE (run_id, attempt);

--
-- Name: usage_model_calls usage_model_calls_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.usage_model_calls
    ADD CONSTRAINT usage_model_calls_pkey PRIMARY KEY (id);

--
-- Name: usage_runs usage_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.usage_runs
    ADD CONSTRAINT usage_runs_pkey PRIMARY KEY (id);

--
-- Name: user_sessions user_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_pkey PRIMARY KEY (id);

--
-- Name: user_sessions user_sessions_token_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_token_hash_key UNIQUE (token_hash);

--
-- Name: users users_login_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_login_key UNIQUE (login);

--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);

--
-- Name: worker_heartbeats worker_heartbeats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.worker_heartbeats
    ADD CONSTRAINT worker_heartbeats_pkey PRIMARY KEY (worker_id);

--
-- Name: ix_answer_model_changes_changed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_answer_model_changes_changed ON public.answer_model_changes USING btree (changed_at);

--
-- Name: ix_audit_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_events_created ON public.audit_events USING btree (created_at);

--
-- Name: ix_conversations_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_conversations_owner ON public.conversations USING btree (project_id, user_id, updated_at);

--
-- Name: ix_documents_project_checksum; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_project_checksum ON public.documents USING btree (project_id, checksum);

--
-- Name: ix_documents_project_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_project_id ON public.documents USING btree (project_id);

--
-- Name: ix_documents_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_status ON public.documents USING btree (status, next_attempt_at);

--
-- Name: ix_project_api_keys_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_project_api_keys_project ON public.project_api_keys USING btree (project_id, created_at);

--
-- Name: ix_project_members_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_project_members_user ON public.project_members USING btree (user_id);

--
-- Name: ix_projects_pending_purge; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_projects_pending_purge ON public.projects USING btree (deleted_at) WHERE ((deleted_at IS NOT NULL) AND (purged_at IS NULL));

--
-- Name: ix_search_index_jobs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_search_index_jobs_status ON public.search_index_jobs USING btree (status, next_attempt_at);

--
-- Name: ix_usage_model_calls_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_usage_model_calls_run ON public.usage_model_calls USING btree (run_id);

--
-- Name: ix_usage_runs_project_started; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_usage_runs_project_started ON public.usage_runs USING btree (project_id, started_at);

--
-- Name: ix_user_sessions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_sessions_user ON public.user_sessions USING btree (user_id);

--
-- Name: ix_worker_heartbeats_last_seen_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_worker_heartbeats_last_seen_at ON public.worker_heartbeats USING btree (last_seen_at);

--
-- Name: ux_conversation_messages_position; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ux_conversation_messages_position ON public.conversation_messages USING btree (conversation_id, "position");

--
-- Name: conversation_messages conversation_messages_conversation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversation_messages
    ADD CONSTRAINT conversation_messages_conversation_id_fkey FOREIGN KEY (conversation_id) REFERENCES public.conversations(id) ON DELETE CASCADE;

--
-- Name: conversations conversations_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversations
    ADD CONSTRAINT conversations_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;

--
-- Name: conversations conversations_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversations
    ADD CONSTRAINT conversations_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: documents documents_project_fk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_project_fk FOREIGN KEY (project_id) REFERENCES public.projects(id);

--
-- Name: project_api_keys project_api_keys_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_api_keys
    ADD CONSTRAINT project_api_keys_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id);

--
-- Name: project_api_keys project_api_keys_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_api_keys
    ADD CONSTRAINT project_api_keys_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;

--
-- Name: project_members project_members_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_members
    ADD CONSTRAINT project_members_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;

--
-- Name: project_members project_members_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_members
    ADD CONSTRAINT project_members_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: project_pins project_pins_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_pins
    ADD CONSTRAINT project_pins_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;

--
-- Name: project_pins project_pins_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_pins
    ADD CONSTRAINT project_pins_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: project_settings project_settings_catalog_model_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_settings
    ADD CONSTRAINT project_settings_catalog_model_id_fkey FOREIGN KEY (catalog_model_id) REFERENCES public.model_catalog(id) ON DELETE SET NULL;

--
-- Name: project_settings project_settings_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_settings
    ADD CONSTRAINT project_settings_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;

--
-- Name: search_index_jobs search_index_jobs_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_index_jobs
    ADD CONSTRAINT search_index_jobs_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;

--
-- Name: usage_model_calls usage_model_calls_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.usage_model_calls
    ADD CONSTRAINT usage_model_calls_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.usage_runs(id) ON DELETE CASCADE;

--
-- Name: usage_runs usage_runs_project_fk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.usage_runs
    ADD CONSTRAINT usage_runs_project_fk FOREIGN KEY (project_id) REFERENCES public.projects(id);

--
-- Name: usage_runs usage_runs_user_fk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.usage_runs
    ADD CONSTRAINT usage_runs_user_fk FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: user_sessions user_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_sessions
    ADD CONSTRAINT user_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- PostgreSQL database dump complete
--

