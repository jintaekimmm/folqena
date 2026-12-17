package systemstatus

import (
	"testing"

	"folqena/server/internal/database/sqlcgen"
)

// TestJudge는 작업 상태별 판정, 실패율, 오류 코드 순서를 확인한다.
func TestJudge(t *testing.T) {
	storageError := "OBJECT_STORAGE_UNAVAILABLE"
	result := func(status string, code *string, total int64) sqlcgen.CountRecentDocumentResultsRow {
		return sqlcgen.CountRecentDocumentResultsRow{Status: status, ErrorCode: code, Total: total}
	}
	cases := []struct {
		name    string
		records queueRecords
		enabled bool
		level   Level
	}{
		{"idle", queueRecords{}, true, OK},
		{"short wait", queueRecords{delay: sqlcgen.DocumentQueueDelayRow{Waiting: 1, LongestWaitSeconds: QueueWaitWarnSeconds - 1}}, true, OK},
		{"long wait", queueRecords{delay: sqlcgen.DocumentQueueDelayRow{Waiting: 1, LongestWaitSeconds: QueueWaitWarnSeconds}}, true, Warn},
		{"long wait while disabled", queueRecords{delay: sqlcgen.DocumentQueueDelayRow{Waiting: 1, LongestWaitSeconds: QueueWaitWarnSeconds}}, false, OK},
		{"stalled", queueRecords{delay: sqlcgen.DocumentQueueDelayRow{Stalled: 1}}, true, Warn},
		{"recent failure", queueRecords{results: []sqlcgen.CountRecentDocumentResultsRow{result("failed", nil, 1)}}, true, Warn},
	}
	for _, test := range cases {
		if queue := test.records.judge(test.enabled); queue.Level != test.level {
			t.Errorf("%s: level = %s, want %s", test.name, queue.Level, test.level)
		}
	}

	queue := queueRecords{results: []sqlcgen.CountRecentDocumentResultsRow{
		result("succeeded", nil, 5), result("failed", nil, 1), result("failed", &storageError, 2),
	}}.judge(true)
	if queue.FailureRate == nil || *queue.FailureRate != 0.375 || queue.OldestWaitSeconds != nil {
		t.Errorf("unexpected queue: %+v", queue)
	}
	if len(queue.RecentErrors) != 2 || queue.RecentErrors[0] != (ErrorCount{Code: storageError, Count: 2}) || queue.RecentErrors[1].Code != "UNKNOWN" {
		t.Errorf("unexpected errors: %v", queue.RecentErrors)
	}
}
