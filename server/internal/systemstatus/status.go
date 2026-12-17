// Package systemstatus는 관리 화면의 시스템 상태(worker 응답, 문서·색인 작업의 대기와 실패, 검색 엔진 디스크)를
// 모은다. 값을 바꾸지 않으며 문서 이름·본문은 읽지 않는다.
package systemstatus

import (
	"cmp"
	"context"
	"math"
	"slices"
	"time"

	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/search"
)

// Level은 항목의 판정이다.
type Level string

const (
	OK   Level = "ok"
	Warn Level = "warn"
	Fail Level = "fail"
)

const (
	// RecentHours는 최근 결과와 실패율을 세는 기간이다.
	RecentHours = 24
	// QueueWaitWarnSeconds만큼 처리 차례를 기다린 작업이 있으면 경고한다(worker가 밀리거나 멈춘 신호).
	QueueWaitWarnSeconds = 30 * 60
	// 검색 엔진은 디스크 90%부터 데이터를 옮기려 하고 95%에서 색인을 막는다. docker/doctor와 같은 기준이다.
	SearchDiskWarnPercent = 80
	SearchDiskFailPercent = 90
	topErrorCodes         = 5
)

// Worker는 최근 heartbeat를 보낸 worker 하나다. ID는 컨테이너 호스트 이름이다.
type Worker struct {
	ID         string
	LastSeenAt time.Time
}

// Workers는 응답 중인 worker와 가장 최근 heartbeat 시각이다.
type Workers struct {
	Level      Level
	Responding []Worker
	LastSeenAt *time.Time
}

// ErrorCount는 오류 코드 하나와 그 개수다.
type ErrorCount struct {
	Code  string `json:"code"`
	Count int64  `json:"count"`
}

// Queue는 문서 분석 또는 검색 색인 작업의 상태다. Enabled가 거짓이면 이 설치에서 처리하지 않는 작업이라
// 개수만 보여 주고 판정은 ok다. Stalled는 처리 중 worker가 멈춘 작업 수다.
type Queue struct {
	Level             Level            `json:"level"`
	Enabled           bool             `json:"enabled"`
	Counts            map[string]int64 `json:"counts"`
	Waiting           int64            `json:"waiting"`
	OldestWaitSeconds *int64           `json:"oldest_wait_seconds"`
	Running           int64            `json:"running"`
	Stalled           int64            `json:"stalled"`
	RecentFinished    int64            `json:"recent_finished"`
	RecentFailed      int64            `json:"recent_failed"`
	FailureRate       *float64         `json:"failure_rate"`
	RecentErrors      []ErrorCount     `json:"recent_errors"`
}

// Search는 검색 엔진 상태다. 연결하지 못하면 Available이 거짓이고 디스크 값은 nil이다.
type Search struct {
	Level           Level    `json:"level"`
	Enabled         bool     `json:"enabled"`
	Available       bool     `json:"available"`
	DiskUsedPercent *float64 `json:"disk_used_percent"`
	DiskFreeBytes   *int64   `json:"disk_free_bytes"`
	DiskTotalBytes  *int64   `json:"disk_total_bytes"`
}

// Status는 시스템 상태 전체와 가장 나쁜 판정이다.
type Status struct {
	CheckedAt   time.Time
	Level       Level
	Workers     Workers
	Documents   Queue
	SearchIndex Queue
	Search      Search
}

// Check는 상태를 모은다. heartbeatMaxAge 안에 신호를 보낸 worker를 응답 중으로 본다.
// 검색을 쓰지 않는 설치는 searchService가 nil이다.
func Check(ctx context.Context, store *database.Store, searchService *search.Service, heartbeatMaxAge time.Duration) (Status, error) {
	var status Status
	err := store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if status.CheckedAt, err = queries.DatabaseNow(ctx); err != nil {
			return err
		}
		if status.Workers, err = checkWorkers(ctx, queries, status.CheckedAt, heartbeatMaxAge); err != nil {
			return err
		}

		records, err := documentRecords(ctx, queries, status.CheckedAt)
		if err != nil {
			return err
		}
		status.Documents = records.judge(true)

		// 검색을 쓰지 않는 설치에서도 색인 작업 행은 생기지만 처리하지 않는다.
		records, err = searchIndexRecords(ctx, queries, status.CheckedAt)
		status.SearchIndex = records.judge(searchService != nil)
		return err
	})
	if err != nil {
		return Status{}, err
	}

	status.Search = checkSearch(ctx, searchService)
	status.Level = worst(status.Workers.Level, status.Documents.Level, status.SearchIndex.Level, status.Search.Level)

	return status, nil
}

// worst는 가장 나쁜 판정을 고른다.
func worst(levels ...Level) Level {
	for _, level := range []Level{Fail, Warn} {
		if slices.Contains(levels, level) {
			return level
		}
	}

	return OK
}

// checkWorkers는 응답 중인 worker를 찾는다. 다시 만든 컨테이너의 예전 행은 응답 중으로 세지 않는다.
func checkWorkers(ctx context.Context, queries *sqlcgen.Queries, now time.Time, maxAge time.Duration) (Workers, error) {
	rows, err := queries.ListWorkerHeartbeats(ctx)
	workers := Workers{Level: Fail, Responding: []Worker{}}
	for _, row := range rows {
		if workers.LastSeenAt == nil || row.LastSeenAt.After(*workers.LastSeenAt) {
			workers.LastSeenAt = &row.LastSeenAt
		}
		if row.LastSeenAt.After(now.Add(-maxAge)) {
			workers.Level = OK
			workers.Responding = append(workers.Responding, Worker{ID: row.WorkerID, LastSeenAt: row.LastSeenAt})
		}
	}

	return workers, err
}

