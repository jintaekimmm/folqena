// Package usage는 프로젝트의 기간별 실행·모델 호출 사용량을 집계한다.
//
// 토큰이나 비용을 관측하지 못한 호출은 0으로 더하지 않는다. 하나도 관측하지 못한 합계는 nil(모름)이다.
package usage

import (
	"context"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
)

const recentRuns = 20

// RunKind는 실행 종류 하나의 실행·실패 수와 소요 시간이다.
type RunKind struct {
	Kind   string  `json:"kind"`
	Runs   int64   `json:"runs"`
	Failed int64   `json:"failed"`
	P50Ms  float64 `json:"p50_ms"`
	P95Ms  float64 `json:"p95_ms"`
}

// Model은 모델 하나의 호출 수와 관측한 토큰·추정 비용이다. 비용은 소수 자리를 지키려고 문자열로 둔다.
type Model struct {
	Model             string  `json:"model"`
	Calls             int64   `json:"calls"`
	Failed            int64   `json:"failed"`
	PromptTokens      *int64  `json:"prompt_tokens"`
	CompletionTokens  *int64  `json:"completion_tokens"`
	UnknownTokenCalls int64   `json:"unknown_token_calls"`
	EstimatedCostUSD  *string `json:"estimated_cost_usd"`
	UnknownCostCalls  int64   `json:"unknown_cost_calls"`
	P50Ms             float64 `json:"p50_ms"`
}

// Day는 날짜(UTC) 하나의 합계다.
type Day struct {
	Day        string `json:"day"`
	Runs       int64  `json:"runs"`
	Failed     int64  `json:"failed"`
	ModelCalls int64  `json:"model_calls"`
	Tokens     int64  `json:"tokens"`
}

// DayKind는 날짜(UTC)와 실행 종류 하나의 실행·실패 수와 소요 시간이다.
type DayKind struct {
	Day string `json:"day"`
	RunKind
}

// User는 요청한 사용자 한 명의 합계다. 사용자가 없거나 지워진 실행은 ID와 이름이 nil인 한 행으로 모인다.
type User struct {
	UserID      *uuid.UUID
	DisplayName *string
	Login       *string
	Runs        int64
	Failed      int64
	ModelCalls  int64
	Tokens      *int64
	LastAt      time.Time
}

// Totals는 [Start, End) 구간의 합계다.
type Totals struct {
	Start             time.Time
	End               time.Time
	Runs              int64
	Failed            int64
	ModelCalls        int64
	Tokens            *int64
	UnknownTokenCalls int64
}

// Run은 최근 실행 하나다. 모델 호출이 없거나 토큰을 모르는 호출이 있으면 Tokens는 nil이다.
type Run struct {
	ID              uuid.UUID
	Kind            string
	Status          string
	ErrorCode       *string
	ElapsedMs       int32
	StartedAt       time.Time
	UserDisplayName *string
	ModelCalls      int64
	Tokens          *int64
}

// Report는 기간 사용량과 바로 앞 같은 길이 기간의 합계다.
type Report struct {
	Totals   Totals
	Previous Totals
	Runs     []RunKind
	Models   []Model
	Days     []Day
	DayKinds []DayKind
	Users    []User
	Recent   []Run
}

// Summarize는 now의 날짜(UTC)를 포함한 최근 days일을 집계한다. 최근 실행 목록은 기간과 상관없다.
func Summarize(ctx context.Context, store *database.Store, projectID uuid.UUID, days int, now time.Time) (Report, error) {
	now = now.UTC()
	since := time.Date(now.Year(), now.Month(), now.Day()-days+1, 0, 0, 0, 0, time.UTC)

	var report Report
	err := store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if report.Totals, err = periodTotals(ctx, queries, projectID, since, now); err != nil {
			return err
		}
		if report.Previous, err = periodTotals(ctx, queries, projectID, since.AddDate(0, 0, -days), since); err != nil {
			return err
		}
		if report.Runs, err = runKinds(ctx, queries, projectID, since); err != nil {
			return err
		}
		if report.Models, err = models(ctx, queries, projectID, since); err != nil {
			return err
		}
		if report.Days, err = dailyTotals(ctx, queries, projectID, since); err != nil {
			return err
		}
		if report.DayKinds, err = dailyKinds(ctx, queries, projectID, since); err != nil {
			return err
		}
		if report.Users, err = users(ctx, queries, projectID, since); err != nil {
			return err
		}
		report.Recent, err = recent(ctx, queries, projectID)
		return err
	})

	return report, err
}

// observed는 관측한 호출이 있을 때만 합계를 돌려준다.
func observed[T any](knownCalls int64, sum T) *T {
	if knownCalls == 0 {
		return nil
	}

	return &sum
}

