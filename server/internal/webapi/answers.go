package webapi

import (
	"net/http"
	"time"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/answers"
	"folqena/server/internal/gateway"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/keywords"
	"folqena/server/internal/projects"
	"folqena/server/internal/usage"
)

const (
	maxQuestionLength   = 1000
	defaultSourceCount  = 5
	maxSourceCount      = 8
	defaultKeywordCount = 15
	maxKeywordCount     = 30
)

// answerStatusView는 채팅이 답변 모델로 답하는지와, 아니면 그 이유다.
type answerStatusView struct {
	ModelReady bool    `json:"model_ready"`
	Reason     *string `json:"reason"`
}

// tokenUsageView는 모델 호출의 토큰 수다. 관측하지 못했으면 null이다.
type tokenUsageView[T int32 | int64] struct {
	PromptTokens     *T `json:"prompt_tokens"`
	CompletionTokens *T `json:"completion_tokens"`
}

// answerView는 답변과 인용, 모델에 넘긴 출처 전체다.
type answerView struct {
	Status           answers.Status        `json:"status"`
	Answer           string                `json:"answer"`
	Citations        []answers.SourceView  `json:"citations"`
	Sources          []answers.SourceView  `json:"sources"`
	RemovedCitations int                   `json:"removed_citations"`
	Usage            tokenUsageView[int64] `json:"usage"`
	Mode             string                `json:"mode"`
	Searches         []string              `json:"searches"`
	ExpandedTerms    []string              `json:"expanded_terms"`
	PageImageCount   int                   `json:"page_image_count"`
}

// orEmpty는 없는 목록을 JSON 빈 배열로 쓰도록 바꾼다.
func orEmpty[T any](items []T) []T {
	if items == nil {
		return []T{}
	}

	return items
}

// searchReady는 검색을 쓰지 않는 설치면 404로 답하고 false를 돌려준다.
func (h *Handler) searchReady(c *gin.Context) bool {
	if h.options.Search == nil {
		httpapi.Refuse(c, http.StatusNotFound, "SEARCH_DISABLED")
		return false
	}

	return true
}

// answersReady는 검색이나 답변을 쓰지 않는 설치면 404로 답하고 false를 돌려준다.
func (h *Handler) answersReady(c *gin.Context) bool {
	if !h.searchReady(c) {
		return false
	}
	if !h.options.AnswerSettings.Enabled {
		httpapi.Refuse(c, http.StatusNotFound, "ANSWERS_DISABLED")
		return false
	}

	return true
}

// showAnswerStatus는 이 프로젝트의 채팅이 답변 모델로 답하는지 알려 준다.
func (h *Handler) showAnswerStatus(c *gin.Context, access projects.Access) {
	reason := "answers_disabled"
	if h.options.AnswerSettings.Enabled {
		choice, err := h.options.Models.ProjectChoice(c.Request.Context(), access.ProjectID)
		if err != nil {
			h.fail(c, err)
			return
		}
		if choice.Model != "" {
			c.PureJSON(http.StatusOK, answerStatusView{ModelReady: true})
			return
		}
		reason = "no_model"
	}
	c.PureJSON(http.StatusOK, answerStatusView{Reason: &reason})
}

// answerQuestion은 프로젝트 문서를 근거로 질문에 답한다.
func (h *Handler) answerQuestion(c *gin.Context, access projects.Access) {
	if !h.answersReady(c) {
		return
	}
	body := httpapi.ReadBody(c, "question", "sources", "scope")
	question := answers.Question{
		Text: body.TrimmedText("question", maxQuestionLength),
		SourceCount: int(httpapi.WithDefault(body, "sources", defaultSourceCount, func() int32 {
			return body.Integer("sources", 1, maxSourceCount)
		})),
	}
	scope := readScope(body)
	if !body.Accepted(c) {
		return
	}

	started := time.Now()
	ctx := c.Request.Context()
	var outcome answers.Outcome
	var tokens tokenUsageView[int64]
	run := usage.Execution{ID: httpapi.RequestID(c), ProjectID: access.ProjectID, UserID: access.UserID, Kind: "answer"}
	err := usage.Track(ctx, h.options.Store, h.options.Logger, run, func(run *usage.Tracker) (err error) {
		if question.Area, err = h.options.Search.Resolve(ctx, access.ProjectID, scope); err != nil {
			return err
		}
		if question.Choice, err = h.options.Models.ProjectChoice(ctx, access.ProjectID); err != nil {
			return err
		}
		if question.Choice.Model == "" {
			return answers.ErrModelNotConfigured
		}
		caller := gateway.NewCaller(h.options.Gateway, run, question.Choice.Model, "ANSWER")
		outcome, err = h.options.Answers.Answer(ctx, caller, question)
		tokens.PromptTokens, tokens.CompletionTokens = run.Tokens()
		return err
	})
	if err != nil {
		h.fail(c, err)
		return
	}

	h.options.Logger.Event("ANSWER_COMPLETED",
		"request_id", run.ID, "status", outcome.Status, "total", len(outcome.Cited), "page_images", outcome.PageImages,
		"prompt_tokens", tokens.PromptTokens, "completion_tokens", tokens.CompletionTokens,
		"elapsed_ms", time.Since(started).Milliseconds())
	c.PureJSON(http.StatusOK, answerView{
		Status:           outcome.Status,
		Answer:           outcome.Answer,
		Citations:        answers.ViewSources(outcome.Cited, false),
		Sources:          answers.ViewSources(outcome.Sources, false),
		RemovedCitations: outcome.RemovedCitations,
		Usage:            tokens,
		Mode:             outcome.Mode,
		Searches:         orEmpty(outcome.Searches),
		ExpandedTerms:    orEmpty(outcome.ExtraTerms),
		PageImageCount:   outcome.PageImages,
	})
}

