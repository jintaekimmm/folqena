package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/accounts"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

// projectView는 프로젝트와 요청한 사용자의 역할이다. ArchivedAt이 있으면 열람만 된다.
type projectView struct {
	ID            uuid.UUID          `json:"id"`
	Name          string             `json:"name"`
	Description   string             `json:"description"`
	Icon          string             `json:"icon"`
	Color         string             `json:"color"`
	Role          projects.Role      `json:"role"`
	Pinned        bool               `json:"pinned"`
	DocumentCount int64              `json:"document_count"`
	MemberCount   int64              `json:"member_count"`
	CreatedAt     httpapi.Timestamp  `json:"created_at"`
	UpdatedAt     httpapi.Timestamp  `json:"updated_at"`
	ArchivedAt    *httpapi.Timestamp `json:"archived_at"`
}

// viewProject는 프로젝트 요약을 응답 모양으로 바꾼다.
func viewProject(summary projects.Summary) projectView {
	project := summary.Project

	return projectView{
		ID:            project.ID,
		Name:          project.Name,
		Description:   project.Description,
		Icon:          project.Icon,
		Color:         project.Color,
		Role:          summary.Role,
		Pinned:        summary.Pinned,
		DocumentCount: summary.DocumentCount,
		MemberCount:   summary.MemberCount,
		CreatedAt:     httpapi.Timestamp(project.CreatedAt),
		UpdatedAt:     httpapi.Timestamp(project.UpdatedAt),
		ArchivedAt:    httpapi.OptionalTimestamp(project.ArchivedAt),
	}
}

// respondProject는 지금 저장된 프로젝트를 읽어 응답한다.
func (h *Handler) respondProject(c *gin.Context, status int, access projects.Access) {
	summary, err := h.options.Projects.Summary(c.Request.Context(), access)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(status, viewProject(summary))
}

// listProjects는 사용자가 볼 수 있는 프로젝트를 돌려준다.
func (h *Handler) listProjects(c *gin.Context, session accounts.Session) {
	summaries, err := h.options.Projects.List(c.Request.Context(), session.User)
	if err != nil {
		h.fail(c, err)
		return
	}

	views := make([]projectView, 0, len(summaries))
	for _, summary := range summaries {
		views = append(views, viewProject(summary))
	}
	c.PureJSON(http.StatusOK, views)
}

// createProject는 프로젝트를 만든다. 설명·아이콘·색을 빼면 기본값을 쓴다.
func (h *Handler) createProject(c *gin.Context, session accounts.Session) {
	body := httpapi.ReadBody(c, "name", "description", "icon", "color")
	appearance := projects.Appearance{
		Name:        body.VisibleText("name", 100),
		Description: httpapi.WithDefault(body, "description", "", func() string { return body.Text("description", 0, 300) }),
		Icon:        httpapi.WithDefault(body, "icon", projects.DefaultIcon, func() string { return body.Choice("icon", projects.Icons...) }),
		Color:       httpapi.WithDefault(body, "color", projects.DefaultColor, func() string { return body.Choice("color", projects.Colors...) }),
	}
	if !body.Accepted(c) {
		return
	}

	access, err := h.options.Projects.Create(c.Request.Context(), session.User.ID, appearance)
	if err != nil {
		h.fail(c, err)
		return
	}

	h.respondProject(c, http.StatusCreated, access)
}

// showProject는 프로젝트와 내 역할을 돌려준다.
func (h *Handler) showProject(c *gin.Context, access projects.Access) {
	h.respondProject(c, http.StatusOK, access)
}

