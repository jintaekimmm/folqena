-- name: CountDocuments :one
-- 삭제하지 않은 문서 수를 센다. filename_pattern이 NULL이면 이름으로 거르지 않는다.
SELECT count(*)
FROM documents
WHERE project_id = @project_id
  AND deleted_at IS NULL
  AND (sqlc.narg('filename_pattern')::text IS NULL
       OR filename ILIKE sqlc.narg('filename_pattern')::text ESCAPE '\');

-- name: ListDocuments :many
-- 삭제하지 않은 문서를 최근 올린 순으로 읽는다.
SELECT id, filename, status, created_at
FROM documents
WHERE project_id = @project_id
  AND deleted_at IS NULL
  AND (sqlc.narg('filename_pattern')::text IS NULL
       OR filename ILIKE sqlc.narg('filename_pattern')::text ESCAPE '\')
ORDER BY created_at DESC, id
LIMIT @row_limit OFFSET @row_offset;

-- name: FindDocument :one
-- 프로젝트가 소유한 삭제하지 않은 문서 하나를 읽는다.
SELECT id, filename, status, result_key
FROM documents
WHERE id = @id AND project_id = @project_id AND deleted_at IS NULL;

-- name: FindSearchableDocuments :many
-- 검색 결과 확인용: 같은 프로젝트의 삭제하지 않은 분석 완료 문서만 읽는다.
SELECT id, filename, result_key
FROM documents
WHERE id = ANY(@ids::uuid[])
  AND project_id = @project_id
  AND status IN ('succeeded', 'needs_review')
  AND deleted_at IS NULL;
