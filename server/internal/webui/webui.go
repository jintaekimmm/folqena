// Package webui는 빌드한 관리·채팅 화면(React)의 정적 파일을 보낸다.
package webui

import (
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/httpapi"
)

const (
	// 빌드 파일은 내용이 바뀌면 이름도 바뀌므로 오래 보관하게 한다.
	assetCache = "public, max-age=31536000, immutable"
	pageCache  = "no-store"
)

var (
	assetName  = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)
	assetTypes = map[string]string{
		".js":    "text/javascript; charset=utf-8",
		".css":   "text/css; charset=utf-8",
		".svg":   "image/svg+xml",
		".png":   "image/png",
		".woff2": "font/woff2",
	}
	// reservedSegments로 시작하는 없는 경로는 화면 대신 404로 답한다. 운영에 두지 않는 API 문서 경로도 포함한다.
	reservedSegments = []string{"api", "assets", "health", "docs", "redoc", "openapi.json"}
)

// Register는 빌드 파일 경로를 등록하고, 다른 경로에 없는 GET 요청은 화면 진입 문서로 답하게 한다.
// root는 index.html과 assets/가 있는 폴더다.
func Register(router *gin.Engine, root string) {
	router.GET("/assets/:name", func(c *gin.Context) {
		name := c.Param("name")
		contentType, known := assetTypes[filepath.Ext(name)]
		if !known || !assetName.MatchString(name) || !sendFile(c, filepath.Join(root, "assets", name), contentType, assetCache) {
			httpapi.Refuse(c, http.StatusNotFound, "NOT_FOUND")
		}
	})
	router.NoRoute(func(c *gin.Context) {
		segment, _, _ := strings.Cut(strings.TrimPrefix(c.Request.URL.Path, "/"), "/")
		if c.Request.Method != http.MethodGet || slices.Contains(reservedSegments, segment) {
			httpapi.Refuse(c, http.StatusNotFound, "NOT_FOUND")
			return
		}
		if !sendFile(c, filepath.Join(root, "index.html"), "text/html; charset=utf-8", pageCache) {
			httpapi.Refuse(c, http.StatusServiceUnavailable, "WEB_NOT_BUILT")
		}
	})
}

// sendFile은 일반 파일 하나를 보낸다. 파일을 열 수 없으면 아무것도 쓰지 않고 false를 돌려준다.
func sendFile(c *gin.Context, path, contentType, cache string) bool {
	file, err := os.Open(path)
	if err != nil {
		return false
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return false
	}

	// 등록하지 않은 경로는 gin이 404로 시작하므로 상태를 되돌린다.
	c.Status(http.StatusOK)
	c.Header("Content-Type", contentType)
	c.Header("Cache-Control", cache)
	http.ServeContent(c.Writer, c.Request, "", info.ModTime(), file)

	return true
}
