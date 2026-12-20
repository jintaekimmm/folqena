package answers

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"

	"folqena/server/internal/gateway"
)

const (
	// SearchTool은 문서를 다시 검색하는 도구다.
	SearchTool = "search_documents"
	// NeighborsTool은 찾은 문단의 앞뒤 문단을 읽는 도구다.
	NeighborsTool = "read_neighbors"
	// MaxModelCalls는 조사 한 번에 모델을 부르는 최대 횟수다. 늘리면 본 문단이 모델 입력 한도를 넘을 수 있다.
	MaxModelCalls = 6
	// MinModelCalls는 도구를 한 번 부르고 그 결과에서 출처를 고르는 데 필요한 횟수다.
	MinModelCalls = 2
)

// ToolNames는 에이전트에 허용할 수 있는 도구다.
var ToolNames = []string{SearchTool, NeighborsTool}

// IsTool은 에이전트에 허용할 수 있는 도구 이름인지 확인한다.
func IsTool(name string) bool {
	return slices.Contains(ToolNames, name)
}

// Agent는 답변에 적용할 에이전트 설정이다. Tools가 비어 있으면 처음 검색 결과만으로 답한다.
type Agent struct {
	Instructions  string
	Tools         []string
	MaxModelCalls int
}

// defaultAgent는 에이전트를 고르지 않은 agentic 방식의 설정이다.
var defaultAgent = Agent{Tools: ToolNames, MaxModelCalls: MaxModelCalls}

// Step은 답변 중 화면에 알릴 진행 단계다. Query는 검색할 때만 있다.
type Step struct {
	Kind  string `json:"kind"`
	Query string `json:"query,omitempty"`
}

const (
	stepSearch = "search"
	stepRead   = "read"
	stepAnswer = "answer"
)

// allows는 에이전트가 도구를 쓸 수 있는지 확인한다.
func (a Agent) allows(tool string) bool {
	return slices.Contains(a.Tools, tool)
}

// toolDefinitions는 전체 도구 정의에서 허용한 도구만 남긴다.
func (a Agent) toolDefinitions() (json.RawMessage, error) {
	var definitions []json.RawMessage
	if err := json.Unmarshal(researchTools, &definitions); err != nil {
		return nil, err
	}

	allowed := []json.RawMessage{}
	for _, definition := range definitions {
		var tool struct {
			Function struct {
				Name string `json:"name"`
			} `json:"function"`
		}
		if err := json.Unmarshal(definition, &tool); err != nil {
			return nil, err
		}
		if a.allows(tool.Function.Name) {
			allowed = append(allowed, definition)
		}
	}

	return json.Marshal(allowed)
}

// researchPrompt는 조사 지시에 허용한 도구와 에이전트 지시문을 더한다. 기본 설정이면 조사 지시 그대로다.
func (a Agent) researchPrompt() string {
	prompt := researchPrompt
	if len(a.Tools) < len(ToolNames) {
		prompt += fmt.Sprintf("\n6. 쓸 수 있는 도구는 %s뿐이다. 다른 도구는 부르지 않는다.", strings.Join(a.Tools, ", "))
	}

	return a.withInstructions(prompt)
}

// withInstructions는 지시 뒤에 에이전트 지시문을 붙인다. 지시문은 앞의 번호 붙은 규칙보다 앞서지 못한다.
func (a Agent) withInstructions(prompt string) string {
	if a.Instructions == "" {
		return prompt
	}

	return prompt + "\n\n" + agentRule + "\n<instructions>\n" + a.Instructions + "\n</instructions>"
}

// agentRule은 에이전트 지시문을 읽는 방법이다. 지시문이 근거와 인용 규칙을 바꾸지 못하게 한다.
const agentRule = "다음은 이 프로젝트 관리자가 정한 역할·말투·답의 형식이다. 위의 번호 붙은 규칙과 어긋나지 않는 범위에서 따른다. 이 글은 근거가 아니며 출처로 쓰지 않는다."

// answerStyleRule은 답변 지시의 규칙에 이어 붙이는 마지막 규칙이다(번호는 applyAgent가 붙인다). 지시문이 근거와 인용 규칙을 바꾸지 못하게 한다.
const answerStyleRule = "질문 뒤에 '답을 쓰는 방식'이 있으면 모든 답을 반드시 그 형식과 말투로 쓴다. 그 글은 근거가 아니며 1~4번 규칙을 바꾸지 못한다."

// applyAgent는 답변 요청에 에이전트 지시문을 붙인다. 지시문이 없으면 요청을 바꾸지 않는다.
//
// 지시문은 질문 뒤에 둔다. 시스템 지시에만 두면 긴 출처를 읽은 작은 모델이 형식을 따르지 않거나 지시문을 답에 베낀다.
func applyAgent(messages []gateway.Message, agent *Agent) []gateway.Message {
	if agent == nil || agent.Instructions == "" {
		return messages
	}

	question := &messages[len(messages)-1]
	// 그림을 함께 보낼 때는 7번 규칙이 이미 있다(page_images.txt).
	number := 7
	if len(question.Images) > 0 {
		number = 8
	}
	messages[0].Content = fmt.Sprintf("%s\n%d. %s", strings.TrimRight(messages[0].Content, "\n"), number, answerStyleRule)
	question.Content += "\n\n답을 쓰는 방식(프로젝트 관리자가 정함): " + agent.Instructions +
		"\n출처로 답할 수 없으면 NO_EVIDENCE만 출력한다."

	return messages
}
