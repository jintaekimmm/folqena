package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
	"folqena/server/internal/search"
)

const (
	maxQueryLength    = 500
	defaultResultSize = 10
	maxResultSize     = 20
)

// searchResponse는 적용한 검색 방식과 점수 순 결과다.
type searchResponse struct {
	Mode    search.Mode  `json:"mode"`
	Results []resultView `json:"results"`
}

// resultView는 검색된 문단 하나의 출처·본문·점수와 본문이 같은 다른 위치다.
type resultView struct {
	DocumentID     uuid.UUID         `json:"document_id"`
	Filename       string            `json:"filename"`
	DocumentStatus string            `json:"document_status"`
	ChunkIndex     int               `json:"chunk_index"`
	Kind           string            `json:"kind"`
	HeadingPath    []string          `json:"heading_path"`
	Body           string            `json:"body"`
	PageNos        []int             `json:"page_nos"`
	SourceRefs     []string          `json:"source_refs"`
	ReviewIssueIDs []string          `json:"review_issue_ids"`
	Score          float64           `json:"score"`
	Duplicates     []search.Location `json:"duplicates"`
}

// searchDocuments는 프로젝트 문서에서 관련 문단을 찾는다.
func (h *Handler) searchDocuments(c *gin.Context, access projects.Access) {
	if h.options.Search == nil {
		httpapi.Refuse(c, http.StatusNotFound, "SEARCH_DISABLED")
		return
	}

	body := httpapi.ReadBody(c, "query", "mode", "size")
	request := search.Request{
		ID:        httpapi.RequestID(c),
		ProjectID: access.ProjectID,
		UserID:    access.UserID,
		Query:     body.TrimmedText("query", maxQueryLength),
		Mode: httpapi.WithDefault(body, "mode", search.Hybrid, func() search.Mode {
			return search.Mode(body.Choice("mode", string(search.Hybrid), string(search.Vector), string(search.Keyword)))
		}),
		Size: int(httpapi.WithDefault(body, "size", defaultResultSize, func() int32 { return body.Integer("size", 1, maxResultSize) })),
	}
	if !body.Accepted(c) {
		return
	}

	results, err := h.options.Search.Search(c.Request.Context(), request)
	switch code := search.ErrorCode(err); {
	case code == "SEARCH_UNAVAILABLE":
		httpapi.Refuse(c, http.StatusServiceUnavailable, code)
		return
	case code != "":
		httpapi.Refuse(c, http.StatusBadGateway, code)
		return
	case err != nil:
		h.fail(c, err)
		return
	}

	response := searchResponse{Mode: request.Mode, Results: make([]resultView, 0, len(results))}
	for _, result := range results {
		response.Results = append(response.Results, resultView{
			DocumentID:     result.DocumentID,
			Filename:       result.Filename,
			DocumentStatus: result.DocumentStatus,
			ChunkIndex:     result.ChunkIndex,
			Kind:           result.Kind,
			HeadingPath:    result.HeadingPath,
			Body:           result.Body,
			PageNos:        result.PageNos,
			SourceRefs:     result.SourceRefs,
			ReviewIssueIDs: result.ReviewIssueIDs,
			Score:          result.Score,
			Duplicates:     result.Duplicates,
		})
	}
	c.PureJSON(http.StatusOK, response)
}
