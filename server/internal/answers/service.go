package answers

import (
	"context"
	_ "embed"
	"errors"
	"net/http"
	"slices"
	"strings"
	"unicode/utf8"

	"folqena/server/internal/answermodels"
	"folqena/server/internal/documents"
	"folqena/server/internal/gateway"
	"folqena/server/internal/logging"
	"folqena/server/internal/preview"
	"folqena/server/internal/refusal"
	"folqena/server/internal/search"
)

const (
	answerMaxTokens    = 1024
	expansionMaxTokens = 120
	maxExtraTerms      = 20
	maxExpansionTerms  = 6
	minTermLength      = 2
	maxTermLength      = 30
)

var (
	//go:embed prompts/answer.txt
	answerPrompt string
	//go:embed prompts/expansion.txt
	expansionPrompt string

	//go:embed prompts/page_images.txt
	pageImagesRule string

	// errDocumentChanged는 출처를 찾은 뒤 문서를 다시 분석해 쪽이 달라졌을 수 있다는 뜻이다.
	errDocumentChanged = errors.New("document changed after search")

	// ErrModelNotConfigured는 프로젝트와 시스템 어디에도 답변 모델이 없다는 뜻이다.
	ErrModelNotConfigured = refusal.New(http.StatusConflict, "ANSWER_MODEL_NOT_CONFIGURED")
)

// Outcome은 답변 결과다. Cited는 확인된 인용, Sources는 모델에 넘긴 출처 전체다.
// Searches는 agentic 방식이 쓴 검색어, ExtraTerms는 키워드 검색에 덧붙인 말이다.
// PageImages는 모델에 함께 보낸 페이지 이미지 수다.
type Outcome struct {
	Status           Status
	Answer           string
	Cited            []Source
	Sources          []Source
	RemovedCitations int
	Mode             string
	Searches         []string
	ExtraTerms       []string
	PageImages       int
}

// Question은 답할 질문과 방식이다. Area는 근거를 찾을 문서 범위다. SourceCount는 rag 방식의 출처 수다.
// OnText가 있으면 답변을 스트리밍으로 받아 미리 보기 글자를 넘긴다. OnStep이 있으면 진행 단계를 알린다.
// Agent가 nil이면 프로젝트의 답변 방식을 그대로 쓴다.
type Question struct {
	Area        search.Area
	Text        string
	SourceCount int
	Choice      answermodels.Choice
	OnText      func(text string)
	OnStep      func(step Step)
	Agent       *Agent
}

// report는 받을 곳이 있으면 진행 단계를 알린다.
func (q Question) report(step Step) {
	if q.OnStep != nil {
		q.OnStep(step)
	}
}

// Service는 검색과 모델로 질문에 답한다.
type Service struct {
	search    *search.Service
	documents *documents.Service
	pages     *preview.Renderer
	logger    logging.Logger
}

// NewService는 답변 서비스를 만든다. documents와 pages는 페이지 이미지를 켠 프로젝트에서만 쓴다.
func NewService(searchService *search.Service, documentService *documents.Service, pages *preview.Renderer, logger logging.Logger) *Service {
	return &Service{search: searchService, documents: documentService, pages: pages, logger: logger}
}

// Answer는 출처를 골라 caller의 모델로 답한다. 출처가 없으면 답변 모델을 부르지 않고 근거 부족을 돌려준다.
func (s *Service) Answer(ctx context.Context, caller *gateway.Caller, question Question) (Outcome, error) {
	extraTerms, err := s.search.Synonyms(ctx, question.Area.ProjectID, question.Text)
	if err != nil {
		return Outcome{}, err
	}
	if question.Choice.QueryExpansion {
		reply, err := caller.Ask(ctx, []gateway.Message{
			{Role: "system", Content: expansionPrompt},
			{Role: "user", Content: "질문: " + question.Text},
		}, expansionMaxTokens, nil)
		if err != nil {
			return Outcome{}, err
		}
		extraTerms = unique(append(extraTerms, parseExpansion(reply.Content, question.Text)...))
	}

	outcome := Outcome{Mode: question.Choice.Mode, ExtraTerms: extraTerms[:min(len(extraTerms), maxExtraTerms)]}
	if outcome.Mode == answermodels.ModeAgentic {
		agent := defaultAgent
		if question.Agent != nil {
			agent = *question.Agent
		}
		outcome.Sources, outcome.Searches, err = s.research(ctx, caller, question, agent, outcome.ExtraTerms)
	} else {
		outcome.Sources, err = s.collect(ctx, question.Area, question.Text, outcome.ExtraTerms, question.SourceCount)
	}
	if err != nil {
		return Outcome{}, err
	}
	if len(outcome.Sources) == 0 {
		outcome.Status, outcome.Answer = InsufficientEvidence, insufficientMessage
		return outcome, nil
	}

	var images [][]byte
	if question.Choice.PageImages {
		if images, err = s.drawPages(ctx, question.Area.ProjectID, outcome.Sources); err != nil {
			return Outcome{}, err
		}
	}
	outcome.PageImages = len(images)

	question.report(Step{Kind: stepAnswer})
	messages := applyAgent(answerMessages(question.Text, outcome.Sources, images), question.Agent)
	reply, err := askForAnswer(ctx, caller, messages, question.OnText)
	if err != nil {
		return Outcome{}, err
	}
	outcome.apply(parseReply(reply.Content, len(outcome.Sources)))

	return outcome, nil
}

