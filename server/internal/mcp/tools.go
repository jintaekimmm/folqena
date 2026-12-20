package mcp

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/documents"
	"folqena/server/internal/refusal"
	"folqena/server/internal/search"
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
	documents *documents.Service
	search    *search.Service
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
	Tags       []string  `json:"tags"`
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
		Scope:     arguments.Scope,
	})
	if err != nil {
		return nil, asToolError(err)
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
	total, rows, err := t.documents.List(ctx, from.projectID, documents.Filter{
		Filename: arguments.Filename, Offset: int32(arguments.Offset), Limit: int32(arguments.Limit),
	})
	if err != nil {
		return nil, err
	}

	items := make([]documentItem, 0, len(rows))
	for _, row := range rows {
		items = append(items, documentItem{
			DocumentID: row.ID,
			Filename:   row.Filename,
			Status:     row.Status,
			Readable:   documents.IsReadable(row.Status),
			UploadedAt: isoTime(row.CreatedAt),
			Tags:       row.Tags,
		})
	}

	return documentList{Total: total, Documents: items}, nil
}

// readDocument는 분석을 마친 문서의 블록을 일부씩 돌려준다.
func (t tools) readDocument(ctx context.Context, arguments readArguments, from caller) (any, error) {
	document, err := t.documents.Find(ctx, from.projectID, arguments.DocumentID)
	if err != nil {
		return nil, asToolError(err)
	}

	var blocks []block
	err = t.documents.ReadStoredResult(ctx, document, func(content []byte) error {
		blocks, err = readingBlocks(content)
		if err != nil {
			return toolError{code: "RESULT_UNAVAILABLE"}
		}
		return nil
	})
	if err != nil {
		return nil, asToolError(err)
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

// asToolError는 업무 규칙으로 거부한 오류를 도구 실패로 바꾼다. 다른 오류는 그대로 둔다.
func asToolError(err error) error {
	var refused *refusal.Error
	if errors.As(err, &refused) {
		return toolError{code: refused.Code}
	}

	return err
}

// isoTime은 시각을 ISO 8601 UTC 문자열(마이크로초)로 바꾼다.
func isoTime(value time.Time) string {
	value = value.UTC()
	if value.Nanosecond()/1000 == 0 {
		return value.Format("2006-01-02T15:04:05+00:00")
	}

	return value.Format("2006-01-02T15:04:05.000000+00:00")
}
