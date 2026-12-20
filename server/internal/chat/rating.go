package chat

import (
	"context"
	"errors"
	"net/http"

	"github.com/google/uuid"

	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
)

var errMessageNotFound = refusal.New(http.StatusNotFound, "MESSAGE_NOT_FOUND")

// Rating은 질문한 사용자가 답변에 남긴 평가다. Reason과 Comment는 나쁨일 때만 있다.
type Rating struct {
	Value   string
	Reason  *string
	Comment *string
}

// Rate는 내 대화의 답변에 평가를 남긴다. rating이 nil이면 평가를 지운다. 다시 평가하면 덮어쓴다.
func (s *Service) Rate(ctx context.Context, owner Owner, conversationID, messageID uuid.UUID, rating *Rating) (message sqlcgen.ConversationMessage, err error) {
	if _, err := s.Find(ctx, owner, conversationID); err != nil {
		return message, err
	}

	change := sqlcgen.SetMessageRatingParams{ID: messageID, ConversationID: conversationID}
	if rating != nil {
		change.Rating, change.Reason, change.Comment = &rating.Value, rating.Reason, rating.Comment
	}
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		message, err = queries.SetMessageRating(ctx, change)
		return err
	})
	if errors.Is(err, database.ErrNotFound) {
		return message, errMessageNotFound
	}

	return message, err
}

// RatedMessages는 프로젝트에서 평가받은 답변을 최근 평가 순으로 한 쪽 읽고 평가별로 센다.
//
// 대화는 만든 사람만 볼 수 있지만 평가한 질문과 답은 관리자에게 보인다. 누가 물었는지는 돌려주지 않는다.
// value가 빈 글자면 거르지 않는다. 프로젝트 관리자 권한은 호출자가 확인한다.
func (s *Service) RatedMessages(ctx context.Context, projectID uuid.UUID, value string, offset, limit int32) ([]sqlcgen.ConversationMessage, map[string]int64, error) {
	var filter *string
	if value != "" {
		filter = &value
	}

	var messages []sqlcgen.ConversationMessage
	counts := map[string]int64{}
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		totals, err := queries.CountRatedMessages(ctx, projectID)
		if err != nil {
			return err
		}
		for _, row := range totals {
			counts[row.Rating] = row.Total
		}

		rows, err := queries.ListRatedMessages(ctx, sqlcgen.ListRatedMessagesParams{
			ProjectID: projectID, Rating: filter, PageOffset: offset, PageLimit: limit,
		})
		for _, row := range rows {
			messages = append(messages, row.ConversationMessage)
		}
		return err
	})

	return messages, counts, err
}
