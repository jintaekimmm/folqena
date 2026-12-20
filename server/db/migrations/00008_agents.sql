-- +goose Up
-- 프로젝트 관리자가 만드는 채팅 에이전트와, 에이전트로 물은 질문의 기록.

CREATE TABLE agents (
    id UUID NOT NULL,
    project_id UUID NOT NULL,
    name VARCHAR(50) NOT NULL,
    description VARCHAR(200) DEFAULT '' NOT NULL,
    instructions TEXT NOT NULL,
    -- NULL이면 프로젝트의 답변 모델을 쓴다.
    catalog_model_id UUID,
    tools TEXT[] NOT NULL,
    max_model_calls SMALLINT NOT NULL,
    -- 문서와 태그가 모두 비어 있으면 프로젝트 전체에서 찾는다.
    document_ids UUID[] DEFAULT '{}' NOT NULL,
    tags TEXT[] DEFAULT '{}' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE CASCADE,
    FOREIGN KEY (catalog_model_id) REFERENCES model_catalog (id) ON DELETE SET NULL,
    CONSTRAINT agents_tools_check CHECK (tools <@ ARRAY['search_documents', 'read_neighbors']),
    CONSTRAINT agents_max_model_calls_check CHECK (max_model_calls BETWEEN 2 AND 6)
);

CREATE UNIQUE INDEX uq_agents_project_name ON agents (project_id, lower(name));

-- 에이전트를 지워도 어떤 에이전트의 답이었는지 보이도록 이름을 함께 남긴다.
ALTER TABLE conversation_messages ADD COLUMN agent_id UUID REFERENCES agents (id) ON DELETE SET NULL;
ALTER TABLE conversation_messages ADD COLUMN agent_name VARCHAR(50);
CREATE INDEX ix_conversation_messages_agent_id ON conversation_messages (agent_id) WHERE agent_id IS NOT NULL;
