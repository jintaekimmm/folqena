-- name: ListAgents :many
SELECT * FROM agents WHERE project_id = @project_id ORDER BY lower(name), id;

-- name: CountAgents :one
SELECT count(*) FROM agents WHERE project_id = @project_id;

-- name: FindAgent :one
SELECT * FROM agents WHERE id = @id AND project_id = @project_id;

-- name: InsertAgent :one
INSERT INTO agents (id, project_id, name, description, instructions, catalog_model_id, tools, max_model_calls,
                    document_ids, tags, created_at, updated_at)
VALUES (@id, @project_id, @name, @description, @instructions, sqlc.narg('catalog_model_id'), @tools, @max_model_calls,
        @document_ids, @tags, @now, @now)
RETURNING *;

-- name: UpdateAgent :one
UPDATE agents
SET name = @name, description = @description, instructions = @instructions, catalog_model_id = sqlc.narg('catalog_model_id'),
    tools = @tools, max_model_calls = @max_model_calls, document_ids = @document_ids, tags = @tags, updated_at = @now
WHERE id = @id AND project_id = @project_id
RETURNING *;

-- name: DeleteAgent :one
DELETE FROM agents WHERE id = @id AND project_id = @project_id RETURNING name;
