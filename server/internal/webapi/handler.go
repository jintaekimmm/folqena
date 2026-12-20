// Package webapi는 화면과 API 키 클라이언트가 쓰는 HTTP API다.
//
// 세션 쿠키로 로그인 사용자를 확인하고, 상태를 바꾸는 요청은 X-CSRF-Token 헤더를 세션의 토큰과 비교한다.
// 문서 조회·업로드와 검색·키워드·답변은 세션 대신 프로젝트 API 키(Authorization: Bearer)도 받는다.
// 프로젝트 권한은 경로의 프로젝트와 로그인 사용자로만 정하며 본문의 ID로 권한을 주지 않는다.
package webapi

import (
	"crypto/subtle"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/accounts"
	"folqena/server/internal/agents"
	"folqena/server/internal/answermodels"
	"folqena/server/internal/answers"
	"folqena/server/internal/chat"
	"folqena/server/internal/compare"
	"folqena/server/internal/config"
	"folqena/server/internal/database"
	"folqena/server/internal/documents"
	"folqena/server/internal/gateway"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/keywords"
	"folqena/server/internal/logging"
	"folqena/server/internal/preview"
	"folqena/server/internal/projects"
	"folqena/server/internal/search"
	"folqena/server/internal/systemsettings"
)

const (
	csrfHeader     = "X-CSRF-Token"
	bearerPrefix   = "Bearer "
	maxTokenLength = 128
)

// Options는 화면 API가 쓰는 업무 서비스와 정책이다.
type Options struct {
	Store          *database.Store
	Accounts       *accounts.Service
	Projects       *projects.Service
	SystemSettings *systemsettings.Service
	Documents      *documents.Service
	Comparisons    *compare.Service
	Previews       *preview.Renderer
	// Search는 검색을 쓰지 않는 설치면 nil이다.
	Search *search.Service
	// Keywords·Answers·Chat은 검색을 쓰지 않는 설치에서도 만들지만 검색이 필요한 요청은 처리기가 먼저 거부한다.
	Keywords *keywords.Service
	Answers  *answers.Service
	Chat     *chat.Service
	Models   *answermodels.Service
	Agents   *agents.Service
	// Gateway는 답변을 쓰지 않는 설치면 nil이다.
	Gateway          *gateway.Client
	AnswerSettings   config.Answers
	HeartbeatMaxAge  time.Duration
	DocumentsEnabled bool
	SecureCookie     bool
	Logger           logging.Logger
}

// Handler는 화면 API 요청을 처리한다.
type Handler struct {
	options Options
}

// NewHandler는 처리기를 만든다.
func NewHandler(options Options) *Handler {
	return &Handler{options: options}
}

