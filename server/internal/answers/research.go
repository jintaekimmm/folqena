package answers

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"

	"folqena/server/internal/gateway"
	"folqena/server/internal/search"
)

// 조사 한도다. 프롬프트(prompts/research.txt)에 적은 값과 같아야 한다.
const (
	firstResults       = 5
	toolResults        = 4
	maxSearches        = 4
	maxSelected        = 5
	maxResearchTime    = 150 * time.Second
	researchMaxTokens  = 512
	maxToolQueryLength = 300
)

var (
	//go:embed prompts/research.txt
	researchPrompt string
	//go:embed prompts/research_tools.json
	researchTools json.RawMessage

	selectionPattern = regexp.MustCompile(`S(\d+)`)
	labelPattern     = regexp.MustCompile(`^S\d{1,3}$`)

	errInvalidTool = errors.New("invalid tool call")
)

// researchNotes는 조사 중 본 문단과 검색어다. 문단 번호(S1부터)는 본 순서다.
type researchNotes struct {
	passages []search.Result
	searches []string
}

// sourceID는 0부터 세는 순서의 출처 번호를 만든다.
func sourceID(number int) string {
	return fmt.Sprintf("S%d", number+1)
}

// research는 첫 근거를 rag와 같게 모은 뒤, 모델이 agent에 허용한 도구로 더 찾고 고른 출처를 돌려준다.
// 고른 것이 없거나 한도에 닿으면 첫 검색 결과를 쓴다. 프로젝트와 문서는 서버가 정하고 모델은 검색어와 번호만 정한다.
func (s *Service) research(ctx context.Context, caller *gateway.Caller, question Question, agent Agent, extraTerms []string) ([]Source, []string, error) {
	tools, err := agent.toolDefinitions()
	if err != nil {
		return nil, nil, err
	}
	notes := &researchNotes{}
	found, err := s.lookUp(ctx, notes, question.Area, question.Text, extraTerms, firstResults)
	if err != nil || len(notes.passages) == 0 {
		return nil, notes.searches, err
	}
	for number := range min(neighborSources, len(notes.passages)) {
		neighbors, err := s.lookAround(ctx, notes, sourceID(number))
		if err != nil {
			return nil, nil, err
		}
		found += "\n\n" + neighbors
	}

	messages := []gateway.Message{
		{Role: "system", Content: agent.researchPrompt()},
		{Role: "user", Content: "질문: " + question.Text + "\n\n처음 검색 결과:\n" + found},
	}
	started := time.Now()
	for calls := 0; calls < agent.MaxModelCalls && time.Since(started) <= maxResearchTime; calls++ {
		reply, err := caller.Ask(ctx, messages, researchMaxTokens, tools)
		if err != nil {
			return nil, nil, err
		}
		if len(reply.ToolCalls) == 0 {
			return notes.sources(notes.selected(reply.Content)), notes.searches, nil
		}

		messages = append(messages, gateway.Message{Role: "assistant", Content: reply.Content, ToolCalls: reply.ToolCalls})
		for _, call := range reply.ToolCalls {
			output, err := s.runTool(ctx, notes, question, agent, call.Function)
			if err != nil {
				return nil, nil, err
			}
			messages = append(messages, gateway.Message{Role: "tool", ToolCallID: call.ID, Content: output})
		}
	}

	return notes.sources(nil), notes.searches, nil
}

// runTool은 도구 호출의 이름·허용 여부·인자를 확인해 실행하고 진행 단계를 알린다. 잘못된 호출은 모델에 안내 문구로 알린다.
func (s *Service) runTool(ctx context.Context, notes *researchNotes, question Question, agent Agent, call gateway.ToolFunction) (string, error) {
	query, label, err := parseTool(call)
	switch {
	case err != nil || !agent.allows(call.Name):
		return "도구 이름이나 인자가 잘못됐다.", nil
	case label != "":
		question.report(Step{Kind: stepRead})
		return s.lookAround(ctx, notes, label)
	case len(notes.searches) >= maxSearches:
		return "검색 한도에 닿았다. 더 검색하지 말고 DONE 형식으로 끝내라.", nil
	case slices.Contains(notes.searches, query):
		return "이미 같은 검색어로 찾았다. 다른 표현으로 검색하거나 DONE 형식으로 끝내라.", nil
	}

	question.report(Step{Kind: stepSearch, Query: query})
	return s.lookUp(ctx, notes, question.Area, query, nil, toolResults)
}

// parseTool은 도구 인자를 읽는다. search_documents면 query, read_neighbors면 label만 채운다.
// 모르는 도구·필드와 형식이 다른 값은 errInvalidTool이다.
func parseTool(call gateway.ToolFunction) (query, label string, err error) {
	var arguments struct {
		Query    *string `json:"query"`
		SourceID *string `json:"source_id"`
	}
	decoder := json.NewDecoder(bytes.NewReader([]byte(call.Arguments)))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&arguments); err != nil {
		return "", "", errInvalidTool
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return "", "", errInvalidTool
	}

	switch {
	case call.Name == SearchTool && arguments.Query != nil && arguments.SourceID == nil:
		query = strings.TrimSpace(*arguments.Query)
		if query != "" && utf8.RuneCountInString(query) <= maxToolQueryLength {
			return query, "", nil
		}
	case call.Name == NeighborsTool && arguments.SourceID != nil && arguments.Query == nil:
		label = strings.TrimSpace(*arguments.SourceID)
		if labelPattern.MatchString(label) {
			return "", label, nil
		}
	}

	return "", "", errInvalidTool
}

