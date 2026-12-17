-- name: FindProjectSynonyms :one
-- 프로젝트 동의어 묶음(JSON 배열의 배열)을 읽는다. 설정 행이 없으면 결과가 없다.
SELECT synonyms FROM project_settings WHERE project_id = @project_id;