// periodTotals는 한 구간의 합계를 구한다.
func periodTotals(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID, start, end time.Time) (Totals, error) {
	runs, err := queries.CountRunsInPeriod(ctx, sqlcgen.CountRunsInPeriodParams{ProjectID: projectID, StartAt: start, EndAt: end})
	if err != nil {
		return Totals{}, err
	}
	calls, err := queries.SumModelCallsInPeriod(ctx, sqlcgen.SumModelCallsInPeriodParams{ProjectID: projectID, StartAt: start, EndAt: end})

	return Totals{
		Start: start, End: end, Runs: runs.Runs, Failed: runs.Failed, ModelCalls: calls.ModelCalls,
		Tokens:            observed(calls.KnownTokenCalls, calls.Tokens),
		UnknownTokenCalls: calls.ModelCalls - calls.KnownTokenCalls,
	}, err
}

// runKinds는 실행 종류별로 집계한다.
func runKinds(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID, since time.Time) ([]RunKind, error) {
	rows, err := queries.SummarizeRunKinds(ctx, sqlcgen.SummarizeRunKindsParams{ProjectID: projectID, Since: since})
	kinds := make([]RunKind, 0, len(rows))
	for _, row := range rows {
		kinds = append(kinds, RunKind(row))
	}

	return kinds, err
}

// models는 모델별로 집계한다.
func models(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID, since time.Time) ([]Model, error) {
	rows, err := queries.SummarizeModels(ctx, sqlcgen.SummarizeModelsParams{ProjectID: projectID, Since: since})
	found := make([]Model, 0, len(rows))
	for _, row := range rows {
		found = append(found, Model{
			Model: row.Model, Calls: row.Calls, Failed: row.Failed, P50Ms: row.P50Ms,
			PromptTokens:      observed(row.KnownPromptCalls, row.PromptTokens),
			CompletionTokens:  observed(row.KnownCompletionCalls, row.CompletionTokens),
			UnknownTokenCalls: row.Calls - row.KnownTokenCalls,
			EstimatedCostUSD:  observed(row.KnownCostCalls, row.CostUsd),
			UnknownCostCalls:  row.Calls - row.KnownCostCalls,
		})
	}

	return found, err
}

// dailyTotals는 날짜별로 집계한다. 실행이 없는 날은 행이 없다.
func dailyTotals(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID, since time.Time) ([]Day, error) {
	rows, err := queries.SummarizeDays(ctx, sqlcgen.SummarizeDaysParams{ProjectID: projectID, Since: since})
	days := make([]Day, 0, len(rows))
	for _, row := range rows {
		days = append(days, Day(row))
	}

	return days, err
}

// dailyKinds는 날짜와 실행 종류별로 집계한다.
func dailyKinds(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID, since time.Time) ([]DayKind, error) {
	rows, err := queries.SummarizeDayKinds(ctx, sqlcgen.SummarizeDayKindsParams{ProjectID: projectID, Since: since})
	kinds := make([]DayKind, 0, len(rows))
	for _, row := range rows {
		kinds = append(kinds, DayKind{
			Day:     row.Day,
			RunKind: RunKind{Kind: row.Kind, Runs: row.Runs, Failed: row.Failed, P50Ms: row.P50Ms, P95Ms: row.P95Ms},
		})
	}

	return kinds, err
}

// users는 사용자별로 집계한다.
func users(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID, since time.Time) ([]User, error) {
	rows, err := queries.SummarizeUsers(ctx, sqlcgen.SummarizeUsersParams{ProjectID: projectID, Since: since})
	found := make([]User, 0, len(rows))
	for _, row := range rows {
		found = append(found, User{
			UserID: row.UserID, DisplayName: row.DisplayName, Login: row.Login, Runs: row.Runs, Failed: row.Failed,
			ModelCalls: row.ModelCalls, Tokens: observed(row.KnownTokenCalls, row.Tokens), LastAt: row.LastAt,
		})
	}

	return found, err
}

// recent는 최근 실행을 새것부터 읽는다.
func recent(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID) ([]Run, error) {
	rows, err := queries.ListRecentRuns(ctx, sqlcgen.ListRecentRunsParams{ProjectID: projectID, RowLimit: recentRuns})
	found := make([]Run, 0, len(rows))
	for _, row := range rows {
		run := Run{
			ID: row.ID, Kind: row.Kind, Status: row.Status, ErrorCode: row.ErrorCode, ElapsedMs: row.ElapsedMs,
			StartedAt: row.StartedAt, UserDisplayName: row.UserDisplayName, ModelCalls: row.ModelCalls,
		}
		if row.KnownTokenCalls == row.ModelCalls {
			run.Tokens = observed(row.KnownTokenCalls, row.Tokens)
		}
		found = append(found, run)
	}

	return found, err
}
