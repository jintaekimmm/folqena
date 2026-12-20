// Package chat은 프로젝트 채팅의 대화를 저장하고, 이어 묻는 질문에 문서 근거로 답한다.
//
// 대화는 만든 사용자만 보고 다른 사용자의 대화는 없는 것으로 다룬다. 이전 대화는 검색용 질문을 만들 때만 쓰고
// 근거는 매번 문서에서 다시 찾는다. 실패한 질문은 저장하지 않는다. 질문·답변 원문은 로그에 남기지 않는다.
package chat

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgconn"

	"folqena/server/internal/agents"
	"folqena/server/internal/answermodels"
	"folqena/server/internal/answers"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/gateway"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
	"folqena/server/internal/search"
	"folqena/server/internal/usage"
)

const (
	sourceCount  = 5
	maxMessages  = 100
	defaultTitle = "새 대화"
	// integrityErrorClass는 고유·외래 키 제약 위반을 묶은 PostgreSQL 오류 분류다.
	integrityErrorClass = "23"
)

var (
	errNotFound = refusal.New(http.StatusNotFound, "CONVERSATION_NOT_FOUND")
	errFull     = refusal.New(http.StatusConflict, "CONVERSATION_FULL")
	// errBusy는 같은 대화에 동시에 보낸 질문이 먼저 저장됐거나 답하는 동안 대화가 지워졌다는 뜻이다.
	errBusy    = refusal.New(http.StatusConflict, "CONVERSATION_BUSY")
	errStopped = refusal.New(http.StatusConflict, "ANSWER_STOPPED")
)

// Owner는 대화를 볼 수 있는 프로젝트와 사용자다.
type Owner struct {
	ProjectID uuid.UUID
	UserID    uuid.UUID
}

// Question은 대화에 보낸 새 질문이다.
type Question struct {
	RequestID      uuid.UUID
	Owner          Owner
	ConversationID uuid.UUID
	Text           string
	// Scope가 비어 있으면 프로젝트 전체에서 찾는다.
	Scope search.Scope
	// AgentID가 nil이면 프로젝트의 답변 방식으로 답한다.
	AgentID *uuid.UUID
}

// Progress는 답변 중 화면에 알릴 내용을 받는다. 받지 않을 항목은 nil이다.
// OnText는 인용을 확인하기 전의 미리 보기 글자, OnStep은 진행 단계를 받는다.
type Progress struct {
	OnText func(text string)
	OnStep func(step answers.Step)
}

// Service는 대화를 저장하고 질문에 답한다.
type Service struct {
	store   *database.Store
	search  *search.Service
	answers *answers.Service
	models  *answermodels.Service
	agents  *agents.Service
	client  *gateway.Client
	logger  logging.Logger
	running runningAnswers
}

// NewService는 서비스를 만든다. client가 nil(답변을 쓰지 않는 설치)이면 모델 없이 근거 문단만 답한다.
func NewService(
	store *database.Store, searchService *search.Service, answerService *answers.Service, models *answermodels.Service,
	agentService *agents.Service, client *gateway.Client, logger logging.Logger,
) *Service {
	return &Service{store: store, search: searchService, answers: answerService, models: models, agents: agentService, client: client, logger: logger}
}

// List는 내 대화를 최근 순으로 한 쪽 읽고 전체 수를 센다.
func (s *Service) List(ctx context.Context, owner Owner, offset, limit int32) ([]sqlcgen.Conversation, int64, error) {
	var rows []sqlcgen.Conversation
	var total int64
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		total, err = queries.CountConversations(ctx, sqlcgen.CountConversationsParams{ProjectID: owner.ProjectID, UserID: owner.UserID})
		if err != nil {
			return err
		}
		rows, err = queries.ListConversations(ctx, sqlcgen.ListConversationsParams{
			ProjectID: owner.ProjectID, UserID: owner.UserID, PageOffset: offset, PageLimit: limit,
		})
		return err
	})

	return rows, total, err
}

