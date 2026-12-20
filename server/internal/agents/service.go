// Package agents는 프로젝트 관리자가 만드는 채팅 에이전트를 관리한다.
//
// 에이전트는 지시문, 답변 모델, 쓸 수 있는 도구, 문서 범위, 모델 호출 한도를 묶은 설정이다. 도구는 문서 검색과
// 앞뒤 문단 읽기뿐이며, 외부를 바꾸거나 코드를 실행하는 도구는 없다. 실행은 answers 패키지가 한다.
package agents

import (
	"context"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"folqena/server/internal/audit"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
	"folqena/server/internal/search"
)

const (
	// maxAgents는 프로젝트 하나에 만들 수 있는 에이전트 수다.
	maxAgents = 20
	// uniqueViolation은 고유 제약 위반의 PostgreSQL 오류 코드다.
	uniqueViolation = "23505"
)

var (
	errNotFound      = refusal.New(http.StatusNotFound, "AGENT_NOT_FOUND")
	errNameTaken     = refusal.New(http.StatusConflict, "AGENT_NAME_TAKEN")
	errLimitReached  = refusal.New(http.StatusConflict, "AGENT_LIMIT_REACHED")
	errModelNotFound = refusal.New(http.StatusNotFound, "MODEL_NOT_FOUND")
)

// Definition은 관리자가 정하는 에이전트 설정이다.
type Definition struct {
	Name         string
	Description  string
	Instructions string
	// ModelID가 nil이면 프로젝트의 답변 모델을 쓴다.
	ModelID       *uuid.UUID
	Tools         []string
	MaxModelCalls int16
	// DocumentIDs와 Tags가 모두 비어 있으면 프로젝트 전체에서 찾는다.
	DocumentIDs []uuid.UUID
	Tags        []string
}

// Service는 에이전트를 만들고 바꾼다.
type Service struct {
	store *database.Store
}

// NewService는 에이전트 서비스를 만든다.
func NewService(store *database.Store) *Service {
	return &Service{store: store}
}

// ScopeOf는 에이전트가 볼 수 있는 문서 조건이다.
func ScopeOf(agent sqlcgen.Agent) search.Scope {
	return search.Scope{DocumentIDs: agent.DocumentIds, Tags: agent.Tags}
}

// List는 프로젝트의 에이전트를 이름순으로 읽고, 범위로 고른 문서의 이름을 ID별로 함께 돌려준다.
// 지웠거나 분석이 끝나지 않은 문서는 이름이 없다.
func (s *Service) List(ctx context.Context, projectID uuid.UUID) ([]sqlcgen.Agent, map[uuid.UUID]string, error) {
	var agents []sqlcgen.Agent
	names := map[uuid.UUID]string{}
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if agents, err = queries.ListAgents(ctx, projectID); err != nil {
			return err
		}
		ids := []uuid.UUID{}
		for _, agent := range agents {
			ids = append(ids, agent.DocumentIds...)
		}
		if len(ids) == 0 {
			return nil
		}

		documents, err := queries.FindDocumentsInScope(ctx, sqlcgen.FindDocumentsInScopeParams{
			ProjectID: projectID, Ids: ids, RowLimit: int32(len(ids)),
		})
		for _, document := range documents {
			names[document.ID] = document.Filename
		}
		return err
	})

	return agents, names, err
}

// Find는 프로젝트의 에이전트를 찾는다. 없으면 404 AGENT_NOT_FOUND 거부 오류다.
func (s *Service) Find(ctx context.Context, projectID, agentID uuid.UUID) (sqlcgen.Agent, error) {
	var agent sqlcgen.Agent
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		agent, err = queries.FindAgent(ctx, sqlcgen.FindAgentParams{ID: agentID, ProjectID: projectID})
		return err
	})

	return agent, refuse(err)
}

