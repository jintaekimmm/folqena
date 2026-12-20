-- +goose Up
-- 질문한 사용자가 답변마다 남긴 평가. 평가하지 않은 답변은 모두 NULL이다.

ALTER TABLE conversation_messages ADD COLUMN rating VARCHAR(8);
ALTER TABLE conversation_messages ADD COLUMN rating_reason VARCHAR(16);
ALTER TABLE conversation_messages ADD COLUMN rating_comment TEXT;
ALTER TABLE conversation_messages ADD COLUMN rated_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE conversation_messages ADD CONSTRAINT conversation_messages_rating_check
    CHECK (rating IS NOT NULL AND rating IN ('good', 'bad') AND rated_at IS NOT NULL
           OR rating IS NULL AND rating_reason IS NULL AND rating_comment IS NULL AND rated_at IS NULL);
ALTER TABLE conversation_messages ADD CONSTRAINT conversation_messages_rating_reason_check
    CHECK (rating_reason IN ('wrong', 'source', 'missing', 'other'));

CREATE INDEX ix_conversation_messages_rated_at ON conversation_messages (rated_at DESC) WHERE rating IS NOT NULL;
