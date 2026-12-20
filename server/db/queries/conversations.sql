-- name: CountConversations :one
SELECT count(*) FROM conversations WHERE project_id = @project_id AND user_id = @user_id;

-- name: ListConversations :many
-- 사용자의 프로젝트 대화를 최근 순으로 한 쪽 읽는다.
SELECT * FROM conversations
WHERE project_id = @project_id AND user_id = @user_id
ORDER BY updated_at DESC, id
OFFSET @page_offset LIMIT @page_limit;

-- name: InsertConversation :one
INSERT INTO conversations (id, project_id, user_id, title, created_at, updated_at)
VALUES (@id, @project_id, @user_id, @title, @created_at, @created_at)
RETURNING *;

-- name: FindConversation :one
-- 만든 사용자의 대화만 찾는다.
SELECT * FROM conversations WHERE id = @id AND project_id = @project_id AND user_id = @user_id;

-- name: DeleteConversation :exec
-- 대화와 메시지를 지운다. 사용량 기록은 남는다.
DELETE FROM conversations WHERE id = @id;

-- name: ListConversationMessages :many
SELECT * FROM conversation_messages WHERE conversation_id = @conversation_id ORDER BY position;

-- name: CountConversationMessages :one
SELECT count(*) FROM conversation_messages WHERE conversation_id = @conversation_id;

-- name: ListRecentMessages :many
-- 최근 메시지를 새것부터 읽는다.
SELECT question, answer FROM conversation_messages
WHERE conversation_id = @conversation_id
ORDER BY position DESC
LIMIT @message_limit;

-- name: InsertConversationMessage :one
INSERT INTO conversation_messages (id, conversation_id, position, question, search_question, answer, status, mode,
                                   citations, source_count, searches, expanded_terms, usage_run_id, created_at, scope)
VALUES (@id, @conversation_id, @position, @question, sqlc.narg('search_question'), @answer, @status, @mode,
        @citations, @source_count, @searches, @expanded_terms, @usage_run_id, @created_at, sqlc.narg('scope'))
RETURNING *;

-- name: TouchConversation :exec
-- 대화 갱신 시각을 바꾼다. title을 주면 제목도 바꾼다.
UPDATE conversations SET updated_at = @updated_at, title = coalesce(sqlc.narg('title'), title) WHERE id = @id;
