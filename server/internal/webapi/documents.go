package webapi

import (
	"net/http"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/documents"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/preview"
	"folqena/server/internal/projects"
)

const (
	defaultDocumentPage = 20
	maxFilenameLength   = 255
)

// previewExtensions는 쪽 미리보기를 제공하는 형식이다.
var previewExtensions = []string{".pdf", ".png", ".jpg", ".jpeg"}

// documentView는 문서와 분석 작업의 상태다. 쪽 진행 수는 분석 중일 때만 있다.
type documentView struct {
	ID                uuid.UUID          `json:"id"`
	JobID             uuid.UUID          `json:"job_id"`
	Filename          string             `json:"filename"`
	Checksum          string             `json:"checksum"`
	SizeBytes         int64              `json:"size_bytes"`
	Status            string             `json:"status"`
	Attempts          int32              `json:"attempts"`
	ErrorCode         *string            `json:"error_code"`
	CreatedAt         httpapi.Timestamp  `json:"created_at"`
	DeletedAt         *httpapi.Timestamp `json:"deleted_at"`
	SearchDataRemoved *bool              `json:"search_data_removed"`
	ParsePagesDone    *int32             `json:"parse_pages_done"`
	ParsePagesTotal   *int32             `json:"parse_pages_total"`
}

// uploadView는 업로드한 문서와 내용이 같은 다른 문서의 ID다.
type uploadView struct {
	documentView
	SameFileDocumentIDs []uuid.UUID `json:"same_file_document_ids"`
}

// skippedFileView는 압축파일에서 등록하지 않은 파일과 그 이유의 고정 코드다.
type skippedFileView struct {
	Filename  string `json:"filename"`
	ErrorCode string `json:"error_code"`
}

// archiveView는 압축파일에서 등록한 문서와 건너뛴 파일이다.
type archiveView struct {
	Documents []uploadView      `json:"documents"`
	Skipped   []skippedFileView `json:"skipped"`
}

// stateCounts는 화면의 상태 묶음별 문서 수다.
type stateCounts struct {
	Total      int64 `json:"total"`
	Done       int64 `json:"done"`
	Processing int64 `json:"processing"`
	Problem    int64 `json:"problem"`
}

// documentPage는 문서 목록 한 쪽이다. Counts는 검색어·상태와 상관없이 삭제 여부가 같은 문서 전체를 센다.
type documentPage struct {
	Items          []documentView `json:"items"`
	Total          int64          `json:"total"`
	Offset         int32          `json:"offset"`
	Limit          int32          `json:"limit"`
	Counts         stateCounts    `json:"counts"`
	MaxUploadBytes int32          `json:"max_upload_bytes"`
	MaxPDFPages    int32          `json:"max_pdf_pages"`
}

// viewDocument는 문서를 응답 모양으로 바꾼다. 저장소 경로와 worker 정보는 넣지 않는다.
func viewDocument(document sqlcgen.Document) documentView {
	view := documentView{
		ID:                document.ID,
		JobID:             document.JobID,
		Filename:          document.Filename,
		Checksum:          document.Checksum,
		SizeBytes:         document.SizeBytes,
		Status:            document.Status,
		Attempts:          document.Attempts,
		ErrorCode:         document.ErrorCode,
		CreatedAt:         httpapi.Timestamp(document.CreatedAt),
		DeletedAt:         httpapi.OptionalTimestamp(document.DeletedAt),
		SearchDataRemoved: document.SearchDataRemoved,
	}
	// 끝난 시도의 진행 수가 DB에 남아 있을 수 있다.
	if document.Status == "running" {
		view.ParsePagesDone = document.ParsePagesDone
		view.ParsePagesTotal = document.ParsePagesTotal
	}

	return view
}

// respondDocument는 오류가 없으면 문서를 응답한다.
func (h *Handler) respondDocument(c *gin.Context, status int, document sqlcgen.Document, err error) {
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(status, viewDocument(document))
}

