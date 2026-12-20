package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"time"

	"folqena/server/internal/database"
	"folqena/server/internal/refusal"
	"folqena/server/internal/usage"
)

// Caller는 실행 한 건 안에서 정한 모델을 부르고 시도마다 사용량에 더한다.
type Caller struct {
	client      *Client
	run         *usage.Tracker
	model       string
	rateLimited *refusal.Error
	unavailable *refusal.Error
	// imagesRejected는 그림을 넣은 요청을 모델이 거절했다는 뜻이다.
	imagesRejected *refusal.Error
}

// NewCaller는 호출기를 만든다. feature는 실패 코드의 앞부분이다
// (ANSWER이면 ANSWER_RATE_LIMITED와 ANSWER_MODEL_UNAVAILABLE).
func NewCaller(client *Client, run *usage.Tracker, model, feature string) *Caller {
	return &Caller{
		client:         client,
		run:            run,
		model:          model,
		rateLimited:    refusal.New(http.StatusTooManyRequests, feature+"_RATE_LIMITED"),
		unavailable:    refusal.New(http.StatusServiceUnavailable, feature+"_MODEL_UNAVAILABLE"),
		imagesRejected: refusal.New(http.StatusConflict, feature+"_IMAGES_REJECTED"),
	}
}

// Ask는 모델을 한 번 부른다. tools는 쓰지 않으면 nil이다.
func (c *Caller) Ask(ctx context.Context, messages []Message, maxTokens int, tools json.RawMessage) (Reply, error) {
	started := time.Now()
	reply, err := c.client.Chat(ctx, c.request(messages, maxTokens, tools))

	return reply, c.record(reply, err, started, hasImages(messages))
}

// Stream은 모델을 스트리밍으로 부르고 글자 조각마다 onText를 부른다.
func (c *Caller) Stream(ctx context.Context, messages []Message, maxTokens int, onText func(text string)) (Reply, error) {
	started := time.Now()
	reply, err := c.client.Stream(ctx, c.request(messages, maxTokens, nil), onText)

	return reply, c.record(reply, err, started, hasImages(messages))
}

// hasImages는 그림을 넣은 메시지가 있는지 알려 준다.
func hasImages(messages []Message) bool {
	return slices.ContainsFunc(messages, func(message Message) bool { return len(message.Images) > 0 })
}

// request는 이 실행의 식별자를 넣은 모델 호출 입력을 만든다.
func (c *Caller) request(messages []Message, maxTokens int, tools json.RawMessage) Request {
	return Request{
		ProjectID: c.run.ProjectID, RequestID: c.run.ID, Model: c.model, Messages: messages, MaxTokens: maxTokens, Tools: tools,
	}
}

// record는 시도를 사용량에 더하고 실패를 고정 코드로 바꾼다. 취소된 호출은 실행 기록에만 남긴다.
func (c *Caller) record(reply Reply, err error, started time.Time, withImages bool) error {
	if errors.Is(err, context.Canceled) {
		return err
	}

	call := database.ModelCall{
		Model:            c.model,
		GatewayCallID:    reply.CallID,
		PromptTokens:     reply.PromptTokens,
		CompletionTokens: reply.CompletionTokens,
		CostUSD:          reply.CostUSD,
		Latency:          time.Since(started),
	}
	var refused *refusal.Error
	var unavailable *UnavailableError
	switch {
	case withImages && errors.As(err, &unavailable) && unavailable.Reason == RequestRejected:
		refused = c.imagesRejected
	case errors.Is(err, ErrRateLimited):
		refused = c.rateLimited
	case err != nil:
		refused = c.unavailable
	}
	if refused == nil {
		c.run.Add(call)
		return nil
	}
	call.ErrorCode = refused.Code
	c.run.Add(call)

	return refused
}
