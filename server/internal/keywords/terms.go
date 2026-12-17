package keywords

import (
	"cmp"
	_ "embed"
	"encoding/json"
	"fmt"
	"html"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/google/uuid"

	"folqena/server/internal/answers"
	"folqena/server/internal/gateway"
	"folqena/server/internal/search"
)

const (
	evidencePerTerm = 3
	// 모델에 자료로 넘기는 문단 수와 문단마다의 최대 글자 수다.
	suggestionChunks      = 8
	suggestionChunkLength = 1200
	maxSuggestions        = 10
	minSuggestionLength   = 2
	maxSuggestionLength   = 60
	maxReasonLength       = 200

	// 이 비율 이상의 문단(최소 세 개)에 똑같이 나오는 줄은 머리말 같은 반복 문구로 본다.
	repeatedLineShare     = 0.3
	minRepeatedLineChunks = 3
	minFrequentChunks     = 2

	basisDistinctive = "distinctive"
	basisFrequent    = "frequent"
)

var (
	//go:embed suggestion_prompt.txt
	suggestionPrompt string

	htmlTagPattern = regexp.MustCompile(`<[^>]+>`)
	// 한 글자, 숫자·기호만, 두 글자 이하 영문·숫자 용어는 빈도 기준에서 뺀다.
	ignoredTermPattern = regexp.MustCompile(`^(?:.|[0-9.,%·\-]+|[a-z0-9]{1,2})$`)
)

// Evidence는 용어가 글자 그대로 나온 문단의 위치다.
type Evidence struct {
	DocumentID uuid.UUID `json:"document_id"`
	Filename   string    `json:"filename"`
	ChunkIndex int       `json:"chunk_index"`
	PageNos    []int     `json:"page_nos"`
}

// Term은 문서에서 고른 용어다. Basis가 distinctive면 프로젝트 전체보다 근거 문단에 유난히 많은 용어,
// frequent면 근거 문단 여러 곳에 나온 용어다. 점수는 사실 관계의 강도가 아니다.
type Term struct {
	Text     string
	Basis    string
	Score    float64
	Chunks   int
	Evidence []Evidence
}

// Suggestion은 모델이 제안한 용어다. Evidence가 비어 있으면 근거 문단에 없는 용어다.
type Suggestion struct {
	Term        string
	Counterpart *string
	Reason      string
	Evidence    []Evidence
}

// passage는 표 태그를 뺀 본문과 비교용 글자를 미리 만든 문단이다.
type passage struct {
	search.Result
	plain  string
	folded string
}

// preparePassages는 검색한 문단에서 표 HTML 태그를 빼고 HTML 문자 참조를 푼다.
func preparePassages(chunks []search.Result) []passage {
	passages := make([]passage, 0, len(chunks))
	for _, chunk := range chunks {
		plain := html.UnescapeString(htmlTagPattern.ReplaceAllString(chunk.Body, " "))
		passages = append(passages, passage{Result: chunk, plain: plain, folded: search.Fold(plain)})
	}

	return passages
}

// findEvidence는 용어가 글자 그대로(대소문자 무시) 나온 문단을 점수 순으로 최대 세 개 찾는다.
func findEvidence(term string, passages []passage) []Evidence {
	needle := search.Fold(term)
	found := []Evidence{}
	for _, item := range passages {
		if len(found) == evidencePerTerm {
			break
		}
		if strings.Contains(item.folded, needle) {
			found = append(found, Evidence{
				DocumentID: item.DocumentID, Filename: item.Filename, ChunkIndex: item.ChunkIndex, PageNos: item.PageNos,
			})
		}
	}

	return found
}

// selectDistinctive는 집계 후보에서 질의의 토큰과 근거 없는 용어를 빼고 최대 size개 고른다.
func selectDistinctive(candidates []search.Term, passages []passage, queryTokens []string, size int) []Term {
	terms := []Term{}
	for _, candidate := range candidates {
		if len(terms) == size {
			break
		}
		if slices.Contains(queryTokens, candidate.Text) {
			continue
		}
		if evidence := findEvidence(candidate.Text, passages); len(evidence) > 0 {
			terms = append(terms, Term{
				Text: candidate.Text, Basis: basisDistinctive, Score: candidate.Score, Chunks: candidate.Chunks, Evidence: evidence,
			})
		}
	}

	return terms
}

// withoutRepeatedLines는 여러 문단에 똑같이 나오는 줄을 뺀 본문을 같은 순서로 돌려준다.
func withoutRepeatedLines(passages []passage) []string {
	chunksWithLine := map[string]int{}
	for _, item := range passages {
		seen := map[string]bool{}
		for line := range strings.Lines(item.plain) {
			line = strings.TrimSpace(line)
			if line != "" && !seen[line] {
				seen[line] = true
				chunksWithLine[line]++
			}
		}
	}

	threshold := max(minRepeatedLineChunks, int(float64(len(passages))*repeatedLineShare))
	texts := make([]string, 0, len(passages))
	for _, item := range passages {
		var kept strings.Builder
		for line := range strings.Lines(item.plain) {
			if chunksWithLine[strings.TrimSpace(line)] < threshold {
				kept.WriteString(line)
			}
		}
		texts = append(texts, kept.String())
	}

	return texts
}