// listDocuments는 문서를 최근 올린 순으로 한 쪽 돌려준다. q는 파일 이름, state는 상태 묶음이다.
func (h *Handler) listDocuments(c *gin.Context, access projects.Access) {
	filter := documents.Filter{Filename: c.Query("q"), StateGroup: c.Query("state")}
	var validOffset, validLimit, validDeleted bool
	filter.Offset, validOffset = queryInteger(c, "offset", 0, 0, maxOffset)
	filter.Limit, validLimit = queryInteger(c, "limit", defaultDocumentPage, 1, maxPageSize)
	filter.Deleted, validDeleted = queryFlag(c, "deleted", false)
	_, hasText := c.GetQuery("q")
	_, hasState := c.GetQuery("state")
	validState := !hasState || documents.StateGroups[filter.StateGroup] != nil
	if !validOffset || !validLimit || !validDeleted || !validState || hasText && !isSearchText(filter.Filename) {
		httpapi.RejectInput(c)
		return
	}

	ctx := c.Request.Context()
	total, rows, err := h.options.Documents.List(ctx, access.ProjectID, filter)
	if err != nil {
		h.fail(c, err)
		return
	}
	byStatus, err := h.options.Documents.CountByStatus(ctx, access.ProjectID, filter.Deleted)
	if err != nil {
		h.fail(c, err)
		return
	}
	settings, _, err := h.options.SystemSettings.Current(ctx)
	if err != nil {
		h.fail(c, err)
		return
	}

	page := documentPage{
		Items: make([]documentView, 0, len(rows)), Total: total, Offset: filter.Offset, Limit: filter.Limit,
		Counts: groupCounts(byStatus), MaxUploadBytes: settings.Documents.MaxUploadBytes, MaxPDFPages: settings.Documents.PDFMaxPages,
	}
	for _, row := range rows {
		page.Items = append(page.Items, viewDocument(row))
	}
	c.PureJSON(http.StatusOK, page)
}

// groupCounts는 상태별 문서 수를 화면의 상태 묶음으로 더한다.
func groupCounts(byStatus map[string]int64) stateCounts {
	sum := func(group string) (total int64) {
		for _, status := range documents.StateGroups[group] {
			total += byStatus[status]
		}
		return total
	}
	counts := stateCounts{Done: sum("done"), Processing: sum("processing"), Problem: sum("problem")}
	counts.Total = counts.Done + counts.Processing + counts.Problem

	return counts
}

// queryFlag는 쿼리의 참/거짓을 읽는다. 없으면 fallback이고, 알 수 없는 값이면 두 번째 값이 false다.
func queryFlag(c *gin.Context, name string, fallback bool) (value, valid bool) {
	raw, given := c.GetQuery(name)
	if !given {
		return fallback, true
	}

	switch strings.ToLower(raw) {
	case "true", "1", "t", "yes", "y", "on":
		return true, true
	case "false", "0", "f", "no", "n", "off":
		return false, true
	}

	return false, false
}

// uploadDocument는 본문 그대로 보낸 파일을 저장하고 분석을 대기시킨 뒤 202로 답한다.
func (h *Handler) uploadDocument(c *gin.Context, access projects.Access) {
	filename := c.Query("filename")
	length := utf8.RuneCountInString(filename)
	idempotencyKey, err := uuid.Parse(c.GetHeader("Idempotency-Key"))
	if err != nil || length < 1 || length > maxFilenameLength || !utf8.ValidString(filename) {
		httpapi.RejectInput(c)
		return
	}

	document, sameFile, err := h.options.Documents.Save(c.Request.Context(), documents.Upload{
		RequestID:      httpapi.RequestID(c),
		ProjectID:      access.ProjectID,
		IdempotencyKey: idempotencyKey,
		Filename:       filename,
		Content:        c.Request.Body,
	})
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusAccepted, viewUpload(document, sameFile))
}