// Register는 경로와 필요한 권한을 등록한다.
func (h *Handler) Register(router gin.IRoutes) {
	viewer := projects.Requirement{Minimum: projects.Viewer}
	viewerWritable := projects.Requirement{Minimum: projects.Viewer, Writable: true}
	admin := projects.Requirement{Minimum: projects.Admin}
	adminWritable := projects.Requirement{Minimum: projects.Admin, Writable: true}
	member := projects.Requirement{Minimum: projects.Member}
	memberWritable := projects.Requirement{Minimum: projects.Member, Writable: true}

	router.POST("/api/auth/login", h.login)
	router.POST("/api/auth/logout", h.signedIn(h.logout))
	router.GET("/api/auth/me", h.signedIn(h.currentUser))
	router.PATCH("/api/auth/me", h.signedIn(h.changeProfile))
	router.POST("/api/auth/password", h.signedIn(h.changePassword))

	router.GET("/api/admin/users", h.systemAdmin(h.listUsers))
	router.POST("/api/admin/users", h.systemAdmin(h.createUser))
	router.PATCH("/api/admin/users/:user_id", h.systemAdmin(h.updateUser))
	router.POST("/api/admin/users/:user_id/password", h.systemAdmin(h.resetPassword))
	router.GET("/api/admin/audit", h.systemAdmin(h.listAuditEvents))

	router.GET("/api/admin/system-settings", h.systemAdmin(h.showSystemSettings))
	router.PUT("/api/admin/system-settings/documents", h.systemAdmin(h.saveDocumentSettings))
	router.PUT("/api/admin/system-settings/usage", h.systemAdmin(h.saveUsageSettings))
	router.PUT("/api/admin/system-settings/security", h.systemAdmin(h.saveSecuritySettings))

	router.GET("/api/admin/system-status", h.systemAdmin(h.showSystemStatus))

	router.GET("/api/admin/answer-model", h.modelAdmin(h.showAnswerModel))
	router.PUT("/api/admin/answer-model", h.modelAdmin(h.setAnswerModel))
	router.POST("/api/admin/answer-model/reset", h.modelAdmin(h.resetAnswerModel))
	router.PUT("/api/admin/answer-mode", h.modelAdmin(h.setAnswerMode))
	router.GET("/api/admin/models", h.modelAdmin(h.listCatalogModels))
	router.POST("/api/admin/models", h.modelAdmin(h.addCatalogModel))
	router.DELETE("/api/admin/models/:model_id", h.modelAdmin(h.removeCatalogModel))

	router.GET("/api/projects", h.signedIn(h.listProjects))
	router.POST("/api/projects", h.systemAdmin(h.createProject))
	router.GET("/api/projects/:project_id", h.project(viewer, h.showProject))
	router.PATCH("/api/projects/:project_id", h.project(adminWritable, h.updateProject))
	router.DELETE("/api/projects/:project_id", h.systemAdmin(h.deleteProject))
	router.POST("/api/projects/:project_id/archive", h.project(admin, h.archiveProject(true)))
	router.POST("/api/projects/:project_id/unarchive", h.project(admin, h.archiveProject(false)))
	router.PUT("/api/projects/:project_id/pin", h.project(viewer, h.pinProject(true)))
	router.DELETE("/api/projects/:project_id/pin", h.project(viewer, h.pinProject(false)))

	router.GET("/api/projects/:project_id/members", h.project(admin, h.listMembers))
	router.POST("/api/projects/:project_id/members", h.project(admin, h.addMember))
	router.PATCH("/api/projects/:project_id/members/:user_id", h.project(admin, h.changeMemberRole))
	router.DELETE("/api/projects/:project_id/members/:user_id", h.project(admin, h.removeMember))

	router.GET("/api/projects/:project_id/api-keys", h.project(admin, h.listAPIKeys))
	router.POST("/api/projects/:project_id/api-keys", h.project(adminWritable, h.createAPIKey))
	router.DELETE("/api/projects/:project_id/api-keys/:key_id", h.project(admin, h.revokeAPIKey))

	router.GET("/api/projects/:project_id/documents", h.projectOrKey(viewer, h.listDocuments))
	router.POST("/api/projects/:project_id/documents", h.projectOrKey(memberWritable, h.uploadDocument))
	router.POST("/api/projects/:project_id/documents/archive", h.projectOrKey(memberWritable, h.uploadArchive))
	router.GET("/api/projects/:project_id/documents/:document_id", h.projectOrKey(viewer, h.showDocument))
	router.DELETE("/api/projects/:project_id/documents/:document_id", h.project(adminWritable, h.deleteDocument))
	router.POST("/api/projects/:project_id/documents/:document_id/restore", h.project(adminWritable, h.restoreDocument))
	router.POST("/api/projects/:project_id/documents/:document_id/reprocess", h.project(memberWritable, h.reprocessDocument))
	router.GET("/api/projects/:project_id/documents/:document_id/chunks", h.project(admin, h.listDocumentChunks))
	router.POST("/api/projects/:project_id/search/inspection", h.project(admin, h.inspectSearch))
	router.PUT("/api/projects/:project_id/documents/:document_id/tags", h.projectOrKey(memberWritable, h.saveDocumentTags))
	router.GET("/api/projects/:project_id/tags", h.projectOrKey(viewer, h.listTags))
	router.GET("/api/projects/:project_id/documents/:document_id/original", h.projectOrKey(viewer, h.downloadOriginal))
	router.GET("/api/projects/:project_id/documents/:document_id/result", h.projectOrKey(viewer, h.downloadResult))
	router.GET("/api/projects/:project_id/documents/:document_id/pages/:page_no/preview", h.project(viewer, h.previewPage))
	router.GET("/api/projects/:project_id/comparison", h.projectOrKey(viewer, h.compareDocuments))
	router.GET("/api/projects/:project_id/jobs/:job_id", h.projectOrKey(viewer, h.showJob))
	router.POST("/api/projects/:project_id/jobs/:job_id/cancel", h.project(member, h.cancelJob))

	router.POST("/api/projects/:project_id/search", h.projectOrKey(viewer, h.searchDocuments))
	router.POST("/api/projects/:project_id/keywords", h.projectOrKey(viewer, h.findKeywords))
	router.POST("/api/projects/:project_id/keywords/suggestions", h.projectOrKey(viewer, h.suggestKeywords))
	router.GET("/api/projects/:project_id/answer-status", h.projectOrKey(viewer, h.showAnswerStatus))
	router.POST("/api/projects/:project_id/answers", h.projectOrKey(viewerWritable, h.answerQuestion))

	router.GET("/api/projects/:project_id/conversations", h.project(viewer, h.listConversations))
	router.POST("/api/projects/:project_id/conversations", h.project(viewerWritable, h.createConversation))
	router.GET("/api/projects/:project_id/conversations/:conversation_id", h.project(viewer, h.showConversation))
	router.DELETE("/api/projects/:project_id/conversations/:conversation_id", h.project(viewer, h.deleteConversation))
	router.POST("/api/projects/:project_id/conversations/:conversation_id/messages", h.project(viewerWritable, h.sendMessage))
	router.POST("/api/projects/:project_id/conversations/:conversation_id/messages/stream", h.project(viewerWritable, h.streamMessage))
	router.PUT("/api/projects/:project_id/conversations/:conversation_id/messages/:message_id/rating", h.project(viewerWritable, h.rateMessage))
	router.DELETE("/api/projects/:project_id/conversations/:conversation_id/messages/:message_id/rating", h.project(viewerWritable, h.removeRating))
	router.GET("/api/projects/:project_id/rated-answers", h.project(admin, h.listRatedAnswers))
	router.POST("/api/projects/:project_id/conversations/:conversation_id/messages/stop", h.project(viewer, h.stopMessage))

	router.GET("/api/projects/:project_id/settings", h.project(viewer, h.showProjectSettings))
	router.PUT("/api/projects/:project_id/settings", h.project(adminWritable, h.saveProjectSettings))
	router.GET("/api/projects/:project_id/agents", h.project(viewer, h.listAgents))
	router.POST("/api/projects/:project_id/agents", h.project(adminWritable, h.createAgent))
	router.PUT("/api/projects/:project_id/agents/:agent_id", h.project(adminWritable, h.updateAgent))
	router.DELETE("/api/projects/:project_id/agents/:agent_id", h.project(adminWritable, h.deleteAgent))
	router.GET("/api/projects/:project_id/synonyms", h.project(viewer, h.showSynonyms))
	router.PUT("/api/projects/:project_id/synonyms", h.project(adminWritable, h.saveSynonyms))
	router.GET("/api/projects/:project_id/usage", h.project(admin, h.showUsage))
}

