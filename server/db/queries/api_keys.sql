-- name: FindUsableAPIKey :one
-- 폐기·만료되지 않았고 프로젝트가 삭제되지 않은 키를 해시로 찾는다.
SELECT k.id, k.project_id, k.created_by, k.last_used_at
FROM project_api_keys AS k
JOIN projects AS p ON p.id = k.project_id
WHERE k.key_hash = @key_hash
  AND k.revoked_at IS NULL
  AND (k.expires_at IS NULL OR k.expires_at > @now::timestamptz)
  AND p.deleted_at IS NULL;

-- name: TouchAPIKey :exec
-- 키의 마지막 사용 시각을 바꾼다.
UPDATE project_api_keys SET last_used_at = @now::timestamptz WHERE id = @id;
