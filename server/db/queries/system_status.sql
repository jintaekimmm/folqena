-- name: DatabaseNow :one
-- 대기 시간과 heartbeat 판정을 DB 시계 하나로 맞춘다.
SELECT clock_timestamp()::timestamptz AS now;

-- name: ListWorkerHeartbeats :many
SELECT worker_id, last_seen_at FROM worker_heartbeats ORDER BY worker_id;

-- name: CountAllDocumentsByStatus :many
SELECT status, count(*) AS total FROM documents WHERE deleted_at IS NULL GROUP BY status;

-- name: DocumentQueueDelay :one
-- 처리할 차례가 된 대기 작업 수·가장 오래 기다린 초와, 처리 중 lease가 지난 작업 수다.
SELECT count(*) FILTER (WHERE status = 'queued' AND next_attempt_at <= clock.now) AS waiting,
       coalesce(floor(max(extract(epoch FROM clock.now - next_attempt_at)) FILTER (WHERE status = 'queued')), 0)::bigint AS longest_wait_seconds,
       count(*) FILTER (WHERE status = 'running' AND lease_until < clock.now) AS stalled
FROM documents
CROSS JOIN (SELECT @now::timestamptz AS now) AS clock
WHERE deleted_at IS NULL;

-- name: CountRecentDocumentResults :many
SELECT status, error_code, count(*) AS total
FROM documents
WHERE deleted_at IS NULL AND status IN ('succeeded', 'needs_review', 'failed') AND updated_at >= @since
GROUP BY status, error_code;

-- name: CountSearchIndexJobsByStatus :many
SELECT status, count(*) AS total FROM search_index_jobs GROUP BY status;

-- name: SearchIndexQueueDelay :one
-- DocumentQueueDelay와 같은 값을 색인 작업에서 구한다.
SELECT count(*) FILTER (WHERE status = 'queued' AND next_attempt_at <= clock.now) AS waiting,
       coalesce(floor(max(extract(epoch FROM clock.now - next_attempt_at)) FILTER (WHERE status = 'queued')), 0)::bigint AS longest_wait_seconds,
       count(*) FILTER (WHERE status = 'running' AND lease_until < clock.now) AS stalled
FROM search_index_jobs
CROSS JOIN (SELECT @now::timestamptz AS now) AS clock;

-- name: CountRecentSearchIndexResults :many
SELECT status, error_code, count(*) AS total
FROM search_index_jobs
WHERE status IN ('succeeded', 'failed') AND updated_at >= @since
GROUP BY status, error_code;
