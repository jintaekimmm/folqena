package search

import (
	"context"
	"errors"
	"maps"
	"net/http"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/config"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
	"folqena/server/internal/usage"
)

var (
	errSearchUnavailable = refusal.New(http.StatusServiceUnavailable, "SEARCH_UNAVAILABLE")
	errSearchFailed      = refusal.New(http.StatusBadGateway, "SEARCH_FAILED")
)

// Request는 확인한 프로젝트의 검색 요청이다. RequestID는 사용량 기록의 ID로도 쓴다.
type Request struct {
	ID        uuid.UUID
	ProjectID uuid.UUID
	UserID    uuid.UUID
	Query     string
	Mode      Mode
	Size      int
	// Scope가 비어 있으면 프로젝트 전체에서 찾는다.
	Scope Scope
}

// Result는 DB 상태까지 확인한 문단 하나다. Duplicates는 본문이 같은 다른 문단의 위치다.
type Result struct {
	Location
	DocumentStatus string
	// ResultKey는 이 문단을 만든 문서의 현재 분석 결과 위치다.
	ResultKey      string
	HeadingPath    []string
	Kind           string
	Body           string
	SourceRefs     []string
	ReviewIssueIDs []string
	Score          float64
	Duplicates     []Location
	contentHash    string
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
// 검색 엔진 실패는 503 SEARCH_UNAVAILABLE이나 502 SEARCH_FAILED 거부 오류로 돌려준다.
func (s *Service) Search(ctx context.Context, request Request) ([]Result, error) {
	started := time.Now()
	var results []Result
	run := usage.Execution{ID: request.ID, ProjectID: request.ProjectID, UserID: request.UserID, Kind: "search"}
	err := usage.Track(ctx, s.store, s.logger, run, func(*usage.Tracker) error {
		area, err := s.Resolve(ctx, request.ProjectID, request.Scope)
		if err != nil {
			return err
		}
		terms, err := s.Synonyms(ctx, request.ProjectID, request.Query)
		if err != nil {
			return err
		}
		chunks, err := s.currentChunks(ctx, area, request.Query, request.Mode, terms)
		results = collapse(chunks, request.Size)
		return err
	})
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

// Synonyms는 질의에 들어 있는 단어의 프로젝트 동의어를 최대 20개 찾는다.
func (s *Service) Synonyms(ctx context.Context, projectID uuid.UUID, query string) ([]string, error) {
	groups, err := s.store.Synonyms(ctx, projectID)
	if err != nil {
		return nil, err
	}

	return matchingSynonyms(query, groups), nil
}

// Passages는 area 안에서 hybrid 검색으로 본문이 서로 다른 문단을 점수 순으로 최대 size개 찾는다.
// extraTerms는 키워드 검색에만 덧붙인다. 사용량은 호출자가 기록한다.
func (s *Service) Passages(ctx context.Context, area Area, query string, extraTerms []string, size int) ([]Result, error) {
	chunks, err := s.Chunks(ctx, area, query, extraTerms)

	return collapse(chunks, size), err
}

// Chunks는 Passages와 같지만 본문이 같은 문단도 합치지 않고 검색 후보를 모두 돌려준다.
func (s *Service) Chunks(ctx context.Context, area Area, query string, extraTerms []string) ([]Result, error) {
	return s.currentChunks(ctx, area, query, Hybrid, extraTerms)
}

// asRefusal은 검색 엔진 실패를 사용자에게 알릴 고정 코드로 바꾼다. 취소와 다른 오류는 그대로 둔다.
func asRefusal(ctx context.Context, err error) error {
	switch {
	case ctx.Err() != nil:
		return err
	case errors.Is(err, ErrUnavailable):
		return errSearchUnavailable
	case errors.Is(err, ErrRejected):
		return errSearchFailed
	}

	return err
}

// currentChunks는 후보를 찾고 DB로 확인한 문단만 남긴다.
func (s *Service) currentChunks(ctx context.Context, area Area, query string, mode Mode, extraTerms []string) ([]Result, error) {
	chunks, _, err := s.checkedCandidates(ctx, area, query, mode, extraTerms)

	return chunks, err
}

// checkedCandidates는 후보를 찾아 DB로 확인한 문단과, 확인에서 빠진 문단의 ID를 나눠 돌려준다.
func (s *Service) checkedCandidates(ctx context.Context, area Area, query string, mode Mode, extraTerms []string) (chunks []Result, dropped []string, err error) {
	if area.IsEmpty() {
		return nil, nil, nil
	}
	hits, err := s.candidates(ctx, area, query, mode, extraTerms)
	if err != nil || len(hits) == 0 {
		return nil, nil, asRefusal(ctx, err)
	}

	documents, err := s.store.SearchableDocuments(ctx, area.ProjectID, documentIDs(hits))
	if err != nil {
		return nil, nil, err
	}

	// 검색 엔진의 필터와 별개로 DB에서 정한 범위를 다시 확인한다.
	maps.DeleteFunc(documents, func(id uuid.UUID, _ sqlcgen.FindSearchableDocumentsRow) bool { return !area.contains(id) })

	chunks, dropped = verify(hits, documents)

	return chunks, dropped, nil
}

// candidates는 검색 후보를 가져온다. 키워드 검색이거나 벡터를 보관하지 않으면 alias를 그대로 검색한다.
func (s *Service) candidates(ctx context.Context, area Area, query string, mode Mode, extraTerms []string) ([]hit, error) {
	if s.embeddings == nil || mode == Keyword {
		body := buildBody(query, mode, area, extraTerms, nil)
		return s.client.search(ctx, indexAlias, body)
	}

	current, err := s.embeddings.target(ctx)
	if err != nil {
		return nil, err
	}

	vector, err := s.embeddings.vector(ctx, current.modelID, query)
	if err != nil {
		return nil, err
	}
	body := buildBody(query, mode, area, extraTerms, vector)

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

// verify는 문서의 현재 분석 결과로 만든 문단만 점수 순으로 남기고, 뺀 문단의 ID를 함께 돌려준다.
// documents에는 같은 프로젝트의 검색 가능한 문서만 있어야 한다.
func verify(hits []hit, documents map[uuid.UUID]sqlcgen.FindSearchableDocumentsRow) (results []Result, dropped []string) {
	for _, found := range hits {
		source := found.Source
		document, known := documents[source.DocumentID]
		isCurrent := known && document.ResultKey != nil && *document.ResultKey == source.ResultKey
		if !isCurrent {
			dropped = append(dropped, chunkID(source.DocumentID, source.ChunkIndex))
			continue
		}

		result := resultOf(found)
		result.Filename = document.Filename
		result.DocumentStatus = document.Status
		results = append(results, result)
	}

	return results, dropped
}

// resultOf는 검색 엔진의 문단을 결과로 바꾼다. 파일 이름과 문서 상태는 DB에서 읽은 쪽이 채운다.
func resultOf(found hit) Result {
	source := found.Source

	return Result{
		Location:       Location{DocumentID: source.DocumentID, ChunkIndex: source.ChunkIndex, PageNos: source.PageNos},
		ResultKey:      source.ResultKey,
		HeadingPath:    source.HeadingPath,
		Kind:           source.Kind,
		Body:           source.Body,
		SourceRefs:     source.SourceRefs,
		ReviewIssueIDs: source.ReviewIssueIDs,
		Score:          found.Score,
		Duplicates:     []Location{},
		contentHash:    source.ContentSHA256,
	}
}

// collapse는 본문이 다른 문단을 점수 순으로 최대 size개 고르고, 본문이 같은 문단의 위치는 Duplicates에 모은다.
func collapse(chunks []Result, size int) []Result {
	results := []Result{}
	positions := map[string]int{}
	for _, chunk := range chunks {
		if position, seen := positions[chunk.contentHash]; seen {
			results[position].Duplicates = append(results[position].Duplicates, chunk.Location)
			continue
		}
		if len(results) < size {
			positions[chunk.contentHash] = len(results)
			results = append(results, chunk)
		}
	}

	return results
}