// queueRecords는 작업 표 하나에서 센 값이다.
type queueRecords struct {
	counts  map[string]int64
	delay   sqlcgen.DocumentQueueDelayRow
	results []sqlcgen.CountRecentDocumentResultsRow
}

// documentRecords는 삭제하지 않은 문서의 분석 작업을 센다.
func documentRecords(ctx context.Context, queries *sqlcgen.Queries, now time.Time) (queueRecords, error) {
	records := queueRecords{counts: map[string]int64{}}
	counts, err := queries.CountAllDocumentsByStatus(ctx)
	if err != nil {
		return records, err
	}
	for _, row := range counts {
		records.counts[row.Status] = row.Total
	}

	if records.delay, err = queries.DocumentQueueDelay(ctx, now); err != nil {
		return records, err
	}
	records.results, err = queries.CountRecentDocumentResults(ctx, now.Add(-RecentHours*time.Hour))

	return records, err
}

// searchIndexRecords는 모든 검색 색인 작업을 센다.
func searchIndexRecords(ctx context.Context, queries *sqlcgen.Queries, now time.Time) (queueRecords, error) {
	records := queueRecords{counts: map[string]int64{}}
	counts, err := queries.CountSearchIndexJobsByStatus(ctx)
	if err != nil {
		return records, err
	}
	for _, row := range counts {
		records.counts[row.Status] = row.Total
	}

	delay, err := queries.SearchIndexQueueDelay(ctx, now)
	if err != nil {
		return records, err
	}
	records.delay = sqlcgen.DocumentQueueDelayRow(delay)

	results, err := queries.CountRecentSearchIndexResults(ctx, now.Add(-RecentHours*time.Hour))
	for _, row := range results {
		records.results = append(records.results, sqlcgen.CountRecentDocumentResultsRow(row))
	}

	return records, err
}

// judge는 센 값을 화면 항목으로 바꾸고, 최근 실패·멈춘 작업·긴 대기가 있으면 warn으로 판정한다.
func (r queueRecords) judge(enabled bool) Queue {
	queue := Queue{
		Level:   OK,
		Enabled: enabled,
		Counts:  r.counts,
		Waiting: r.delay.Waiting,
		Running: r.counts["running"],
		Stalled: r.delay.Stalled,
	}

	errorCounts := map[string]int64{}
	for _, result := range r.results {
		queue.RecentFinished += result.Total
		if result.Status != "failed" {
			continue
		}

		queue.RecentFailed += result.Total
		code := "UNKNOWN"
		if result.ErrorCode != nil && *result.ErrorCode != "" {
			code = *result.ErrorCode
		}
		errorCounts[code] += result.Total
	}
	queue.RecentErrors = mostFrequent(errorCounts)
	if queue.RecentFinished > 0 {
		rate := float64(queue.RecentFailed) / float64(queue.RecentFinished)
		queue.FailureRate = &rate
	}

	if queue.Waiting > 0 {
		queue.OldestWaitSeconds = &r.delay.LongestWaitSeconds
	}
	isWaitingLong := queue.Waiting > 0 && r.delay.LongestWaitSeconds >= QueueWaitWarnSeconds
	if enabled && (queue.RecentFailed > 0 || queue.Stalled > 0 || isWaitingLong) {
		queue.Level = Warn
	}

	return queue
}

// mostFrequent는 많이 나온 오류 코드부터 최대 다섯 개를 고른다.
func mostFrequent(counts map[string]int64) []ErrorCount {
	errorCounts := make([]ErrorCount, 0, len(counts))
	for code, count := range counts {
		errorCounts = append(errorCounts, ErrorCount{Code: code, Count: count})
	}
	slices.SortFunc(errorCounts, func(a, b ErrorCount) int {
		return cmp.Or(cmp.Compare(b.Count, a.Count), cmp.Compare(a.Code, b.Code))
	})

	return errorCounts[:min(len(errorCounts), topErrorCodes)]
}

// checkSearch는 검색 데이터 디스크 사용률을 잰다.
func checkSearch(ctx context.Context, service *search.Service) Search {
	if service == nil {
		return Search{Level: OK}
	}

	total, free, err := service.DiskSpace(ctx)
	if err != nil {
		return Search{Level: Fail, Enabled: true}
	}

	return judgeDisk(total, free)
}

// judgeDisk는 디스크 사용률을 경고·실패 기준과 비교한다. total은 0보다 커야 한다.
func judgeDisk(total, free int64) Search {
	// 소수 첫째 자리까지 반올림한 값으로 보여 주고 판정한다.
	usedPercent := math.Round(float64(total-free)*1000/float64(total)) / 10
	level := OK
	switch {
	case usedPercent >= SearchDiskFailPercent:
		level = Fail
	case usedPercent >= SearchDiskWarnPercent:
		level = Warn
	}

	return Search{
		Level: level, Enabled: true, Available: true,
		DiskUsedPercent: &usedPercent, DiskFreeBytes: &free, DiskTotalBytes: &total,
	}
}
