package webapi

import (
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

// apiKeyView는 API 키 한 개다. 원문과 해시는 넣지 않고 구분용 앞부분만 넣는다.
type apiKeyView struct {
	ID         uuid.UUID          `json:"id"`
	Name       string             `json:"name"`
	Prefix     string             `json:"prefix"`
	Role       string             `json:"role"`
	CreatedAt  httpapi.Timestamp  `json:"created_at"`
	ExpiresAt  *httpapi.Timestamp `json:"expires_at"`
	LastUsedAt *httpapi.Timestamp `json:"last_used_at"`
	RevokedAt  *httpapi.Timestamp `json:"revoked_at"`
}

// createdAPIKeyView는 새로 만든 키다. Key 원문은 이 응답에서만 돌려준다.
type createdAPIKeyView struct {
	apiKeyView
	Key string `json:"key"`
}

// viewAPIKey는 키를 응답 모양으로 바꾼다.
func viewAPIKey(key sqlcgen.ProjectApiKey) apiKeyView {
	return apiKeyView{
		ID:         key.ID,
		Name:       key.Name,
		Prefix:     key.Prefix,
		Role:       key.Role,
		CreatedAt:  httpapi.Timestamp(key.CreatedAt),
		ExpiresAt:  httpapi.OptionalTimestamp(key.ExpiresAt),
		LastUsedAt: httpapi.OptionalTimestamp(key.LastUsedAt),
		RevokedAt:  httpapi.OptionalTimestamp(key.RevokedAt),
	}
}

// listAPIKeys는 폐기한 키를 포함해 프로젝트의 키를 돌려준다.
func (h *Handler) listAPIKeys(c *gin.Context, access projects.Access) {
	keys, err := h.options.Projects.APIKeys(c.Request.Context(), access.ProjectID)
	if err != nil {
		h.fail(c, err)
		return
	}

	views := make([]apiKeyView, 0, len(keys))
	for _, key := range keys {
		views = append(views, viewAPIKey(key))
	}
	c.PureJSON(http.StatusOK, views)
}

// createAPIKey는 새 키를 만들고 원문을 한 번만 돌려준다.
func (h *Handler) createAPIKey(c *gin.Context, access projects.Access) {
	body := httpapi.ReadBody(c, "name", "role", "expires_in_days")
	input := projects.NewAPIKey{
		Name:          strings.TrimSpace(body.VisibleText("name", 100)),
		Role:          projects.Role(body.Choice("role", string(projects.Viewer), string(projects.Member))),
		ExpiresInDays: httpapi.Nullable(body, "expires_in_days", func() int32 { return body.Integer("expires_in_days", 1, 365) }),
	}
	if !body.Accepted(c) {
		return
	}

	key, rawKey, err := h.options.Projects.CreateAPIKey(c.Request.Context(), access, input)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusCreated, createdAPIKeyView{apiKeyView: viewAPIKey(key), Key: rawKey})
}

// revokeAPIKey는 키를 폐기한다.
func (h *Handler) revokeAPIKey(c *gin.Context, access projects.Access) {
	keyID, valid := pathID(c, "key_id")
	if !valid {
		return
	}

	if err := h.options.Projects.RevokeAPIKey(c.Request.Context(), access, keyID); err != nil {
		h.fail(c, err)
		return
	}

	c.Status(http.StatusNoContent)
}
