package webapi

import (
	"os"
	"regexp"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
)

// proxyPattern은 nginx 설정에서 web_api_backend로 보내는 경로 조건을 읽는다.
func proxyPattern(t *testing.T) *regexp.Regexp {
	t.Helper()
	template, err := os.ReadFile("../../../docker/nginx/default.conf.template")
	if err != nil {
		t.Fatal(err)
	}
	found := regexp.MustCompile(`location ~ (\S+) \{\s+proxy_pass http://web_api_backend;`).FindSubmatch(template)
	if found == nil {
		t.Fatal("web_api_backend location not found")
	}

	return regexp.MustCompile(string(found[1]))
}

// TestProxySendsEveryRoute는 등록한 경로를 nginx가 모두 이 서버로 보내고, Python API만 처리하는 경로는 보내지
// 않는지 확인한다.
func TestProxySendsEveryRoute(t *testing.T) {
	gin.SetMode(gin.TestMode)
	router := gin.New()
	NewHandler(Options{}).Register(router)
	pattern := proxyPattern(t)

	const id = "0b0c8a52-9a5c-4c1e-8f7a-3d2b1a0f9e8d"
	parameter := regexp.MustCompile(`:\w+`)
	for _, route := range router.Routes() {
		path := parameter.ReplaceAllString(route.Path, id)
		if !pattern.MatchString(path) || !pattern.MatchString(strings.ReplaceAll(path, id, strings.ToUpper(id))) {
			t.Errorf("proxy does not send %s to this server", path)
		}
	}

	for _, path := range []string{
		"/", "/mcp", "/health", "/api/admin/models", "/api/admin/system-settings/other",
		"/api/projects/" + id + "/documents/" + id + "/other", "/api/projects/" + id + "/settings", "/api/projects/" + id + "/synonyms",
		"/api/projects/" + id + "/conversations/" + id, "/api/projects/" + id + "/answers",
		"/api/projects/" + id + "/keywords", "/api/projects/" + id + "/conversations",
	} {
		if pattern.MatchString(path) {
			t.Errorf("proxy sends %s to this server", path)
		}
	}
}
