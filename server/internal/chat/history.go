package chat

import (
	_ "embed"
	"regexp"
	"strings"

	"folqena/server/internal/answers"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/gateway"
)

const (
	historyTurns            = 3
	historyAnswerLength     = 600
	rewriteMaxTokens        = 200
	maxSearchQuestionLength = 300
	maxTitleLength          = 60
)

var (
	//go:embed rewrite_prompt.txt
	rewritePrompt string

	labelPattern = regexp.MustCompile(`(?i)^(검색용 질문|독립 질문|질문|question|standalone question)\s*[:：]\s*`)
)

// truncate는 글을 최대 length글자로 자른다.
func truncate(text string, length int) string {
	letters := []rune(text)

	return string(letters[:min(len(letters), length)])
}

// makeTitle은 첫 질문의 공백을 정리해 대화 제목을 만든다. 길면 줄임표로 끝낸다.
func makeTitle(question string) string {
	flat := strings.Join(strings.Fields(question), " ")
	if truncate(flat, maxTitleLength) == flat {
		return flat
	}

	return truncate(flat, maxTitleLength-1) + "…"
}

// rewriteMessages는 이전 대화와 새 질문으로 검색용 질문을 만들 모델 입력을 만든다.
func rewriteMessages(history []sqlcgen.ListRecentMessagesRow, question string) []gateway.Message {
	turns := make([]string, 0, len(history))
	for _, turn := range history {
		answer := truncate(strings.TrimSpace(answers.RemoveCitations(turn.Answer)), historyAnswerLength)
		turns = append(turns, "사용자: "+turn.Question+"\n도우미: "+answer)
	}

	return []gateway.Message{
		{Role: "system", Content: rewritePrompt},
		{Role: "user", Content: "<conversation>\n" + strings.Join(turns, "\n") + "\n</conversation>\n\n마지막 질문: " + question},
	}
}

// parseRewrite는 모델이 다시 쓴 질문의 첫 줄에서 머리말과 따옴표를 뺀다. 비었으면 원래 질문이다.
func parseRewrite(content, original string) string {
	line, _, _ := strings.Cut(strings.TrimSpace(answers.RemoveThinking(content)), "\n")
	rewritten := strings.TrimSpace(labelPattern.ReplaceAllString(strings.TrimSpace(line), ""))
	rewritten = strings.TrimSpace(strings.Trim(rewritten, `"'“”‘’`))
	if rewritten == "" {
		return original
	}

	return withoutNull(truncate(rewritten, maxSearchQuestionLength))
}
