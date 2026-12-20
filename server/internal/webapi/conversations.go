package webapi

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"folqena/server/internal/answers"
	"folqena/server/internal/chat"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

const (
	defaultConversationPage = 30
	// stopWait는 멈춤 요청 하나가 정리를 기다리는 시간이다. nginx의 기본 응답 대기(15초)보다 짧아야 한다.
	stopWait = 10 * time.Second
	// eventWriteTimeout은 이벤트 하나를 브라우저로 보내는 최대 시간이다.
	eventWriteTimeout = 10 * time.Second
)

// conversationView는 대화 목록의 한 항목이다.
type conversationView struct {
	ID        uuid.UUID         `json:"id"`
	Title     string            `json:"title"`
	CreatedAt httpapi.Timestamp `json:"created_at"`
	UpdatedAt httpapi.Timestamp `json:"updated_at"`
}

// messageView는 질문과 답변 하나다. search_question은 이어 묻기로 다시 쓴 검색용 질문이다.
type messageView struct {
	ID             uuid.UUID            `json:"id"`
	Position       int32                `json:"position"`
	Question       string               `json:"question"`
	SearchQuestion *string              `json:"search_question"`
	Answer         string               `json:"answer"`
	Status         string               `json:"status"`
	Mode           string               `json:"mode"`
	Citations      []answers.SourceView `json:"citations"`
	SourceCount    int32                `json:"source_count"`
	Searches       []string             `json:"searches"`
	ExpandedTerms  []string             `json:"expanded_terms"`
	CreatedAt      httpapi.Timestamp    `json:"created_at"`
	// Scope가 null이면 프로젝트 전체에서 찾은 질문이다.
	Scope *chat.ScopeView `json:"scope"`
	// Rating이 null이면 평가하지 않은 답변이다.
	Rating *ratingView `json:"rating"`
	// Agent가 null이면 에이전트 없이 답한 질문이다.
	Agent *messageAgentView `json:"agent"`
}

// messageAgentView는 답한 에이전트다. 에이전트를 지웠으면 ID가 null이다.
type messageAgentView struct {
	ID   *uuid.UUID `json:"id"`
	Name string     `json:"name"`
}

// viewConversation은 대화를 응답 모양으로 바꾼다.
func viewConversation(row sqlcgen.Conversation) conversationView {
	return conversationView{
		ID: row.ID, Title: row.Title, CreatedAt: httpapi.Timestamp(row.CreatedAt), UpdatedAt: httpapi.Timestamp(row.UpdatedAt),
	}
}

// viewMessage는 저장한 메시지를 응답 모양으로 바꾼다.
func viewMessage(row sqlcgen.ConversationMessage) (messageView, error) {
	view := messageView{
		ID: row.ID, Position: row.Position, Question: row.Question, SearchQuestion: row.SearchQuestion, Answer: row.Answer,
		Status: row.Status, Mode: row.Mode, SourceCount: row.SourceCount, CreatedAt: httpapi.Timestamp(row.CreatedAt),
	}
	if err := json.Unmarshal(row.Citations, &view.Citations); err != nil {
		return view, err
	}
	if err := json.Unmarshal(row.Searches, &view.Searches); err != nil {
		return view, err
	}
	// 예전에 저장한 메시지에는 덧붙인 검색어가 없다.
	if row.ExpandedTerms != nil {
		if err := json.Unmarshal(row.ExpandedTerms, &view.ExpandedTerms); err != nil {
			return view, err
		}
	}
	if row.Scope != nil {
		if err := json.Unmarshal(row.Scope, &view.Scope); err != nil {
			return view, err
		}
	}
	if row.Rating != nil && row.RatedAt != nil {
		view.Rating = &ratingView{Value: *row.Rating, Reason: row.RatingReason, Comment: row.RatingComment, RatedAt: httpapi.Timestamp(*row.RatedAt)}
	}
	if row.AgentName != nil {
		view.Agent = &messageAgentView{ID: row.AgentID, Name: *row.AgentName}
	}
	answers.FillEmpty(view.Citations)
	view.Citations, view.Searches, view.ExpandedTerms = orEmpty(view.Citations), orEmpty(view.Searches), orEmpty(view.ExpandedTerms)

	return view, nil
}

// ownerOf는 대화를 볼 수 있는 프로젝트와 사용자를 정한다.
func ownerOf(access projects.Access) chat.Owner {
	return chat.Owner{ProjectID: access.ProjectID, UserID: access.UserID}
}

// listConversations는 내 대화를 최근 순으로 한 쪽 돌려준다.
func (h *Handler) listConversations(c *gin.Context, access projects.Access) {
	offset, validOffset := queryInteger(c, "offset", 0, 0, maxOffset)
	limit, validLimit := queryInteger(c, "limit", defaultConversationPage, 1, maxPageSize)
	if !validOffset || !validLimit {
		httpapi.RejectInput(c)
		return
	}

	rows, total, err := h.options.Chat.List(c.Request.Context(), ownerOf(access), offset, limit)
	if err != nil {
		h.fail(c, err)
		return
	}
	items := make([]conversationView, 0, len(rows))
	for _, row := range rows {
		items = append(items, viewConversation(row))
	}
	c.PureJSON(http.StatusOK, gin.H{"items": items, "total": total, "offset": offset, "limit": limit})
}

// createConversation은 빈 대화를 만든다.
func (h *Handler) createConversation(c *gin.Context, access projects.Access) {
	conversation, err := h.options.Chat.Create(c.Request.Context(), ownerOf(access))
	if err != nil {
		h.fail(c, err)
		return
	}
	c.PureJSON(http.StatusCreated, viewConversation(conversation))
}