// Create는 빈 대화를 만든다. 제목은 첫 질문으로 바뀐다.
func (s *Service) Create(ctx context.Context, owner Owner) (sqlcgen.Conversation, error) {
	var conversation sqlcgen.Conversation
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		conversation, err = queries.InsertConversation(ctx, sqlcgen.InsertConversationParams{
			ID: uuid.New(), ProjectID: owner.ProjectID, UserID: owner.UserID, Title: defaultTitle, CreatedAt: time.Now().UTC(),
		})
		return err
	})

	return conversation, err
}

// Find는 내 대화를 찾는다. 없거나 다른 사용자의 대화면 404 CONVERSATION_NOT_FOUND 거부 오류다.
func (s *Service) Find(ctx context.Context, owner Owner, id uuid.UUID) (sqlcgen.Conversation, error) {
	var conversation sqlcgen.Conversation
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		conversation, err = queries.FindConversation(ctx, sqlcgen.FindConversationParams{
			ID: id, ProjectID: owner.ProjectID, UserID: owner.UserID,
		})
		return err
	})
	if errors.Is(err, database.ErrNotFound) {
		return conversation, errNotFound
	}

	return conversation, err
}

// Messages는 내 대화와 메시지 전체를 순서대로 읽는다.
func (s *Service) Messages(ctx context.Context, owner Owner, id uuid.UUID) (sqlcgen.Conversation, []sqlcgen.ConversationMessage, error) {
	conversation, err := s.Find(ctx, owner, id)
	if err != nil {
		return conversation, nil, err
	}

	var messages []sqlcgen.ConversationMessage
	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		messages, err = queries.ListConversationMessages(ctx, id)
		return err
	})

	return conversation, messages, err
}

// Delete는 내 대화와 메시지를 지운다.
func (s *Service) Delete(ctx context.Context, owner Owner, id uuid.UUID) error {
	if _, err := s.Find(ctx, owner, id); err != nil {
		return err
	}

	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		return queries.DeleteConversation(ctx, id)
	})
}

// Send는 소유를 확인한 대화의 질문에 답하고 메시지를 저장한다. 실행과 모델 호출은 사용량에 남긴다.
// progress.OnText가 있으면 답변을 스트리밍으로 받는다.
func (s *Service) Send(ctx context.Context, question Question, progress Progress) (sqlcgen.ConversationMessage, error) {
	started := time.Now()
	var message sqlcgen.ConversationMessage
	var promptTokens, completionTokens *int64
	citations, pageImages := 0, 0

	run := usage.Execution{ID: question.RequestID, ProjectID: question.Owner.ProjectID, UserID: question.Owner.UserID, Kind: "chat"}
	err := usage.Track(ctx, s.store, s.logger, run, func(run *usage.Tracker) error {
		position, err := s.nextPosition(ctx, question.ConversationID)
		if err != nil {
			return err
		}
		agent, err := s.findAgent(ctx, question)
		if err != nil {
			return err
		}
		agentScope := search.Scope{}
		if agent != nil {
			agentScope = agents.ScopeOf(*agent)
		}
		area, err := s.search.Resolve(ctx, question.Owner.ProjectID, agentScope, question.Scope)
		if err != nil {
			return err
		}
		if area.IsEmpty() {
			return errScopeEmpty
		}
		outcome, searchQuestion, err := s.answer(ctx, run, question, agent, area, progress)
		if err != nil {
			return err
		}
		message, err = s.save(ctx, question, agent, area, position, outcome, searchQuestion)
		promptTokens, completionTokens = run.Tokens()
		citations, pageImages = len(outcome.Cited), outcome.PageImages
		return err
	})
	if err != nil {
		return sqlcgen.ConversationMessage{}, err
	}
	s.logger.Event("CHAT_ANSWERED",
		"request_id", question.RequestID, "status", message.Status, "total", citations, "page_images", pageImages,
		"prompt_tokens", promptTokens, "completion_tokens", completionTokens, "elapsed_ms", time.Since(started).Milliseconds())

	return message, nil
}