// termView는 문서에서 고른 용어다.
type termView struct {
	Term       string              `json:"term"`
	Origin     string              `json:"origin"`
	Basis      string              `json:"basis"`
	Score      float64             `json:"score"`
	ChunkCount int                 `json:"chunk_count"`
	Evidence   []keywords.Evidence `json:"evidence"`
}

// suggestionView는 모델이 제안한 용어다. 근거 문단에 없으면 in_documents가 거짓이다.
type suggestionView struct {
	Term        string              `json:"term"`
	Origin      string              `json:"origin"`
	Counterpart *string             `json:"counterpart"`
	Reason      string              `json:"reason"`
	InDocuments bool                `json:"in_documents"`
	Evidence    []keywords.Evidence `json:"evidence"`
}

// readKeywordRequest는 키워드 질의를 읽는다. 형식이 틀리면 422로 답하고 false를 돌려준다.
func readKeywordRequest(c *gin.Context, access projects.Access) (keywords.Request, bool) {
	body := httpapi.ReadBody(c, "query", "size")
	request := keywords.Request{
		ID:        httpapi.RequestID(c),
		ProjectID: access.ProjectID,
		UserID:    access.UserID,
		Query:     body.TrimmedText("query", maxQueryLength),
		Size: int(httpapi.WithDefault(body, "size", defaultKeywordCount, func() int32 {
			return body.Integer("size", 1, maxKeywordCount)
		})),
	}

	return request, body.Accepted(c)
}

// findKeywords는 질의와 관련된 문서 용어를 근거와 함께 돌려준다.
func (h *Handler) findKeywords(c *gin.Context, access projects.Access) {
	if !h.searchReady(c) {
		return
	}
	request, valid := readKeywordRequest(c, access)
	if !valid {
		return
	}

	found, err := h.options.Keywords.Find(c.Request.Context(), request)
	if err != nil {
		h.fail(c, err)
		return
	}
	terms := make([]termView, 0, len(found.Terms))
	for _, term := range found.Terms {
		terms = append(terms, termView{
			Term: term.Text, Origin: "document", Basis: term.Basis, Score: term.Score, ChunkCount: term.Chunks, Evidence: term.Evidence,
		})
	}
	c.PureJSON(http.StatusOK, gin.H{"source_chunks": found.SourceChunks, "terms": terms})
}

// suggestKeywords는 모델이 제안한 용어를 문서 근거와 함께 돌려준다.
func (h *Handler) suggestKeywords(c *gin.Context, access projects.Access) {
	if !h.answersReady(c) {
		return
	}
	request, valid := readKeywordRequest(c, access)
	if !valid {
		return
	}

	suggested, err := h.options.Keywords.Suggest(c.Request.Context(), request)
	if err != nil {
		h.fail(c, err)
		return
	}
	suggestions := make([]suggestionView, 0, len(suggested.Suggestions))
	for _, item := range suggested.Suggestions {
		suggestions = append(suggestions, suggestionView{
			Term: item.Term, Origin: "llm", Counterpart: item.Counterpart, Reason: item.Reason,
			InDocuments: len(item.Evidence) > 0, Evidence: item.Evidence,
		})
	}
	c.PureJSON(http.StatusOK, gin.H{
		"source_chunks": suggested.SourceChunks,
		"suggestions":   suggestions,
		"usage": tokenUsageView[int32]{
			PromptTokens: suggested.PromptTokens, CompletionTokens: suggested.CompletionTokens,
		},
	})
}
