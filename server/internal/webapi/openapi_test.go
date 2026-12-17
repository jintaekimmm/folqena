package webapi

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
)

// apiDocument는 API 키용 명세에서 경로와 메서드만 읽는다.
type apiDocument struct {
	Paths map[string]map[string]json.RawMessage `json:"paths"`
}

// TestOpenAPIListsEveryKeyRoute는 명세의 경로가 API 키를 받는 경로와 정확히 같은지 확인한다.
// 문서 기능을 끈 처리기는 키 요청을 404 DOCUMENTS_DISABLED로, 로그인만 받는 경로는 401로 거부하므로 둘을 구분할 수 있다.
func TestOpenAPIListsEveryKeyRoute(t *testing.T) {
	content, err := os.ReadFile("openapi.json")
	if err != nil {
		t.Fatal(err)
	}
	var document apiDocument
	if err := json.Unmarshal(content, &document); err != nil {
		t.Fatal(err)
	}

	documented := map[string]bool{}
	for path, operations := range document.Paths {
		route := strings.NewReplacer("{", ":", "}", "").Replace(path)
		for method := range operations {
			documented[strings.ToUpper(method)+" "+route] = true
		}
	}

	gin.SetMode(gin.TestMode)
	router := gin.New()
	NewHandler(Options{}).Register(router)
	accepted := map[string]bool{}
	for _, route := range router.Routes() {
		request := httptest.NewRequest(route.Method, route.Path, nil)
		request.Header.Set("Authorization", "Bearer fq_test")
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		if response.Code == http.StatusNotFound && strings.Contains(response.Body.String(), "DOCUMENTS_DISABLED") {
			accepted[route.Method+" "+route.Path] = true
		}
	}

	for route := range accepted {
		if !documented[route] {
			t.Errorf("명세에 없는 경로: %s", route)
		}
	}
	for route := range documented {
		if !accepted[route] {
			t.Errorf("API 키로 쓸 수 없는 경로: %s", route)
		}
	}
}
