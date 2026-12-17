package mcp

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database"
	"folqena/server/internal/search"
	"folqena/server/internal/storage"
)

// caller는 API 키로 확인한 프로젝트·발급자와 요청 ID다.
type caller struct {
	requestID uuid.UUID
	projectID uuid.UUID
	userID    uuid.UUID
}

// toolError는 도구 실행 실패를 고정 코드로 알린다(결과의 isError).
type toolError struct {
	code string
}

// Error는 고정 코드를 돌려준다.
func (e toolError) Error() string {
	return e.code
}

// tools는 읽기 전용 도구 세 개를 실행한다.
type tools struct {
	store   *database.Store
	storage *storage.Client
	search  *search.Service
}

type searchResults struct {
	Results []searchResult `json:"results"`
}

type searchResult struct {
	DocumentID  uuid.UUID `json:"document_id"`
	Filename    string    `json:"filename"`
	PageNos     []int     `json:"page_nos"`
	HeadingPath []string  `json:"heading_path"`
	Kind        string    `json:"kind"`
	Text        string    `json:"text"`
	Score       float64   `json:"score"`
}

type documentList struct {
	Total     int64          `json:"total"`
	Documents []documentItem `json:"documents"`
}

type documentItem struct {
	DocumentID uuid.UUID `json:"document_id"`
	Filename   string    `json:"filename"`
	Status     string    `json:"status"`
	Readable   bool      `json:"readable"`
	UploadedAt string    `json:"uploaded_at"`
}

type documentPart struct {
	DocumentID  uuid.UUID `json:"document_id"`
	Filename    string    `json:"filename"`
	TotalBlocks int       `json:"total_blocks"`
	Blocks      []block   `json:"blocks"`
	NextStart   *int      `json:"next_start"`
}

// call은 이름에 맞는 도구를 실행한다. 잘못된 인자는 errInvalidArguments, 도구 실패는 toolError이고,
// DB 실패는 database.ErrUnavailable을 감싼 오류다. name은 호출 전에 확인한 도구여야 한다.
func (t tools) call(ctx context.Context, name string, values map[string]json.RawMessage, from caller) (any, error) {
	switch name {
	case "search_documents":
		arguments, err := parseSearchArguments(values)
		if err != nil {
			return nil, err
		}
		return t.searchDocuments(ctx, arguments, from)
	case "list_documents":
		arguments, err := parseListArguments(values)
		if err != nil {
			return nil, err
		}
		return t.listDocuments(ctx, arguments, from)
	default:
		arguments, err := parseReadArguments(values)
		if err != nil {
			return nil, err
		}
		return t.readDocument(ctx, arguments, from)
	}
}

// searchDocuments는 프로젝트 문서에서 관련 문단을 찾는다.
func (t tools) searchDocuments(ctx context.Context, arguments searchArguments, from caller) (any, error) {
	found, err := t.search.Search(ctx, search.Request{
		ID:        from.requestID,
		ProjectID: from.projectID,
		UserID:    from.userID,
		Query:     arguments.Query,
		Mode:      arguments.Mode,
		Size:      arguments.Size,
	})
	if code := search.ErrorCode(err); code != "" {
		return nil, toolError{code: code}
	}
	if err != nil {
		return nil, err
	}

	results := make([]searchResult, 0, len(found))
	for _, item := range found {
		results = append(results, searchResult{
			DocumentID:  item.DocumentID,
			Filename:    item.Filename,
			PageNos:     item.PageNos,
			HeadingPath: item.HeadingPath,
			Kind:        item.Kind,
			Text:        item.Body,
			Score:       item.Score,
		})
	}

	return searchResults{Results: results}, nil
}

// listDocuments는 삭제하지 않은 문서를 최근 올린 순으로 돌려준다.
func (t tools) listDocuments(ctx context.Context, arguments listArguments, from caller) (any, error) {
	total, rows, err := t.store.Documents(ctx, from.projectID, arguments.Filename, arguments.Limit, arguments.Offset)
	if err != nil {
		return nil, err
	}

	documents := make([]documentItem, 0, len(rows))
	for _, row := range rows {
		documents = append(documents, documentItem{
			DocumentID: row.ID,
			Filename:   row.Filename,
			Status:     row.Status,
			Readable:   isReadable(row.Status),
			UploadedAt: isoTime(row.CreatedAt),
		})
	}

	return documentList{Total: total, Documents: documents}, nil
}

// readDocument는 분석을 마친 문서의 블록을 일부씩 돌려준다.
func (t tools) readDocument(ctx context.Context, arguments readArguments, from caller) (any, error) {
	document, err := t.store.Document(ctx, from.projectID, arguments.DocumentID)
	if errors.Is(err, database.ErrNotFound) {
		return nil, toolError{code: "DOCUMENT_NOT_FOUND"}
	}
	if err != nil {
		return nil, err
	}
	if !isReadable(document.Status) || document.ResultKey == nil {
		return nil, toolError{code: "RESULT_NOT_READY"}
	}

	var blocks []block
	err = t.storage.Read(ctx, *document.ResultKey, func(content []byte) error {
		var readErr error
		blocks, readErr = readingBlocks(content)
		return readErr
	})
	if err != nil {
		return nil, toolError{code: "RESULT_UNAVAILABLE"}
	}
	selected, next := selectBlocks(blocks, arguments)

	return documentPart{
		DocumentID:  document.ID,
		Filename:    document.Filename,
		TotalBlocks: len(blocks),
		Blocks:      selected,
		NextStart:   next,
	}, nil
}

// isReadable은 분석 결과를 읽을 수 있는 상태인지 확인한다.
func isReadable(status string) bool {
	return status == "succeeded" || status == "needs_review"
}

// isoTime은 시각을 Python API와 같은 ISO 8601 UTC 문자열(마이크로초)로 바꾼다.
func isoTime(value time.Time) string {
	value = value.UTC()
	if value.Nanosecond()/1000 == 0 {
		return value.Format("2006-01-02T15:04:05+00:00")
	}

	return value.Format("2006-01-02T15:04:05.000000+00:00")
}
