package webapi

import (
	"net/http"

	"github.com/gin-gonic/gin"

	"folqena/server/internal/chat"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/projects"
)

const (
	ratingGood         = "good"
	ratingBad          = "bad"
	maxRatingComment   = 500
	defaultRatingsPage = 20
)

// ratingView는 답변 하나의 평가다. 이유와 의견은 나쁨일 때만 있고, 적지 않았으면 null이다.
type ratingView struct {
	Value   string            `json:"value"`
	Reason  *string           `json:"reason"`
	Comment *string           `json:"comment"`
	RatedAt httpapi.Timestamp `json:"rated_at"`
}

// readRating은 평가 본문을 읽는다. 이유와 의견은 나쁨에만 쓸 수 있다.
func readRating(c *gin.Context) (*chat.Rating, bool) {
	body := httpapi.ReadBody(c, "value", "reason", "comment")
	rating := chat.Rating{
		Value: body.Choice("value", ratingGood, ratingBad),
		Reason: httpapi.Nullable(body, "reason", func() string {
			return body.Choice("reason", "wrong", "source", "missing", "other")
		}),
		Comment: httpapi.Nullable(body, "comment", func() string { return body.TrimmedText("comment", maxRatingComment) }),
	}
	if !body.Accepted(c) {
		return nil, false
	}
	if rating.Value == ratingGood && (rating.Reason != nil || rating.Comment != nil) {
		httpapi.RejectInput(c)
		return nil, false
	}

	return &rating, true
}

// rateMessage는 내 대화의 답변에 평가를 남기고 바뀐 메시지를 돌려준다.
func (h *Handler) rateMessage(c *gin.Context, access projects.Access) {
	rating, valid := readRating(c)
	if !valid {
		return
	}

	h.changeRating(c, access, rating)
}

// removeRating은 내 대화의 답변에서 평가를 지우고 바뀐 메시지를 돌려준다.
func (h *Handler) removeRating(c *gin.Context, access projects.Access) {
	h.changeRating(c, access, nil)
}

// changeRating은 평가를 저장하거나(nil이면 지우고) 바뀐 메시지로 답한다.
func (h *Handler) changeRating(c *gin.Context, access projects.Access, rating *chat.Rating) {
	conversationID, valid := pathID(c, "conversation_id")
	if !valid {
		return
	}
	messageID, valid := pathID(c, "message_id")
	if !valid {
		return
	}

	message, err := h.options.Chat.Rate(c.Request.Context(), ownerOf(access), conversationID, messageID, rating)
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

// listRatedAnswers는 프로젝트에서 평가받은 질문과 답을 최근 순으로 돌려준다(프로젝트 관리자). 질문한 사람은 넣지 않는다.
func (h *Handler) listRatedAnswers(c *gin.Context, access projects.Access) {
	value := c.Query("value")
	offset, validOffset := queryInteger(c, "offset", 0, 0, maxOffset)
	limit, validLimit := queryInteger(c, "limit", defaultRatingsPage, 1, maxPageSize)
	if !validOffset || !validLimit || value != "" && value != ratingGood && value != ratingBad {
		httpapi.RejectInput(c)
		return
	}

	rows, counts, err := h.options.Chat.RatedMessages(c.Request.Context(), access.ProjectID, value, offset, limit)
	if err != nil {
		h.fail(c, err)
		return
	}
	items := make([]messageView, 0, len(rows))
	for _, row := range rows {
		view, err := viewMessage(row)
		if err != nil {
			h.fail(c, err)
			return
		}
		items = append(items, view)
	}

	total := counts[ratingGood] + counts[ratingBad]
	if value != "" {
		total = counts[value]
	}
	c.PureJSON(http.StatusOK, gin.H{
		"items": items, "total": total, "offset": offset, "limit": limit,
		"counts": gin.H{ratingGood: counts[ratingGood], ratingBad: counts[ratingBad]},
	})
}
