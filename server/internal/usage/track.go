package usage

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
)

const (
	cancelledCode = "REQUEST_CANCELLED"
	unknownCode   = "INTERNAL_ERROR"
)

// Execution은 사용량에 남길 실행의 정보다. ID는 요청 ID, Kind는 usage_runs.kind의 허용 값이다.
type Execution struct {
	ID        uuid.UUID
	ProjectID uuid.UUID
	UserID    uuid.UUID
	Kind      string
}

// Tracker는 실행 중의 모델 호출 시도를 모은다. 한 실행 안에서 순서대로만 쓴다.
type Tracker struct {
	Execution
	calls []database.ModelCall
}

// Add는 모델 호출 시도 하나를 더한다.
func (t *Tracker) Add(call database.ModelCall) {
	t.calls = append(t.calls, call)
}

// Tokens는 모든 호출의 입력·출력 토큰을 더한다. 하나라도 모르면 그 합계는 nil이고, 호출이 없으면 0이다.
func (t *Tracker) Tokens() (prompt, completion *int64) {
	prompt, completion = new(int64), new(int64)
	for _, call := range t.calls {
		prompt = addTokens(prompt, call.PromptTokens)
		completion = addTokens(completion, call.CompletionTokens)
	}

	return prompt, completion
}

// addTokens는 합계에 값을 더한다. 둘 중 하나라도 모르면 nil이다.
func addTokens(total *int64, count *int32) *int64 {
	if total == nil || count == nil {
		return nil
	}
	sum := *total + int64(*count)

	return &sum
}

// Track은 work를 실행하고 성공·실패·취소를 모델 호출 시도와 함께 사용량에 한 건 남긴다.
// 기록에 실패하면 로그만 남기고 work의 결과를 그대로 돌려준다.
func Track(ctx context.Context, store *database.Store, logger logging.Logger, run Execution, work func(tracker *Tracker) error) error {
	started := time.Now()
	tracker := &Tracker{Execution: run}
	err := work(tracker)

	recordErr := store.RecordRun(ctx, database.Run{
		ID:        run.ID,
		ProjectID: run.ProjectID,
		UserID:    run.UserID,
		Kind:      run.Kind,
		ErrorCode: errorCode(ctx, err),
		StartedAt: started.UTC(),
		Elapsed:   time.Since(started),
		Calls:     tracker.calls,
	})
	if recordErr != nil {
		logger.Failure("USAGE_RECORD_FAILED", recordErr, "request_id", run.ID, "stage", run.Kind)
	}

	return err
}

// errorCode는 사용량에 남길 오류 코드를 고른다. 성공이면 빈 문자열이다.
func errorCode(ctx context.Context, err error) string {
	if err == nil {
		return ""
	}
	if errors.Is(ctx.Err(), context.Canceled) {
		return cancelledCode
	}
	var refused *refusal.Error
	if errors.As(err, &refused) {
		return refused.Code
	}

	return unknownCode
}
