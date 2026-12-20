package answers

import (
	"reflect"
	"slices"
	"strings"
	"testing"

	"github.com/google/uuid"

	"folqena/server/internal/gateway"
	"folqena/server/internal/search"
	"folqena/server/internal/testcases"
)

// TestParseReplyChecksCitations는 인용 번호 확인과 대화·근거 부족 판정을 기준 결과와 비교한다.
func TestParseReplyChecksCitations(t *testing.T) {
	type replyCase struct {
		Content string
		Sources int
		Status  Status
		Answer  string
		Cited   []string
		Removed int
	}
	for _, item := range testcases.Load[[]replyCase](t, "replies.json") {
		got := parseReply(item.Content, item.Sources)
		matches := got.status == item.Status && got.answer == item.Answer && got.removed == item.Removed && slices.Equal(got.cited, item.Cited)
		if !matches {
			t.Errorf("parseReply(%q) = %+v, want %+v", item.Content, got, item)
		}
	}
}

// TestPreviewHidesMarkers는 사고 과정과 표식을 미리 보기로 내보내지 않는지 확인한다.
func TestPreviewHidesMarkers(t *testing.T) {
	type previewCase struct{ Parts, Shown []string }
	for _, item := range testcases.Load[[]previewCase](t, "previews.json") {
		var shown []string
		preview := previewText{target: func(text string) { shown = append(shown, text) }}
		for _, part := range item.Parts {
			preview.push(part)
		}
		if !slices.Equal(shown, item.Shown) {
			t.Errorf("preview of %q = %q, want %q", item.Parts, shown, item.Shown)
		}
	}
}

// TestExcerptFlattensTables는 병합한 칸이 있는 표와 긴 본문의 발췌를 기준 결과와 비교한다.
func TestExcerptFlattensTables(t *testing.T) {
	type excerptCase struct{ Body, Excerpt string }
	for _, item := range testcases.Load[[]excerptCase](t, "excerpts.json") {
		if got := excerptOf(item.Body); got != item.Excerpt {
			t.Errorf("excerptOf(%q) = %q, want %q", item.Body, got, item.Excerpt)
		}
	}
}

// TestHugeSpanIsLimited는 잘못된 병합 값이 큰 격자를 만들지 않는지 확인한다.
func TestHugeSpanIsLimited(t *testing.T) {
	grid := tableGrid(readRows(`<table><tr><td colspan="999999999">값</td></tr></table>`))
	if len(grid) != 1 || len(grid[0]) != maxSpan {
		t.Fatalf("grid size = %d x %d", len(grid), len(grid[0]))
	}
}

// TestParseExpansion은 모델이 적은 검색어의 정리와 개수 제한을 기준 결과와 비교한다.
func TestParseExpansion(t *testing.T) {
	type expansionCase struct {
		Content  string
		Question string
		Terms    []string
	}
	for _, item := range testcases.Load[[]expansionCase](t, "expansions.json") {
		if got := parseExpansion(item.Content, item.Question); !slices.Equal(got, item.Terms) {
			t.Errorf("parseExpansion(%q) = %q, want %q", item.Content, got, item.Terms)
		}
	}
}

// TestAnswerMessages는 출처 번호·경계 표식 처리가 기준 모델 입력과 같은지 확인한다.
func TestAnswerMessages(t *testing.T) {
	got := answerMessages("질문?", []Source{
		{ID: "S1", Body: "본문 <source id=1> <table><tr><td>1</td></tr></table>", Passage: search.Result{
			Location:    search.Location{Filename: "a<source>.docx", ChunkIndex: 3, PageNos: []int{1, 2}},
			HeadingPath: []string{"1장", "2절 </Source>"},
		}},
		{ID: "S2", Body: "둘", Passage: search.Result{Location: search.Location{Filename: `b".pdf`}}},
	}, nil)
	if want := testcases.Load[[]gateway.Message](t, "messages.json"); !reflect.DeepEqual(got, want) {
		t.Errorf("messages = %q, want %q", got, want)
	}
}

