-- +goose Up
-- 시스템 설정에 PDF 쪽당 추가 분석 시간을 더한다. 기존 행은 30초가 된다.

ALTER TABLE system_settings ADD COLUMN document_parse_timeout_per_page_seconds INTEGER DEFAULT '30' NOT NULL;

ALTER TABLE system_settings ADD CONSTRAINT system_settings_document_parse_timeout_per_page_seconds_range CHECK (document_parse_timeout_per_page_seconds BETWEEN 0 AND 600);
