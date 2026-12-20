// API 응답 형식(서버 Pydantic 모델과 같은 이름·필드).

export type ProjectRole = 'admin' | 'member' | 'viewer';
export type AnswerMode = 'rag' | 'agentic';
// sources_only: 답변 모델이 꺼져 모델 없이 근거 문단만 돌려준 응답.
// conversation: 정보를 묻지 않는 대화(인사·감사 등)에 출처 없이 짧게 답한 응답.
export type AnswerStatus = 'answered' | 'insufficient_evidence' | 'sources_only' | 'conversation';

// 채팅이 답변 모델로 답하는지. answers_disabled: 서버의 답변 기능 꺼짐, no_model: 답변 모델 없음.
export interface AnswerStatusView {
    model_ready: boolean;
    reason: 'answers_disabled' | 'no_model' | null;
}
export type DocumentState =
    | 'uploading'
    | 'queued'
    | 'running'
    | 'succeeded'
    | 'needs_review'
    | 'failed'
    | 'cancelled';

export interface CurrentUser {
    id: string;
    login: string;
    display_name: string;
    is_system_admin: boolean;
}

export interface SessionView {
    user: CurrentUser;
    csrf_token: string;
}

export type ProjectIconName =
    | 'folder'
    | 'book'
    | 'briefcase'
    | 'building'
    | 'scale'
    | 'chart'
    | 'shield'
    | 'flask'
    | 'cube'
    | 'people'
    | 'globe'
    | 'megaphone';
export type ProjectColor = 'slate' | 'blue' | 'indigo' | 'violet' | 'rose' | 'orange' | 'emerald' | 'teal';

export interface Project {
    id: string;
    name: string;
    description: string;
    icon: ProjectIconName;
    color: ProjectColor;
    role: ProjectRole;
    pinned: boolean;
    document_count: number;
    member_count: number;
    created_at: string;
    updated_at: string;
    // 보관 시각. 보관한 프로젝트는 열람만 된다.
    archived_at: string | null;
}

export interface Member {
    user_id: string;
    login: string;
    display_name: string;
    is_active: boolean;
    role: ProjectRole;
}

export interface DocumentStatus {
    id: string;
    job_id: string;
    filename: string;
    checksum: string;
    size_bytes: number;
    status: DocumentState;
    attempts: number;
    error_code: string | null;
    created_at: string;
    deleted_at: string | null;
    search_data_removed: boolean | null;
    // 분석 중인 PDF의 글자 인식을 마친 쪽 수와 전체 쪽수. 분석 중이 아니거나 모르면 null.
    parse_pages_done: number | null;
    parse_pages_total: number | null;
    tags: string[];
}

// 프로젝트에서 쓰는 태그와 그 태그가 붙은 파일 수.
export interface DocumentTag {
    tag: string;
    documents: number;
}

export interface ScopeDocument {
    id: string;
    filename: string;
}

// 질문할 때 고른 검색 범위. uploaded_before는 포함하지 않는 시각이다.
export interface MessageScope {
    documents: ScopeDocument[];
    tags: string[];
    uploaded_from: string | null;
    uploaded_before: string | null;
}

// 비교한 글의 출처. 쪽이 없는 형식(DOCX 등)이면 page_nos가 비어 있다.
export interface ComparisonSource {
    page_nos: number[];
    source_refs: string[];
}

// 두 문서에서 바뀐 곳 하나. 추가된 곳은 before가, 삭제된 곳은 after가 빈 글자다.
export interface ComparisonChange {
    section: string;
    before: string;
    after: string;
    before_source: ComparisonSource;
    after_source: ComparisonSource;
}

// 칸을 제대로 읽지 못해 비교하지 않은 표의 위치.
export interface UncheckedTable {
    section: string;
    before_source: ComparisonSource;
    after_source: ComparisonSource;
}

