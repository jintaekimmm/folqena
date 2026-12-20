package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/documents"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
	"folqena/server/internal/search"
)

const (
	defaultChunkPage = 20
	maxChunkPage     = 50
	maxChunkOffset   = 100_000
)

// chunkView는 검색용으로 나눈 문단 하나의 위치와 본문이다.
type chunkView struct {
	search.Location
	Kind        string   `json:"kind"`
	HeadingPath []string `json:"heading_path"`
	Body        string   `json:"body"`
	SourceRefs  []string `json:"source_refs"`
}

// inspectedChunkView는 문단과 검색 방식마다의 순위·점수다. 후보에 없던 방식은 null이다.
type inspectedChunkView struct {
	chunkView
	Hybrid  *search.Placement `json:"hybrid"`
	Keyword *search.Placement `json:"keyword"`
	Vector  *search.Placement `json:"vector"`
}

// viewChunk는 검색 문단을 응답으로 바꾼다.
func viewChunk(chunk search.Result) chunkView {
	location := chunk.Location
	location.PageNos = orEmpty(location.PageNos)

	return chunkView{
		Location: location, Kind: chunk.Kind, HeadingPath: orEmpty(chunk.HeadingPath), Body: chunk.Body, SourceRefs: orEmpty(chunk.SourceRefs),
	}
}

// inspectSearch는 질문이 어떤 문단을 어떤 순위로 찾았는지 검색 방식별로 보여 준다(프로젝트 관리자).
func (h *Handler) inspectSearch(c *gin.Context, access projects.Access) {
	if !h.searchReady(c) {
		return
	}
	body := httpapi.ReadBody(c, "query", "scope")
	request := search.Request{
		ID: httpapi.RequestID(c), ProjectID: access.ProjectID, UserID: access.UserID,
		Query: body.TrimmedText("query", maxQueryLength), Scope: readScope(body),
	}
	if !body.Accepted(c) {
		return
	}

	inspection, err := h.options.Search.Inspect(c.Request.Context(), request)
	if err != nil {
		h.fail(c, err)
		return
	}

	chunks := make([]inspectedChunkView, 0, len(inspection.Chunks))
	for _, chunk := range inspection.Chunks {
		chunks = append(chunks, inspectedChunkView{
			chunkView: viewChunk(chunk.Result), Hybrid: chunk.Hybrid, Keyword: chunk.Keyword, Vector: chunk.Vector,
		})
	}
	var semanticError *string
	if inspection.SemanticError != "" {
		semanticError = &inspection.SemanticError
	}
	c.PureJSON(http.StatusOK, gin.H{
		"tokens": orEmpty(inspection.Tokens), "synonyms": orEmpty(inspection.Synonyms),
		"excluded": inspection.Excluded, "semantic_error": semanticError, "chunks": chunks,
	})
}

// listDocumentChunks는 문서가 검색용으로 어떻게 나뉘었는지 순서대로 보여 준다(프로젝트 관리자).
func (h *Handler) listDocumentChunks(c *gin.Context, access projects.Access) {
	documentID, valid := pathID(c, "document_id")
	if !valid || !h.searchReady(c) {
		return
	}
	offset, offsetValid := queryInteger(c, "offset", 0, 0, maxChunkOffset)
	limit, limitValid := queryInteger(c, "limit", defaultChunkPage, 1, maxChunkPage)
	if !offsetValid || !limitValid {
		httpapi.RejectInput(c)
		return
	}

	ctx := c.Request.Context()
	document, err := h.options.Documents.Find(ctx, access.ProjectID, documentID)
	if err != nil {
		h.fail(c, err)
		return
	}
	if document.ResultKey == nil || !documents.IsReadable(document.Status) {
		h.fail(c, documents.ErrResultNotReady)
		return
	}

	chunks, total, err := h.options.Search.DocumentChunks(ctx, access.ProjectID, documentID, *document.ResultKey, int(offset), int(limit))
	if err != nil {
		h.fail(c, err)
		return
	}

	items := make([]chunkView, 0, len(chunks))
	for _, chunk := range chunks {
		chunk.Filename = document.Filename
		items = append(items, viewChunk(chunk))
	}
	c.PureJSON(http.StatusOK, gin.H{"items": items, "total": total, "offset": offset, "limit": limit})
}
