-- +goose Up
-- 문서에 사용자가 붙인 태그와, 채팅 질문마다 고른 검색 범위를 저장한다.

ALTER TABLE documents ADD COLUMN tags TEXT[] DEFAULT '{}' NOT NULL;
ALTER TABLE documents ADD CONSTRAINT documents_tags_check CHECK (cardinality(tags) <= 10);

-- NULL이면 프로젝트 전체에서 찾은 질문이다.
ALTER TABLE conversation_messages ADD COLUMN scope JSONB;
