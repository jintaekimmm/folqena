package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/compare"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

// comparedDocument는 비교한 문서 하나의 식별자와 이름이다.
type comparedDocument struct {
	ID       uuid.UUID `json:"id"`
	Filename string    `json:"filename"`
}

// comparisonView는 두 문서를 비교한 응답이다.
type comparisonView struct {
	Before          comparedDocument         `json:"before"`
	After           comparedDocument         `json:"after"`
	Changes         []compare.Change         `json:"changes"`
	TotalChanges    int                      `json:"total_changes"`
	UncheckedTables []compare.UncheckedTable `json:"unchecked_tables"`
	Approximate     bool                     `json:"approximate"`
}

// compareDocuments는 같은 프로젝트의 두 문서에서 바뀐 곳을 찾는다. 결과를 저장하지 않으므로 조회로 다룬다.
func (h *Handler) compareDocuments(c *gin.Context, access projects.Access) {
	beforeID, beforeErr := uuid.Parse(c.Query("before"))
	afterID, afterErr := uuid.Parse(c.Query("after"))
	if beforeErr != nil || afterErr != nil {
		httpapi.RejectInput(c)
		return
	}

	ctx := c.Request.Context()
	var found [2]sqlcgen.Document
	for index, id := range []uuid.UUID{beforeID, afterID} {
		document, err := h.options.Documents.Find(ctx, access.ProjectID, id)
		if err != nil {
			h.fail(c, err)
			return
		}
		found[index] = document
	}
	before, after := found[0], found[1]

	result, err := h.options.Comparisons.Compare(ctx, httpapi.RequestID(c), before, after)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.Header("Cache-Control", "no-store")
	c.PureJSON(http.StatusOK, comparisonView{
		Before:          comparedDocument{ID: before.ID, Filename: before.Filename},
		After:           comparedDocument{ID: after.ID, Filename: after.Filename},
		Changes:         result.Changes,
		TotalChanges:    result.Total,
		UncheckedTables: result.UncheckedTables,
		Approximate:     result.Approximate,
	})
}
