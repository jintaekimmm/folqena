package webapi

import (
	"net/http"
	"time"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
	"folqena/server/internal/search"
)

const (
	maxScopeDocumentIDs = 50
	maxDocumentTags     = 10
	maxTagLength        = 30
)

// tagView는 태그와 그 태그가 붙은 문서 수다.
type tagView struct {
	Tag       string `json:"tag"`
	Documents int64  `json:"documents"`
}

// readScope는 본문의 scope 객체를 읽는다. 없거나 null이면 프로젝트 전체다.
func readScope(body *httpapi.Body) search.Scope {
	if !body.Has("scope") {
		return search.Scope{}
	}

	values := body.Object("scope", "document_ids", "tags", "uploaded_from", "uploaded_before")
	scope := search.Scope{
		UploadedFrom:   httpapi.Nullable(values, "uploaded_from", func() time.Time { return values.Time("uploaded_from") }),
		UploadedBefore: httpapi.Nullable(values, "uploaded_before", func() time.Time { return values.Time("uploaded_before") }),
	}
	if values.Has("document_ids") {
		scope.DocumentIDs = values.UUIDs("document_ids", maxScopeDocumentIDs)
	}
	if values.Has("tags") {
		scope.Tags = values.Texts("tags", maxDocumentTags, maxTagLength)
	}

	return scope
}

// listTags는 프로젝트 문서에 붙은 태그를 이름 순으로 돌려준다.
func (h *Handler) listTags(c *gin.Context, access projects.Access) {
	rows, err := h.options.Documents.Tags(c.Request.Context(), access.ProjectID)
	if err != nil {
		h.fail(c, err)
		return
	}

	items := make([]tagView, 0, len(rows))
	for _, row := range rows {
		items = append(items, tagView{Tag: row.Tag, Documents: row.Total})
	}
	c.PureJSON(http.StatusOK, gin.H{"items": items})
}

// saveDocumentTags는 문서의 태그를 받은 목록으로 바꾼다.
func (h *Handler) saveDocumentTags(c *gin.Context, access projects.Access) {
	documentID, valid := pathID(c, "document_id")
	if !valid {
		return
	}
	body := httpapi.ReadBody(c, "tags")
	tags := body.Texts("tags", maxDocumentTags, maxTagLength)
	if !body.Accepted(c) {
		return
	}

	document, err := h.options.Documents.SetTags(c.Request.Context(), httpapi.RequestID(c), access.ProjectID, documentID, tags)
	h.respondDocument(c, http.StatusOK, document, err)
}
