// Package httpapi는 모든 경로가 함께 쓰는 요청 ID·요청 로그·Host 검사·오류 응답을 제공한다.
package httpapi

import (
	"fmt"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/logging"
)

const (
	requestIDHeader = "X-Request-ID"
	requestIDKey    = "request_id"
	uuidLength      = 36
)

// NewRouter는 공통 처리와 GET /health를 등록한 라우터를 만든다.
func NewRouter(allowedHosts []string, logger logging.Logger) (*gin.Engine, error) {
	gin.SetMode(gin.ReleaseMode)
	router := gin.New()
	router.HandleMethodNotAllowed = true
	// 접속 주소를 권한 판단에 쓰지 않으므로 전달 헤더를 믿지 않는다.
	if err := router.SetTrustedProxies(nil); err != nil {
		return nil, err
	}

	router.Use(logRequests(logger), checkHost(allowedHosts))
	router.GET("/health", func(c *gin.Context) {
		c.JSON(http.StatusOK, gin.H{"status": "ok"})
	})

	return router, nil
}

// Refuse는 고정 오류 코드만 담은 응답을 쓰고 다음 처리를 멈춘다.
func Refuse(c *gin.Context, status int, code string) {
	c.AbortWithStatusJSON(status, gin.H{"detail": gin.H{"code": code}})
}

// RequestID는 logRequests가 정한 요청 ID를 돌려준다.
func RequestID(c *gin.Context) uuid.UUID {
	return c.MustGet(requestIDKey).(uuid.UUID)
}

// readRequestID는 헤더가 하나뿐인 36자 UUID면 그대로 쓰고, 아니면 새로 만든다.
func readRequestID(request *http.Request) uuid.UUID {
	values := request.Header.Values(requestIDHeader)
	if len(values) == 1 && len(values[0]) == uuidLength {
		if id, err := uuid.Parse(values[0]); err == nil {
			return id
		}
	}

	return uuid.New()
}

// logRequests는 요청 ID를 정해 응답 헤더로 돌려주고, 시작과 끝(상태·경로 이름·처리 시간)을 기록한다.
// 정상 /health 요청은 기록하지 않는다. 처리 중 panic은 종류만 기록하고 500으로 답한다.
func logRequests(logger logging.Logger) gin.HandlerFunc {
	return func(c *gin.Context) {
		started := time.Now()
		id := readRequestID(c.Request)
		c.Set(requestIDKey, id)
		c.Header(requestIDHeader, id.String())
		quiet := c.Request.URL.Path == "/health"
		method := knownMethod(c.Request.Method)
		if !quiet {
			logger.Event("HTTP_REQUEST_STARTED", "request_id", id, "method", method)
		}

		defer func() {
			event := "HTTP_REQUEST_FINISHED"
			cause := recover()
			if cause != nil {
				event = "HTTP_REQUEST_FAILED"
				c.AbortWithStatus(http.StatusInternalServerError)
			}
			status := c.Writer.Status()
			if quiet && status < http.StatusBadRequest {
				return
			}

			route := c.FullPath()
			if route == "" {
				route = "unmatched"
			}
			fields := []any{
				"request_id", id, "method", method, "route", route, "http_status", status,
				"elapsed_ms", float64(time.Since(started).Microseconds()) / 1000,
			}
			if cause != nil {
				logger.Failure(event, panicError(cause), fields...)
				return
			}
			logger.Event(event, fields...)
		}()
		c.Next()
	}
}

// panicError는 panic 값을 오류로 바꾼다.
func panicError(cause any) error {
	if err, isError := cause.(error); isError {
		return err
	}

	return fmt.Errorf("panic: %v", cause)
}

// knownMethod는 표준 메서드만 로그에 남기고 나머지는 OTHER로 바꾼다.
func knownMethod(method string) string {
	known := []string{"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
	if slices.Contains(known, method) {
		return method
	}

	return "OTHER"
}

// checkHost는 Host 헤더가 허용 호스트인지 확인한다. "*"는 모든 주소, "*.example"은 하위 도메인을 허용한다.
func checkHost(allowedHosts []string) gin.HandlerFunc {
	return func(c *gin.Context) {
		host, _, _ := strings.Cut(c.Request.Host, ":")
		if !hostAllowed(host, allowedHosts) {
			c.String(http.StatusBadRequest, "Invalid host header")
			c.Abort()
		}
	}
}

// hostAllowed는 포트를 뺀 호스트 이름이 허용 목록에 맞는지 확인한다.
func hostAllowed(host string, allowedHosts []string) bool {
	for _, allowed := range allowedHosts {
		isSubdomain := strings.HasPrefix(allowed, "*.") && strings.HasSuffix(host, allowed[1:])
		if allowed == "*" || allowed == host || isSubdomain {
			return true
		}
	}

	return false
}
