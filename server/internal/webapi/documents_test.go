package webapi

import (
	"testing"

	"folqena/server/internal/database/sqlcgen"
)

// TestProgressIsShownOnlyWhileRunning은 끝났거나 기다리는 문서에 DB에 남은 진행 쪽수를 보여 주지 않는지 확인한다.
func TestProgressIsShownOnlyWhileRunning(t *testing.T) {
	done, total := int32(3), int32(12)
	for _, status := range []string{"queued", "running", "succeeded", "needs_review", "failed", "cancelled"} {
		view := viewDocument(sqlcgen.Document{Status: status, ParsePagesDone: &done, ParsePagesTotal: &total})
		shown := view.ParsePagesDone != nil && view.ParsePagesTotal != nil
		hidden := view.ParsePagesDone == nil && view.ParsePagesTotal == nil
		if status == "running" && !shown || status != "running" && !hidden {
			t.Errorf("%s: progress = %v/%v", status, view.ParsePagesDone, view.ParsePagesTotal)
		}
	}
}
