// Package gateway는 모델 Gateway(LiteLLM, OpenAI 호환)를 부르고 관리자가 고른 모델을 등록한다.
//
// 서비스 호출 키는 동시 1건으로 제한돼 있어 이 프로세스가 모델 호출을 한 번에 하나씩 보낸다. Gateway를 부르는
// 프로세스는 이 서버 하나여야 한다. 질문·응답 본문은 오류와 로그에 넣지 않는다.
package gateway

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/config"
)

const (
	// silenceLimit은 응답 헤더나 다음 조각을 기다리는 최대 시간이다.
	silenceLimit = 180 * time.Second
	// slotWait는 앞 모델 호출이 끝나기를 기다리는 최대 시간이다.
	slotWait         = 30 * time.Second
	maxAnswerBytes   = 8 << 20
	maxStreamLine    = 1 << 20
	maxCallIDLength  = 128
	streamDataPrefix = "data:"
	streamEnd        = "[DONE]"
)

// ErrRateLimited는 호출 제한에 걸렸거나(429) 앞 호출을 기다리다 시간을 넘긴 실패다.
var ErrRateLimited = errors.New("model rate limited")

// Reason은 모델 호출이 실패한 원인이다.
type Reason string

const (
	ModelNotFound   Reason = "model_not_found"
	AuthFailed      Reason = "auth_failed"
	RequestRejected Reason = "request_rejected"
	Unreachable     Reason = "unreachable"
)

// UnavailableError는 Gateway나 모델이 답하지 못한 실패다.
type UnavailableError struct {
	Reason Reason
}

// Error는 실패 원인의 고정 이름을 돌려준다.
func (e *UnavailableError) Error() string {
	return "model unavailable: " + string(e.Reason)
}

// Message는 모델과 주고받는 메시지 하나다. Images는 글과 함께 보낼 PNG 그림이다.
type Message struct {
	Role       string     `json:"role"`
	Content    string     `json:"content"`
	ToolCalls  []ToolCall `json:"tool_calls,omitempty"`
	ToolCallID string     `json:"tool_call_id,omitempty"`
	Images     [][]byte   `json:"-"`
}

// contentPart는 글과 그림을 함께 보낼 때 쓰는 OpenAI 형식의 본문 조각이다.
type contentPart struct {
	Type     string    `json:"type"`
	Text     string    `json:"text,omitempty"`
	ImageURL *imageURL `json:"image_url,omitempty"`
}

// imageURL은 data URL로 넣은 그림이다.
type imageURL struct {
	URL string `json:"url"`
}

// MarshalJSON은 그림이 있으면 본문을 글과 그림 조각의 목록으로, 없으면 문자열로 쓴다.
func (m Message) MarshalJSON() ([]byte, error) {
	type plain Message
	if len(m.Images) == 0 {
		return json.Marshal(plain(m))
	}

	parts := []contentPart{{Type: "text", Text: m.Content}}
	for _, image := range m.Images {
		url := "data:image/png;base64," + base64.StdEncoding.EncodeToString(image)
		parts = append(parts, contentPart{Type: "image_url", ImageURL: &imageURL{URL: url}})
	}

	return json.Marshal(struct {
		Role    string        `json:"role"`
		Content []contentPart `json:"content"`
	}{Role: m.Role, Content: parts})
}

// ToolCall은 모델이 요청한 도구 호출이다. Arguments는 모델이 만든 JSON 문자열이며 호출자가 검증한다.
type ToolCall struct {
	ID       string       `json:"id"`
	Type     string       `json:"type"`
	Function ToolFunction `json:"function"`
}

// ToolFunction은 부를 도구의 이름과 인자다.
type ToolFunction struct {
	Name      string `json:"name"`
	Arguments string `json:"arguments"`
}

// Request는 모델 호출 한 번의 입력이다. Tools는 OpenAI 형식의 도구 정의 JSON이다.
type Request struct {
	ProjectID uuid.UUID
	RequestID uuid.UUID
	Model     string
	Messages  []Message
	MaxTokens int
	Tools     json.RawMessage
}

// Reply는 모델의 응답과 관측한 사용량이다. 응답에 없는 값은 nil이다.
type Reply struct {
	Content          string
	ToolCalls        []ToolCall
	CallID           *string
	PromptTokens     *int32
	CompletionTokens *int32
	CostUSD          *string
}

// Client는 서비스 호출 키로 모델을 부른다. 여러 요청에서 동시에 써도 된다.
type Client struct {
	http *http.Client
	base string
	key  string
	slot chan struct{}
}

// NewClient는 Gateway 주소와 호출 키로 클라이언트를 만든다.
func NewClient(settings config.Answers) *Client {
	return &Client{
		http: &http.Client{Transport: &http.Transport{IdleConnTimeout: 30 * time.Second}},
		base: baseURL(settings),
		key:  settings.APIKey,
		slot: make(chan struct{}, 1),
	}
}

