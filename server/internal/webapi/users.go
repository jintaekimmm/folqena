package webapi

import (
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/accounts"
	"folqena/server/internal/audit"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/httpapi"
)

const (
	maxOffset           = 1_000_000
	maxPageSize         = 100
	defaultAuditPage    = 50
	maxSearchTextLength = 100
)

// userView는 관리 화면의 계정 한 개다. 비밀번호 해시는 넣지 않는다.
type userView struct {
	ID            uuid.UUID         `json:"id"`
	Login         string            `json:"login"`
	DisplayName   string            `json:"display_name"`
	IsActive      bool              `json:"is_active"`
	IsSystemAdmin bool              `json:"is_system_admin"`
	Locked        bool              `json:"locked"`
	CreatedAt     httpapi.Timestamp `json:"created_at"`
}

// viewUser는 계정을 응답 모양으로 바꾼다.
func viewUser(user sqlcgen.User) userView {
	return userView{
		ID:            user.ID,
		Login:         user.Login,
		DisplayName:   user.DisplayName,
		IsActive:      user.IsActive,
		IsSystemAdmin: user.IsSystemAdmin,
		Locked:        user.LockedUntil != nil && user.LockedUntil.After(time.Now()),
		CreatedAt:     httpapi.Timestamp(user.CreatedAt),
	}
}

// listUsers는 모든 계정을 돌려준다.
func (h *Handler) listUsers(c *gin.Context, _ accounts.Session) {
	users, err := h.options.Accounts.Users(c.Request.Context())
	if err != nil {
		h.fail(c, err)
		return
	}

	views := make([]userView, 0, len(users))
	for _, user := range users {
		views = append(views, viewUser(user))
	}
	c.PureJSON(http.StatusOK, views)
}

// createUser는 초기 비밀번호를 정해 계정을 만든다.
func (h *Handler) createUser(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "login", "display_name", "password", "is_system_admin")
	input := accounts.NewUser{
		Login:         body.Text("login", 3, 64),
		DisplayName:   body.Text("display_name", 1, 100),
		Password:      body.Text("password", 1, 128),
		IsSystemAdmin: httpapi.WithDefault(body, "is_system_admin", false, func() bool { return body.Flag("is_system_admin") }),
	}
	if !body.Accepted(c) {
		return
	}

	user, err := h.options.Accounts.CreateUser(c.Request.Context(), &session.User.ID, input)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusCreated, viewUser(user))
}

// updateUser는 계정의 이름·활성·시스템 관리자 여부 중 보낸 항목을 바꾼다.
func (h *Handler) updateUser(c *gin.Context, session accounts.Session) {
	userID, valid := pathID(c, "user_id")
	if !valid {
		return
	}
	body := httpapi.ReadBody(c, "display_name", "is_active", "is_system_admin")
	changes := accounts.UserChanges{
		DisplayName:   httpapi.Nullable(body, "display_name", func() string { return body.Text("display_name", 1, 100) }),
		IsActive:      httpapi.Nullable(body, "is_active", func() bool { return body.Flag("is_active") }),
		IsSystemAdmin: httpapi.Nullable(body, "is_system_admin", func() bool { return body.Flag("is_system_admin") }),
	}
	if !body.Accepted(c) {
		return
	}

	user, err := h.options.Accounts.UpdateUser(c.Request.Context(), session.User.ID, userID, changes)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusOK, viewUser(user))
}

// resetPassword는 다른 사용자의 비밀번호를 다시 정하고 잠금과 세션을 푼다.
func (h *Handler) resetPassword(c *gin.Context, session accounts.Session) {
	userID, valid := pathID(c, "user_id")
	if !valid {
		return
	}
	body := httpapi.ReadBody(c, "password")
	password := body.Text("password", 1, 128)
	if !body.Accepted(c) {
		return
	}

	if err := h.options.Accounts.ResetPassword(c.Request.Context(), session.User.ID, userID, password); err != nil {
		h.fail(c, err)
		return
	}

	c.Status(http.StatusNoContent)
}

// auditView는 감사 기록 한 건이다. 지워진 사용자·프로젝트의 이름은 null이다.
type auditView struct {
	Action      string            `json:"action"`
	ActorLogin  *string           `json:"actor_login"`
	TargetLogin *string           `json:"target_login"`
	ProjectName *string           `json:"project_name"`
	Detail      json.RawMessage   `json:"detail"`
	CreatedAt   httpapi.Timestamp `json:"created_at"`
}

// auditPage는 감사 기록 한 쪽이다. Total은 거르기를 적용한 전체 수다.
type auditPage struct {
	Items  []auditView `json:"items"`
	Total  int64       `json:"total"`
	Offset int32       `json:"offset"`
	Limit  int32       `json:"limit"`
}

// listAuditEvents는 감사 기록을 새것부터 한 쪽 돌려준다. category와 q(로그인 ID·프로젝트·동작 이름)로 거른다.
func (h *Handler) listAuditEvents(c *gin.Context, _ accounts.Session) {
	offset, validOffset := queryInteger(c, "offset", 0, 0, maxOffset)
	limit, validLimit := queryInteger(c, "limit", defaultAuditPage, 1, maxPageSize)
	category, hasCategory := c.GetQuery("category")
	text, hasText := c.GetQuery("q")
	validCategory := !hasCategory || audit.IsCategory(category)
	validText := !hasText || isSearchText(text)
	if !validOffset || !validLimit || !validCategory || !validText {
		httpapi.RejectInput(c)
		return
	}

	total, events, err := audit.List(c.Request.Context(), h.options.Store, audit.Filter{
		Category: category, Text: text, Offset: offset, Limit: limit,
	})
	if err != nil {
		h.fail(c, err)
		return
	}

	page := auditPage{Items: make([]auditView, 0, len(events)), Total: total, Offset: offset, Limit: limit}
	for _, event := range events {
		page.Items = append(page.Items, auditView{
			Action:      event.Action,
			ActorLogin:  event.ActorLogin,
			TargetLogin: event.TargetLogin,
			ProjectName: event.ProjectName,
			Detail:      event.Detail,
			CreatedAt:   httpapi.Timestamp(event.CreatedAt),
		})
	}
	c.PureJSON(http.StatusOK, page)
}

// queryInteger는 쿼리의 정수를 읽는다. 없으면 fallback이고, 정수가 아니거나 범위 밖이면 false다.
func queryInteger(c *gin.Context, name string, fallback, minimum, maximum int32) (int32, bool) {
	raw, given := c.GetQuery(name)
	if !given {
		return fallback, true
	}
	value, err := strconv.ParseInt(raw, 10, 32)
	if err != nil || int32(value) < minimum || int32(value) > maximum {
		return 0, false
	}

	return int32(value), true
}

// isSearchText는 검색어가 1~100자이고 PostgreSQL에 넘길 수 있는 글자인지 확인한다.
func isSearchText(text string) bool {
	length := utf8.RuneCountInString(text)

	return utf8.ValidString(text) && !strings.ContainsRune(text, 0) && length >= 1 && length <= maxSearchTextLength
}