// 문서 비교 응답. changes는 최대 1,000개이고 전체 수는 total_changes다.
export interface Comparison {
    before: {id: string; filename: string};
    after: {id: string; filename: string};
    changes: ComparisonChange[];
    total_changes: number;
    unchecked_tables: UncheckedTable[];
    approximate: boolean;
}

export interface Page<Item> {
    items: Item[];
    total: number;
    offset: number;
    limit: number;
}

export interface StateCounts {
    total: number;
    done: number;
    processing: number;
    problem: number;
}

export interface DocumentPage extends Page<DocumentStatus> {
    counts: StateCounts;
    // 이 서버의 업로드 최대 크기(바이트)와 PDF 최대 쪽수(관리 화면의 시스템 설정).
    max_upload_bytes: number;
    max_pdf_pages: number;
}

export interface UploadAccepted extends DocumentStatus {
    same_file_document_ids: string[];
}

// 압축파일에서 등록한 문서와 등록하지 않은 파일(이유는 고정 오류 코드).
export interface ArchiveAccepted {
    documents: UploadAccepted[];
    skipped: {filename: string; error_code: string}[];
}

export interface SourceView {
    source_id: string;
    document_id: string;
    filename: string;
    document_status: 'succeeded' | 'needs_review';
    chunk_index: number;
    neighbor_chunk_indexes: number[];
    heading_path: string[];
    page_nos: number[];
    // 출처 chunk가 나온 문서 항목 참조. 이 기능 전에 저장된 인용에는 없다(빈 목록).
    source_refs: string[];
    // 모델 없이 근거 문단만 보여 줄 때의 본문 발췌(모델 답변 인용에는 없음).
    excerpt?: string | null;
}

export interface Conversation {
    id: string;
    title: string;
    created_at: string;
    updated_at: string;
}

export interface Message {
    id: string;
    position: number;
    question: string;
    search_question: string | null;
    answer: string;
    status: AnswerStatus;
    mode: AnswerMode;
    citations: SourceView[];
    source_count: number;
    searches: string[];
    expanded_terms: string[];
    created_at: string;
    // null이면 프로젝트 전체에서 찾은 질문이다.
    scope: MessageScope | null;
    // null이면 평가하지 않은 답변이다.
    rating: AnswerRating | null;
    // 이 답을 만든 에이전트. 에이전트 없이 물었으면 null이고, 에이전트를 지웠으면 id만 null이다.
    agent: {id: string | null; name: string} | null;
}

export type AgentTool = 'search_documents' | 'read_neighbors';

// 채팅에서 골라 쓰는 에이전트. model_id가 null이면 프로젝트의 답변 모델을 쓴다.
export interface Agent {
    id: string;
    name: string;
    description: string;
    instructions: string;
    model_id: string | null;
    tools: AgentTool[];
    max_model_calls: number;
    // 지웠거나 분석이 끝나지 않은 파일이면 filename이 null이다.
    documents: {id: string; filename: string | null}[];
    tags: string[];
    updated_at: string;
}

export type RatingReason = 'wrong' | 'source' | 'missing' | 'other';

// 질문한 사용자가 남긴 평가. 이유와 의견은 나쁨일 때만 있다.
export interface AnswerRating {
    value: 'good' | 'bad';
    reason: RatingReason | null;
    comment: string | null;
    rated_at: string;
}

export interface RatedAnswerPage extends Page<Message> {
    counts: {good: number; bad: number};
}

// 검색용으로 나눈 문단 하나(검색 확인 화면).
export interface SearchChunk {
    document_id: string;
    filename: string;
    chunk_index: number;
    page_nos: number[];
    kind: string;
    heading_path: string[];
    body: string;
    source_refs: string[];
}

export interface ChunkPage {
    items: SearchChunk[];
    total: number;
    offset: number;
    limit: number;
}

// 한 검색 방식의 후보 안 순위(1부터)와 점수.
export interface ChunkPlacement {
    rank: number;
    score: number;
}