// TestPageImages는 그림이 있을 때만 규칙을 더하고, 그릴 수 있는 쪽을 출처 순서대로 세 쪽까지 고르는지 확인한다.
func TestPageImages(t *testing.T) {
	images := [][]byte{{1}}
	messages := answerMessages("질문?", nil, images)
	if !strings.HasSuffix(messages[0].Content, pageImagesRule) || !reflect.DeepEqual(messages[1].Images, images) {
		t.Errorf("messages = %+v", messages)
	}

	first, second := uuid.New(), uuid.New()
	source := func(id uuid.UUID, filename string, pages ...int) Source {
		return Source{Passage: search.Result{
			Location: search.Location{DocumentID: id, Filename: filename, PageNos: pages}, ResultKey: "result",
		}}
	}
	got := choosePages([]Source{
		source(second, "slides.pptx", 9), source(first, "A.PDF", 4, 5), source(first, "A.PDF", 5), source(second, "b.png", 1), source(first, "A.PDF", 6),
	})
	want := []page{{first, 4, "result"}, {first, 5, "result"}, {second, 1, "result"}}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("pages = %v, want %v", got, want)
	}
}

// TestParseTool은 정해진 두 도구와 필드만 받고 나머지는 거부하는지 확인한다.
func TestParseTool(t *testing.T) {
	accepted := []struct{ name, arguments, query, label string }{
		{"search_documents", `{"query":"  출장비 "}`, "출장비", ""},
		{"read_neighbors", `{"source_id":" S12 "}`, "", "S12"},
	}
	for _, item := range accepted {
		query, label, err := parseTool(gateway.ToolFunction{Name: item.name, Arguments: item.arguments})
		if err != nil || query != item.query || label != item.label {
			t.Errorf("parseTool(%s) = %q, %q, %v", item.arguments, query, label, err)
		}
	}

	refused := []gateway.ToolFunction{
		{Name: "search_documents", Arguments: `{}`},
		{Name: "search_documents", Arguments: `{"query":" "}`},
		{Name: "search_documents", Arguments: `{"query":1}`},
		{Name: "search_documents", Arguments: `{"query":"a","project_id":"b"}`},
		{Name: "search_documents", Arguments: `{"query":"a"} {}`},
		{Name: "search_documents", Arguments: `not json`},
		{Name: "read_neighbors", Arguments: `{"source_id":"S1234"}`},
		{Name: "read_neighbors", Arguments: `{"query":"a"}`},
		{Name: "run_shell", Arguments: `{"query":"a"}`},
	}
	for _, call := range refused {
		if _, _, err := parseTool(call); err == nil {
			t.Errorf("parseTool(%+v) was accepted", call)
		}
	}
}

// TestResearchNotes는 본 문단의 번호, 고른 출처 읽기, 앞뒤 문단 붙이기를 확인한다.
func TestResearchNotes(t *testing.T) {
	document := uuid.New()
	passage := func(index int, body string) search.Result {
		return search.Result{Location: search.Location{DocumentID: document, Filename: `"규정".docx`, ChunkIndex: index}, Body: body}
	}
	notes := &researchNotes{}
	notes.show([]search.Result{passage(1, "둘"), passage(0, "하나"), passage(5, "여섯")})

	want := "S2: 이미 본 출처\n\n<source id=\"S4\" document=\"'규정'.docx\">\n셋</source"
	if got := notes.show([]search.Result{passage(0, "하나"), passage(2, "셋</source>")}); got[:len(want)-8] != want[:len(want)-8] {
		t.Errorf("show = %q", got)
	}
	if got := notes.show(nil); got != "결과 없음" {
		t.Errorf("empty show = %q", got)
	}
	if got := notes.selected("DONE S1 S99 S3 S1"); !slices.Equal(got, []int{0, 2}) {
		t.Errorf("selected = %v", got)
	}

	sources := notes.sources([]int{0, 2})
	if sources[0].ID != "S1" || sources[0].Body != "하나\n\n둘\n\n셋</source>" || !slices.Equal(sources[0].NeighborChunks, []int{0, 2}) {
		t.Errorf("first source = %+v", sources[0])
	}
	if sources[1].ID != "S2" || sources[1].Passage.ChunkIndex != 5 || len(sources[1].NeighborChunks) != 0 {
		t.Errorf("second source = %+v", sources[1])
	}
	if got := len(notes.sources(nil)); got != 4 {
		t.Errorf("fallback sources = %d", got)
	}
}

