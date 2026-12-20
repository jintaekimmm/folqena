-- +goose Up
-- 답변할 때 출처의 원본 페이지 이미지를 모델에 함께 보낼지 프로젝트마다 정한다.

ALTER TABLE project_settings ADD COLUMN page_images BOOLEAN DEFAULT false NOT NULL;
