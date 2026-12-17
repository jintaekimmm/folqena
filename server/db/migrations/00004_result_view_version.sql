-- +goose Up
-- 분석 결과 파일에 저장한 화면용 항목의 버전을 더한다.
-- NULL은 아직 만들지 않은 결과, 0은 저장된 결과가 잘못되어 만들 수 없는 문서다.

ALTER TABLE documents ADD COLUMN result_view_version INTEGER;

ALTER TABLE documents ADD CONSTRAINT documents_result_view_version_check CHECK (result_view_version >= 0);
