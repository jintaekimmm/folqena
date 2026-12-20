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
                                   citations, source_count, searches, expanded_terms, usage_run_id, created_at, scope,
                                   agent_id, agent_name)
VALUES (@id, @conversation_id, @position, @question, sqlc.narg('search_question'), @answer, @status, @mode,
        @citations, @source_count, @searches, @expanded_terms, @usage_run_id, @created_at, sqlc.narg('scope'),
        sqlc.narg('agent_id'), sqlc.narg('agent_name'))
RETURNING *;

-- name: TouchConversation :exec
-- 대화 갱신 시각을 바꾼다. title을 주면 제목도 바꾼다.
UPDATE conversations SET updated_at = @updated_at, title = coalesce(sqlc.narg('title'), title) WHERE id = @id;

-- name: SetMessageRating :one
-- 답변의 평가를 바꾼다. rating이 NULL이면 평가를 지운다. 대화의 소유는 호출자가 먼저 확인한다.
UPDATE conversation_messages
SET rating = sqlc.narg('rating')::text, rating_reason = sqlc.narg('reason'), rating_comment = sqlc.narg('comment'),
    rated_at = CASE WHEN sqlc.narg('rating')::text IS NULL THEN NULL ELSE clock_timestamp() END
WHERE id = @id AND conversation_id = @conversation_id
RETURNING *;

-- name: CountRatedMessages :many
-- 프로젝트에서 평가받은 답변을 평가별로 센다.
SELECT message.rating::text AS rating, count(*) AS total
FROM conversation_messages AS message
JOIN conversations AS conversation ON conversation.id = message.conversation_id
WHERE conversation.project_id = @project_id AND message.rating IS NOT NULL
GROUP BY message.rating;

-- name: ListRatedMessages :many
-- 프로젝트에서 평가받은 답변을 최근 평가 순으로 한 쪽 읽는다. rating이 NULL이면 거르지 않는다.
SELECT sqlc.embed(message)
FROM conversation_messages AS message
JOIN conversations AS conversation ON conversation.id = message.conversation_id
WHERE conversation.project_id = @project_id AND message.rating IS NOT NULL
  AND (sqlc.narg('rating')::text IS NULL OR message.rating = sqlc.narg('rating')::text)
ORDER BY message.rated_at DESC, message.id
OFFSET @page_offset LIMIT @page_limit;