// sessionHandler는 로그인한 사용자의 요청을 처리한다.
type sessionHandler func(c *gin.Context, session accounts.Session)

// projectHandler는 프로젝트 권한을 확인한 요청을 처리한다.
type projectHandler func(c *gin.Context, access projects.Access)

// signedIn은 세션 쿠키와 CSRF 토큰을 확인한 뒤 run을 실행한다.
func (h *Handler) signedIn(run sessionHandler) gin.HandlerFunc {
	return func(c *gin.Context) {
		token, err := c.Request.Cookie(h.cookieName())
		if err != nil || token.Value == "" || utf8.RuneCountInString(token.Value) > maxTokenLength {
			httpapi.Refuse(c, http.StatusUnauthorized, "AUTHENTICATION_REQUIRED")
			return
		}

		session, err := h.options.Accounts.FindSession(c.Request.Context(), token.Value)
		if accounts.IsSignedOut(err) {
			httpapi.Refuse(c, http.StatusUnauthorized, "AUTHENTICATION_REQUIRED")
			return
		}
		if err != nil {
			h.fail(c, err)
			return
		}

		if changesState(c.Request.Method) && !sameToken(c.GetHeader(csrfHeader), session.CSRFToken) {
			httpapi.Refuse(c, http.StatusForbidden, "CSRF_TOKEN_INVALID")
			return
		}

		run(c, session)
	}
}

