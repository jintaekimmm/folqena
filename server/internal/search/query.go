package search

import (
	"strings"

	"github.com/google/uuid"
	"golang.org/x/text/cases"
)

// Mode는 검색 방식이다.
type Mode string

const (
	// Hybrid는 키워드와 의미 검색 점수를 함께 쓴다.
	Hybrid Mode = "hybrid"
	// Vector는 의미 검색만 쓴다.
	Vector Mode = "vector"
	// Keyword는 키워드(BM25) 검색만 쓴다.
	Keyword Mode = "keyword"
)

const (
	// candidateDepth는 검색 방식마다 가져오는 후보 수다. DB 확인에서 빠지거나 합쳐질 결과를 감안한다.
	candidateDepth = 50
	maxExtraTerms  = 20
	// 동의어는 원래 질의보다 조금 낮게 센다.
	extraTermsBoost = 0.8
)

var sourceFields = []string{
	"document_id", "result_key", "chunk_index", "kind", "heading_path",
	"body", "page_nos", "source_refs", "review_issue_ids", "content_sha256",
}

// buildBody는 OpenSearch 검색 요청 본문을 만든다. Python API의 build_search_body와 같은 본문이며,
// 두 구현은 tests/fixtures/search_bodies.json으로 함께 검사한다.
//
// 프로젝트·삭제 필터는 키워드와 벡터 후보 단계에 모두 넣는다. extraTerms는 키워드 검색에만 더한다.
// vector가 nil이면 OpenSearch가 질문 문장으로 임베딩을 만든다(neural).
func buildBody(query string, mode Mode, projectID uuid.UUID, extraTerms []string, vector []float32) map[string]any {
	filters := projectFilters(projectID)

	var searchQuery any
	switch mode {
	case Keyword:
		searchQuery = keywordClause(query, extraTerms, filters)
	case Vector:
		searchQuery = vectorClause(query, vector, filters)
	default:
		searchQuery = map[string]any{"hybrid": map[string]any{
			"pagination_depth": candidateDepth,
			"queries":          []any{keywordClause(query, extraTerms, filters), vectorClause(query, vector, filters)},
		}}
	}

	return map[string]any{"size": candidateDepth, "_source": sourceFields, "query": searchQuery}
}

// projectFilters는 프로젝트의 삭제하지 않은 문단만 남기는 조건이다.
func projectFilters(projectID uuid.UUID) []any {
	return []any{
		map[string]any{"term": map[string]any{"project_id": projectID.String()}},
		map[string]any{"term": map[string]any{"deleted": false}},
	}
}

// keywordClause는 질의와 동의어 중 하나라도 맞는 문단을 찾는 절을 만든다.
func keywordClause(query string, extraTerms []string, filters []any) map[string]any {
	clauses := []any{map[string]any{"match": map[string]any{"text": query}}}
	if len(extraTerms) > 0 {
		clauses = append(clauses, map[string]any{"match": map[string]any{
			"text": map[string]any{"query": strings.Join(extraTerms, " "), "boost": extraTermsBoost},
		}})
	}

	return map[string]any{"bool": map[string]any{
		"should":               clauses,
		"minimum_should_match": 1,
		"filter":               filters,
	}}
}

// vectorClause는 질문 벡터(knn) 또는 질문 문장(neural)으로 가까운 문단을 찾는 절을 만든다.
func vectorClause(query string, vector []float32, filters []any) map[string]any {
	embedding := map[string]any{
		"k":      candidateDepth,
		"filter": map[string]any{"bool": map[string]any{"filter": filters}},
	}
	if vector == nil {
		embedding["query_text"] = query
		return map[string]any{"neural": map[string]any{"embedding": embedding}}
	}
	embedding["vector"] = vector

	return map[string]any{"knn": map[string]any{"embedding": embedding}}
}

// matchingSynonyms는 질의에 들어 있는 단어와 같은 묶음의 나머지 단어를 묶음·단어 순서대로 최대 20개 모은다.
// 대소문자를 무시하고, 조사가 붙어도 글자가 들어 있으면 찾는다.
func matchingSynonyms(query string, groups [][]string) []string {
	text := Fold(query)
	seen := map[string]bool{}
	var found []string

	for _, group := range groups {
		if !containsAny(text, group) {
			continue
		}

		for _, term := range group {
			if strings.Contains(text, Fold(term)) || seen[term] {
				continue
			}
			seen[term] = true
			found = append(found, term)
		}
	}

	return found[:min(len(found), maxExtraTerms)]
}

// containsAny는 묶음의 단어가 하나라도 text에 들어 있는지 확인한다.
func containsAny(text string, group []string) bool {
	for _, term := range group {
		if strings.Contains(text, Fold(term)) {
			return true
		}
	}

	return false
}

// Fold는 대소문자를 무시하고 비교할 수 있는 글자로 바꾼다.
func Fold(text string) string {
	return cases.Fold().String(text)
}
