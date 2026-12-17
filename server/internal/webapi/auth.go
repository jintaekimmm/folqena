package webapi

import (
	"errors"
	"net/http"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/accounts"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/refusal"
)

// sessionView는 현재 사용자와 변경 요청에 쓸 CSRF 토큰이다.
type sessionView struct {
	User      currentUserView `json:"user"`
	CSRFToken string          `json:"csrf_token"`
}

type currentUserView struct {
	ID            uuid.UUID `json:"id"`
	Login         string    `json:"login"`
	DisplayName   string    `json:"display_name"`
	IsSystemAdmin bool      `json:"is_system_admin"`
}

// viewSession은 세션을 응답 모양으로 바꾼다.
func viewSession(session accounts.Session) sessionView {
	return sessionView{
		User: currentUserView{
			ID:            session.User.ID,
			Login:         session.User.Login,
			DisplayName:   session.User.DisplayName,
			IsSystemAdmin: session.User.IsSystemAdmin,
		},
		CSRFToken: session.CSRFToken,
	}
}

// cookieName은 세션 쿠키 이름이다. Secure 쿠키는 __Host- 접두어로 도메인과 경로를 고정한다.
func (h *Handler) cookieName() string {
	if h.options.SecureCookie {
		return "__Host-folqena_session"
	}

	return "folqena_session"
}

// setCookie는 세션 쿠키를 응답에 넣는다. maxAge가 음수면 쿠키를 지운다.
func (h *Handler) setCookie(c *gin.Context, token string, maxAge int) {
	http.SetCookie(c.Writer, &http.Cookie{
		Name:     h.cookieName(),
		Value:    token,
		Path:     "/",
		MaxAge:   maxAge,
		HttpOnly: true,
		Secure:   h.options.SecureCookie,
		SameSite: http.SameSiteLaxMode,
	})
}

// login은 로그인 ID와 비밀번호를 확인하고 세션 쿠키를 준다.
func (h *Handler) login(c *gin.Context) {
	body := httpapi.ReadBody(c, "login", "password")
	login := body.Text("login", 1, 64)
	password := body.Text("password", 1, 128)
	if !body.Accepted(c) {
		return
	}

	created, err := h.options.Accounts.Login(c.Request.Context(), login, password)
	var refused *refusal.Error
	if errors.As(err, &refused) {
		h.options.Logger.Event("LOGIN_FAILED", "request_id", httpapi.RequestID(c), "error_code", refused.Code)
	}
	if err != nil {
		h.fail(c, err)
		return
	}

	h.setCookie(c, created.Token, int(time.Until(created.ExpiresAt).Seconds()))
	h.options.Logger.Event("LOGIN_SUCCEEDED", "request_id", httpapi.RequestID(c))
	c.PureJSON(http.StatusOK, viewSession(created.Session))
}

// logout은 현재 세션과 쿠키를 지운다.
func (h *Handler) logout(c *gin.Context, session accounts.Session) {
	if err := h.options.Accounts.Logout(c.Request.Context(), session.ID); err != nil {
		h.fail(c, err)
		return
	}

	h.setCookie(c, "", -1)
	c.Status(http.StatusNoContent)
}

// currentUser는 현재 사용자와 CSRF 토큰을 돌려준다.
func (h *Handler) currentUser(c *gin.Context, session accounts.Session) {
	c.PureJSON(http.StatusOK, viewSession(session))
}

// changeProfile은 본인 표시 이름을 바꾼다. 로그인 ID와 권한은 이 경로로 바꿀 수 없다.
func (h *Handler) changeProfile(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "display_name")
	name := body.VisibleText("display_name", 100)
	if !body.Accepted(c) {
		return
	}

	changes := accounts.UserChanges{DisplayName: &name}
	updated, err := h.options.Accounts.UpdateUser(c.Request.Context(), session.User.ID, session.User.ID, changes)
	if err != nil {
		h.fail(c, err)
		return
	}

	session.User = updated
	c.PureJSON(http.StatusOK, viewSession(session))
}

// changePassword는 현재 비밀번호를 확인하고 본인 비밀번호를 바꾼다.
func (h *Handler) changePassword(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "current_password", "new_password")
	current := body.Text("current_password", 1, 128)
	replacement := body.Text("new_password", 1, 128)
	if !body.Accepted(c) {
		return
	}

	if err := h.options.Accounts.ChangePassword(c.Request.Context(), session, current, replacement); err != nil {
		h.fail(c, err)
		return
	}

	h.options.Logger.Event("PASSWORD_CHANGED", "request_id", httpapi.RequestID(c))
	c.Status(http.StatusNoContent)
}
