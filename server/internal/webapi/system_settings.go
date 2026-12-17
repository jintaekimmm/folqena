package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/accounts"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/systemsettings"
)

// systemSettingsView는 관리 화면의 시스템 설정이다. Ranges는 구역과 항목별 허용 범위다.
type systemSettingsView struct {
	Current             systemsettings.Values                      `json:"current"`
	Defaults            systemsettings.Values                      `json:"defaults"`
	Ranges              map[string]map[string]systemsettings.Range `json:"ranges"`
	DocumentMaxAttempts int                                        `json:"document_max_attempts"`
	UpdatedAt           *httpapi.Timestamp                         `json:"updated_at"`
}

// showSystemSettings는 현재 값·기본값·허용 범위를 돌려준다.
func (h *Handler) showSystemSettings(c *gin.Context, _ accounts.Session) {
	current, updatedAt, err := h.options.SystemSettings.Current(c.Request.Context())
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusOK, systemSettingsView{
		Current:             current,
		Defaults:            systemsettings.Defaults,
		Ranges:              systemsettings.Ranges,
		DocumentMaxAttempts: systemsettings.DocumentMaxAttempts,
		UpdatedAt:           httpapi.OptionalTimestamp(updatedAt),
	})
}

// settingReader는 한 구역의 정수 항목을 그 항목의 허용 범위로 읽는 함수를 만든다.
func settingReader(body *httpapi.Body, section string) func(name string) int32 {
	return func(name string) int32 {
		allowed := systemsettings.Ranges[section][name]

		return body.Integer(name, allowed.Minimum, allowed.Maximum)
	}
}

// saveDocumentSettings는 문서 분석 설정을 바꾼다. 모든 항목이 있어야 한다.
func (h *Handler) saveDocumentSettings(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "parse_timeout_seconds", "parse_timeout_per_page_seconds", "auto_retry",
		"max_upload_bytes", "pdf_max_pages", "pptx_max_slides", "office_max_images")
	integer := settingReader(body, "documents")
	values := systemsettings.Documents{
		ParseTimeoutSeconds:        integer("parse_timeout_seconds"),
		ParseTimeoutPerPageSeconds: integer("parse_timeout_per_page_seconds"),
		AutoRetry:                  body.Flag("auto_retry"),
		MaxUploadBytes:             integer("max_upload_bytes"),
		PDFMaxPages:                integer("pdf_max_pages"),
		PPTXMaxSlides:              integer("pptx_max_slides"),
		OfficeMaxImages:            integer("office_max_images"),
	}
	if !body.Accepted(c) {
		return
	}

	h.respondSaved(c, "documents", h.options.SystemSettings.SaveDocuments(c.Request.Context(), session.User.ID, values))
}

// saveUsageSettings는 사용량 기록 보관 일수를 바꾼다.
func (h *Handler) saveUsageSettings(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "retention_days")
	integer := settingReader(body, "usage")
	values := systemsettings.Usage{RetentionDays: integer("retention_days")}
	if !body.Accepted(c) {
		return
	}

	h.respondSaved(c, "usage", h.options.SystemSettings.SaveUsage(c.Request.Context(), session.User.ID, values))
}

// saveSecuritySettings는 로그인 잠금과 로그인 유지 시간을 바꾼다. 모든 항목이 있어야 한다.
func (h *Handler) saveSecuritySettings(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "login_max_failures", "login_lock_minutes", "session_idle_hours", "session_max_days")
	integer := settingReader(body, "security")
	values := systemsettings.Security{
		LoginMaxFailures: integer("login_max_failures"),
		LoginLockMinutes: integer("login_lock_minutes"),
		SessionIdleHours: integer("session_idle_hours"),
		SessionMaxDays:   integer("session_max_days"),
	}
	if !body.Accepted(c) {
		return
	}

	h.respondSaved(c, "security", h.options.SystemSettings.SaveSecurity(c.Request.Context(), session.User.ID, values))
}

// respondSaved는 저장 결과를 확인해 바뀐 설정을 돌려준다.
func (h *Handler) respondSaved(c *gin.Context, section string, err error) {
	if err != nil {
		h.fail(c, err)
		return
	}

	h.options.Logger.Event("SYSTEM_SETTINGS_CHANGED", "request_id", httpapi.RequestID(c), "stage", section)
	h.showSystemSettings(c, accounts.Session{})
}
