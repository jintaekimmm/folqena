package httpapi

import (
	"context"
	"errors"
	"net/http"
	"time"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/database"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
)

// Timestamp는 JSON에 UTC 마이크로초 단위로 쓰는 시각이다. 표기는 기존 API(Pydantic)와 같다.
type Timestamp time.Time

// MarshalJSON은 소수 초가 있으면 여섯 자리로, 없으면 빼고 쓴다.
func (t Timestamp) MarshalJSON() ([]byte, error) {
	moment := time.Time(t).UTC().Truncate(time.Microsecond)
	layout := `"2006-01-02T15:04:05.000000Z"`
	if moment.Nanosecond() == 0 {
		layout = `"2006-01-02T15:04:05Z"`
	}

	return []byte(moment.Format(layout)), nil
}

// OptionalTimestamp는 없는 시각을 JSON null로 쓰도록 바꾼다.
func OptionalTimestamp(moment *time.Time) *Timestamp {
	if moment == nil {
		return nil
	}
	converted := Timestamp(*moment)

	return &converted
}

// statusClientClosed는 클라이언트가 먼저 연결을 끊은 요청의 로그용 상태다. nginx와 같은 값을 쓴다.
const statusClientClosed = 499

// RejectInput은 입력 원문 없이 HTTP 422 INVALID_REQUEST로 답한다.
func RejectInput(c *gin.Context) {
	c.AbortWithStatusJSON(http.StatusUnprocessableEntity, gin.H{"error": gin.H{"code": "INVALID_REQUEST"}})
}

// Fail은 처리하지 못한 오류로 응답을 끝낸다. 업무 규칙으로 거부한 오류는 그 상태·코드로, DB 실패는 503으로,
// 나머지는 500으로 답한다. 응답에는 고정 코드만 넣고 원인은 로그에 종류만 남긴다.
func Fail(c *gin.Context, logger logging.Logger, err error) {
	var refused *refusal.Error
	if errors.As(err, &refused) {
		Refuse(c, refused.Status, refused.Code)
		return
	}

	// 응답을 받을 쪽이 먼저 끊은 요청은 서버 장애가 아니다.
	if errors.Is(c.Request.Context().Err(), context.Canceled) {
		c.AbortWithStatus(statusClientClosed)
		return
	}

	status, code, event := http.StatusInternalServerError, "INTERNAL_ERROR", "API_REQUEST_FAILED"
	if errors.Is(err, database.ErrUnavailable) {
		status, code, event = http.StatusServiceUnavailable, "DATABASE_UNAVAILABLE", "API_DATABASE_UNAVAILABLE"
	}

	logger.Failure(event, err, "request_id", RequestID(c), "http_status", status, "error_code", code)
	c.AbortWithStatusJSON(status, gin.H{"error": gin.H{"code": code}})
}
