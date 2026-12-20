package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/agents"
	"folqena/server/internal/answers"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

const (
	maxAgentName         = 50
	maxAgentDescription  = 200
	maxAgentInstructions = 2000
)

// agentDocumentView는 에이전트 범위로 고른 문서다. 지웠거나 분석이 끝나지 않았으면 이름이 null이다.
type agentDocumentView struct {
	ID       uuid.UUID `json:"id"`
	Filename *string   `json:"filename"`
}

// agentView는 에이전트 하나의 설정이다. model_id가 null이면 프로젝트의 답변 모델을 쓴다.
type agentView struct {
	ID            uuid.UUID           `json:"id"`
	Name          string              `json:"name"`
	Description   string              `json:"description"`
	Instructions  string              `json:"instructions"`
	ModelID       *uuid.UUID          `json:"model_id"`
	Tools         []string            `json:"tools"`
	MaxModelCalls int16               `json:"max_model_calls"`
	Documents     []agentDocumentView `json:"documents"`
	Tags          []string            `json:"tags"`
	UpdatedAt     httpapi.Timestamp   `json:"updated_at"`
}

// listAgents는 프로젝트의 에이전트를 이름순으로 돌려준다. 답에 영향을 주는 지시문을 구성원도 볼 수 있다.
func (h *Handler) listAgents(c *gin.Context, access projects.Access) {
	rows, names, err := h.options.Agents.List(c.Request.Context(), access.ProjectID)
	if err != nil {
		h.fail(c, err)
		return
	}

	items := make([]agentView, 0, len(rows))
	for _, row := range rows {
		view := agentView{
			ID: row.ID, Name: row.Name, Description: row.Description, Instructions: row.Instructions, ModelID: row.CatalogModelID,
			Tools: orEmpty(row.Tools), MaxModelCalls: row.MaxModelCalls, Documents: []agentDocumentView{}, Tags: orEmpty(row.Tags),
			UpdatedAt: httpapi.Timestamp(row.UpdatedAt),
		}
		for _, id := range row.DocumentIds {
			view.Documents = append(view.Documents, agentDocumentView{ID: id, Filename: optional(names[id])})
		}
		items = append(items, view)
	}
	c.PureJSON(http.StatusOK, gin.H{"items": items})
}

// readAgent는 에이전트 설정을 읽는다. 형식이 틀리면 422로 답하고 false를 돌려준다.
func readAgent(c *gin.Context) (agents.Definition, bool) {
	body := httpapi.ReadBody(c, "name", "description", "instructions", "model_id", "tools", "max_model_calls", "document_ids", "tags")
	body.Require("model_id")
	definition := agents.Definition{
		Name:          body.TrimmedText("name", maxAgentName),
		Description:   body.Text("description", 0, maxAgentDescription),
		Instructions:  body.TrimmedText("instructions", maxAgentInstructions),
		ModelID:       httpapi.Nullable(body, "model_id", func() uuid.UUID { return body.UUID("model_id") }),
		Tools:         body.Texts("tools", len(answers.ToolNames), maxAgentName),
		MaxModelCalls: int16(body.Integer("max_model_calls", answers.MinModelCalls, answers.MaxModelCalls)),
		DocumentIDs:   body.UUIDs("document_ids", maxScopeDocumentIDs),
		Tags:          body.Texts("tags", maxDocumentTags, maxTagLength),
	}
	for _, tool := range definition.Tools {
		if !answers.IsTool(tool) {
			body.Reject()
		}
	}

	return definition, body.Accepted(c)
}

// createAgent는 에이전트를 만들고 바뀐 목록을 돌려준다.
func (h *Handler) createAgent(c *gin.Context, access projects.Access) {
	definition, valid := readAgent(c)
	if !valid {
		return
	}

	if err := h.options.Agents.Create(c.Request.Context(), access.UserID, access.ProjectID, definition); err != nil {
		h.fail(c, err)
		return
	}
	h.listAgents(c, access)
}

// updateAgent는 에이전트의 설정을 모두 바꾸고 바뀐 목록을 돌려준다.
func (h *Handler) updateAgent(c *gin.Context, access projects.Access) {
	agentID, valid := pathID(c, "agent_id")
	if !valid {
		return
	}
	definition, valid := readAgent(c)
	if !valid {
		return
	}

	if err := h.options.Agents.Update(c.Request.Context(), access.UserID, access.ProjectID, agentID, definition); err != nil {
		h.fail(c, err)
		return
	}
	h.listAgents(c, access)
}

// deleteAgent는 에이전트를 지운다.
func (h *Handler) deleteAgent(c *gin.Context, access projects.Access) {
	agentID, valid := pathID(c, "agent_id")
	if !valid {
		return
	}

	if err := h.options.Agents.Delete(c.Request.Context(), access.UserID, access.ProjectID, agentID); err != nil {
		h.fail(c, err)
		return
	}
	c.Status(http.StatusNoContent)
}