// baseURL은 내부 Gateway의 주소를 만든다.
func baseURL(settings config.Answers) string {
	return "http://" + net.JoinHostPort(settings.Host, strconv.Itoa(settings.Port))
}

// Chat은 모델을 한 번 부른다. 도중에 ctx가 취소돼도 응답을 받은 뒤에 끝난다(exchange 참고).
func (c *Client) Chat(ctx context.Context, request Request) (Reply, error) {
	var reply Reply
	err := c.exchange(ctx, request, false, func(response *http.Response, _ func()) (err error) {
		reply, err = readReply(response.Body)
		reply.readHeaders(response.Header)
		return err
	})
	if err != nil {
		return Reply{}, err
	}

	return reply, nil
}

// Stream은 모델을 스트리밍으로 부르며 글자 조각마다 onText를 부르고, 끝나면 이어 붙인 응답을 돌려준다.
// 도구 호출은 지원하지 않는다.
func (c *Client) Stream(ctx context.Context, request Request, onText func(text string)) (Reply, error) {
	var reply Reply
	err := c.exchange(ctx, request, true, func(response *http.Response, alive func()) (err error) {
		reply, err = readStream(response.Body, alive, onText)
		reply.readHeaders(response.Header)
		return err
	})
	if err != nil {
		return Reply{}, err
	}

	return reply, nil
}

// exchange는 모델 호출 자리를 잡고 요청을 보낸 뒤 read로 본문을 읽는다. alive를 부르면 응답 대기 시간을 다시 센다.
//
// Gateway는 응답 전에 끊긴 호출의 자리를 모델이 답을 끝낼 때까지 풀지 않는다. 그래서 ctx가 취소돼도 응답 헤더를
// 받을 때까지 기다렸다가 연결을 닫고 나서 자리를 넘긴다. 헤더를 받은 뒤의 취소는 바로 연결을 닫는다.
func (c *Client) exchange(ctx context.Context, request Request, stream bool, read func(response *http.Response, alive func()) error) error {
	if err := c.reserve(ctx); err != nil {
		return err
	}
	defer func() { <-c.slot }()

	connection, disconnect := context.WithCancel(context.WithoutCancel(ctx))
	defer disconnect()
	silence := time.AfterFunc(silenceLimit, disconnect)
	defer silence.Stop()

	response, err := c.send(connection, request, stream)
	if err != nil {
		return firstError(ctx.Err(), &UnavailableError{Reason: Unreachable})
	}
	defer response.Body.Close()
	stopWatching := context.AfterFunc(ctx, disconnect)
	defer stopWatching()

	err = statusError(response.StatusCode)
	if err == nil {
		err = read(response, func() { silence.Reset(silenceLimit) })
	}

	return firstError(ctx.Err(), err)
}

// firstError는 취소됐으면 취소 오류를, 아니면 원래 오류를 고른다.
func firstError(cancelled, err error) error {
	if cancelled != nil {
		return cancelled
	}

	return err
}

// reserve는 모델 호출 자리를 잡는다. slotWait 안에 나지 않으면 ErrRateLimited다.
func (c *Client) reserve(ctx context.Context) error {
	timeout := time.NewTimer(slotWait)
	defer timeout.Stop()

	select {
	case c.slot <- struct{}{}:
		return nil
	case <-timeout.C:
		return ErrRateLimited
	case <-ctx.Done():
		return ctx.Err()
	}
}

// send는 chat completions 요청을 보내고 응답 헤더까지 받는다. 본문을 닫는 책임은 호출자에게 있다.
func (c *Client) send(ctx context.Context, request Request, stream bool) (*http.Response, error) {
	body := map[string]any{
		"model": request.Model, "messages": request.Messages, "max_tokens": request.MaxTokens, "temperature": 0,
	}
	if len(request.Tools) > 0 {
		body["tools"] = request.Tools
	}
	if stream {
		body["stream"] = true
		body["stream_options"] = map[string]any{"include_usage": true}
	}
	content, err := json.Marshal(body)
	if err != nil {
		return nil, err
	}
	metadata, err := json.Marshal(map[string]string{
		"project_id": request.ProjectID.String(), "request_id": request.RequestID.String(),
	})
	if err != nil {
		return nil, err
	}

	outgoing, err := http.NewRequestWithContext(ctx, http.MethodPost, c.base+"/v1/chat/completions", bytes.NewReader(content))
	if err != nil {
		return nil, err
	}
	outgoing.Header.Set("Content-Type", "application/json")
	outgoing.Header.Set("Authorization", "Bearer "+c.key)
	outgoing.Header.Set("x-litellm-spend-logs-metadata", string(metadata))

	return c.http.Do(outgoing)
}

