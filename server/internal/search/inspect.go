package search

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"math"
	"net/http"
	"slices"

	"github.com/google/uuid"

	"folqena/server/internal/refusal"
	"folqena/server/internal/usage"
)

// Placement는 한 검색 방식의 후보 안에서 문단이 나온 순위(1부터)와 점수다.
type Placement struct {
	Rank  int     `json:"rank"`
	Score float64 `json:"score"`
}

// InspectedChunk는 어느 한 방식에서라도 후보가 된 문단과 방식마다의 순위다. 후보에 없던 방식은 nil이다.
type InspectedChunk struct {
	Result
	Hybrid  *Placement
	Keyword *Placement
	Vector  *Placement
}

// Inspection은 질문 하나가 문단을 어떻게 찾았는지 보여 준다.
type Inspection struct {
	// Tokens는 질문을 색인과 같은 분석기로 나눈 말이고, Synonyms는 키워드 검색에 더한 동의어다.
	Tokens   []string
	Synonyms []string
	Chunks   []InspectedChunk
	// Excluded는 검색 엔진에는 있었지만 DB 확인(이전 분석 결과·삭제·범위)에서 뺀 문단 수다.
	Excluded int
	// SemanticError는 의미 검색이 실패한 이유의 고정 코드다. 이때는 키워드 순위만 있다.
	SemanticError string
}

// Inspect는 같은 질문을 세 방식으로 각각 검색해 문단마다 순위와 점수를 모은다. 본문이 같은 문단도 합치지 않는다.
//
// 의미 검색만 실패하면 키워드 결과와 실패 코드를 함께 돌려준다. 실행 한 건을 검색 사용량에 남긴다.
func (s *Service) Inspect(ctx context.Context, request Request) (Inspection, error) {
	var inspection Inspection
	run := usage.Execution{ID: request.ID, ProjectID: request.ProjectID, UserID: request.UserID, Kind: "search"}
	err := usage.Track(ctx, s.store, s.logger, run, func(*usage.Tracker) (err error) {
		inspection, err = s.inspect(ctx, request)
		return err
	})

	return inspection, err
}

// inspect는 질문을 분석하고 키워드·의미·결합 검색을 차례로 실행한다.
func (s *Service) inspect(ctx context.Context, request Request) (Inspection, error) {
	area, err := s.Resolve(ctx, request.ProjectID, request.Scope)
	if err != nil {
		return Inspection{}, err
	}
	synonyms, err := s.Synonyms(ctx, request.ProjectID, request.Query)
	if err != nil {
		return Inspection{}, err
	}
	tokens, err := s.Tokens(ctx, request.Query)
	if err != nil {
		return Inspection{}, err
	}

	inspection := Inspection{Tokens: tokens[0], Synonyms: synonyms}
	placements := newPlacementTable()
	for _, mode := range []Mode{Keyword, Vector, Hybrid} {
		chunks, dropped, err := s.checkedCandidates(ctx, area, request.Query, mode, synonyms)
		var refused *refusal.Error
		if mode != Keyword && errors.As(err, &refused) && ctx.Err() == nil {
			inspection.SemanticError = refused.Code
			break
		}
		if err != nil {
			return Inspection{}, err
		}
		placements.add(mode, chunks, dropped)
	}
	inspection.Chunks = placements.sorted()
	inspection.Excluded = len(placements.dropped)

	return inspection, nil
}

// placementTable은 방식마다 찾은 문단을 문단 ID로 모은다.
type placementTable struct {
	chunks  map[string]*InspectedChunk
	dropped map[string]bool
}

// newPlacementTable은 빈 표를 만든다.
func newPlacementTable() *placementTable {
	return &placementTable{chunks: map[string]*InspectedChunk{}, dropped: map[string]bool{}}
}

// add는 한 방식의 점수 순 문단과 DB 확인에서 빠진 문단을 더한다.
func (t *placementTable) add(mode Mode, chunks []Result, dropped []string) {
	for position, chunk := range chunks {
		id := chunkID(chunk.DocumentID, chunk.ChunkIndex)
		if t.chunks[id] == nil {
			t.chunks[id] = &InspectedChunk{Result: chunk}
		}

		placement := &Placement{Rank: position + 1, Score: chunk.Score}
		switch mode {
		case Keyword:
			t.chunks[id].Keyword = placement
		case Vector:
			t.chunks[id].Vector = placement
		default:
			t.chunks[id].Hybrid = placement
		}
	}
	for _, id := range dropped {
		t.dropped[id] = true
	}
}

// sorted는 결합 검색, 키워드, 의미 검색 순위가 높은 차례로 문단을 돌려준다. 순위가 없으면 뒤로 보낸다.
func (t *placementTable) sorted() []InspectedChunk {
	chunks := make([]InspectedChunk, 0, len(t.chunks))
	for _, chunk := range t.chunks {
		chunks = append(chunks, *chunk)
	}
	slices.SortFunc(chunks, func(a, b InspectedChunk) int {
		return cmp.Or(
			cmp.Compare(rankOf(a.Hybrid), rankOf(b.Hybrid)),
			cmp.Compare(rankOf(a.Keyword), rankOf(b.Keyword)),
			cmp.Compare(rankOf(a.Vector), rankOf(b.Vector)),
		)
	})

	return chunks
}

// rankOf는 순위를 돌려주고, 후보가 아니면 가장 뒤의 값으로 본다.
func rankOf(placement *Placement) int {
	if placement == nil {
		return math.MaxInt
	}

	return placement.Rank
}

// DocumentChunks는 문서의 지금 분석 결과로 만든 문단을 순번 from부터 최대 size개와 전체 수로 돌려준다.
// 색인이 아직 끝나지 않은 문서는 0개다.
func (s *Service) DocumentChunks(ctx context.Context, projectID, documentID uuid.UUID, resultKey string, from, size int) ([]Result, int, error) {
	conditions := append(projectFilters(projectID),
		map[string]any{"term": map[string]any{"document_id": documentID.String()}},
		map[string]any{"term": map[string]any{"result_key": resultKey}},
	)
	var response struct {
		Hits struct {
			Total struct {
				Value int `json:"value"`
			} `json:"total"`
			Hits []hit `json:"hits"`
		} `json:"hits"`
	}
	err := s.client.send(ctx, http.MethodPost, "/"+indexAlias+"/_search", map[string]any{
		"size":             size,
		"_source":          sourceFields,
		"track_total_hits": true,
		"query":            map[string]any{"bool": map[string]any{"filter": conditions}},
		// 순번은 0부터 빠짐없이 이어진다. search_after는 from과 달리 1만 개 뒤도 읽고 전체 수를 바꾸지 않는다.
		"search_after": []any{from - 1},
		"sort":         []any{map[string]any{"chunk_index": "asc"}},
	}, &response)
	if err != nil {
		return nil, 0, asRefusal(ctx, fmt.Errorf("read document chunks: %w", err))
	}

	chunks := make([]Result, 0, len(response.Hits.Hits))
	for _, found := range response.Hits.Hits {
		chunks = append(chunks, resultOf(found))
	}

	return chunks, response.Hits.Total.Value, nil
}
