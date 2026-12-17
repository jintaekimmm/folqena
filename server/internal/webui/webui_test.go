package webui

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/gin-gonic/gin"
)

// TestRegister는 화면 경로·빌드 파일·예약 경로의 상태와 캐시 정책을 확인한다.
func TestRegister(t *testing.T) {
	gin.SetMode(gin.TestMode)
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, "assets"), 0o755); err != nil {
		t.Fatal(err)
	}
	for name, content := range map[string]string{
		"index.html": "<main>", "assets/app-1.js": "run()", "assets/notes.txt": "private", "secret.js": "private",
	} {
		if err := os.WriteFile(filepath.Join(root, name), []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	router := gin.New()
	Register(router, root)

	for _, test := range []struct {
		method, path string
		status       int
		body, cache  string
	}{
		{"GET", "/", 200, "<main>", pageCache},
		{"GET", "/projects/1/chat", 200, "<main>", pageCache},
		{"GET", "/index.html", 200, "<main>", pageCache},
		{"GET", "/assets/app-1.js", 200, "run()", assetCache},
		{"GET", "/assets/missing.js", 404, "", ""},
		{"GET", "/assets/notes.txt", 404, "", ""},
		{"GET", "/assets/..%2Fsecret.js", 404, "", ""},
		{"GET", "/assets", 404, "", ""},
		{"GET", "/api/unknown", 404, "", ""},
		{"GET", "/health/ready", 404, "", ""},
		{"GET", "/docs", 404, "", ""},
		{"GET", "/openapi.json", 404, "", ""},
		{"POST", "/projects", 404, "", ""},
	} {
		response := httptest.NewRecorder()
		router.ServeHTTP(response, httptest.NewRequest(test.method, test.path, nil))
		if response.Code != test.status {
			t.Errorf("%s %s: status %d, want %d", test.method, test.path, response.Code, test.status)
		}
		if test.status == http.StatusOK && (response.Body.String() != test.body || response.Header().Get("Cache-Control") != test.cache) {
			t.Errorf("%s %s: body %q, cache %q", test.method, test.path, response.Body.String(), response.Header().Get("Cache-Control"))
		}
	}
}

// TestMissingBuild는 화면을 빌드하지 않았으면 503으로 알리는지 확인한다.
func TestMissingBuild(t *testing.T) {
	gin.SetMode(gin.TestMode)
	router := gin.New()
	Register(router, t.TempDir())
	response := httptest.NewRecorder()
	router.ServeHTTP(response, httptest.NewRequest("GET", "/", nil))
	if response.Code != http.StatusServiceUnavailable {
		t.Errorf("status %d, want 503", response.Code)
	}
}
