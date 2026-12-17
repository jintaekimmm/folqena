-- name: InsertUsageRun :exec
-- API 실행 한 건을 기록한다. id는 요청 ID와 같다.
INSERT INTO usage_runs (id, project_id, user_id, kind, status, error_code, elapsed_ms, started_at)
VALUES (@id, @project_id, @user_id, @kind, @status, @error_code, @elapsed_ms, @started_at);

-- name: InsertUsageModelCall :exec
-- 실행 한 건 안의 모델 호출 시도를 기록한다. 관측하지 못한 토큰·비용은 NULL이다.
INSERT INTO usage_model_calls (id, run_id, attempt, model, gateway_call_id, status, error_code, prompt_tokens,
                               completion_tokens, cost_usd, latency_ms, created_at)
VALUES (@id, @run_id, @attempt, @model, sqlc.narg('gateway_call_id'), @status, sqlc.narg('error_code'),
        sqlc.narg('prompt_tokens'), sqlc.narg('completion_tokens'), (sqlc.narg('cost_usd')::text)::numeric,
        @latency_ms, @created_at);

-- name: ListUsageModelNames :many
-- Gateway 공개 이름을 지금 등록된 실제 모델 이름으로 바꿀 짝을 읽는다.
SELECT c.gateway_name, c.model FROM model_catalog AS c WHERE c.gateway_name = ANY(@gateway_names::text[])
UNION ALL
SELECT 'custom-chat', s.model FROM answer_model_settings AS s WHERE s.source = 'custom' AND s.model IS NOT NULL;

-- 아래 집계에서 known_으로 시작하는 값은 토큰·비용을 관측한 호출 수다. 0이면 합계를 모르는 것이므로 화면에
-- 0이 아니라 "모름"으로 보여 준다.

-- name: CountRunsInPeriod :one
-- [start_at, end_at) 구간의 실행 수와 실패 수를 센다.
SELECT count(*) AS runs, count(*) FILTER (WHERE status = 'failed') AS failed
FROM usage_runs
WHERE project_id = @project_id AND started_at >= @start_at AND started_at < @end_at;

-- name: SumModelCallsInPeriod :one
-- [start_at, end_at) 구간의 모델 호출 수와 입력·출력 토큰을 모두 관측한 호출의 토큰 합을 구한다.
SELECT count(*) AS model_calls,
       count(c.prompt_tokens + c.completion_tokens) AS known_token_calls,
       coalesce(sum(c.prompt_tokens + c.completion_tokens), 0)::bigint AS tokens
FROM usage_model_calls AS c
JOIN usage_runs AS r ON r.id = c.run_id
WHERE r.project_id = @project_id AND r.started_at >= @start_at AND r.started_at < @end_at;

-- name: SummarizeRunKinds :many
SELECT kind,
       count(*) AS runs,
       count(*) FILTER (WHERE status = 'failed') AS failed,
       (percentile_cont(0.5) WITHIN GROUP (ORDER BY elapsed_ms))::double precision AS p50_ms,
       (percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms))::double precision AS p95_ms
FROM usage_runs
WHERE project_id = @project_id AND started_at >= @since
GROUP BY kind
ORDER BY kind;

-- name: SummarizeModels :many
SELECT c.model,
       count(*) AS calls,
       count(*) FILTER (WHERE c.status = 'failed') AS failed,
       count(c.prompt_tokens) AS known_prompt_calls,
       coalesce(sum(c.prompt_tokens), 0)::bigint AS prompt_tokens,
       count(c.completion_tokens) AS known_completion_calls,
       coalesce(sum(c.completion_tokens), 0)::bigint AS completion_tokens,
       count(c.prompt_tokens + c.completion_tokens) AS known_token_calls,
       count(c.cost_usd) AS known_cost_calls,
       coalesce(sum(c.cost_usd), 0)::text AS cost_usd,
       (percentile_cont(0.5) WITHIN GROUP (ORDER BY c.latency_ms))::double precision AS p50_ms
FROM usage_model_calls AS c
JOIN usage_runs AS r ON r.id = c.run_id
WHERE r.project_id = @project_id AND r.started_at >= @since
GROUP BY c.model
ORDER BY c.model;

-- name: SummarizeDays :many
-- 날짜(UTC)별 합계다. 관측하지 못한 토큰은 0으로 더한다.
SELECT to_char(r.started_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS day,
       count(DISTINCT r.id) AS runs,
       count(DISTINCT r.id) FILTER (WHERE r.status = 'failed') AS failed,
       count(c.id) AS model_calls,
       sum(coalesce(c.prompt_tokens, 0) + coalesce(c.completion_tokens, 0))::bigint AS tokens
FROM usage_runs AS r
LEFT JOIN usage_model_calls AS c ON c.run_id = r.id
WHERE r.project_id = @project_id AND r.started_at >= @since
GROUP BY day
ORDER BY day;

-- name: SummarizeDayKinds :many
SELECT to_char(started_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS day,
       kind,
       count(*) AS runs,
       count(*) FILTER (WHERE status = 'failed') AS failed,
       (percentile_cont(0.5) WITHIN GROUP (ORDER BY elapsed_ms))::double precision AS p50_ms,
       (percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms))::double precision AS p95_ms
FROM usage_runs
WHERE project_id = @project_id AND started_at >= @since
GROUP BY day, kind
ORDER BY day, kind;

-- name: SummarizeUsers :many
-- 실행이 많은 사용자부터 읽는다. 사용자가 없거나 지워진 실행은 user_id가 NULL인 한 행으로 모인다.
WITH calls AS (
    SELECT run_id,
           count(*) AS model_calls,
           count(prompt_tokens + completion_tokens) AS known_token_calls,
           sum(prompt_tokens + completion_tokens) AS tokens
    FROM usage_model_calls
    GROUP BY run_id
)
SELECT r.user_id,
       u.display_name,
       u.login,
       count(*) AS runs,
       count(*) FILTER (WHERE r.status = 'failed') AS failed,
       coalesce(sum(calls.model_calls), 0)::bigint AS model_calls,
       coalesce(sum(calls.known_token_calls), 0)::bigint AS known_token_calls,
       coalesce(sum(calls.tokens), 0)::bigint AS tokens,
       max(r.started_at)::timestamptz AS last_at
FROM usage_runs AS r
LEFT JOIN users AS u ON u.id = r.user_id
LEFT JOIN calls ON calls.run_id = r.id
WHERE r.project_id = @project_id AND r.started_at >= @since
GROUP BY r.user_id, u.display_name, u.login
ORDER BY runs DESC, u.login;

-- name: ListRecentRuns :many
SELECT r.id, r.kind, r.status, r.error_code, r.elapsed_ms, r.started_at,
       u.display_name AS user_display_name,
       count(c.id) AS model_calls,
       count(c.prompt_tokens + c.completion_tokens) AS known_token_calls,
       coalesce(sum(c.prompt_tokens + c.completion_tokens), 0)::bigint AS tokens
FROM usage_runs AS r
LEFT JOIN usage_model_calls AS c ON c.run_id = r.id
LEFT JOIN users AS u ON u.id = r.user_id
WHERE r.project_id = @project_id
GROUP BY r.id, u.display_name
ORDER BY r.started_at DESC
LIMIT @row_limit;
