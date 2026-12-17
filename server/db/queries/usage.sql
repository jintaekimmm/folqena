-- name: InsertUsageRun :exec
-- API 실행 한 건을 기록한다. id는 요청 ID와 같다.
INSERT INTO usage_runs (id, project_id, user_id, kind, status, error_code, elapsed_ms, started_at)
VALUES (@id, @project_id, @user_id, @kind, @status, @error_code, @elapsed_ms, @started_at);