// lookUp은 검색해 새 문단을 더하고 모델에 보여 줄 글을 만든다. 동의어와 extraTerms는 키워드 검색에만 쓴다.
func (s *Service) lookUp(ctx context.Context, notes *researchNotes, area search.Area, query string, extraTerms []string, size int) (string, error) {
	notes.searches = append(notes.searches, query)
	synonyms, err := s.search.Synonyms(ctx, area.ProjectID, query)
	if err != nil {
		return "", err
	}
	passages, err := s.search.Passages(ctx, area, query, unique(append(synonyms, extraTerms...)), size)
	if err != nil {
		return "", err
	}

	return notes.show(passages), nil
}

// lookAround는 이미 본 문단의 앞뒤 문단을 더하고 모델에 보여 줄 글을 만든다.
func (s *Service) lookAround(ctx context.Context, notes *researchNotes, label string) (string, error) {
	position := notes.position(label)
	if position < 0 {
		return label + "는 없는 출처 번호다.", nil
	}

	origin := notes.passages[position]
	neighbors, err := s.search.Neighbors(ctx, origin.DocumentID, origin.ChunkIndex, origin.ResultKey)
	if err != nil {
		return "", err
	}
	passages := make([]search.Result, 0, len(neighbors))
	for _, neighbor := range neighbors {
		passage := origin
		passage.ChunkIndex, passage.HeadingPath, passage.PageNos = neighbor.ChunkIndex, neighbor.HeadingPath, neighbor.PageNos
		passage.Body, passage.SourceRefs = neighbor.Body, neighbor.SourceRefs
		passages = append(passages, passage)
	}

	return notes.show(passages), nil
}

// position은 번호로 본 문단의 자리를 찾는다. 없으면 -1이다.
func (n *researchNotes) position(label string) int {
	for number := range n.passages {
		if sourceID(number) == label {
			return number
		}
	}

	return -1
}

// find는 문서와 순번으로 본 문단의 자리를 찾는다. 없으면 -1이다.
func (n *researchNotes) find(documentID uuid.UUID, chunkIndex int) int {
	return slices.IndexFunc(n.passages, func(passage search.Result) bool {
		return passage.DocumentID == documentID && passage.ChunkIndex == chunkIndex
	})
}

// show는 문단에 번호를 붙여 자료 글로 만든다. 이미 본 문단은 번호만 알린다.
func (n *researchNotes) show(passages []search.Result) string {
	if len(passages) == 0 {
		return "결과 없음"
	}

	blocks := make([]string, 0, len(passages))
	for _, passage := range passages {
		if seen := n.find(passage.DocumentID, passage.ChunkIndex); seen >= 0 {
			blocks = append(blocks, sourceID(seen)+": 이미 본 출처")
			continue
		}
		n.passages = append(n.passages, passage)
		filename := strings.ReplaceAll(neutralize(passage.Filename), `"`, "'")
		blocks = append(blocks, fmt.Sprintf("<source id=\"%s\" document=\"%s\">\n%s\n</source>",
			sourceID(len(n.passages)-1), filename, neutralize(passage.Body)))
	}

	return strings.Join(blocks, "\n\n")
}

// selected는 조사를 끝내는 응답에서 본 문단의 번호만 순서대로 최대 다섯 개 읽는다.
func (n *researchNotes) selected(content string) []int {
	var positions []int
	for _, label := range selectionPattern.FindAllString(content, -1) {
		position := n.position(label)
		if position >= 0 && !slices.Contains(positions, position) {
			positions = append(positions, position)
		}
	}

	return positions[:min(len(positions), maxSelected)]
}

// sources는 고른 문단(없으면 처음 본 다섯 개)에 이미 본 앞뒤 문단을 붙여 번호를 다시 매긴다.
func (n *researchNotes) sources(positions []int) []Source {
	if len(positions) == 0 {
		for number := range min(firstResults, len(n.passages)) {
			positions = append(positions, number)
		}
	}

	sources := make([]Source, 0, len(positions))
	for number, position := range positions {
		passage := n.passages[position]
		var neighbors []search.Neighbor
		for _, index := range []int{passage.ChunkIndex - 1, passage.ChunkIndex + 1} {
			if seen := n.find(passage.DocumentID, index); seen >= 0 {
				neighbors = append(neighbors, search.Neighbor{ChunkIndex: index, Body: n.passages[seen].Body})
			}
		}
		source := Source{ID: sourceID(number), Passage: passage}
		source.Body, source.NeighborChunks = mergeNeighbors(passage.Body, passage.ChunkIndex, neighbors)
		sources = append(sources, source)
	}

	return sources
}
