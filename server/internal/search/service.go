package search

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/config"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/logging"
)

// Request는 확인한 프로젝트의 검색 요청이다. RequestID는 사용량 기록의 ID로도 쓴다.
type Request struct {
	ID        uuid.UUID
	ProjectID uuid.UUID
	UserID    uuid.UUID
	Query     string
	Mode      Mode
	Size      int
}

// Result는 DB 상태까지 확인한 문단 하나다. Duplicates는 본문이 같은 다른 문단의 위치다.
type Result struct {
	Location
	DocumentStatus string
	HeadingPath    []string
	Kind           string
	Body           string
	SourceRefs     []string
	ReviewIssueIDs []string
	Score          float64
	Duplicates     []Location
}

// Location은 문단이 있는 문서와 위치다.
type Location struct {
	DocumentID uuid.UUID `json:"document_id"`
	Filename   string    `json:"filename"`
	ChunkIndex int       `json:"chunk_index"`
	PageNos    []int     `json:"page_nos"`
}

// Service는 검색 한 건을 실행하고 사용량에 남긴다. 여러 요청에서 동시에 써도 된다.
type Service struct {
	store      *database.Store
	client     *client
	embeddings *queryEmbeddings
	logger     logging.Logger
}

// NewService는 OpenSearch 인증서를 읽어 검색 서비스를 만든다. 질문 벡터 보관 개수가 0이면 보관하지 않는다.
func NewService(settings config.Search, store *database.Store, logger logging.Logger) (*Service, error) {
	client, err := newClient(settings)
	if err != nil {
		return nil, err
	}

	service := &Service{store: store, client: client, logger: logger}
	if settings.QueryCacheSize > 0 {
		service.embeddings = newQueryEmbeddings(client, settings.QueryCacheSize)
	}

	return service, nil
}

// Search는 동의어를 더해 검색하고, 현재 프로젝트의 최신 분석 결과로 만든 문단만 점수 순으로 돌려준다.
//
// 실행 한 건을 성공·실패 모두 사용량에 남긴다. 기록에 실패하면 로그만 남기고 결과는 그대로 돌려준다.
// 실패는 ErrUnavailable, ErrRejected, database.ErrUnavailable 중 하나를 감싼 오류다.
func (s *Service) Search(ctx context.Context, request Request) ([]Result, error) {
	started := time.Now()
	groups, err := s.store.Synonyms(ctx, request.ProjectID)
	if err != nil {
		return nil, err
	}

	runStarted := time.Now()
	results, err := s.run(ctx, request, matchingSynonyms(request.Query, groups))
	recordErr := s.store.RecordRun(ctx, database.Run{
		ID:        request.ID,
		ProjectID: request.ProjectID,
		UserID:    request.UserID,
		Kind:      "search",
		ErrorCode: runErrorCode(ctx, err),
		StartedAt: runStarted.UTC(),
		Elapsed:   time.Since(runStarted),
	})
	if recordErr != nil {
		s.logger.Failure("USAGE_RECORD_FAILED", recordErr, "request_id", request.ID, "stage", "search")
	}
	if err != nil {
		return nil, err
	}

	s.logger.Event("SEARCH_COMPLETED",
		"request_id", request.ID,
		"stage", string(request.Mode),
		"total", len(results),
		"elapsed_ms", time.Since(started).Milliseconds(),
	)

	return results, nil
}

// DiskSpace는 검색 엔진 데이터 디스크의 전체 용량과 남은 용량(bytes)을 읽는다.
func (s *Service) DiskSpace(ctx context.Context) (total, free int64, err error) {
	return s.client.diskSpace(ctx)
}

// ErrorCode는 검색 실패를 사용자에게 알릴 고정 코드로 바꾼다. 검색 엔진 실패가 아니면 빈 문자열이다.
func ErrorCode(err error) string {
	switch {
	case errors.Is(err, ErrUnavailable):
		return "SEARCH_UNAVAILABLE"
	case errors.Is(err, ErrRejected):
		return "SEARCH_FAILED"
	}

	return ""
}