// selectFrequent는 두 문단 이상에 나온 용어를 문단 수, 전체 횟수, 글자 순으로 최대 size개 고른다.
// chunkTokens는 문단마다의 분석기 토큰이고, 점수는 용어가 나온 문단의 비율이다.
func selectFrequent(chunkTokens [][]string, passages []passage, excluded []string, size int) []Term {
	chunks, total := map[string]int{}, map[string]int{}
	for _, tokens := range chunkTokens {
		seen := map[string]bool{}
		for _, token := range tokens {
			total[token]++
			if !seen[token] {
				seen[token] = true
				chunks[token]++
			}
		}
	}

	var candidates []string
	for token, count := range chunks {
		if count >= minFrequentChunks && !slices.Contains(excluded, token) && !ignoredTermPattern.MatchString(token) {
			candidates = append(candidates, token)
		}
	}
	slices.SortFunc(candidates, func(a, b string) int {
		return cmp.Or(cmp.Compare(chunks[b], chunks[a]), cmp.Compare(total[b], total[a]), cmp.Compare(a, b))
	})

	var terms []Term
	for _, candidate := range candidates {
		if len(terms) == size {
			break
		}
		if evidence := findEvidence(candidate, passages); len(evidence) > 0 {
			score := float64(chunks[candidate]) / float64(len(chunkTokens))
			terms = append(terms, Term{
				Text: candidate, Basis: basisFrequent, Score: score, Chunks: chunks[candidate], Evidence: evidence,
			})
		}
	}

	return terms
}

// suggestionMessages는 지시, 번호를 붙인 자료, 질의로 모델 입력을 만든다. 본문 안의 자료 경계 표식은 바꾼다.
func suggestionMessages(query string, passages []passage) []gateway.Message {
	boundaries := strings.NewReplacer("<source", "&lt;source", "</source>", "&lt;/source&gt;")
	var user strings.Builder
	for number, item := range passages[:min(len(passages), suggestionChunks)] {
		body := []rune(item.Body)
		excerpt := boundaries.Replace(string(body[:min(len(body), suggestionChunkLength)]))
		fmt.Fprintf(&user, "<source id=\"S%d\">\n%s\n</source>\n\n", number+1, excerpt)
	}
	user.WriteString("질의: " + query)

	return []gateway.Message{{Role: "system", Content: suggestionPrompt}, {Role: "user", Content: user.String()}}
}

// parseSuggestions는 모델 응답의 첫 {부터 마지막 }까지를 JSON으로 읽어 형식이 맞는 제안을 최대 열 개 남긴다.
// 읽을 수 없으면 빈 목록이고, 같은 용어는 처음 것만 남긴다.
func parseSuggestions(content string) []Suggestion {
	text := answers.RemoveThinking(content)
	start, end := strings.Index(text, "{"), strings.LastIndex(text, "}")
	if start < 0 || end < start {
		return nil
	}
	var listed struct {
		Suggestions []json.RawMessage `json:"suggestions"`
	}
	if err := json.Unmarshal([]byte(text[start:end+1]), &listed); err != nil {
		return nil
	}

	var suggestions []Suggestion
	seen := map[string]bool{}
	for _, raw := range listed.Suggestions {
		suggestion, valid := parseSuggestion(raw)
		key := search.Fold(suggestion.Term)
		if !valid || seen[key] || len(suggestions) == maxSuggestions {
			continue
		}
		seen[key] = true
		suggestions = append(suggestions, suggestion)
	}

	return suggestions
}

// parseSuggestion은 제안 하나의 형식과 글자 수를 확인한다.
func parseSuggestion(raw json.RawMessage) (Suggestion, bool) {
	var item struct {
		Term        string  `json:"term"`
		Counterpart *string `json:"counterpart"`
		Reason      string  `json:"reason"`
	}
	if err := json.Unmarshal(raw, &item); err != nil {
		return Suggestion{}, false
	}

	suggestion := Suggestion{Term: strings.TrimSpace(item.Term), Reason: strings.TrimSpace(item.Reason)}
	if item.Counterpart != nil {
		counterpart := strings.TrimSpace(*item.Counterpart)
		if utf8.RuneCountInString(counterpart) > maxSuggestionLength {
			return Suggestion{}, false
		}
		if !strings.EqualFold(counterpart, "null") {
			suggestion.Counterpart = &counterpart
		}
	}
	length := utf8.RuneCountInString(suggestion.Term)
	valid := length >= minSuggestionLength && length <= maxSuggestionLength &&
		utf8.RuneCountInString(suggestion.Reason) <= maxReasonLength

	return suggestion, valid
}

// attachEvidence는 제안 용어가, 없으면 대응어가 글자 그대로 나온 문단을 붙인다.
func attachEvidence(suggestions []Suggestion, passages []passage) {
	for number := range suggestions {
		suggestion := &suggestions[number]
		suggestion.Evidence = findEvidence(suggestion.Term, passages)
		hasCounterpart := suggestion.Counterpart != nil && *suggestion.Counterpart != ""
		if len(suggestion.Evidence) == 0 && hasCounterpart {
			suggestion.Evidence = findEvidence(*suggestion.Counterpart, passages)
		}
	}
}