// 후보에 없던 방식은 null이다.
export interface InspectedChunk extends SearchChunk {
    hybrid: ChunkPlacement | null;
    keyword: ChunkPlacement | null;
    vector: ChunkPlacement | null;
}

export interface SearchInspection {
    tokens: string[];
    synonyms: string[];
    // 검색 엔진에는 있었지만 이전 분석 결과 등이라 뺀 문단 수.
    excluded: number;
    semantic_error: string | null;
    chunks: InspectedChunk[];
}

export interface ConversationDetail {
    conversation: Conversation;
    messages: Message[];
}

export interface ModelOption {
    id: string;
    display_name: string;
    scope: 'internal' | 'external';
}

export interface ProjectSettings {
    model_id: string | null;
    answer_mode: AnswerMode | null;
    /** 답변 모델이 아직 없으면 null(채팅은 근거 문단만 보여 준다). */
    effective_model: string | null;
    effective_answer_mode: AnswerMode;
    system_model: string | null;
    system_answer_mode: AnswerMode;
    options: ModelOption[];
    can_edit: boolean;
    query_expansion: boolean;
    page_images: boolean;
}

export interface Evidence {
    document_id: string;
    filename: string;
    chunk_index: number;
    page_nos: number[];
}

export interface DocumentTerm {
    term: string;
    origin: 'document';
    basis: 'distinctive' | 'frequent';
    score: number;
    chunk_count: number;
    evidence: Evidence[];
}

export interface KeywordResponse {
    source_chunks: number;
    terms: DocumentTerm[];
}

export interface Suggestion {
    term: string;
    origin: 'llm';
    counterpart: string | null;
    reason: string;
    in_documents: boolean;
    evidence: Evidence[];
}

export interface SuggestionResponse {
    source_chunks: number;
    suggestions: Suggestion[];
}

export interface RunKindUsage {
    kind: string;
    runs: number;
    failed: number;
    p50_ms: number;
    p95_ms: number;
}

export interface ModelUsage {
    model: string;
    calls: number;
    failed: number;
    prompt_tokens: number | null;
    completion_tokens: number | null;
    unknown_token_calls: number;
    estimated_cost_usd: string | null;
    unknown_cost_calls: number;
    p50_ms: number;
}

export interface DailyUsage {
    day: string;
    runs: number;
    failed: number;
    model_calls: number;
    tokens: number | null;
}

export interface DailyKindUsage {
    day: string;
    kind: string;
    runs: number;
    failed: number;
    p50_ms: number;
    p95_ms: number;
}

export interface UserUsage {
    user_id: string | null;
    display_name: string | null;
    login: string | null;
    runs: number;
    failed: number;
    model_calls: number;
    tokens: number | null;
    last_at: string;
}

export interface PeriodTotals {
    start: string;
    end: string;
    runs: number;
    failed: number;
    model_calls: number;
    tokens: number | null;
    unknown_token_calls: number;
}

export interface RecentRun {
    id: string;
    kind: string;
    status: string;
    error_code: string | null;
    elapsed_ms: number;
    started_at: string;
    user_display_name: string | null;
    model_calls: number;
    tokens: number | null;
}

export interface UsageResponse {
    days: number;
    since: string;
    totals: PeriodTotals;
    previous: PeriodTotals;
    runs: RunKindUsage[];
    models: ModelUsage[];
    daily: DailyUsage[];
    daily_kinds: DailyKindUsage[];
    users: UserUsage[];
    recent: RecentRun[];
}

export interface AdminUser {
    id: string;
    login: string;
    display_name: string;
    is_active: boolean;
    is_system_admin: boolean;
    locked: boolean;
    created_at: string;
}

export interface AuditEvent {
    action: string;
    actor_login: string | null;
    target_login: string | null;
    project_name: string | null;
    detail: Record<string, unknown>;
    created_at: string;
}

