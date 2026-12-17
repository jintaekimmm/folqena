-- name: InsertAuditEvent :exec
INSERT INTO audit_events (id, actor_user_id, action, project_id, target_user_id, detail, created_at)
VALUES (@id, @actor_user_id, @action, @project_id, @target_user_id, @detail, @created_at);

-- name: CountAuditEvents :one
-- 조건은 ListAuditEvents와 같다.
SELECT count(*)
FROM audit_events AS e
LEFT JOIN users AS actor ON actor.id = e.actor_user_id
LEFT JOIN users AS target ON target.id = e.target_user_id
LEFT JOIN projects AS p ON p.id = e.project_id
WHERE (cardinality(@action_prefixes::text[]) = 0
       OR EXISTS (SELECT 1 FROM unnest(@action_prefixes::text[]) AS prefix WHERE starts_with(e.action, prefix)))
  AND (sqlc.narg('pattern')::text IS NULL
       OR actor.login ILIKE sqlc.narg('pattern')::text ESCAPE '\'
       OR target.login ILIKE sqlc.narg('pattern')::text ESCAPE '\'
       OR p.name ILIKE sqlc.narg('pattern')::text ESCAPE '\'
       OR e.action ILIKE sqlc.narg('pattern')::text ESCAPE '\');

-- name: ListAuditEvents :many
-- 새 기록부터 읽는다. action_prefixes가 비었거나 pattern이 NULL이면 그 조건으로 거르지 않는다.
SELECT e.action, actor.login AS actor_login, target.login AS target_login, p.name AS project_name, e.detail, e.created_at
FROM audit_events AS e
LEFT JOIN users AS actor ON actor.id = e.actor_user_id
LEFT JOIN users AS target ON target.id = e.target_user_id
LEFT JOIN projects AS p ON p.id = e.project_id
WHERE (cardinality(@action_prefixes::text[]) = 0
       OR EXISTS (SELECT 1 FROM unnest(@action_prefixes::text[]) AS prefix WHERE starts_with(e.action, prefix)))
  AND (sqlc.narg('pattern')::text IS NULL
       OR actor.login ILIKE sqlc.narg('pattern')::text ESCAPE '\'
       OR target.login ILIKE sqlc.narg('pattern')::text ESCAPE '\'
       OR p.name ILIKE sqlc.narg('pattern')::text ESCAPE '\'
       OR e.action ILIKE sqlc.narg('pattern')::text ESCAPE '\')
ORDER BY e.created_at DESC, e.id
LIMIT @row_limit OFFSET @row_offset;