// statusError는 Gateway 응답 상태를 실패 원인으로 바꾼다. Gateway는 모델 제공자의 상태를 그대로 돌려준다.
func statusError(status int) error {
	switch {
	case status < http.StatusMultipleChoices:
		return nil
	case status == http.StatusTooManyRequests:
		return ErrRateLimited
	case status == http.StatusNotFound:
		return &UnavailableError{Reason: ModelNotFound}
	case status == http.StatusUnauthorized, status == http.StatusForbidden:
		return &UnavailableError{Reason: AuthFailed}
	case status == http.StatusBadRequest, status == http.StatusUnprocessableEntity:
		return &UnavailableError{Reason: RequestRejected}
	}

	return &UnavailableError{Reason: Unreachable}
}

// tokenUsage는 응답의 토큰 수다. 형식이 다르면 모르는 값으로 둔다.
type tokenUsage struct {
	Prompt     json.RawMessage `json:"prompt_tokens"`
	Completion json.RawMessage `json:"completion_tokens"`
}

// tokenCount는 0 이상의 정수만 토큰 수로 읽는다.
func tokenCount(raw json.RawMessage) *int32 {
	parsed, err := strconv.ParseInt(string(raw), 10, 32)
	if err != nil || parsed < 0 {
		return nil
	}
	count := int32(parsed)

	return &count
}

// readReply는 스트리밍이 아닌 응답을 읽는다. 이름이 없는 도구 호출은 버린다.
func readReply(body io.Reader) (Reply, error) {
	var answer struct {
		Choices []struct {
			Message struct {
				Content   *string `json:"content"`
				ToolCalls []struct {
					ID       string `json:"id"`
					Function struct {
						Name      string          `json:"name"`
						Arguments json.RawMessage `json:"arguments"`
					} `json:"function"`
				} `json:"tool_calls"`
			} `json:"message"`
		} `json:"choices"`
		Usage tokenUsage `json:"usage"`
	}
	err := json.NewDecoder(io.LimitReader(body, maxAnswerBytes)).Decode(&answer)
	if err != nil || len(answer.Choices) == 0 {
		return Reply{}, &UnavailableError{Reason: Unreachable}
	}

	message := answer.Choices[0].Message
	reply := Reply{PromptTokens: tokenCount(answer.Usage.Prompt), CompletionTokens: tokenCount(answer.Usage.Completion)}
	if message.Content != nil {
		reply.Content = *message.Content
	}
	for _, call := range message.ToolCalls {
		if call.Function.Name == "" {
			continue
		}
		arguments := "{}"
		_ = json.Unmarshal(call.Function.Arguments, &arguments)
		reply.ToolCalls = append(reply.ToolCalls, ToolCall{
			ID: call.ID, Type: "function", Function: ToolFunction{Name: call.Function.Name, Arguments: arguments},
		})
	}

	return reply, nil
}

// readStream은 SSE 응답의 글자 조각을 이어 붙인다. 사용량은 마지막 조각에만 온다.
func readStream(body io.Reader, alive func(), onText func(text string)) (Reply, error) {
	var content strings.Builder
	var reply Reply
	lines := bufio.NewScanner(body)
	lines.Buffer(nil, maxStreamLine)

	for lines.Scan() {
		alive()
		data, isData := strings.CutPrefix(lines.Text(), streamDataPrefix)
		if !isData {
			continue
		}
		data = strings.TrimSpace(data)
		if data == streamEnd {
			break
		}

		var chunk struct {
			Choices []struct {
				Delta struct {
					Content string `json:"content"`
				} `json:"delta"`
			} `json:"choices"`
			Usage tokenUsage `json:"usage"`
		}
		if err := json.Unmarshal([]byte(data), &chunk); err != nil {
			return Reply{}, &UnavailableError{Reason: Unreachable}
		}
		if count := tokenCount(chunk.Usage.Prompt); count != nil {
			reply.PromptTokens = count
		}
		if count := tokenCount(chunk.Usage.Completion); count != nil {
			reply.CompletionTokens = count
		}
		if len(chunk.Choices) > 0 && chunk.Choices[0].Delta.Content != "" {
			content.WriteString(chunk.Choices[0].Delta.Content)
			onText(chunk.Choices[0].Delta.Content)
		}
	}
	if err := lines.Err(); err != nil {
		return Reply{}, &UnavailableError{Reason: Unreachable}
	}
	reply.Content = content.String()

	return reply, nil
}

// costPattern은 Gateway가 응답 헤더에 적는 0 이상의 십진수다.
var costPattern = regexp.MustCompile(`^\d{1,9}(\.\d+)?([eE]-\d{1,3})?$`)

// readHeaders는 응답 헤더의 Gateway 호출 ID와 추정 비용을 더한다. 없거나 형식이 다르면 모르는 값으로 둔다.
func (r *Reply) readHeaders(header http.Header) {
	if id := header.Get("x-litellm-call-id"); id != "" {
		id = id[:min(len(id), maxCallIDLength)]
		r.CallID = &id
	}
	if cost := header.Get("x-litellm-response-cost"); costPattern.MatchString(cost) {
		r.CostUSD = &cost
	}
}