export interface CatalogModel {
    id: string;
    display_name: string;
    kind: string;
    scope: string;
    endpoint: string;
    model: string;
    has_api_key: boolean;
    created_at: string;
}

export interface SystemModel {
    source: 'default' | 'custom';
    gateway_model: string | null;
    default_gateway_model: string | null;
    kind: string | null;
    scope: string | null;
    endpoint: string | null;
    model: string | null;
    has_api_key: boolean;
    external_allowed: boolean;
    answer_mode: AnswerMode;
    answer_mode_is_default: boolean;
    default_answer_mode: AnswerMode;
}

export interface ModelConfig {
    kind: 'ollama' | 'openai_compatible' | 'anthropic';
    scope: 'internal' | 'external';
    model: string;
    host?: string;
    port?: number;
    tls?: boolean;
    base_url?: string;
    api_key?: string;
}

// 시스템 설정의 문서 분석 구역(서버 단위: 초·바이트).
export interface DocumentSettings {
    parse_timeout_seconds: number;
    parse_timeout_per_page_seconds: number;
    auto_retry: boolean;
    max_upload_bytes: number;
    pdf_max_pages: number;
    pptx_max_slides: number;
    office_max_images: number;
}

// 시스템 설정의 사용량 기록 구역.
export interface UsageSettings {
    retention_days: number;
}

// 시스템 설정의 로그인·보안 구역.
export interface SecuritySettings {
    login_max_failures: number;
    login_lock_minutes: number;
    session_idle_hours: number;
    session_max_days: number;
}

export interface SystemSettingsValues {
    documents: DocumentSettings;
    usage: UsageSettings;
    security: SecuritySettings;
}

export interface SettingRange {
    minimum: number;
    maximum: number;
}

// 시스템 설정(시스템 관리자). ranges는 구역 → 항목 → 허용 범위(서버 단위).
export interface SystemSettings {
    current: SystemSettingsValues;
    defaults: SystemSettingsValues;
    ranges: {
        documents: Record<'parse_timeout_seconds' | 'parse_timeout_per_page_seconds' | 'max_upload_bytes' | 'pdf_max_pages' | 'pptx_max_slides' | 'office_max_images', SettingRange>;
        usage: Record<'retention_days', SettingRange>;
        security: Record<'login_max_failures' | 'login_lock_minutes' | 'session_idle_hours' | 'session_max_days', SettingRange>;
    };
    document_max_attempts: number;
    updated_at: string | null;
}

// 시스템 상태 판정. ok 정상, warn 확인 필요, fail 조치 필요.
export type StatusLevel = 'ok' | 'warn' | 'fail';

// 응답 중인 worker 하나(worker_id는 컨테이너 호스트 이름).
export interface WorkerView {
    worker_id: string;
    last_seen_at: string;
}

// 문서 분석·검색 색인 작업 표 하나의 상태. recent_*는 최근 recent_hours시간 안에 끝난 작업이다.
export interface QueueStatus {
    level: StatusLevel;
    enabled: boolean;
    counts: Record<string, number>;
    waiting: number;
    oldest_wait_seconds: number | null;
    running: number;
    stalled: number;
    recent_finished: number;
    recent_failed: number;
    failure_rate: number | null;
    recent_errors: {code: string; count: number}[];
}

// 시스템 상태(시스템 관리자). GET /api/admin/system-status.
export interface SystemStatus {
    checked_at: string;
    level: StatusLevel;
    recent_hours: number;
    queue_wait_warn_seconds: number;
    search_disk_warn_percent: number;
    search_disk_fail_percent: number;
    workers: {
        level: StatusLevel;
        responding: WorkerView[];
        last_seen_at: string | null;
        max_age_seconds: number;
    };
    documents: QueueStatus;
    search_index: QueueStatus;
    search: {
        level: StatusLevel;
        enabled: boolean;
        available: boolean;
        disk_used_percent: number | null;
        disk_free_bytes: number | null;
        disk_total_bytes: number | null;
    };
}
