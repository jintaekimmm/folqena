package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/accounts"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/systemstatus"
)

// systemStatusView는 시스템 상태와 화면이 함께 보여 주는 판정 기준이다.
type systemStatusView struct {
	CheckedAt             httpapi.Timestamp   `json:"checked_at"`
	Level                 systemstatus.Level  `json:"level"`
	RecentHours           int                 `json:"recent_hours"`
	QueueWaitWarnSeconds  int                 `json:"queue_wait_warn_seconds"`
	SearchDiskWarnPercent int                 `json:"search_disk_warn_percent"`
	SearchDiskFailPercent int                 `json:"search_disk_fail_percent"`
	Workers               workersView         `json:"workers"`
	Documents             systemstatus.Queue  `json:"documents"`
	SearchIndex           systemstatus.Queue  `json:"search_index"`
	Search                systemstatus.Search `json:"search"`
}

// workersView는 응답 중인 worker와 판정 기준이다.
type workersView struct {
	Level         systemstatus.Level `json:"level"`
	Responding    []workerView       `json:"responding"`
	LastSeenAt    *httpapi.Timestamp `json:"last_seen_at"`
	MaxAgeSeconds int                `json:"max_age_seconds"`
}

// workerView는 응답 중인 worker 하나다.
type workerView struct {
	WorkerID   string            `json:"worker_id"`
	LastSeenAt httpapi.Timestamp `json:"last_seen_at"`
}

// showSystemStatus는 worker·작업·검색 엔진 상태를 돌려준다.
func (h *Handler) showSystemStatus(c *gin.Context, _ accounts.Session) {
	maxAge := h.options.HeartbeatMaxAge
	status, err := systemstatus.Check(c.Request.Context(), h.options.Store, h.options.Search, maxAge)
	if err != nil {
		h.fail(c, err)
		return
	}

	workers := workersView{
		Level:         status.Workers.Level,
		Responding:    make([]workerView, 0, len(status.Workers.Responding)),
		LastSeenAt:    httpapi.OptionalTimestamp(status.Workers.LastSeenAt),
		MaxAgeSeconds: int(maxAge.Seconds()),
	}
	for _, worker := range status.Workers.Responding {
		workers.Responding = append(workers.Responding, workerView{WorkerID: worker.ID, LastSeenAt: httpapi.Timestamp(worker.LastSeenAt)})
	}

	c.PureJSON(http.StatusOK, systemStatusView{
		CheckedAt:             httpapi.Timestamp(status.CheckedAt),
		Level:                 status.Level,
		RecentHours:           systemstatus.RecentHours,
		QueueWaitWarnSeconds:  systemstatus.QueueWaitWarnSeconds,
		SearchDiskWarnPercent: systemstatus.SearchDiskWarnPercent,
		SearchDiskFailPercent: systemstatus.SearchDiskFailPercent,
		Workers:               workers,
		Documents:             status.Documents,
		SearchIndex:           status.SearchIndex,
		Search:                status.Search,
	})
}