// Stream은 Send와 같지만 다른 요청이 Stop으로 멈출 수 있다. 멈췄으면 409 ANSWER_STOPPED 거부 오류다.
func (s *Service) Stream(ctx context.Context, question Question, progress Progress) (sqlcgen.ConversationMessage, error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	finished := s.running.add(question.ConversationID, func() { cancel(errStopped) })
	defer finished()

	message, err := s.Send(ctx, question, progress)
	if err != nil && errors.Is(context.Cause(ctx), errStopped) {
		return message, errStopped
	}

	return message, err
}

// Stop은 대화에서 진행 중인 답변을 멈추고 모델 호출 자리를 놓을 때까지 기다린다.
// ctx가 끝날 때까지 정리가 끝나지 않으면 참을 돌려준다.
func (s *Service) Stop(ctx context.Context, conversationID uuid.UUID) (stillRunning bool) {
	return s.running.stop(ctx, conversationID)
}

// nextPosition은 다음 메시지의 순번을 구한다. 메시지가 100개면 409 CONVERSATION_FULL이다.
func (s *Service) nextPosition(ctx context.Context, conversationID uuid.UUID) (int32, error) {
	var count int64
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		count, err = queries.CountConversationMessages(ctx, conversationID)
		return err
	})
	if err == nil && count >= maxMessages {
		return 0, errFull
	}

	return int32(count), err
}

// findAgent는 질문에 고른 에이전트를 읽는다. 고르지 않았으면 nil이다.
func (s *Service) findAgent(ctx context.Context, question Question) (*sqlcgen.Agent, error) {
	if question.AgentID == nil {
		return nil, nil
	}
	agent, err := s.agents.Find(ctx, question.Owner.ProjectID, *question.AgentID)
	if err != nil {
		return nil, err
	}

	return &agent, nil
}

// chooseModel은 답변에 쓸 모델과 방식을 정한다. 에이전트를 골랐는데 쓸 모델이 없으면
// 409 ANSWER_MODEL_NOT_CONFIGURED이고, 고르지 않았으면 Model이 빈 선택을 돌려준다.
func (s *Service) chooseModel(ctx context.Context, projectID uuid.UUID, agent *sqlcgen.Agent) (answermodels.Choice, error) {
	var modelID *uuid.UUID
	if agent != nil {
		modelID = agent.CatalogModelID
	}
	var choice answermodels.Choice
	if s.client != nil {
		var err error
		if choice, err = s.models.AgentChoice(ctx, projectID, modelID); err != nil {
			return choice, err
		}
	}
	if agent == nil {
		return choice, nil
	}

	if choice.Model == "" {
		return choice, answers.ErrModelNotConfigured
	}
	choice.Mode = answermodels.ModeAgentic
	if len(agent.Tools) == 0 {
		choice.Mode = answermodels.ModeRAG
	}

	return choice, nil
}

// answer는 프로젝트 설정이나 고른 에이전트의 모델·방식으로 답한다. 이전 대화가 있으면 먼저 검색용 질문을 다시 쓴다.
// 모델을 쓸 수 없는 설치나 고른 모델이 없는 프로젝트에서는 근거 문단만 찾는다.
func (s *Service) answer(
	ctx context.Context, run *usage.Tracker, question Question, agent *sqlcgen.Agent, area search.Area, progress Progress,
) (answers.Outcome, *string, error) {
	choice, err := s.chooseModel(ctx, question.Owner.ProjectID, agent)
	if err != nil {
		return answers.Outcome{}, nil, err
	}
	if choice.Model == "" {
		outcome, err := s.answers.FindSources(ctx, area, question.Text, sourceCount)
		return outcome, nil, err
	}

	caller := gateway.NewCaller(s.client, run, choice.Model, "ANSWER")
	history, err := s.recentTurns(ctx, question.ConversationID)
	if err != nil {
		return answers.Outcome{}, nil, err
	}
	asked := question.Text
	var searchQuestion *string
	if len(history) > 0 {
		reply, err := caller.Ask(ctx, rewriteMessages(history, question.Text), rewriteMaxTokens, nil)
		if err != nil {
			return answers.Outcome{}, nil, err
		}
		asked = parseRewrite(reply.Content, question.Text)
		searchQuestion = &asked
	}
	request := answers.Question{
		Area: area, Text: asked, SourceCount: sourceCount, Choice: choice, OnText: progress.OnText, OnStep: progress.OnStep,
	}
	if agent != nil {
		request.Agent = &answers.Agent{Instructions: agent.Instructions, Tools: agent.Tools, MaxModelCalls: int(agent.MaxModelCalls)}
	}
	outcome, err := s.answers.Answer(ctx, caller, request)

	return outcome, searchQuestion, err
}

