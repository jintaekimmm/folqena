// Package audit는 계정·프로젝트·설정 변경의 감사 기록을 남기고 조회한다.
package audit

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
)

// Detail은 기록에 남길 추가 정보다. 비밀번호·토큰·키 원문은 넣지 않는다.
type Detail map[string]any

// Event는 감사 기록 한 건이다. 관련이 없는 ID는 nil로 둔다.
type Event struct {
	Action       string
	ActorUserID  *uuid.UUID
	ProjectID    *uuid.UUID
	TargetUserID *uuid.UUID
	Detail       any
}

// categoryPrefixes는 화면의 분류 이름별 동작 이름 앞부분이다.
var categoryPrefixes = map[string][]string{
	"login":        {"login."},
	"login_failed": {"login.failed"},
	"account":      {"user.", "password."},
	"project":      {"project."},
	"member":       {"member."},
	"model":        {"model.", "system_model.", "system_answer_mode."},
	"system":       {"system_settings."},
}

// IsCategory는 감사 기록을 거를 수 있는 분류 이름인지 확인한다.
func IsCategory(name string) bool {
	_, known := categoryPrefixes[name]

	return known
}

// Record는 감사 기록 한 건을 호출자의 트랜잭션에 더한다.
func Record(ctx context.Context, queries *sqlcgen.Queries, event Event) error {
	if event.Detail == nil {
		event.Detail = Detail{}
	}
	detail, err := json.Marshal(event.Detail)
	if err != nil {
		return err
	}

	return queries.InsertAuditEvent(ctx, sqlcgen.InsertAuditEventParams{
		ID:           uuid.New(),
		ActorUserID:  event.ActorUserID,
		Action:       event.Action,
		ProjectID:    event.ProjectID,
		TargetUserID: event.TargetUserID,
		Detail:       detail,
		CreatedAt:    time.Now().UTC(),
	})
}

// Filter는 조회 조건이다. Category와 Text가 비어 있으면 거르지 않는다.
type Filter struct {
	Category string
	Text     string
	Offset   int32
	Limit    int32
}

// List는 조건에 맞는 전체 수와 새 기록부터 한 쪽을 읽는다.
func List(ctx context.Context, store *database.Store, filter Filter) (int64, []sqlcgen.ListAuditEventsRow, error) {
	prefixes := categoryPrefixes[filter.Category]
	if prefixes == nil {
		// nil은 SQL NULL이 되어 "거르지 않음" 조건에 맞지 않으므로 빈 배열을 넘긴다.
		prefixes = []string{}
	}
	var pattern *string
	if text := strings.TrimSpace(filter.Text); text != "" {
		contains := database.ContainsPattern(text)
		pattern = &contains
	}

	var total int64
	var events []sqlcgen.ListAuditEventsRow
	err := store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		total, err = queries.CountAuditEvents(ctx, sqlcgen.CountAuditEventsParams{ActionPrefixes: prefixes, Pattern: pattern})
		if err != nil {
			return err
		}
		events, err = queries.ListAuditEvents(ctx, sqlcgen.ListAuditEventsParams{
			ActionPrefixes: prefixes,
			Pattern:        pattern,
			RowLimit:       filter.Limit,
			RowOffset:      filter.Offset,
		})

		return err
	})

	return total, events, err
}
