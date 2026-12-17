package keywords

import (
	"fmt"
	"reflect"
	"slices"
	"strings"
	"testing"

	"folqena/server/internal/gateway"
	"folqena/server/internal/search"
	"folqena/server/internal/testcases"
)

// passagesOf는 순번·쪽 번호가 같은 문단을 만든다.
func passagesOf(bodies []string) []passage {
	var chunks []search.Result
	for number, body := range bodies {
		chunks = append(chunks, search.Result{
			Location: search.Location{Filename: fmt.Sprintf("f%d.docx", number), ChunkIndex: number, PageNos: []int{number}}, Body: body,
		})
	}

	return preparePassages(chunks)
}

// positions는 근거를 [파일 이름, 순번]으로 줄인다.
func positions(evidence []Evidence) [][]any {
	found := [][]any{}
	for _, item := range evidence {
		found = append(found, []any{item.Filename, float64(item.ChunkIndex)})
	}

	return found
}

// TestSuggestions는 모델 제안의 형식 확인·중복 제거·근거 대조를 기준 결과와 비교한다.
func TestSuggestions(t *testing.T) {
	type expected struct {
		Term        string
		Counterpart *string
		Reason      string
		Evidence    [][]any
	}
	data := testcases.Load[struct {
		Bodies []string
		Cases  []struct {
			Content     string
			Suggestions []expected
		}
	}](t, "suggestions.json")
	passages := passagesOf(data.Bodies)

	for _, item := range data.Cases {
		suggestions := parseSuggestions(item.Content)
		attachEvidence(suggestions, passages)
		got := []expected{}
		for _, suggestion := range suggestions {
			got = append(got, expected{suggestion.Term, suggestion.Counterpart, suggestion.Reason, positions(suggestion.Evidence)})
		}
		if !reflect.DeepEqual(got, item.Suggestions) {
			t.Errorf("suggestions of %q = %+v, want %+v", item.Content, got, item.Suggestions)
		}
	}
}

// TestFrequentTerms는 반복 줄 제거와 빈도 기준 용어를 기준 결과와 비교한다.
func TestFrequentTerms(t *testing.T) {
	data := testcases.Load[struct {
		Bodies, Stripped, Excluded []string
		Tokens                     [][]string
		Terms                      []struct {
			Term     string
			Score    float64
			Chunks   int
			Evidence [][]any
		}
	}](t, "frequent.json")
	passages := passagesOf(data.Bodies)

	for number, text := range withoutRepeatedLines(passages) {
		if strings.TrimSpace(text) != strings.TrimSpace(data.Stripped[number]) {
			t.Errorf("stripped %d = %q, want %q", number, text, data.Stripped[number])
		}
	}
	terms := selectFrequent(data.Tokens, passages, data.Excluded, 10)
	if len(terms) != len(data.Terms) {
		t.Fatalf("terms = %+v, want %+v", terms, data.Terms)
	}
	for number, want := range data.Terms {
		got := terms[number]
		matches := got.Text == want.Term && got.Score == want.Score && got.Chunks == want.Chunks &&
			got.Basis == basisFrequent && reflect.DeepEqual(positions(got.Evidence), want.Evidence)
		if !matches {
			t.Errorf("term %d = %+v, want %+v", number, got, want)
		}
	}
}

// TestSuggestionMessages는 자료를 자르고 경계 표식을 바꾼 모델 입력을 기준 결과와 비교한다.
func TestSuggestionMessages(t *testing.T) {
	data := testcases.Load[struct {
		Bodies   []string
		Messages []gateway.Message
	}](t, "messages.json")
	if got := suggestionMessages("질의", passagesOf(data.Bodies)); !reflect.DeepEqual(got, data.Messages) {
		t.Errorf("messages = %q, want %q", got, data.Messages)
	}
}

// TestDistinctiveTermsNeedEvidence는 질의 토큰과 본문에 없는 용어를 빼고 요청 수만큼 고르는지 확인한다.
func TestDistinctiveTermsNeedEvidence(t *testing.T) {
	candidates := []search.Term{{Text: "출장비"}, {Text: "없음"}, {Text: "정산"}, {Text: "버스"}, {Text: "요금"}}
	terms := selectDistinctive(candidates, passagesOf([]string{"출장비 정산", "버스 요금"}), []string{"출장비"}, 2)
	names := make([]string, 0, len(terms))
	for _, term := range terms {
		names = append(names, term.Text)
	}
	if !slices.Equal(names, []string{"정산", "버스"}) {
		t.Errorf("terms = %v", names)
	}
}
