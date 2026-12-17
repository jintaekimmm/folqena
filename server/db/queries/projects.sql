-- name: FindProjectSynonyms :one
-- 프로젝트 동의어 묶음(JSON 배열의 배열)을 읽는다. 설정 행이 없으면 결과가 없다.
SELECT synonyms FROM project_settings WHERE project_id = @project_id;

-- name: FindProjectAccess :one
-- 삭제하지 않은 프로젝트의 보관 시각과 사용자의 역할을 읽는다. 구성원이 아니면 role이 NULL이다.
SELECT p.archived_at, m.role
FROM projects AS p
LEFT JOIN project_members AS m ON m.project_id = p.id AND m.user_id = @user_id
WHERE p.id = @project_id AND p.deleted_at IS NULL;

-- name: ListProjects :many
-- 삭제하지 않은 프로젝트를 이름순으로 읽는다. include_all이 거짓이면 구성원인 프로젝트만 읽는다.
-- project_id가 NULL이 아니면 그 프로젝트만 읽는다. 문서 수는 삭제하지 않은 문서만 센다.
SELECT sqlc.embed(p),
       m.role AS member_role,
       EXISTS (SELECT 1 FROM project_pins AS pin WHERE pin.project_id = p.id AND pin.user_id = @user_id) AS pinned,
       (SELECT count(*) FROM documents AS d WHERE d.project_id = p.id AND d.deleted_at IS NULL) AS document_count,
       (SELECT count(*) FROM project_members AS other WHERE other.project_id = p.id) AS member_count
FROM projects AS p
LEFT JOIN project_members AS m ON m.project_id = p.id AND m.user_id = @user_id
WHERE p.deleted_at IS NULL
  AND (@include_all::boolean OR m.role IS NOT NULL)
  AND (sqlc.narg('project_id')::uuid IS NULL OR p.id = sqlc.narg('project_id')::uuid)
ORDER BY p.name, p.id;

-- name: LockProject :one
-- 삭제하지 않은 프로젝트를 잠근다. 프로젝트·구성원·API 키 변경이 서로 겹치지 않게 한다.
SELECT * FROM projects WHERE id = @id AND deleted_at IS NULL FOR NO KEY UPDATE;

-- name: InsertProject :exec
INSERT INTO projects (id, name, description, icon, color, created_at, updated_at)
VALUES (@id, @name, @description, @icon, @color, @now::timestamptz, @now::timestamptz);

-- name: UpdateProject :exec
UPDATE projects
SET name = @name, description = @description, icon = @icon, color = @color, updated_at = @now::timestamptz
WHERE id = @id;

-- name: SetProjectArchived :exec
-- archived_at이 NULL이면 보관을 푼다.
UPDATE projects SET archived_at = @archived_at, updated_at = @now::timestamptz WHERE id = @id;

-- name: MarkProjectDeleted :exec
UPDATE projects SET deleted_at = @now::timestamptz, updated_at = @now::timestamptz WHERE id = @id;

-- name: CancelProjectDocuments :exec
-- 끝나지 않은 문서 처리를 취소해 늦은 결과가 게시되지 않게 한다.
UPDATE documents
SET status = 'cancelled', claim_token = NULL, lease_until = NULL, updated_at = @now::timestamptz
WHERE project_id = @project_id AND status IN ('uploading', 'queued', 'running');

-- name: MarkProjectDocumentsDeleted :exec
UPDATE documents
SET deleted_at = @now::timestamptz, search_data_removed = true, updated_at = @now::timestamptz
WHERE project_id = @project_id AND deleted_at IS NULL;

-- name: DeleteProjectConversations :exec
DELETE FROM conversations WHERE project_id = @project_id;

-- name: DeleteProjectPins :exec
DELETE FROM project_pins WHERE project_id = @project_id;

-- name: DeleteProjectMembers :exec
DELETE FROM project_members WHERE project_id = @project_id;

-- name: PinProject :exec
INSERT INTO project_pins (user_id, project_id, created_at)
VALUES (@user_id, @project_id, @now::timestamptz)
ON CONFLICT DO NOTHING;

-- name: UnpinProject :exec
DELETE FROM project_pins WHERE user_id = @user_id AND project_id = @project_id;

-- name: ListProjectMembers :many
SELECT u.id, u.login, u.display_name, u.is_active, m.role
FROM project_members AS m
JOIN users AS u ON u.id = m.user_id
WHERE m.project_id = @project_id
ORDER BY u.login;

-- name: FindProjectMember :one
SELECT u.id, u.login, u.display_name, u.is_active, m.role
FROM project_members AS m
JOIN users AS u ON u.id = m.user_id
WHERE m.project_id = @project_id AND m.user_id = @user_id;

-- name: CountProjectAdmins :one
SELECT count(*) FROM project_members WHERE project_id = @project_id AND role = 'admin';

-- name: InsertProjectMember :execrows
-- 이미 구성원이면 바꾸지 않고 0행이다.
INSERT INTO project_members (project_id, user_id, role, created_at)
VALUES (@project_id, @user_id, @role, @now::timestamptz)
ON CONFLICT DO NOTHING;

-- name: UpdateProjectMemberRole :exec
UPDATE project_members SET role = @role WHERE project_id = @project_id AND user_id = @user_id;

-- name: DeleteProjectMember :exec
DELETE FROM project_members WHERE project_id = @project_id AND user_id = @user_id;
