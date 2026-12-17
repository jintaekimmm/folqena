package webapi

import (
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/accounts"
	"folqena/server/internal/answermodels"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/httpapi"
)

const (
	maxDisplayNameLength = 100
	maxModelNameLength   = 128
	maxHostLength        = 253
	maxBaseURLLength     = 512
	maxModelKeyLength    = 512
	maxPort              = 65535
)

// customModelFields는 모델 접속 설정이 받는 항목이다.
var customModelFields = []string{"kind", "scope", "model", "host", "port", "tls", "base_url", "api_key"}

// modelChangeView는 시스템 기본 변경 이력 한 건이다. 접속 키는 유무만 보여 준다.
type modelChangeView struct {
	Source     string            `json:"source"`
	Kind       *string           `json:"kind"`
	Scope      *string           `json:"scope"`
	Endpoint   *string           `json:"endpoint"`
	Model      *string           `json:"model"`
	HasAPIKey  bool              `json:"has_api_key"`
	AnswerMode *string           `json:"answer_mode"`
	ChangedAt  httpapi.Timestamp `json:"changed_at"`
}

// answerModelView는 시스템 기본 답변 모델·방식과 서버 정책이다. 답변 모델이 없으면 이름이 null이다.
type answerModelView struct {
	Source              string             `json:"source"`
	GatewayModel        *string            `json:"gateway_model"`
	DefaultGatewayModel *string            `json:"default_gateway_model"`
	Kind                *string            `json:"kind"`
	Scope               *string            `json:"scope"`
	Endpoint            *string            `json:"endpoint"`
	Model               *string            `json:"model"`
	HasAPIKey           bool               `json:"has_api_key"`
	UpdatedAt           *httpapi.Timestamp `json:"updated_at"`
	ExternalAllowed     bool               `json:"external_allowed"`
	AnswerMode          string             `json:"answer_mode"`
	AnswerModeIsDefault bool               `json:"answer_mode_is_default"`
	DefaultAnswerMode   string             `json:"default_answer_mode"`
	RecentChanges       []modelChangeView  `json:"recent_changes"`
}

// catalogModelView는 프로젝트가 고를 수 있는 모델 하나다. 접속 키는 유무만 보여 준다.
type catalogModelView struct {
	ID          uuid.UUID         `json:"id"`
	DisplayName string            `json:"display_name"`
	Kind        string            `json:"kind"`
	Scope       string            `json:"scope"`
	Endpoint    string            `json:"endpoint"`
	Model       string            `json:"model"`
	HasAPIKey   bool              `json:"has_api_key"`
	CreatedAt   httpapi.Timestamp `json:"created_at"`
}

// modelAdmin은 시스템 관리자이고 이 설치에서 모델을 관리할 수 있을 때만 run을 실행한다.
func (h *Handler) modelAdmin(run sessionHandler) gin.HandlerFunc {
	return h.systemAdmin(func(c *gin.Context, session accounts.Session) {
		if !h.options.AnswerSettings.Enabled || h.options.AnswerSettings.MasterKey == "" {
			httpapi.Refuse(c, http.StatusNotFound, "ADMIN_DISABLED")
			return
		}

		run(c, session)
	})
}

// optional은 빈 문자열을 JSON null로 쓰도록 바꾼다.
func optional(text string) *string {
	if text == "" {
		return nil
	}

	return &text
}

// showAnswerModel은 시스템 기본 답변 모델과 최근 변경을 돌려준다.
func (h *Handler) showAnswerModel(c *gin.Context, _ accounts.Session) {
	overview, err := h.options.Models.Overview(c.Request.Context())
	if err != nil {
		h.fail(c, err)
		return
	}

	policy := h.options.AnswerSettings
	view := answerModelView{
		Source:              "default",
		GatewayModel:        optional(overview.System.Model),
		DefaultGatewayModel: optional(policy.DefaultModel),
		ExternalAllowed:     policy.ExternalAllowed,
		AnswerMode:          overview.System.Mode,
		AnswerModeIsDefault: true,
		DefaultAnswerMode:   policy.DefaultMode,
		RecentChanges:       make([]modelChangeView, 0, len(overview.Changes)),
	}
	if setting := overview.System.Setting; setting != nil {
		view.UpdatedAt = httpapi.OptionalTimestamp(&setting.UpdatedAt)
		view.AnswerModeIsDefault = setting.AnswerMode == nil
		if overview.System.IsCustom() {
			view.Source = setting.Source
			view.Kind, view.Scope, view.Endpoint = setting.Kind, setting.Scope, setting.Endpoint
			view.Model, view.HasAPIKey = setting.Model, setting.HasApiKey
		}
	}
	for _, change := range overview.Changes {
		view.RecentChanges = append(view.RecentChanges, modelChangeView{
			Source: change.Source, Kind: change.Kind, Scope: change.Scope, Endpoint: change.Endpoint, Model: change.Model,
			HasAPIKey: change.HasApiKey, AnswerMode: change.AnswerMode, ChangedAt: httpapi.Timestamp(change.ChangedAt),
		})
	}
	c.PureJSON(http.StatusOK, view)
}

