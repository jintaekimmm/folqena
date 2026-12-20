-- name: CountDocuments :one
-- 조건에 맞는 문서 수를 센다. deleted가 참이면 삭제한 문서만, 거짓이면 삭제하지 않은 문서만 본다.
-- filename_pattern·statuses·tag가 NULL이면 그 조건으로 거르지 않는다.
SELECT count(*)
FROM documents
WHERE project_id = @project_id
  AND (deleted_at IS NOT NULL) = @deleted::boolean
  AND (sqlc.narg('filename_pattern')::text IS NULL
       OR filename ILIKE sqlc.narg('filename_pattern')::text ESCAPE '\')
  AND (sqlc.narg('statuses')::text[] IS NULL OR status = ANY(sqlc.narg('statuses')::text[]))
  AND (sqlc.narg('tag')::text IS NULL OR sqlc.narg('tag')::text = ANY(tags));

-- name: ListDocuments :many
-- CountDocuments와 같은 조건의 문서를 최근 올린 순으로 읽는다.
SELECT *
FROM documents
WHERE project_id = @project_id
  AND (deleted_at IS NOT NULL) = @deleted::boolean
  AND (sqlc.narg('filename_pattern')::text IS NULL
       OR filename ILIKE sqlc.narg('filename_pattern')::text ESCAPE '\')
  AND (sqlc.narg('statuses')::text[] IS NULL OR status = ANY(sqlc.narg('statuses')::text[]))
  AND (sqlc.narg('tag')::text IS NULL OR sqlc.narg('tag')::text = ANY(tags))
ORDER BY created_at DESC, id
LIMIT @row_limit OFFSET @row_offset;

-- name: CountDocumentsByStatus :many
SELECT status, count(*) AS total
FROM documents
WHERE project_id = @project_id AND (deleted_at IS NOT NULL) = @deleted::boolean
GROUP BY status;

-- name: FindDocument :one
-- 프로젝트가 소유한 문서 하나를 읽는다. 삭제한 문서도 돌려주므로 deleted_at은 호출자가 확인한다.
SELECT * FROM documents WHERE id = @id AND project_id = @project_id;

-- name: LockDocument :one
-- FindDocument와 같고, 트랜잭션이 끝날 때까지 다른 변경을 막는다.
SELECT * FROM documents WHERE id = @id AND project_id = @project_id FOR NO KEY UPDATE;

-- name: FindDocumentByJob :one
SELECT * FROM documents WHERE job_id = @job_id AND project_id = @project_id;

-- name: FindDocumentByIdempotencyKey :one
SELECT * FROM documents WHERE project_id = @project_id AND idempotency_key = @idempotency_key;

-- name: FindSameFileDocuments :many
-- 내용이 같고 삭제하지 않은 다른 문서를 오래된 순으로 찾는다.
SELECT id
FROM documents
WHERE project_id = @project_id AND checksum = @checksum AND id <> @exclude_id AND deleted_at IS NULL
ORDER BY created_at
LIMIT @row_limit;

-- name: InsertUploadingDocument :execrows
-- 원본을 저장하기 전에 문서를 예약한다. 같은 멱등성 키가 이미 있으면 바꾸지 않고 0행이다.
INSERT INTO documents (id, job_id, project_id, idempotency_key, filename, checksum, size_bytes, object_key, status, attempts)
VALUES (@id, @job_id, @project_id, @idempotency_key, @filename, @checksum, @size_bytes, @object_key, 'uploading', 0)
ON CONFLICT ON CONSTRAINT uq_documents_project_idempotency DO NOTHING;

-- name: QueueUploadedDocument :exec
-- 원본을 저장한 문서를 worker가 처리하게 한다. 그사이 취소·삭제됐으면 바꾸지 않는다.
UPDATE documents SET status = 'queued' WHERE id = @id AND status = 'uploading';

-- name: CancelDocumentJob :exec
-- 끝나지 않은 작업만 취소하고 worker가 늦은 결과를 게시하지 못하게 한다.
UPDATE documents
SET status = 'cancelled', claim_token = NULL, lease_until = NULL, updated_at = clock_timestamp()
WHERE job_id = @job_id AND project_id = @project_id AND status IN ('uploading', 'queued', 'running');

-- name: MarkDocumentDeleted :one
-- 삭제로 표시하고 끝나지 않은 처리는 취소한다.
UPDATE documents
SET deleted_at = clock_timestamp(),
    search_data_removed = @search_data_removed::boolean,
    status = CASE WHEN status IN ('uploading', 'queued', 'running') THEN 'cancelled' ELSE status END,
    claim_token = NULL,
    lease_until = NULL,
    updated_at = clock_timestamp()
WHERE id = @id
RETURNING *;

-- name: MarkDocumentRestored :one
UPDATE documents
SET deleted_at = NULL, search_data_removed = NULL, updated_at = clock_timestamp()
WHERE id = @id
RETURNING *;

-- name: RequeueSearchIndexJobs :exec
-- 문서의 모든 세대 색인 작업을 다시 대기시켜 worker가 삭제·복원 상태를 색인에 반영하게 한다.
UPDATE search_index_jobs
SET status = 'queued', attempts = 0, error_code = NULL, claim_token = NULL, lease_until = NULL,
    next_attempt_at = clock_timestamp(), updated_at = clock_timestamp()
WHERE document_id = @document_id;

-- name: RequeueDocument :one
-- 처리가 끝난 문서를 다시 대기시킨다. 이미 대기·처리 중이면 행을 돌려주지 않는다.
UPDATE documents
SET status = 'queued', attempts = 0, error_code = NULL, claim_token = NULL, lease_until = NULL,
    next_attempt_at = clock_timestamp(), updated_at = clock_timestamp()
WHERE id = @id AND status IN ('succeeded', 'needs_review', 'failed', 'cancelled')
RETURNING *;

-- name: FindSearchableDocuments :many
-- 검색 결과 확인용: 같은 프로젝트의 삭제하지 않은 분석 완료 문서만 읽는다.
SELECT id, filename, status, result_key
FROM documents
WHERE id = ANY(@ids::uuid[])
  AND project_id = @project_id
  AND status IN ('succeeded', 'needs_review')
  AND deleted_at IS NULL;

-- name: SetDocumentTags :one
UPDATE documents SET tags = @tags::text[], updated_at = clock_timestamp()
WHERE id = @id
RETURNING *;

-- name: ListDocumentTags :many
-- 삭제하지 않은 문서에 붙은 태그와 문서 수를 글자 코드 순(한글은 가나다순)으로 센다.
SELECT tag::text AS tag, count(*) AS total
FROM documents, unnest(tags) AS tag
WHERE project_id = @project_id AND deleted_at IS NULL
GROUP BY tag
ORDER BY tag COLLATE "C"
LIMIT @row_limit;

-- name: FindDocumentsInScope :many
-- 검색 범위에 드는 문서를 읽는다. NULL인 조건으로는 거르지 않고, 태그는 하나라도 있으면 맞는 것으로 본다.
SELECT id, filename
FROM documents
WHERE project_id = @project_id
  AND status IN ('succeeded', 'needs_review')
  AND deleted_at IS NULL
  AND (sqlc.narg('ids')::uuid[] IS NULL OR id = ANY(sqlc.narg('ids')::uuid[]))
  AND (sqlc.narg('tags')::text[] IS NULL OR tags && sqlc.narg('tags')::text[])
  AND (sqlc.narg('uploaded_from')::timestamptz IS NULL OR created_at >= sqlc.narg('uploaded_from')::timestamptz)
  AND (sqlc.narg('uploaded_before')::timestamptz IS NULL OR created_at < sqlc.narg('uploaded_before')::timestamptz)
ORDER BY created_at DESC, id
LIMIT @row_limit;
