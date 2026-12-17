-- +goose Up
-- 분석 중인 문서의 진행 쪽수를 더한다. 쪽수를 모르는 형식과 기존 행은 NULL이다.

ALTER TABLE documents ADD COLUMN parse_pages_done INTEGER;

ALTER TABLE documents ADD COLUMN parse_pages_total INTEGER;

ALTER TABLE documents ADD CONSTRAINT documents_parse_progress_check CHECK (parse_pages_done IS NULL OR (parse_pages_total IS NOT NULL AND parse_pages_done BETWEEN 0 AND parse_pages_total));