// readCustomModel은 모델 접속 설정을 읽는다. 형식이 틀리면 본문을 잘못된 입력으로 표시한다.
func readCustomModel(body *httpapi.Body) answermodels.Custom {
	custom := answermodels.Custom{
		Kind:    body.Choice("kind", answermodels.KindOllama, answermodels.KindOpenAI, answermodels.KindAnthropic),
		Scope:   body.Choice("scope", answermodels.ScopeInternal, answermodels.ScopeExternal),
		Model:   body.TrimmedText("model", maxModelNameLength),
		Host:    optionalText(body, "host", maxHostLength),
		TLS:     httpapi.WithDefault(body, "tls", false, func() bool { return body.Flag("tls") }),
		BaseURL: optionalText(body, "base_url", maxBaseURLLength),
		APIKey:  optionalText(body, "api_key", maxModelKeyLength),
	}
	if port := httpapi.Nullable(body, "port", func() int32 { return body.Integer("port", 1, maxPort) }); port != nil {
		custom.Port = *port
	}
	if !custom.IsValid() {
		body.Reject()
	}

	return custom
}

// optionalText는 없거나 null이면 빈 문자열로 읽고 앞뒤 공백을 뺀다.
func optionalText(body *httpapi.Body, name string, maximum int) string {
	text := httpapi.Nullable(body, name, func() string { return body.Text(name, 0, maximum) })
	if text == nil {
		return ""
	}

	return strings.TrimSpace(*text)
}

// setAnswerModel은 모델을 등록·시험하고 시스템 기본으로 쓴다.
func (h *Handler) setAnswerModel(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, customModelFields...)
	custom := readCustomModel(body)
	if !body.Accepted(c) {
		return
	}

	if err := h.options.Models.SetSystemModel(c.Request.Context(), httpapi.RequestID(c), session.User.ID, custom); err != nil {
		h.fail(c, err)
		return
	}
	h.showAnswerModel(c, session)
}

// resetAnswerModel은 서버 설정의 기본 모델로 되돌린다.
func (h *Handler) resetAnswerModel(c *gin.Context, session accounts.Session) {
	if err := h.options.Models.ResetSystemModel(c.Request.Context(), httpapi.RequestID(c), session.User.ID); err != nil {
		h.fail(c, err)
		return
	}
	h.showAnswerModel(c, session)
}

// readAnswerMode는 답변 방식을 읽는다. null은 기본값을 쓴다는 뜻이며 항목 자체는 있어야 한다.
func readAnswerMode(body *httpapi.Body, name string) *string {
	body.Require(name)

	return httpapi.Nullable(body, name, func() string {
		return body.Choice(name, answermodels.ModeRAG, answermodels.ModeAgentic)
	})
}

// setAnswerMode는 시스템 기본 답변 방식을 바꾼다.
func (h *Handler) setAnswerMode(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "mode")
	mode := readAnswerMode(body, "mode")
	if !body.Accepted(c) {
		return
	}

	if err := h.options.Models.SetSystemMode(c.Request.Context(), httpapi.RequestID(c), session.User.ID, mode); err != nil {
		h.fail(c, err)
		return
	}
	h.showAnswerModel(c, session)
}

// viewCatalogModel은 모델을 응답 모양으로 바꾼다.
func viewCatalogModel(entry sqlcgen.ModelCatalog) catalogModelView {
	return catalogModelView{
		ID: entry.ID, DisplayName: entry.DisplayName, Kind: entry.Kind, Scope: entry.Scope, Endpoint: entry.Endpoint,
		Model: entry.Model, HasAPIKey: entry.HasApiKey, CreatedAt: httpapi.Timestamp(entry.CreatedAt),
	}
}

// listCatalogModels는 프로젝트가 고를 수 있는 모델을 돌려준다.
func (h *Handler) listCatalogModels(c *gin.Context, _ accounts.Session) {
	entries, err := h.options.Models.Catalog(c.Request.Context())
	if err != nil {
		h.fail(c, err)
		return
	}

	views := make([]catalogModelView, 0, len(entries))
	for _, entry := range entries {
		views = append(views, viewCatalogModel(entry))
	}
	c.PureJSON(http.StatusOK, views)
}

// addCatalogModel은 모델을 등록·시험하고 목록에 더한다.
func (h *Handler) addCatalogModel(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "display_name", "config")
	displayName := body.VisibleText("display_name", maxDisplayNameLength)
	custom := readCustomModel(body.Object("config", customModelFields...))
	if !body.Accepted(c) {
		return
	}

	entry, err := h.options.Models.AddCatalogModel(
		c.Request.Context(), httpapi.RequestID(c), session.User.ID, displayName, custom,
	)
	if err != nil {
		h.fail(c, err)
		return
	}
	c.PureJSON(http.StatusCreated, viewCatalogModel(entry))
}

// removeCatalogModel은 모델을 지운다. 이 모델을 고른 프로젝트는 시스템 기본으로 돌아간다.
func (h *Handler) removeCatalogModel(c *gin.Context, session accounts.Session) {
	modelID, valid := pathID(c, "model_id")
	if !valid {
		return
	}

	if err := h.options.Models.RemoveCatalogModel(c.Request.Context(), httpapi.RequestID(c), session.User.ID, modelID); err != nil {
		h.fail(c, err)
		return
	}
	c.Status(http.StatusNoContent)
}
