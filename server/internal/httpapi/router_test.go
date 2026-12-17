package httpapi

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/logging"
)

// TestRouter는 Host 검사·요청 ID·허용하지 않는 메서드·panic 처리와, 로그에 쿼리와 오류 원문이 없는지 확인한다.
func TestRouter(t *testing.T) {
	var output bytes.Buffer
	router, err := NewRouter([]string{"localhost", "*.folqena.internal"}, logging.New(&output, false).Component("test"))
	if err != nil {
		t.Fatal(err)
	}
	router.GET("/broken", func(*gin.Context) { panic("비밀원문") })

	for _, item := range []struct {
		method, path, host string
		status             int
	}{
		{http.MethodGet, "/health", "localhost:8000", http.StatusOK},
		{http.MethodGet, "/health", "docs.folqena.internal", http.StatusOK},
		{http.MethodGet, "/health", "evil.example", http.StatusBadRequest},
		{http.MethodPost, "/health", "localhost", http.StatusMethodNotAllowed},
		{http.MethodGet, "/missing?q=비밀원문", "localhost", http.StatusNotFound},
		{http.MethodGet, "/broken", "localhost", http.StatusInternalServerError},
	} {
		request := httptest.NewRequest(item.method, item.path, nil)
		request.Host = item.host
		request.Header.Set("X-Request-ID", "not-a-uuid")
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		if response.Code != item.status {
			t.Errorf("%s %s (%s): status %d", item.method, item.path, item.host, response.Code)
		}
		if len(response.Header().Get("X-Request-ID")) != uuidLength {
			t.Errorf("%s: request ID missing", item.path)
		}
	}

	if strings.Contains(output.String(), "비밀원문") || !strings.Contains(output.String(), `"route":"unmatched"`) {
		t.Errorf("unexpected log: %s", output.String())
	}
}