// changesState는 상태를 바꾸는 메서드인지 확인한다.
func changesState(method string) bool {
	return method != http.MethodGet && method != http.MethodHead && method != http.MethodOptions
}

// sameToken은 두 토큰을 상수 시간으로 비교한다.
func sameToken(sent, expected string) bool {
	return subtle.ConstantTimeCompare([]byte(sent), []byte(expected)) == 1
}

// systemAdmin은 시스템 관리자만 허용한다.
func (h *Handler) systemAdmin(run sessionHandler) gin.HandlerFunc {
	return h.signedIn(func(c *gin.Context, session accounts.Session) {
		if !session.User.IsSystemAdmin {
			httpapi.Refuse(c, http.StatusForbidden, "ADMIN_REQUIRED")
			return
		}

		run(c, session)
	})
}

// project는 경로의 프로젝트에서 사용자의 역할이 조건에 맞는지 확인한 뒤 run을 실행한다.
func (h *Handler) project(required projects.Requirement, run projectHandler) gin.HandlerFunc {
	return h.signedIn(func(c *gin.Context, session accounts.Session) {
		projectID, valid := pathID(c, "project_id")
		if !valid {
			return
		}
		if !h.options.DocumentsEnabled {
			httpapi.Refuse(c, http.StatusNotFound, "DOCUMENTS_DISABLED")
			return
		}

		access, err := h.options.Projects.CheckAccess(c.Request.Context(), session.User, projectID, required)
		if err != nil {
			h.fail(c, err)
			return
		}

		run(c, access)
	})
}

// projectOrKey는 Bearer API 키가 있으면 키로만, 없으면 로그인 세션으로 프로젝트 권한을 확인한다.
// 키 요청은 브라우저가 자동으로 보내는 쿠키를 쓰지 않으므로 CSRF 토큰을 확인하지 않는다.
func (h *Handler) projectOrKey(required projects.Requirement, run projectHandler) gin.HandlerFunc {
	bySession := h.project(required, run)

	return func(c *gin.Context) {
		rawKey, isBearer := strings.CutPrefix(c.GetHeader("Authorization"), bearerPrefix)
		if !isBearer {
			bySession(c)
			return
		}
		if !h.options.DocumentsEnabled {
			httpapi.Refuse(c, http.StatusNotFound, "DOCUMENTS_DISABLED")
			return
		}
		projectID, valid := pathID(c, "project_id")
		if !valid {
			return
		}

		access, err := h.options.Projects.CheckKeyAccess(c.Request.Context(), strings.TrimSpace(rawKey), projectID, required)
		if err != nil {
			h.fail(c, err)
			return
		}

		run(c, access)
	}
}

// pathID는 경로의 UUID를 읽는다. 형식이 틀리면 422로 답하고 false를 돌려준다.
func pathID(c *gin.Context, name string) (uuid.UUID, bool) {
	id, err := uuid.Parse(c.Param(name))
	if err != nil {
		httpapi.RejectInput(c)
		return uuid.UUID{}, false
	}

	return id, true
}

// fail은 오류를 기록하고 맞는 오류 응답을 쓴다.
func (h *Handler) fail(c *gin.Context, err error) {
	httpapi.Fail(c, h.options.Logger, err)
}