// runErrorCode는 사용량에 남길 오류 코드를 고른다. 성공이면 빈 문자열이다.
func runErrorCode(ctx context.Context, err error) string {
	if err == nil {
		return ""
	}
	if errors.Is(ctx.Err(), context.Canceled) {
		return "REQUEST_CANCELLED"
	}
	if code := ErrorCode(err); code != "" {
		return code
	}

	return "INTERNAL_ERROR"
}

// run은 후보를 찾고 DB로 확인한 뒤 같은 본문을 합친다.
func (s *Service) run(ctx context.Context, request Request, extraTerms []string) ([]Result, error) {
	hits, err := s.candidates(ctx, request, extraTerms)
	if err != nil || len(hits) == 0 {
		return []Result{}, err
	}

	documents, err := s.store.SearchableDocuments(ctx, request.ProjectID, documentIDs(hits))
	if err != nil {
		return nil, err
	}

	return currentResults(hits, documents, request.Size), nil
}

// candidates는 검색 후보를 가져온다. 키워드 검색이거나 벡터를 보관하지 않으면 alias를 그대로 검색한다.
func (s *Service) candidates(ctx context.Context, request Request, extraTerms []string) ([]hit, error) {
	if s.embeddings == nil || request.Mode == Keyword {
		body := buildBody(request.Query, request.Mode, request.ProjectID, extraTerms, nil)
		return s.client.search(ctx, indexAlias, body)
	}

	current, err := s.embeddings.target(ctx)
	if err != nil {
		return nil, err
	}

	vector, err := s.embeddings.vector(ctx, current.modelID, request.Query)
	if err != nil {
		return nil, err
	}
	body := buildBody(request.Query, request.Mode, request.ProjectID, extraTerms, vector)

	return s.client.search(ctx, current.index, body)
}

// documentIDs는 결과에 나온 문서 ID를 중복 없이 모은다.
func documentIDs(hits []hit) []uuid.UUID {
	seen := map[uuid.UUID]bool{}
	var ids []uuid.UUID
	for _, found := range hits {
		id := found.Source.DocumentID
		if !seen[id] {
			seen[id] = true
			ids = append(ids, id)
		}
	}

	return ids
}

// currentResults는 문서의 현재 분석 결과로 만든 문단만 점수 순으로 최대 size개 돌려준다.
// 본문이 같은 문단은 점수가 가장 높은 결과의 Duplicates에 모은다.
// documents에는 같은 프로젝트의 검색 가능한 문서만 있어야 한다.
func currentResults(hits []hit, documents map[uuid.UUID]sqlcgen.FindSearchableDocumentsRow, size int) []Result {
	results := []Result{}
	positions := map[string]int{}
	for _, found := range hits {
		source := found.Source
		document, known := documents[source.DocumentID]
		isCurrent := known && document.ResultKey != nil && *document.ResultKey == source.ResultKey
		if !isCurrent {
			continue
		}

		location := Location{
			DocumentID: source.DocumentID, Filename: document.Filename, ChunkIndex: source.ChunkIndex, PageNos: source.PageNos,
		}
		if position, seen := positions[source.ContentSHA256]; seen {
			results[position].Duplicates = append(results[position].Duplicates, location)
			continue
		}
		if len(results) == size {
			continue
		}

		positions[source.ContentSHA256] = len(results)
		results = append(results, Result{
			Location:       location,
			DocumentStatus: document.Status,
			HeadingPath:    source.HeadingPath,
			Kind:           source.Kind,
			Body:           source.Body,
			SourceRefs:     source.SourceRefs,
			ReviewIssueIDs: source.ReviewIssueIDs,
			Score:          found.Score,
			Duplicates:     []Location{},
		})
	}

	return results
}