// recentTurns는 최근 메시지를 오래된 것부터 읽는다.
func (s *Service) recentTurns(ctx context.Context, conversationID uuid.UUID) ([]sqlcgen.ListRecentMessagesRow, error) {
	var turns []sqlcgen.ListRecentMessagesRow
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		turns, err = queries.ListRecentMessages(ctx, sqlcgen.ListRecentMessagesParams{
			ConversationID: conversationID, MessageLimit: historyTurns,
		})
		return err
	})
	slices.Reverse(turns)

	return turns, err
}

// save는 메시지를 저장하고 대화의 갱신 시각과, 첫 질문이면 제목도 바꾼다.
func (s *Service) save(
	ctx context.Context, question Question, agent *sqlcgen.Agent, area search.Area, position int32, outcome answers.Outcome, searchQuestion *string,
) (sqlcgen.ConversationMessage, error) {
	citations, err := json.Marshal(answers.ViewSources(outcome.Cited, outcome.Status == answers.SourcesOnly))
	if err != nil {
		return sqlcgen.ConversationMessage{}, err
	}
	searches, err := encodeTexts(outcome.Searches)
	if err != nil {
		return sqlcgen.ConversationMessage{}, err
	}
	extraTerms, err := encodeTexts(outcome.ExtraTerms)
	if err != nil {
		return sqlcgen.ConversationMessage{}, err
	}
	scope, err := encodeScope(question.Scope, area)
	if err != nil {
		return sqlcgen.ConversationMessage{}, err
	}
	now := time.Now().UTC()
	var title *string
	if position == 0 {
		made := makeTitle(question.Text)
		title = &made
	}

	var agentName *string
	if agent != nil {
		agentName = &agent.Name
	}

	var message sqlcgen.ConversationMessage
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		message, err = queries.InsertConversationMessage(ctx, sqlcgen.InsertConversationMessageParams{
			ID:             uuid.New(),
			ConversationID: question.ConversationID,
			Position:       position,
			Question:       question.Text,
			SearchQuestion: searchQuestion,
			Answer:         withoutNull(outcome.Answer),
			Status:         string(outcome.Status),
			Mode:           outcome.Mode,
			Citations:      citations,
			SourceCount:    int32(len(outcome.Sources)),
			Searches:       searches,
			ExpandedTerms:  extraTerms,
			UsageRunID:     question.RequestID,
			CreatedAt:      now,
			Scope:          scope,
			AgentID:        question.AgentID,
			AgentName:      agentName,
		})
		if err != nil {
			return err
		}
		return queries.TouchConversation(ctx, sqlcgen.TouchConversationParams{
			ID: question.ConversationID, UpdatedAt: now, Title: title,
		})
	})
	var databaseErr *pgconn.PgError
	if errors.As(err, &databaseErr) && strings.HasPrefix(databaseErr.Code, integrityErrorClass) {
		return message, errBusy
	}

	return message, err
}

// encodeTexts는 문자열 목록을 JSON 배열로 바꾼다. 없는 목록은 빈 배열이다.
func encodeTexts(texts []string) ([]byte, error) {
	cleaned := make([]string, 0, len(texts))
	for _, text := range texts {
		cleaned = append(cleaned, withoutNull(text))
	}

	return json.Marshal(cleaned)
}

// withoutNull은 PostgreSQL이 저장하지 못하는 NUL 글자를 뺀다. 모델 응답에 들어올 수 있다.
func withoutNull(text string) string {
	return strings.ReplaceAll(text, "\x00", "")
}
