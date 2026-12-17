// Package mcp는 외부 AI 도구가 프로젝트 문서를 읽기 전용으로 검색·조회하는 MCP 서버(POST /mcp)다.
//
// Streamable HTTP의 JSON 응답 방식만 제공하고 세션 상태를 두지 않는다. 프로젝트 API 키로만 인증하며 키가
// 속한 프로젝트 안에서만 동작한다. 요청 형식 오류는 HTTP 200의 JSON-RPC 고정 오류로, 도구 실패는 결과의
// isError와 고정 코드로 알린다. 질의·문서 본문은 응답 오류와 로그에 넣지 않는다.
//
// 공식 Go SDK는 요청 형식 오류를 HTTP 400으로 답하고 검증 오류에 입력 내용을 넣어, 기존 클라이언트와의
// 계약(tests/integration/test_mcp_http.py)을 지키려고 쓰지 않는다.
package mcp

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/database"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/logging"
	"folqena/server/internal/search"
	"folqena/server/internal/storage"
)

const (
	maxBodyBytes  = 64 << 10
	bearerPrefix  = "Bearer "
	keyPrefix     = "fq_"
	maxKeyLength  = 128
	jsonMediaType = "application/json"
)

// Options는 MCP 서버가 쓰는 연결과 정책이다. 검색이 꺼져 있으면 Search는 nil이다.
type Options struct {
	Store            *database.Store
	Storage          *storage.Client
	Search           *search.Service
	AllowedHosts     []string
	DocumentsEnabled bool
	Version          string
	Logger           logging.Logger
}

// Handler는 MCP 요청을 처리한다.
type Handler struct {
	options Options
	tools   tools
}

// NewHandler는 처리기를 만든다.
func NewHandler(options Options) *Handler {
	return &Handler{
		options: options,
		tools:   tools{store: options.Store, storage: options.Storage, search: options.Search},
	}
}

// Register는 /mcp 경로를 등록한다. 서버가 먼저 보내는 SSE 흐름은 제공하지 않으므로 GET은 405다.
func (h *Handler) Register(router gin.IRoutes) {
	router.POST("/mcp", h.handle)
	router.GET("/mcp", func(c *gin.Context) {
		c.Header("Allow", http.MethodPost)
		c.Status(http.StatusMethodNotAllowed)
	})
}

// handle은 인증·Origin·본문 크기를 확인한 뒤 JSON-RPC 메시지 하나를 처리한다.
func (h *Handler) handle(c *gin.Context) {
	from, allowed := h.authenticate(c)
	if !allowed {
		return
	}
	if h.options.Search == nil {
		httpapi.Refuse(c, http.StatusNotFound, "SEARCH_DISABLED")
		return
	}
	if !originAllowed(c.Request.Header.Values("Origin"), h.options.AllowedHosts) {
		httpapi.Refuse(c, http.StatusForbidden, "ORIGIN_NOT_ALLOWED")
		return
	}

	body, err := io.ReadAll(io.LimitReader(c.Request.Body, maxBodyBytes+1))
	if err != nil {
		c.Status(http.StatusBadRequest)
		return
	}
	if len(body) > maxBodyBytes {
		httpapi.Refuse(c, http.StatusRequestEntityTooLarge, "MCP_BODY_TOO_LARGE")
		return
	}

	received, err := parseMessage(body)
	switch {
	case errors.Is(err, errNotJSON):
		h.respondError(c, nil, parseError, "Parse error")
	case err != nil:
		h.respondError(c, nil, invalidRequest, "Invalid request")
	case received.id == nil:
		c.Status(http.StatusAccepted)
	default:
		h.dispatch(c, received, from)
	}
}

// authenticate는 Bearer 프로젝트 API 키를 확인한다. 거부했으면 응답을 쓰고 false를 돌려준다.
func (h *Handler) authenticate(c *gin.Context) (caller, bool) {
	if !h.options.DocumentsEnabled {
		httpapi.Refuse(c, http.StatusNotFound, "DOCUMENTS_DISABLED")
		return caller{}, false
	}

	key, isBearer := strings.CutPrefix(c.GetHeader("Authorization"), bearerPrefix)
	if !isBearer {
		refuseKey(c, "API_KEY_REQUIRED")
		return caller{}, false
	}

	key = strings.TrimSpace(key)
	if !strings.HasPrefix(key, keyPrefix) || utf8.RuneCountInString(key) > maxKeyLength {
		refuseKey(c, "API_KEY_INVALID")
		return caller{}, false
	}

	hash := sha256.Sum256([]byte(key))
	found, err := h.options.Store.UsableAPIKey(c.Request.Context(), hex.EncodeToString(hash[:]))
	if errors.Is(err, database.ErrNotFound) {
		refuseKey(c, "API_KEY_INVALID")
		return caller{}, false
	}
	if err != nil {
		h.fail(c, err)
		return caller{}, false
	}

	return caller{requestID: httpapi.RequestID(c), projectID: found.ProjectID, userID: found.CreatedBy}, true
}