// showConversation은 대화와 메시지 전체를 돌려준다.
func (h *Handler) showConversation(c *gin.Context, access projects.Access) {
	conversationID, valid := pathID(c, "conversation_id")
	if !valid {
		return
	}

	conversation, rows, err := h.options.Chat.Messages(c.Request.Context(), ownerOf(access), conversationID)
	if err != nil {
		h.fail(c, err)
		return
	}
	messages := make([]messageView, 0, len(rows))
	for _, row := range rows {
		view, err := viewMessage(row)
		if err != nil {
			h.fail(c, err)
			return
		}
		messages = append(messages, view)
	}
	c.PureJSON(http.StatusOK, gin.H{"conversation": viewConversation(conversation), "messages": messages})
}

// deleteConversation은 대화를 지운다.
func (h *Handler) deleteConversation(c *gin.Context, access projects.Access) {
	conversationID, valid := pathID(c, "conversation_id")
	if !valid {
		return
	}

	if err := h.options.Chat.Delete(c.Request.Context(), ownerOf(access), conversationID); err != nil {
		h.fail(c, err)
		return
	}
	c.Status(http.StatusNoContent)
}

// readChatQuestion은 질문을 읽고 대화의 소유를 확인한다. 거부했으면 응답을 쓰고 false를 돌려준다.
func (h *Handler) readChatQuestion(c *gin.Context, access projects.Access) (chat.Question, bool) {
	if !h.searchReady(c) {
		return chat.Question{}, false
	}
	conversationID, valid := pathID(c, "conversation_id")
	if !valid {
		return chat.Question{}, false
	}
	body := httpapi.ReadBody(c, "question", "scope", "agent_id")
	question := chat.Question{
		RequestID: httpapi.RequestID(c), Owner: ownerOf(access), ConversationID: conversationID,
		Text: body.TrimmedText("question", maxQuestionLength), Scope: readScope(body),
		AgentID: httpapi.Nullable(body, "agent_id", func() uuid.UUID { return body.UUID("agent_id") }),
	}
	if !body.Accepted(c) {
		return chat.Question{}, false
	}
	if _, err := h.options.Chat.Find(c.Request.Context(), question.Owner, conversationID); err != nil {
		h.fail(c, err)
		return chat.Question{}, false
	}

	return question, true
}

// sendMessage는 질문에 답하고 저장한 메시지를 한 번에 돌려준다.
func (h *Handler) sendMessage(c *gin.Context, access projects.Access) {
	question, valid := h.readChatQuestion(c, access)
	if !valid {
		return
	}

	message, err := h.options.Chat.Send(c.Request.Context(), question, chat.Progress{})
	if err != nil {
		h.fail(c, err)
		return
	}
	view, err := viewMessage(message)
	if err != nil {
		h.fail(c, err)
		return
	}
	c.PureJSON(http.StatusOK, view)
}

// streamMessage는 답하는 과정을 SSE로 보낸다. step은 진행 단계, delta는 인용을 확인하기 전의 미리 보기 글자, done은 저장한 메시지,
// error는 실패 코드다. 브라우저가 연결을 끊거나 이벤트를 받지 않으면 답변을 취소한다.
func (h *Handler) streamMessage(c *gin.Context, access projects.Access) {
	question, valid := h.readChatQuestion(c, access)
	if !valid {
		return
	}

	ctx, cancel := context.WithCancel(c.Request.Context())
	defer cancel()
	send := func(name string, data any) {
		if err := writeEvent(c, name, data); err != nil {
			cancel()
		}
	}
	header := c.Writer.Header()
	header.Set("Content-Type", "text/event-stream; charset=utf-8")
	header.Set("Cache-Control", "no-cache")
	// 프록시가 이벤트를 모아 두지 않고 바로 넘기게 한다.
	header.Set("X-Accel-Buffering", "no")
	c.Status(http.StatusOK)
	c.Writer.Flush()

	message, err := h.options.Chat.Stream(ctx, question, chat.Progress{
		OnText: func(text string) { send("delta", gin.H{"text": text}) },
		OnStep: func(step answers.Step) { send("step", step) },
	})
	var view messageView
	if err == nil {
		view, err = viewMessage(message)
	}
	if err != nil {
		status, code := httpapi.Classify(c, h.options.Logger, err)
		send("error", gin.H{"code": code, "status": status})
		return
	}
	send("done", view)
}

// writeEvent는 SSE 이벤트 하나를 바로 보낸다. JSON은 한 줄이라 줄바꿈으로 이벤트가 나뉘지 않는다.
func writeEvent(c *gin.Context, name string, data any) error {
	content, err := json.Marshal(data)
	if err != nil {
		return err
	}
	connection := http.NewResponseController(c.Writer)
	if err := connection.SetWriteDeadline(time.Now().Add(eventWriteTimeout)); err != nil {
		return err
	}
	if _, err := fmt.Fprintf(c.Writer, "event: %s\ndata: %s\n\n", name, content); err != nil {
		return err
	}

	return connection.Flush()
}

// stopMessage는 진행 중인 스트림 답변을 멈춘다. running이 참이면 아직 정리 중이므로 화면이 다시 요청한다.
func (h *Handler) stopMessage(c *gin.Context, access projects.Access) {
	conversationID, valid := pathID(c, "conversation_id")
	if !valid {
		return
	}
	if _, err := h.options.Chat.Find(c.Request.Context(), ownerOf(access), conversationID); err != nil {
		h.fail(c, err)
		return
	}

	ctx, cancel := context.WithTimeout(c.Request.Context(), stopWait)
	defer cancel()
	c.PureJSON(http.StatusOK, gin.H{"running": h.options.Chat.Stop(ctx, conversationID)})
}
