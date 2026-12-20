package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/answermodels"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

const (
	maxSynonymGroups     = 500
	maxSynonymTermLength = 50
	// maxSynonymBodyBytes는 묶음 500개에 긴 한글 단어 20개씩을 담을 수 있는 크기다.
	maxSynonymBodyBytes = 4 << 20
)

// modelOption은 프로젝트가 고를 수 있는 모델의 이름과 위치다.
type modelOption struct {
	ID          uuid.UUID `json:"id"`
	DisplayName string    `json:"display_name"`
	Scope       string    `json:"scope"`
}

// projectSettingsView는 프로젝트가 고른 값(null은 시스템 기본)과 실제로 쓰는 값이다.
type projectSettingsView struct {
	ModelID             *uuid.UUID    `json:"model_id"`
	AnswerMode          *string       `json:"answer_mode"`
	EffectiveModel      *string       `json:"effective_model"`
	EffectiveAnswerMode string        `json:"effective_answer_mode"`
	SystemModel         *string       `json:"system_model"`
	SystemAnswerMode    string        `json:"system_answer_mode"`
	Options             []modelOption `json:"options"`
	CanEdit             bool          `json:"can_edit"`
	QueryExpansion      bool          `json:"query_expansion"`
	PageImages          bool          `json:"page_images"`
}

// synonymsView는 동의어 묶음 목록이다.
type synonymsView struct {
	Groups [][]string `json:"groups"`
}

// showProjectSettings는 프로젝트의 답변 설정을 돌려준다.
func (h *Handler) showProjectSettings(c *gin.Context, access projects.Access) {
	settings, err := h.options.Models.ProjectSettings(c.Request.Context(), access.ProjectID)
	if err != nil {
		h.fail(c, err)
		return
	}

	view := projectSettingsView{
		ModelID:             settings.Choice.CatalogModelID,
		AnswerMode:          settings.Choice.ChosenMode,
		EffectiveModel:      optional(settings.ModelName),
		EffectiveAnswerMode: settings.Choice.Mode,
		SystemModel:         optional(settings.SystemName),
		SystemAnswerMode:    settings.SystemMode,
		Options:             make([]modelOption, 0, len(settings.Catalog)),
		CanEdit:             access.Role == projects.Admin,
		QueryExpansion:      settings.Choice.QueryExpansion,
		PageImages:          settings.Choice.PageImages,
	}
	for _, entry := range settings.Catalog {
		view.Options = append(view.Options, modelOption{ID: entry.ID, DisplayName: entry.DisplayName, Scope: entry.Scope})
	}
	c.PureJSON(http.StatusOK, view)
}

// saveProjectSettings는 프로젝트의 답변 모델·방식과 질문 확장, 페이지 이미지 사용을 바꾼다.
// 페이지 이미지를 켜면 모델이 그림을 읽는지 시험하므로 모델을 처음 불러오는 시간만큼 걸릴 수 있다.
func (h *Handler) saveProjectSettings(c *gin.Context, access projects.Access) {
	body := httpapi.ReadBody(c, "model_id", "answer_mode", "query_expansion", "page_images")
	body.Require("model_id")
	chosen := answermodels.NewChoice{
		ModelID:        httpapi.Nullable(body, "model_id", func() uuid.UUID { return body.UUID("model_id") }),
		Mode:           readAnswerMode(body, "answer_mode"),
		QueryExpansion: httpapi.WithDefault(body, "query_expansion", false, func() bool { return body.Flag("query_expansion") }),
		PageImages:     httpapi.WithDefault(body, "page_images", false, func() bool { return body.Flag("page_images") }),
	}
	if !body.Accepted(c) {
		return
	}

	err := h.options.Models.SaveProjectChoice(c.Request.Context(), httpapi.RequestID(c), access.UserID, access.ProjectID, chosen)
	if err != nil {
		h.fail(c, err)
		return
	}
	h.showProjectSettings(c, access)
}

// showSynonyms는 프로젝트 동의어 사전을 돌려준다.
func (h *Handler) showSynonyms(c *gin.Context, access projects.Access) {
	groups, err := h.options.Models.Synonyms(c.Request.Context(), access.ProjectID)
	if err != nil {
		h.fail(c, err)
		return
	}
	if groups == nil {
		groups = [][]string{}
	}
	c.PureJSON(http.StatusOK, synonymsView{Groups: groups})
}

// saveSynonyms는 프로젝트 동의어 사전을 통째로 바꾸고 정리해 저장한 묶음을 돌려준다.
func (h *Handler) saveSynonyms(c *gin.Context, access projects.Access) {
	body := httpapi.ReadBodyUpTo(c, maxSynonymBodyBytes, "groups")
	groups := body.TextGroups("groups", maxSynonymGroups, maxSynonymTermLength)
	if !body.Accepted(c) {
		return
	}

	saved, err := h.options.Models.SaveSynonyms(c.Request.Context(), access.UserID, access.ProjectID, groups)
	if err != nil {
		h.fail(c, err)
		return
	}
	c.PureJSON(http.StatusOK, synonymsView{Groups: saved})
}
