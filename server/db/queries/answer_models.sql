-- name: FindAnswerModelSetting :one
-- 시스템 기본 답변 모델과 답변 방식 선택을 읽는다. 관리자가 바꾼 적이 없으면 결과가 없다.
SELECT source, kind, scope, endpoint, model, has_api_key, answer_mode, updated_at
FROM answer_model_settings
WHERE id = 1;

-- name: SaveAnswerModel :exec
-- 시스템 기본 답변 모델을 바꾼다. 답변 방식은 그대로 둔다.
INSERT INTO answer_model_settings (id, source, kind, scope, endpoint, model, has_api_key, updated_at)
VALUES (1, @source, sqlc.narg('kind'), sqlc.narg('scope'), sqlc.narg('endpoint'), sqlc.narg('model'), @has_api_key, @updated_at)
ON CONFLICT (id) DO UPDATE
SET source = excluded.source, kind = excluded.kind, scope = excluded.scope, endpoint = excluded.endpoint,
    model = excluded.model, has_api_key = excluded.has_api_key, updated_at = excluded.updated_at;

-- name: SaveAnswerMode :exec
-- 시스템 기본 답변 방식을 바꾼다. NULL이면 서버 설정값을 쓴다. 답변 모델 선택은 그대로 둔다.
INSERT INTO answer_model_settings (id, source, has_api_key, answer_mode, updated_at)
VALUES (1, 'default', false, sqlc.narg('answer_mode'), @updated_at)
ON CONFLICT (id) DO UPDATE SET answer_mode = excluded.answer_mode, updated_at = excluded.updated_at;

-- name: RecordAnswerModelChange :exec
-- 방금 저장한 선택을 변경 이력에 더한다.
INSERT INTO answer_model_changes (id, source, kind, scope, endpoint, model, has_api_key, answer_mode, changed_at)
SELECT @change_id::uuid, s.source, s.kind, s.scope, s.endpoint, s.model, s.has_api_key, s.answer_mode, s.updated_at
FROM answer_model_settings AS s
WHERE s.id = 1;

-- name: ListAnswerModelChanges :many
-- 최근 변경 다섯 건을 읽는다.
SELECT source, kind, scope, endpoint, model, has_api_key, answer_mode, changed_at
FROM answer_model_changes
ORDER BY changed_at DESC
LIMIT 5;

-- name: ListCatalogModels :many
-- 프로젝트가 고를 수 있는 모델을 이름순으로 읽는다.
SELECT * FROM model_catalog ORDER BY display_name;

-- name: FindCatalogModel :one
SELECT * FROM model_catalog WHERE id = @id;

-- name: InsertCatalogModel :one
INSERT INTO model_catalog (id, display_name, gateway_name, kind, scope, endpoint, model, has_api_key, created_at)
VALUES (@id, @display_name, @gateway_name, @kind, @scope, @endpoint, @model, @has_api_key, @created_at)
RETURNING *;

-- name: DeleteCatalogModel :exec
-- 모델을 지운다. 이 모델을 고른 프로젝트는 외래 키 규칙으로 시스템 기본으로 돌아간다.
DELETE FROM model_catalog WHERE id = @id;

-- name: FindProjectChoice :one
-- 프로젝트가 고른 답변 모델·방식을 읽는다. 저장한 적이 없으면 결과가 없다.
SELECT s.catalog_model_id, s.answer_mode, s.query_expansion, s.page_images, m.gateway_name
FROM project_settings AS s
LEFT JOIN model_catalog AS m ON m.id = s.catalog_model_id
WHERE s.project_id = @project_id;

-- name: SaveProjectChoice :exec
INSERT INTO project_settings (project_id, catalog_model_id, answer_mode, query_expansion, page_images, updated_at)
VALUES (@project_id, sqlc.narg('catalog_model_id'), sqlc.narg('answer_mode'), @query_expansion, @page_images, @updated_at)
ON CONFLICT (project_id) DO UPDATE
SET catalog_model_id = excluded.catalog_model_id, answer_mode = excluded.answer_mode,
    query_expansion = excluded.query_expansion, page_images = excluded.page_images, updated_at = excluded.updated_at;

-- name: SaveProjectSynonyms :exec
INSERT INTO project_settings (project_id, synonyms, updated_at)
VALUES (@project_id, @synonyms, @updated_at)
ON CONFLICT (project_id) DO UPDATE SET synonyms = excluded.synonyms, updated_at = excluded.updated_at;
