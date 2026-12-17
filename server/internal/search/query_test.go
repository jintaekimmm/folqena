package search

import (
	"encoding/json"
	"os"
	"reflect"
	"slices"
	"testing"

	"github.com/google/uuid"
)

// TestBuildBodyMatchesSharedFixture는 Python API와 함께 쓰는 고정 파일의 요청 본문과 같은지 확인한다.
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
		encoded, err := json.Marshal(buildBody(item.Query, item.Mode, fixture.ProjectID, item.ExtraTerms, item.QueryVector))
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
