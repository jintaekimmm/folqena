package answers

import (
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Status는 답변의 상태다.
type Status string

const (
	// Answered는 확인된 인용이 있는 답변이다.
	Answered Status = "answered"
	// InsufficientEvidence는 근거를 찾지 못한 경우다.
	InsufficientEvidence Status = "insufficient_evidence"
	// SourcesOnly는 답변 모델 없이 검색한 문단만 돌려준 경우다.
	SourcesOnly Status = "sources_only"
	// Conversation은 인사처럼 정보를 묻지 않는 말에 출처 없이 짧게 답한 경우다.
	Conversation Status = "conversation"
)

const (
	insufficientMessage = "제공된 문서에서 질문에 답할 근거를 찾지 못했습니다."
	sourcesOnlyMessage  = "답변 모델이 설정되지 않아 질문과 관련된 문서 문단만 보여 드립니다."

	// 모델이 답변 첫머리에 적는 표식이다(prompts/answer.txt).
	noEvidenceToken   = "NO_EVIDENCE"
	conversationToken = "CONVERSATION"
	// 대화 답변이 이보다 길면 정보 답변을 잘못 표시한 것으로 보고 근거 부족으로 처리한다.
	conversationMaxLength = 300

	thinkOpen = "<think>"
)

var (
	citationPattern = regexp.MustCompile(`\[S(\d+)\]`)
	thinkingPattern = regexp.MustCompile(`(?s)<think>.*?</think>`)
)

// parsedReply는 서버 규칙으로 확인한 모델 응답이다.
type parsedReply struct {
	status  Status
	answer  string
	cited   []string
	removed int
}

// RemoveCitations는 답변의 [S1] 같은 인용 표시를 지운다.
func RemoveCitations(answer string) string {
	return citationPattern.ReplaceAllString(answer, "")
}

// RemoveThinking은 모델의 사고 과정 표식과 그 안의 글을 지운다.
func RemoveThinking(content string) string {
	return thinkingPattern.ReplaceAllString(content, "")
}

// parseReply는 인용 번호를 확인해 답변 상태를 정한다. 넘기지 않은 번호는 지우고, 유효한 인용이 없거나 인용을 빼면
// 내용이 없으면 근거 부족이다. 대화 표식이 있어도 넘긴 출처를 인용했으면 문서 답변으로 본다.
func parseReply(content string, sourceCount int) parsedReply {
	cleaned := strings.TrimSpace(RemoveThinking(content))
	if strings.HasPrefix(cleaned, conversationToken) {
		cleaned = afterConversationToken(cleaned)
		if !citesSource(cleaned, sourceCount) {
			return parseConversation(cleaned)
		}
	}

	var cited []string
	removed := 0
	answer := strings.TrimSpace(citationPattern.ReplaceAllStringFunc(cleaned, func(citation string) string {
		id := strings.Trim(citation, "[]")
		if !isSourceID(id, sourceCount) {
			removed++
			return ""
		}
		if !slices.Contains(cited, id) {
			cited = append(cited, id)
		}
		return citation
	}))

	hasContent := strings.Trim(RemoveCitations(answer), " .\n") != ""
	if strings.HasPrefix(cleaned, noEvidenceToken) || len(cited) == 0 || !hasContent {
		return parsedReply{status: InsufficientEvidence, answer: insufficientMessage, removed: removed}
	}

	return parsedReply{status: Answered, answer: answer, cited: cited, removed: removed}
}

// parseConversation은 인용 표시를 지운 짧은 대화 답변을 만든다. 비었거나 너무 길면 근거 부족이다.
func parseConversation(body string) parsedReply {
	removed := len(citationPattern.FindAllString(body, -1))
	answer := strings.TrimSpace(RemoveCitations(body))
	if answer == "" || utf8.RuneCountInString(answer) > conversationMaxLength {
		return parsedReply{status: InsufficientEvidence, answer: insufficientMessage, removed: removed}
	}

	return parsedReply{status: Conversation, answer: answer, removed: removed}
}

// afterConversationToken은 대화 표식과 바로 뒤의 구분 문자를 뺀다.
func afterConversationToken(text string) string {
	return strings.TrimLeft(strings.TrimPrefix(text, conversationToken), " :：-\n")
}

// citesSource는 넘긴 출처를 하나라도 인용했는지 확인한다.
func citesSource(text string, sourceCount int) bool {
	return slices.ContainsFunc(citationPattern.FindAllString(text, -1), func(citation string) bool {
		return isSourceID(strings.Trim(citation, "[]"), sourceCount)
	})
}

// isSourceID는 S1부터 S<sourceCount>까지의 번호인지 확인한다.
func isSourceID(id string, sourceCount int) bool {
	number, err := strconv.Atoi(strings.TrimPrefix(id, "S"))

	return err == nil && number >= 1 && number <= sourceCount && id == fmt.Sprintf("S%d", number)
}

// previewText는 스트리밍 응답에서 화면에 먼저 보여 줄 글자만 골라 target에 넘긴다.
//
// 사고 과정과 표식은 넘기지 않고, 응답이 표식으로 시작할 수 있는 동안은 기다린다. 넘긴 글자는 미리 보기이며
// 인용을 확인한 답변은 parseReply로 따로 만든다.
type previewText struct {
	target func(text string)
	raw    string
	sent   int
}

// push는 새 조각을 더하고 보여 줄 글자가 늘었으면 늘어난 부분만 넘긴다.
func (p *previewText) push(delta string) {
	p.raw += delta
	visible := p.visible()
	mayBecomeToken := strings.HasPrefix(noEvidenceToken, visible) || strings.HasPrefix(conversationToken, visible)
	if mayBecomeToken || strings.HasPrefix(visible, noEvidenceToken) {
		return
	}
	if strings.HasPrefix(visible, conversationToken) {
		visible = afterConversationToken(visible)
	}
	if len(visible) <= p.sent {
		return
	}

	added := visible[p.sent:]
	p.sent = len(visible)
	p.target(added)
}

// visible은 지금까지 받은 글에서 사고 과정과, <think>의 앞부분일 수 있는 끝 글자를 뺀다.
func (p *previewText) visible() string {
	text, _, _ := strings.Cut(RemoveThinking(p.raw), thinkOpen)
	for length := len(thinkOpen) - 1; length > 0; length-- {
		if strings.HasSuffix(text, thinkOpen[:length]) {
			text = strings.TrimSuffix(text, thinkOpen[:length])
			break
		}
	}

	return strings.TrimLeftFunc(text, unicode.IsSpace)
}