// Create는 에이전트를 만들고 감사 기록을 남긴다. 프로젝트의 에이전트가 20개면 409 AGENT_LIMIT_REACHED다.
func (s *Service) Create(ctx context.Context, actorID, projectID uuid.UUID, definition Definition) error {
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		total, err := queries.CountAgents(ctx, projectID)
		if err != nil {
			return err
		}
		if total >= maxAgents {
			return errLimitReached
		}
		if err := checkModel(ctx, queries, definition.ModelID); err != nil {
			return err
		}

		agent, err := queries.InsertAgent(ctx, sqlcgen.InsertAgentParams{
			ID: uuid.New(), ProjectID: projectID, Name: definition.Name, Description: definition.Description,
			Instructions: definition.Instructions, CatalogModelID: definition.ModelID, Tools: definition.Tools,
			MaxModelCalls: definition.MaxModelCalls, DocumentIds: definition.DocumentIDs, Tags: definition.Tags, Now: time.Now().UTC(),
		})
		if err != nil {
			return err
		}
		return record(ctx, queries, "project.agent_created", actorID, projectID, agent.ID, agent.Name)
	})

	return refuse(err)
}

// Update는 에이전트의 설정을 모두 바꾸고 감사 기록을 남긴다.
func (s *Service) Update(ctx context.Context, actorID, projectID, agentID uuid.UUID, definition Definition) error {
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if err := checkModel(ctx, queries, definition.ModelID); err != nil {
			return err
		}
		agent, err := queries.UpdateAgent(ctx, sqlcgen.UpdateAgentParams{
			ID: agentID, ProjectID: projectID, Name: definition.Name, Description: definition.Description,
			Instructions: definition.Instructions, CatalogModelID: definition.ModelID, Tools: definition.Tools,
			MaxModelCalls: definition.MaxModelCalls, DocumentIds: definition.DocumentIDs, Tags: definition.Tags, Now: time.Now().UTC(),
		})
		if err != nil {
			return err
		}
		return record(ctx, queries, "project.agent_updated", actorID, projectID, agent.ID, agent.Name)
	})

	return refuse(err)
}

// Delete는 에이전트를 지우고 감사 기록을 남긴다. 이미 저장한 답변에는 에이전트 이름이 남는다.
func (s *Service) Delete(ctx context.Context, actorID, projectID, agentID uuid.UUID) error {
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		name, err := queries.DeleteAgent(ctx, sqlcgen.DeleteAgentParams{ID: agentID, ProjectID: projectID})
		if err != nil {
			return err
		}
		return record(ctx, queries, "project.agent_deleted", actorID, projectID, agentID, name)
	})

	return refuse(err)
}

// checkModel은 고른 모델이 카탈로그에 있는지 확인한다. 고르지 않았으면 확인하지 않는다.
func checkModel(ctx context.Context, queries *sqlcgen.Queries, modelID *uuid.UUID) error {
	if modelID == nil {
		return nil
	}
	_, err := queries.FindCatalogModel(ctx, *modelID)
	if errors.Is(err, pgx.ErrNoRows) {
		return errModelNotFound
	}

	return err
}

// record는 에이전트 변경을 감사 기록에 남긴다. 지시문은 넣지 않는다.
func record(ctx context.Context, queries *sqlcgen.Queries, action string, actorID, projectID, agentID uuid.UUID, name string) error {
	return audit.Record(ctx, queries, audit.Event{
		Action: action, ActorUserID: &actorID, ProjectID: &projectID, Detail: audit.Detail{"agent_id": agentID, "name": name},
	})
}

// refuse는 없는 행과 같은 이름의 DB 오류를 거부 오류로 바꾼다.
func refuse(err error) error {
	var databaseErr *pgconn.PgError
	switch {
	case errors.Is(err, database.ErrNotFound):
		return errNotFound
	case errors.As(err, &databaseErr) && databaseErr.Code == uniqueViolation && strings.Contains(databaseErr.ConstraintName, "name"):
		return errNameTaken
	}

	return err
}
