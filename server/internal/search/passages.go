package search

import (
	"cmp"
	"context"
	"fmt"
	"net/http"
	"slices"

	"github.com/google/uuid"
	"golang.org/x/sync/errgroup"
)

const (
	// 색인할 때 쓴 한국어·영어 분석기 이름과 문서당 문단 상한이다(src/domain/search/chunk_index.py).
	analyzerName         = "ko_en"
	maxChunksPerDocument = 100_000
	concurrentAnalyses   = 8
	// 두 문단 이상에 나온 용어만 후보로 본다. 한 문단에만 있는 용어는 우연일 가능성이 크다.
	minTermChunks = 2
)

// Neighbor는 어떤 문단의 바로 앞이나 뒤 문단이다.
type Neighbor struct {
	ChunkIndex  int
	HeadingPath []string
	PageNos     []int
	Body        string
	SourceRefs  []string
}

// Term은 고른 문단에 프로젝트 전체보다 유난히 많이 나오는 용어다.
type Term struct {
	Text   string  `json:"key"`
	Score  float64 `json:"score"`
	Chunks int     `json:"doc_count"`
}

// chunkID는 OpenSearch에 저장한 문단의 ID를 만든다.
func chunkID(documentID uuid.UUID, index int) string {
	return fmt.Sprintf("%s-%05d", documentID, index)
}

// Neighbors는 문단의 바로 앞뒤 문단을 순서대로 읽는다. 같은 분석 결과로 만든 삭제하지 않은 문단만 돌려준다.
func (s *Service) Neighbors(ctx context.Context, documentID uuid.UUID, chunkIndex int, resultKey string) ([]Neighbor, error) {
	var ids []string
	for _, index := range []int{chunkIndex - 1, chunkIndex + 1} {
		if index >= 0 && index < maxChunksPerDocument {
			ids = append(ids, chunkID(documentID, index))
		}
	}

	hits, err := s.client.search(ctx, indexAlias, map[string]any{
		"size":    len(ids),
		"_source": map[string]any{"excludes": []string{"embedding"}},
		"query":   map[string]any{"ids": map[string]any{"values": ids}},
	})
	if err != nil {
		return nil, asRefusal(ctx, err)
	}

	return usableNeighbors(hits, resultKey), nil
}

// usableNeighbors는 같은 분석 결과의 삭제하지 않은 문단만 순서대로 남긴다.
func usableNeighbors(hits []hit, resultKey string) []Neighbor {
	var neighbors []Neighbor
	for _, found := range hits {
		source := found.Source
		if source.ResultKey != resultKey || source.Deleted == nil || *source.Deleted {
			continue
		}
		neighbors = append(neighbors, Neighbor{
			ChunkIndex: source.ChunkIndex, HeadingPath: source.HeadingPath, PageNos: source.PageNos,
			Body: source.Body, SourceRefs: source.SourceRefs,
		})
	}
	slices.SortFunc(neighbors, func(a, b Neighbor) int { return cmp.Compare(a.ChunkIndex, b.ChunkIndex) })

	return neighbors
}

// SignificantTerms는 chunks에 프로젝트 전체보다 많이 나오는 용어를 점수 순으로 최대 size개 센다.
// skipRepeated가 참이면 머리말처럼 반복되는 문구를 빼고 센다.
func (s *Service) SignificantTerms(ctx context.Context, projectID uuid.UUID, chunks []Result, size int, skipRepeated bool) ([]Term, error) {
	ids := make([]string, 0, len(chunks))
	for _, chunk := range chunks {
		ids = append(ids, chunkID(chunk.DocumentID, chunk.ChunkIndex))
	}

	body := map[string]any{
		"size":  0,
		"query": map[string]any{"ids": map[string]any{"values": ids}},
		"aggs": map[string]any{"terms": map[string]any{"significant_text": map[string]any{
			"field":                 "text",
			"size":                  size,
			"min_doc_count":         minTermChunks,
			"filter_duplicate_text": skipRepeated,
			// 한 글자 용어와 숫자·기호만으로 된 용어는 뺀다.
			"exclude":           `.|[0-9.,%·\-]+`,
			"background_filter": map[string]any{"bool": map[string]any{"filter": projectFilters(projectID)}},
		}}},
	}
	var response struct {
		Aggregations struct {
			Terms struct {
				Buckets []Term `json:"buckets"`
			} `json:"terms"`
		} `json:"aggregations"`
	}
	err := s.client.send(ctx, http.MethodPost, "/"+indexAlias+"/_search", body, &response)

	return response.Aggregations.Terms.Buckets, asRefusal(ctx, err)
}

// Tokens는 문장마다 색인과 같은 분석기로 나눈 토큰을 나온 순서대로 돌려준다.
func (s *Service) Tokens(ctx context.Context, texts ...string) ([][]string, error) {
	tokens := make([][]string, len(texts))
	group, groupCtx := errgroup.WithContext(ctx)
	group.SetLimit(concurrentAnalyses)
	for number, text := range texts {
		group.Go(func() (err error) {
			tokens[number], err = s.client.analyze(groupCtx, text)
			return err
		})
	}

	return tokens, asRefusal(ctx, group.Wait())
}

// analyze는 문장 하나를 토큰으로 나눈다.
func (c *client) analyze(ctx context.Context, text string) ([]string, error) {
	var response struct {
		Tokens []struct {
			Token string `json:"token"`
		} `json:"tokens"`
	}
	body := map[string]any{"analyzer": analyzerName, "text": text}
	if err := c.send(ctx, http.MethodPost, "/"+indexAlias+"/_analyze", body, &response); err != nil {
		return nil, err
	}

	tokens := make([]string, 0, len(response.Tokens))
	for _, item := range response.Tokens {
		tokens = append(tokens, item.Token)
	}

	return tokens, nil
}
