-- name: FindUser :one
SELECT * FROM users WHERE id = @id;

-- name: FindUserByLogin :one
SELECT * FROM users WHERE login = @login;

-- name: LockUserByLogin :one
-- 로그인 시도 동안 실패 횟수를 다른 요청이 함께 바꾸지 못하게 잠근다.
SELECT * FROM users WHERE login = @login FOR UPDATE;

-- name: ListUsers :many
SELECT * FROM users ORDER BY login;

-- name: LockActiveAdmins :many
-- 마지막 시스템 관리자인지 확인하는 동안 다른 요청이 관리자를 줄이지 못하게 잠근다.
SELECT id FROM users WHERE is_system_admin AND is_active ORDER BY id FOR UPDATE;

-- name: InsertUser :one
-- 같은 로그인 ID가 있으면 만들지 않고 결과가 없다.
INSERT INTO users (id, login, display_name, password_hash, is_active, is_system_admin, failed_logins, created_at, updated_at)
VALUES (@id, @login, @display_name, @password_hash, true, @is_system_admin, 0, @now::timestamptz, @now::timestamptz)
ON CONFLICT (login) DO NOTHING
RETURNING *;

-- name: UpdateUser :one
-- NULL로 넘긴 항목은 바꾸지 않는다.
UPDATE users
SET display_name = COALESCE(sqlc.narg('display_name'), display_name),
    is_active = COALESCE(sqlc.narg('is_active'), is_active),
    is_system_admin = COALESCE(sqlc.narg('is_system_admin'), is_system_admin),
    updated_at = @now::timestamptz
WHERE id = @id
RETURNING *;

-- name: SetLoginFailures :exec
UPDATE users SET failed_logins = @failed_logins, locked_until = @locked_until WHERE id = @id;

-- name: SetPassword :execrows
-- 비밀번호를 바꾸고 로그인 잠금을 푼다.
UPDATE users
SET password_hash = @password_hash, failed_logins = 0, locked_until = NULL, updated_at = @now::timestamptz
WHERE id = @id;

-- name: InsertSession :exec
INSERT INTO user_sessions (id, token_hash, csrf_token, user_id, created_at, last_seen_at, expires_at)
VALUES (@id, @token_hash, @csrf_token, @user_id, @now::timestamptz, @now::timestamptz, @expires_at);

-- name: FindSession :one
SELECT sqlc.embed(s), sqlc.embed(u)
FROM user_sessions AS s
JOIN users AS u ON u.id = s.user_id
WHERE s.token_hash = @token_hash;

-- name: TouchSession :exec
UPDATE user_sessions SET last_seen_at = @now::timestamptz WHERE id = @id;

-- name: DeleteSession :exec
DELETE FROM user_sessions WHERE id = @id;

-- name: DeleteUserSessions :exec
-- keep_id가 NULL이면 사용자의 세션을 모두 지운다.
DELETE FROM user_sessions
WHERE user_id = @user_id AND (sqlc.narg('keep_id')::uuid IS NULL OR id <> sqlc.narg('keep_id')::uuid);
