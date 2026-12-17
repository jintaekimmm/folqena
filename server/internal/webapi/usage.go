package webapi

import (
	"net/http"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
	"folqena/server/internal/usage"
)

const (
	defaultUsageDays = 7
	maxUsageDays     = 90
)

// usageView는 기간 사용량이다. 관측하지 못한 토큰·비용은 null이다.
type usageView struct {
	Days       int32             `json:"days"`
	Since      httpapi.Timestamp `json:"since"`
	UserScope  string            `json:"user_scope"`
	Totals     usageTotals       `json:"totals"`
	Previous   usageTotals       `json:"previous"`
	Runs       []usage.RunKind   `json:"runs"`
	Models     []usage.Model     `json:"models"`
	Daily      []usage.Day       `json:"daily"`
	DailyKinds []usage.DayKind   `json:"daily_kinds"`
	Users      []usageUser       `json:"users"`
	Recent     []usageRun        `json:"recent"`
}

// usageTotals는 한 구간의 합계다.
type usageTotals struct {
	Start             httpapi.Timestamp `json:"start"`
	End               httpapi.Timestamp `json:"end"`
	Runs              int64             `json:"runs"`
	Failed            int64             `json:"failed"`
	ModelCalls        int64             `json:"model_calls"`
	Tokens            *int64            `json:"tokens"`
	UnknownTokenCalls int64             `json:"unknown_token_calls"`
}

// usageUser는 사용자 한 명의 합계다.
type usageUser struct {
	UserID      *uuid.UUID        `json:"user_id"`
	DisplayName *string           `json:"display_name"`
	Login       *string           `json:"login"`
	Runs        int64             `json:"runs"`
	Failed      int64             `json:"failed"`
	ModelCalls  int64             `json:"model_calls"`
	Tokens      *int64            `json:"tokens"`
	LastAt      httpapi.Timestamp `json:"last_at"`
}

// usageRun은 최근 실행 하나다.
type usageRun struct {
	ID              uuid.UUID         `json:"id"`
	Kind            string            `json:"kind"`
	Status          string            `json:"status"`
	ErrorCode       *string           `json:"error_code"`
	ElapsedMs       int32             `json:"elapsed_ms"`
	StartedAt       httpapi.Timestamp `json:"started_at"`
	UserDisplayName *string           `json:"user_display_name"`
	ModelCalls      int64             `json:"model_calls"`
	Tokens          *int64            `json:"tokens"`
}

// viewTotals는 구간 합계를 응답 모양으로 바꾼다.
func viewTotals(totals usage.Totals) usageTotals {
	return usageTotals{
		Start:             httpapi.Timestamp(totals.Start),
		End:               httpapi.Timestamp(totals.End),
		Runs:              totals.Runs,
		Failed:            totals.Failed,
		ModelCalls:        totals.ModelCalls,
		Tokens:            totals.Tokens,
		UnknownTokenCalls: totals.UnknownTokenCalls,
	}
}

// showUsage는 오늘(UTC)을 포함한 최근 days일(1~90)의 사용량을 돌려준다.
func (h *Handler) showUsage(c *gin.Context, access projects.Access) {
	days, valid := queryInteger(c, "days", defaultUsageDays, 1, maxUsageDays)
	if !valid {
		httpapi.RejectInput(c)
		return
	}

	report, err := usage.Summarize(c.Request.Context(), h.options.Store, access.ProjectID, int(days), time.Now())
	if err != nil {
		h.fail(c, err)
		return
	}

	view := usageView{
		Days:       days,
		Since:      httpapi.Timestamp(report.Totals.Start),
		UserScope:  "project",
		Totals:     viewTotals(report.Totals),
		Previous:   viewTotals(report.Previous),
		Runs:       report.Runs,
		Models:     report.Models,
		Daily:      report.Days,
		DailyKinds: report.DayKinds,
		Users:      make([]usageUser, 0, len(report.Users)),
		Recent:     make([]usageRun, 0, len(report.Recent)),
	}
	for _, user := range report.Users {
		view.Users = append(view.Users, usageUser{
			UserID: user.UserID, DisplayName: user.DisplayName, Login: user.Login, Runs: user.Runs, Failed: user.Failed,
			ModelCalls: user.ModelCalls, Tokens: user.Tokens, LastAt: httpapi.Timestamp(user.LastAt),
		})
	}
	for _, run := range report.Recent {
		view.Recent = append(view.Recent, usageRun{
			ID: run.ID, Kind: run.Kind, Status: run.Status, ErrorCode: run.ErrorCode, ElapsedMs: run.ElapsedMs,
			StartedAt: httpapi.Timestamp(run.StartedAt), UserDisplayName: run.UserDisplayName,
			ModelCalls: run.ModelCalls, Tokens: run.Tokens,
		})
	}
	c.PureJSON(http.StatusOK, view)
}