// updateProject는 이름·설명·아이콘·색 중 보낸 항목을 바꾼다.
func (h *Handler) updateProject(c *gin.Context, access projects.Access) {
	body := httpapi.ReadBody(c, "name", "description", "icon", "color")
	changes := projects.Changes{
		Name:        httpapi.Nullable(body, "name", func() string { return body.VisibleText("name", 100) }),
		Description: httpapi.Nullable(body, "description", func() string { return body.Text("description", 0, 300) }),
		Icon:        httpapi.Nullable(body, "icon", func() string { return body.Choice("icon", projects.Icons...) }),
		Color:       httpapi.Nullable(body, "color", func() string { return body.Choice("color", projects.Colors...) }),
	}
	if !body.Accepted(c) {
		return
	}

	if err := h.options.Projects.Update(c.Request.Context(), access, changes); err != nil {
		h.fail(c, err)
		return
	}

	h.respondProject(c, http.StatusOK, access)
}

// deleteProject는 다시 입력한 이름이 맞으면 프로젝트를 되돌릴 수 없게 삭제한다.
func (h *Handler) deleteProject(c *gin.Context, session accounts.Session) {
	projectID, valid := pathID(c, "project_id")
	if !valid {
		return
	}
	body := httpapi.ReadBody(c, "confirm_name")
	confirmName := body.Text("confirm_name", 1, 100)
	if !body.Accepted(c) {
		return
	}

	if err := h.options.Projects.Delete(c.Request.Context(), session.User.ID, projectID, confirmName); err != nil {
		h.fail(c, err)
		return
	}

	c.Status(http.StatusNoContent)
}

// archiveProject는 프로젝트를 보관하거나 보관을 푸는 처리기를 만든다.
func (h *Handler) archiveProject(archived bool) projectHandler {
	return func(c *gin.Context, access projects.Access) {
		if err := h.options.Projects.SetArchived(c.Request.Context(), access, archived); err != nil {
			h.fail(c, err)
			return
		}

		h.respondProject(c, http.StatusOK, access)
	}
}

// pinProject는 프로젝트를 내 즐겨찾기에 고정하거나 빼는 처리기를 만든다.
func (h *Handler) pinProject(pinned bool) projectHandler {
	return func(c *gin.Context, access projects.Access) {
		if err := h.options.Projects.SetPinned(c.Request.Context(), access, pinned); err != nil {
			h.fail(c, err)
			return
		}

		c.Status(http.StatusNoContent)
	}
}

// listMembers는 구성원을 돌려준다.
func (h *Handler) listMembers(c *gin.Context, access projects.Access) {
	members, err := h.options.Projects.Members(c.Request.Context(), access.ProjectID)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusOK, members)
}

// readRole은 본문의 역할을 읽는다.
func readRole(body *httpapi.Body) projects.Role {
	return projects.Role(body.Choice("role", string(projects.Admin), string(projects.Member), string(projects.Viewer)))
}

// addMember는 로그인 ID로 찾은 사용자를 구성원으로 더한다.
func (h *Handler) addMember(c *gin.Context, access projects.Access) {
	body := httpapi.ReadBody(c, "login", "role")
	login := body.Text("login", 3, 64)
	role := readRole(body)
	if !body.Accepted(c) {
		return
	}

	member, err := h.options.Projects.AddMember(c.Request.Context(), access, login, role)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusCreated, member)
}

// changeMemberRole은 구성원의 역할을 바꾼다.
func (h *Handler) changeMemberRole(c *gin.Context, access projects.Access) {
	userID, valid := pathID(c, "user_id")
	if !valid {
		return
	}
	body := httpapi.ReadBody(c, "role")
	role := readRole(body)
	if !body.Accepted(c) {
		return
	}

	member, err := h.options.Projects.ChangeMemberRole(c.Request.Context(), access, userID, role)
	if err != nil {
		h.fail(c, err)
		return
	}

	c.PureJSON(http.StatusOK, member)
}

// removeMember는 구성원을 뺀다.
func (h *Handler) removeMember(c *gin.Context, access projects.Access) {
	userID, valid := pathID(c, "user_id")
	if !valid {
		return
	}

	if err := h.options.Projects.RemoveMember(c.Request.Context(), access, userID); err != nil {
		h.fail(c, err)
		return
	}

	c.Status(http.StatusNoContent)
}