// refuseKey는 인증 방식을 알리는 401 응답을 쓴다.
func refuseKey(c *gin.Context, code string) {
	c.Header("WWW-Authenticate", "Bearer")
	httpapi.Refuse(c, http.StatusUnauthorized, code)
}

// originAllowed는 Origin 헤더가 없거나 그 호스트가 허용 호스트인지 확인한다(브라우저 경유 DNS rebinding 방지).
func originAllowed(origins, allowedHosts []string) bool {
	if len(origins) == 0 || slices.Contains(allowedHosts, "*") {
		return true
	}

	origin, err := url.Parse(origins[0])
	if err != nil {
		return false
	}

	return slices.Contains(allowedHosts, strings.ToLower(origin.Hostname()))
}

// dispatch는 메서드에 맞는 응답을 쓴다.
func (h *Handler) dispatch(c *gin.Context, received message, from caller) {
	switch received.method {
	case "initialize":
		h.respond(c, received.id, h.initializeResult(received.params))
	case "ping":
		h.respond(c, received.id, object{})
	case "tools/list":
		h.respond(c, received.id, object{"tools": toolDefinitions})
	case "tools/call":
		h.callTool(c, received, from)
	default:
		h.respondError(c, received.id, methodNotFound, "Method not found")
	}
}

// initializeResult는 프로토콜 버전을 정하고 서버 정보를 만든다.
func (h *Handler) initializeResult(params map[string]json.RawMessage) object {
	var requested string
	// 문자열이 아니면 빈 값으로 두어 최신 버전으로 답한다.
	_ = json.Unmarshal(params["protocolVersion"], &requested)
	version := supportedProtocols[0]
	if slices.Contains(supportedProtocols, requested) {
		version = requested
	}

	return object{
		"protocolVersion": version,
		"capabilities":    object{"tools": object{"listChanged": false}},
		"serverInfo":      object{"name": serverName, "version": h.options.Version},
		"instructions":    instructions,
	}
}

// callTool은 도구를 실행하고 글자 결과와 구조화 결과를 함께 돌려준다.
func (h *Handler) callTool(c *gin.Context, received message, from caller) {
	name, arguments, valid := parseToolCall(received.params)
	if !valid {
		h.respondError(c, received.id, invalidParams, "Invalid params")
		return
	}
	if !isKnownTool(name) {
		h.respondError(c, received.id, invalidParams, "Unknown tool")
		return
	}

	content, err := h.tools.call(c.Request.Context(), name, arguments, from)
	if errors.Is(err, errInvalidArguments) {
		h.respondError(c, received.id, invalidParams, "Invalid arguments")
		return
	}

	var failure toolError
	isError := errors.As(err, &failure)
	if isError {
		content = object{"error": failure.code}
	} else if err != nil {
		h.fail(c, err)
		return
	}

	text, err := encode(content)
	if err != nil {
		h.fail(c, err)
		return
	}

	succeeded := 1
	if isError {
		succeeded = 0
	}
	h.options.Logger.Event("MCP_TOOL_CALLED", "request_id", from.requestID, "stage", name, "total", succeeded)
	h.respond(c, received.id, object{
		"content":           []object{{"type": "text", "text": string(text)}},
		"structuredContent": json.RawMessage(text),
		"isError":           isError,
	})
}

// respond는 JSON-RPC 성공 응답을 쓴다.
func (h *Handler) respond(c *gin.Context, id json.RawMessage, result object) {
	h.write(c, rpcResponse{Version: "2.0", ID: id, Result: result})
}

// respondError는 HTTP 200으로 JSON-RPC 오류 응답을 쓴다. id를 모르면 null이다.
func (h *Handler) respondError(c *gin.Context, id json.RawMessage, code int, text string) {
	h.write(c, rpcResponse{Version: "2.0", ID: id, Error: &rpcError{Code: code, Message: text}})
}

// write는 JSON-RPC 응답을 인코딩해 쓴다.
func (h *Handler) write(c *gin.Context, response rpcResponse) {
	body, err := encode(response)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.Data(http.StatusOK, jsonMediaType, body)
}

// fail은 예상하지 못한 실패를 기록하고 원인을 숨긴 5xx 응답을 쓴다. DB 실패는 503이다.
func (h *Handler) fail(c *gin.Context, err error) {
	status, code, event := http.StatusInternalServerError, "INTERNAL_ERROR", "MCP_REQUEST_FAILED"
	if errors.Is(err, database.ErrUnavailable) {
		status, code, event = http.StatusServiceUnavailable, "DATABASE_UNAVAILABLE", "API_DATABASE_UNAVAILABLE"
	}

	h.options.Logger.Failure(event, err,
		"request_id", httpapi.RequestID(c), "http_status", status, "error_code", code)
	c.JSON(status, gin.H{"error": gin.H{"code": code}})
}