// uploadArchive는 ZIP 본문을 풀어 파일마다 문서로 저장하고, 등록한 문서와 건너뛴 파일을 돌려준다.
func (h *Handler) uploadArchive(c *gin.Context, access projects.Access) {
	idempotencyKey, err := uuid.Parse(c.GetHeader("Idempotency-Key"))
	if err != nil {
		httpapi.RejectInput(c)
		return
	}

	saved, skipped, err := h.options.Documents.SaveArchive(c.Request.Context(), documents.Upload{
		RequestID:      httpapi.RequestID(c),
		ProjectID:      access.ProjectID,
		IdempotencyKey: idempotencyKey,
		Content:        c.Request.Body,
	})
	if err != nil {
		h.fail(c, err)
		return
	}

	view := archiveView{Documents: []uploadView{}, Skipped: []skippedFileView{}}
	for _, file := range saved {
		view.Documents = append(view.Documents, viewUpload(file.Document, file.SameFileDocumentIDs))
	}
	for _, file := range skipped {
		view.Skipped = append(view.Skipped, skippedFileView{Filename: file.Filename, ErrorCode: file.Code})
	}
	c.PureJSON(http.StatusAccepted, view)
}

// viewUpload는 업로드한 문서의 응답을 만든다. 내용이 같은 문서가 없으면 빈 배열이다.
func viewUpload(document sqlcgen.Document, sameFile []uuid.UUID) uploadView {
	if sameFile == nil {
		sameFile = []uuid.UUID{}
	}

	return uploadView{documentView: viewDocument(document), SameFileDocumentIDs: sameFile}
}

// showDocument는 문서 상태를 돌려준다. 삭제한 문서도 삭제 시각과 함께 돌려준다.
func (h *Handler) showDocument(c *gin.Context, access projects.Access) {
	documentID, valid := pathID(c, "document_id")
	if !valid {
		return
	}

	document, err := h.options.Documents.FindWithDeleted(c.Request.Context(), access.ProjectID, documentID)
	h.respondDocument(c, http.StatusOK, document, err)
}

// showJob은 업로드 응답의 작업 ID로 문서 상태를 돌려준다.
func (h *Handler) showJob(c *gin.Context, access projects.Access) {
	jobID, valid := pathID(c, "job_id")
	if !valid {
		return
	}

	document, err := h.options.Documents.FindJob(c.Request.Context(), access.ProjectID, jobID)
	h.respondDocument(c, http.StatusOK, document, err)
}

// cancelJob은 끝나지 않은 분석을 취소한다.
func (h *Handler) cancelJob(c *gin.Context, access projects.Access) {
	jobID, valid := pathID(c, "job_id")
	if !valid {
		return
	}

	document, err := h.options.Documents.Cancel(c.Request.Context(), httpapi.RequestID(c), access.ProjectID, jobID)
	h.respondDocument(c, http.StatusOK, document, err)
}

// deleteDocument는 문서를 삭제로 표시한다. remove_search_data는 기본값 없이 호출자가 반드시 고른다.
func (h *Handler) deleteDocument(c *gin.Context, access projects.Access) {
	documentID, valid := pathID(c, "document_id")
	if !valid {
		return
	}
	_, given := c.GetQuery("remove_search_data")
	removeSearchData, validFlag := queryFlag(c, "remove_search_data", false)
	if !given || !validFlag {
		httpapi.RejectInput(c)
		return
	}

	document, err := h.options.Documents.Delete(c.Request.Context(), httpapi.RequestID(c), access.ProjectID, documentID, removeSearchData)
	h.respondDocument(c, http.StatusOK, document, err)
}

// restoreDocument는 삭제한 문서를 되살린다.
func (h *Handler) restoreDocument(c *gin.Context, access projects.Access) {
	documentID, valid := pathID(c, "document_id")
	if !valid {
		return
	}

	document, err := h.options.Documents.Restore(c.Request.Context(), httpapi.RequestID(c), access.ProjectID, documentID)
	h.respondDocument(c, http.StatusOK, document, err)
}