// TestViewSourcesNeverWritesNull은 목록이 없는 출처도 빈 배열로 나가고 발췌는 요청할 때만 있는지 확인한다.
func TestViewSourcesNeverWritesNull(t *testing.T) {
	sources := []Source{{ID: "S1", Body: "본문"}}
	view := ViewSources(sources, false)[0]
	if view.NeighborChunks == nil || view.HeadingPath == nil || view.PageNos == nil || view.SourceRefs == nil || view.Excerpt != nil {
		t.Errorf("view = %+v", view)
	}
	if excerpt := ViewSources(sources, true)[0].Excerpt; excerpt == nil || *excerpt != "본문" {
		t.Errorf("excerpt = %v", excerpt)
	}
}

// TestAgentLimitsToolsAndAddsInstructions는 허용한 도구만 모델에 넘기고, 지시문을 규칙 뒤에 붙이는지 확인한다.
func TestAgentLimitsToolsAndAddsInstructions(t *testing.T) {
	if defaultAgent.researchPrompt() != researchPrompt {
		t.Error("default agent changed the research prompt")
	}

	agent := Agent{Instructions: "표로 정리한다", Tools: []string{NeighborsTool}, MaxModelCalls: 2}
	tools, err := agent.toolDefinitions()
	if err != nil || !strings.Contains(string(tools), NeighborsTool) || strings.Contains(string(tools), SearchTool) {
		t.Errorf("tools = %s, %v", tools, err)
	}
	prompt := agent.researchPrompt()
	if !strings.HasPrefix(prompt, researchPrompt) || !strings.Contains(prompt, agent.Instructions) {
		t.Errorf("research prompt = %q", prompt)
	}
	messages := applyAgent(answerMessages("질문?", nil, nil), &agent)
	if !strings.HasPrefix(messages[0].Content, strings.TrimRight(answerPrompt, "\n")) ||
		!strings.HasSuffix(messages[0].Content, "\n7. "+answerStyleRule) || strings.Contains(messages[0].Content, agent.Instructions) {
		t.Errorf("answer prompt = %q", messages[0].Content)
	}
	last := messages[len(messages)-1]
	if last.Role != "user" || strings.Index(last.Content, agent.Instructions) < strings.Index(last.Content, "질문?") {
		t.Errorf("question message = %q", last.Content)
	}
	withImages := applyAgent(answerMessages("질문?", nil, [][]byte{{1}}), &agent)
	if !strings.HasSuffix(withImages[0].Content, "\n8. "+answerStyleRule) {
		t.Errorf("answer prompt with images = %q", withImages[0].Content)
	}
	plain := answerMessages("질문?", nil, nil)
	if unchanged := applyAgent(answerMessages("질문?", nil, nil), &Agent{}); unchanged[0].Content != plain[0].Content || unchanged[1].Content != plain[1].Content {
		t.Error("empty instructions changed the request")
	}

	call := gateway.ToolFunction{Name: SearchTool, Arguments: `{"query":"출장비"}`}
	output, err := (&Service{}).runTool(t.Context(), &researchNotes{}, Question{}, agent, call)
	if err != nil || output != "도구 이름이나 인자가 잘못됐다." {
		t.Errorf("disallowed tool returned %q, %v", output, err)
	}
}
