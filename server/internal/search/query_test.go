package search

import (
	"encoding/json"
	"os"
	"reflect"
	"slices"
	"strings"
	"testing"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
)

// TestBuildBodyMatchesSharedFixture는 평가로 정한 검색식을 담은 기준 파일의 요청 본문과 같은지 확인한다.
func TestBuildBodyMatchesSharedFixture(t *testing.T) {
	content, err := os.ReadFile("../../../tests/fixtures/search_bodies.json")
	if err != nil {
		t.Fatal(err)
	}

	var fixture struct {
		ProjectID uuid.UUID `json:"project_id"`
		Cases     []struct {
			Query       string    `json:"query"`
			Mode        Mode      `json:"mode"`
			ExtraTerms  []string  `json:"extra_terms"`
			QueryVector []float32 `json:"query_vector"`
			Body        any       `json:"body"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(content, &fixture); err != nil {
		t.Fatal(err)
	}
	if len(fixture.Cases) == 0 {
		t.Fatal("fixture has no cases")
	}

	for _, item := range fixture.Cases {
		encoded, err := json.Marshal(buildBody(item.Query, item.Mode, WholeProject(fixture.ProjectID), item.ExtraTerms, item.QueryVector))
		if err != nil {
			t.Fatal(err)
		}
		var body any
		if err := json.Unmarshal(encoded, &body); err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(body, item.Body) {
			t.Errorf("mode %s, terms %v: body differs: %s", item.Mode, item.ExtraTerms, encoded)
		}
	}
}

// TestMatchingSynonyms는 조사가 붙은 단어·대소문자·중복·질의에 이미 있는 단어와 20개 상한을 확인한다.
func TestMatchingSynonyms(t *testing.T) {
	groups := [][]string{{"월급", "급여", "임금"}, {"VPN", "가상사설망"}, {"임금", "급여", "보수"}, {"휴가", "연차"}}
	if found := matchingSynonyms("월급은 vpn으로 확인?", groups); !slices.Equal(found, []string{"급여", "임금", "가상사설망"}) {
		t.Errorf("unexpected terms: %v", found)
	}
	if found := matchingSynonyms("보안", groups); len(found) != 0 {
		t.Errorf("unexpected terms: %v", found)
	}

	long := []string{"단어"}
	for letter := 'a'; letter <= 'z'; letter++ {
		long = append(long, string(letter))
	}
	if found := matchingSynonyms("단어", [][]string{long}); len(found) != maxExtraTerms {
		t.Errorf("expected %d terms, got %d", maxExtraTerms, len(found))
	}
}

// TestSearchPipelineName은 세대 인덱스 이름만 받아 그 세대의 pipeline 이름을 만드는지 확인한다.
func TestSearchPipelineName(t *testing.T) {
	for index, expected := range map[string]string{
		"folqena-chunks-g0001": "folqena-chunks-search",
		"folqena-chunks-g0002": "folqena-chunks-g0002-search",
	} {
		if name, err := searchPipelineName(index); err != nil || name != expected {
			t.Errorf("%s: got %q, %v", index, name, err)
		}
	}

	for _, index := range []string{"folqena-chunks", "folqena-chunks-g", "folqena-chunks-gx", "folqena-chunks-g0000", "other-g0002"} {
		if _, err := searchPipelineName(index); err == nil {
			t.Errorf("%s was accepted", index)
		}
	}
}

// TestAreaLimitsEveryCandidateQuery는 좁힌 범위가 키워드와 벡터 후보 단계에 모두 들어가는지,
// 맞는 문서가 없는 범위를 프로젝트 전체와 구분하는지 확인한다.
func TestAreaLimitsEveryCandidateQuery(t *testing.T) {
	projectID, chosen, other := uuid.New(), uuid.New(), uuid.New()
	area := Area{ProjectID: projectID, isLimited: true, documents: []sqlcgen.FindDocumentsInScopeRow{{ID: chosen}}}

	encoded, err := json.Marshal(buildBody("출장비", Hybrid, area, nil, []float32{1}))
	if err != nil {
		t.Fatal(err)
	}
	condition := `{"terms":{"document_id":["` + chosen.String() + `"]}}`
	if count := strings.Count(string(encoded), condition); count != 2 {
		t.Errorf("expected the filter in 2 queries, got %d: %s", count, encoded)
	}
	if !area.contains(chosen) || area.contains(other) || area.IsEmpty() {
		t.Error("area does not match the chosen document")
	}

	nothing := Area{ProjectID: projectID, isLimited: true}
	if !nothing.IsEmpty() || nothing.contains(chosen) {
		t.Error("an empty scope must not mean the whole project")
	}
	if whole := WholeProject(projectID); whole.IsEmpty() || !whole.contains(other) {
		t.Error("the whole project must contain every document")
	}
}