// reprocessDocument는 같은 원본을 다시 분석하도록 대기시킨다.
func (h *Handler) reprocessDocument(c *gin.Context, access projects.Access) {
	documentID, valid := pathID(c, "document_id")
	if !valid {
		return
	}

	document, err := h.options.Documents.Reprocess(c.Request.Context(), httpapi.RequestID(c), access.ProjectID, documentID)
	h.respondDocument(c, http.StatusAccepted, document, err)
}

// findDocument는 경로의 삭제하지 않은 문서를 읽는다. 실패하면 응답을 쓰고 false를 돌려준다.
func (h *Handler) findDocument(c *gin.Context, access projects.Access) (sqlcgen.Document, bool) {
	documentID, valid := pathID(c, "document_id")
	if !valid {
		return sqlcgen.Document{}, false
	}

	document, err := h.options.Documents.Find(c.Request.Context(), access.ProjectID, documentID)
	if err != nil {
		h.fail(c, err)
		return sqlcgen.Document{}, false
	}

	return document, true
}

// sendFile은 문서 내용을 캐시하지 않는 응답으로 보낸다.
func sendFile(c *gin.Context, mediaType string, content []byte) {
	c.Header("Cache-Control", "no-store")
	c.Header("X-Content-Type-Options", "nosniff")
	c.Data(http.StatusOK, mediaType, content)
}

// downloadOriginal은 원본을 내려받기로 보낸다. 브라우저가 바로 열지 않도록 형식을 알리지 않는다.
func (h *Handler) downloadOriginal(c *gin.Context, access projects.Access) {
	document, found := h.findDocument(c, access)
	if !found {
		return
	}

	err := h.options.Documents.ReadOriginal(c.Request.Context(), document, func(content []byte) error {
		c.Header("Content-Disposition", `attachment; filename="`+documents.DownloadName(document)+`"`)
		sendFile(c, "application/octet-stream", content)
		return nil
	})
	if err != nil {
		h.fail(c, err)
	}
}

// downloadResult는 worker가 저장한 분석 결과 JSON을 그대로 보낸다.
func (h *Handler) downloadResult(c *gin.Context, access projects.Access) {
	document, found := h.findDocument(c, access)
	if !found {
		return
	}

	err := h.options.Documents.ReadResultView(c.Request.Context(), document, func(content []byte) error {
		sendFile(c, "application/json", content)
		return nil
	})
	if err != nil {
		h.fail(c, err)
	}
}

// previewPage는 분석을 마친 PDF·PNG·JPEG의 한 쪽을 PNG로 보낸다. 원본 PDF는 브라우저로 보내지 않는다.
func (h *Handler) previewPage(c *gin.Context, access projects.Access) {
	pageNumber, err := strconv.Atoi(c.Param("page_no"))
	if err != nil || pageNumber < 1 || pageNumber > preview.MaxPages {
		httpapi.RejectInput(c)
		return
	}
	document, found := h.findDocument(c, access)
	if !found {
		return
	}
	if !documents.IsReadable(document.Status) {
		h.fail(c, documents.ErrResultNotReady)
		return
	}
	if !hasPreview(document.Filename) {
		httpapi.Refuse(c, http.StatusUnsupportedMediaType, "PREVIEW_UNSUPPORTED_FORMAT")
		return
	}

	err = h.options.Documents.ReadOriginal(c.Request.Context(), document, func(content []byte) error {
		rendered, err := h.options.Previews.Page(c.Request.Context(), content, pageNumber)
		if err != nil {
			return err
		}
		sendFile(c, "image/png", rendered)
		return nil
	})
	if err != nil {
		h.fail(c, err)
	}
}

// hasPreview는 파일 이름이 미리보기를 제공하는 형식인지 확인한다.
func hasPreview(filename string) bool {
	for _, extension := range previewExtensions {
		if strings.HasSuffix(strings.ToLower(filename), extension) {
			return true
		}
	}

	return false
}