// askForAnswer는 최종 답변을 받는다. onText가 있으면 스트리밍으로 받으며 미리 보기 글자를 넘긴다.
func askForAnswer(ctx context.Context, caller *gateway.Caller, messages []gateway.Message, onText func(text string)) (gateway.Reply, error) {
	if onText == nil {
		return caller.Ask(ctx, messages, answerMaxTokens, nil)
	}
	preview := &previewText{target: onText}

	return caller.Stream(ctx, messages, answerMaxTokens, preview.push)
}

// apply는 확인한 모델 응답을 결과에 넣는다. 대화 답변은 문서를 근거로 쓰지 않았으므로 출처를 뺀다.
func (o *Outcome) apply(reply parsedReply) {
	o.Status, o.Answer, o.RemovedCitations = reply.status, reply.answer, reply.removed
	for _, id := range reply.cited {
		position := slices.IndexFunc(o.Sources, func(source Source) bool { return source.ID == id })
		o.Cited = append(o.Cited, o.Sources[position])
	}
	if reply.status == Conversation {
		o.Sources = nil
	}
}

// FindSources는 모델 없이 질문과 관련된 문단만 찾는다. 찾은 문단은 모두 인용으로 돌려준다.
func (s *Service) FindSources(ctx context.Context, area search.Area, question string, count int) (Outcome, error) {
	extraTerms, err := s.search.Synonyms(ctx, area.ProjectID, question)
	if err != nil {
		return Outcome{}, err
	}
	sources, err := s.collect(ctx, area, question, extraTerms, count)
	if err != nil {
		return Outcome{}, err
	}

	outcome := Outcome{
		Status: SourcesOnly, Answer: sourcesOnlyMessage, Cited: sources, Sources: sources,
		Mode: answermodels.ModeRAG, ExtraTerms: extraTerms,
	}
	if len(sources) == 0 {
		outcome.Status, outcome.Answer = InsufficientEvidence, insufficientMessage
	}

	return outcome, nil
}

// collect는 검색으로 출처를 고르고 상위 출처에는 앞뒤 문단을 붙인다.
func (s *Service) collect(ctx context.Context, area search.Area, question string, extraTerms []string, count int) ([]Source, error) {
	passages, err := s.search.Passages(ctx, area, question, extraTerms, count)
	if err != nil {
		return nil, err
	}

	sources := make([]Source, 0, len(passages))
	for number, passage := range passages {
		source := Source{ID: sourceID(number), Passage: passage, Body: passage.Body}
		if number < neighborSources {
			neighbors, err := s.search.Neighbors(ctx, passage.DocumentID, passage.ChunkIndex, passage.ResultKey)
			if err != nil {
				return nil, err
			}
			source.Body, source.NeighborChunks = mergeNeighbors(passage.Body, passage.ChunkIndex, neighbors)
		}
		sources = append(sources, source)
	}

	return sources, nil
}

// mergeNeighbors는 앞뒤 문단을 순서대로 붙인 본문과 붙인 문단의 순번을 돌려준다.
func mergeNeighbors(body string, chunkIndex int, neighbors []search.Neighbor) (string, []int) {
	var before, after, indexes = []string{}, []string{}, []int{}
	for _, neighbor := range neighbors {
		indexes = append(indexes, neighbor.ChunkIndex)
		if neighbor.ChunkIndex < chunkIndex {
			before = append(before, neighbor.Body)
		} else {
			after = append(after, neighbor.Body)
		}
	}

	return strings.Join(slices.Concat(before, []string{body}, after), "\n\n"), indexes
}

// parseExpansion은 모델이 적은 검색어를 최대 여섯 개 읽는다. 질문에 이미 있거나 너무 짧거나 긴 말은 뺀다.
func parseExpansion(content, question string) []string {
	asked := search.Fold(question)
	pieces := strings.FieldsFunc(RemoveThinking(content), func(letter rune) bool { return strings.ContainsRune(",\n、·", letter) })

	var terms []string
	for _, piece := range pieces {
		term := strings.TrimSpace(strings.Trim(strings.TrimSpace(piece), "-•*\"'“”‘’.→ "))
		length := utf8.RuneCountInString(term)
		if length < minTermLength || length > maxTermLength || strings.Contains(asked, search.Fold(term)) {
			continue
		}
		terms = append(terms, term)
	}
	terms = unique(terms)

	return terms[:min(len(terms), maxExpansionTerms)]
}

// unique는 처음 나온 순서를 지키며 중복을 뺀다.
func unique(texts []string) []string {
	var kept []string
	for _, text := range texts {
		if !slices.Contains(kept, text) {
			kept = append(kept, text)
		}
	}

	return kept
}
