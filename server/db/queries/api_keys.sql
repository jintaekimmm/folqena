-- name: FindUsableAPIKey :one
-- 폐기·만료되지 않았고 프로젝트가 삭제되지 않은 키를 해시로 찾는다.
SELECT k.id, k.project_id, k.created_by, k.last_used_at, k.role, p.archived_at AS project_archived_at
FROM project_api_keys AS k
JOIN projects AS p ON p.id = k.project_id
WHERE k.key_hash = @key_hash
  AND k.revoked_at IS NULL
  AND (k.expires_at IS NULL OR k.expires_at > @now::timestamptz)
  AND p.deleted_at IS NULL;

-- name: TouchAPIKey :exec
-- 키의 마지막 사용 시각을 바꾼다.
UPDATE project_api_keys SET last_used_at = @now::timestamptz WHERE id = @id;

-- name: ListProjectAPIKeys :many
-- 폐기한 키도 함께 최근 만든 순으로 읽는다.
SELECT * FROM project_api_keys WHERE project_id = @project_id ORDER BY created_at DESC;

-- name: CountUnrevokedAPIKeys :one
SELECT count(*) FROM project_api_keys WHERE project_id = @project_id AND revoked_at IS NULL;

-- name: InsertAPIKey :one
INSERT INTO project_api_keys (id, project_id, name, prefix, key_hash, role, created_by, created_at, expires_at)
VALUES (@id, @project_id, @name, @prefix, @key_hash, @role, @created_by, @created_at, @expires_at)
RETURNING *;

-- name: LockProjectAPIKey :one
SELECT * FROM project_api_keys WHERE id = @id AND project_id = @project_id FOR UPDATE;

-- name: RevokeAPIKey :exec
UPDATE project_api_keys SET revoked_at = @now::timestamptz WHERE id = @id;

-- name: RevokeProjectAPIKeys :exec
UPDATE project_api_keys SET revoked_at = @now::timestamptz WHERE project_id = @project_id AND revoked_at IS NULL;
