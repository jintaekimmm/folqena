package answermodels

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/audit"
	"folqena/server/internal/config"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/gateway"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
)

const (
	// ModeRAG는 질문으로 한 번 검색하고, ModeAgentic은 모델이 검색을 반복한다.
	ModeRAG     = "rag"
	ModeAgentic = "agentic"

	customModelName = "custom-chat"
	catalogPrefix   = "catalog-"
	sourceCustom    = "custom"
	sourceDefault   = "default"
	testMaxTokens   = 16
	minGroupTerms   = 2
	maxGroupTerms   = 20
)

var (
	errModelNotFound = refusal.New(http.StatusNotFound, "MODEL_NOT_FOUND")
	errGatewayAdmin  = refusal.New(http.StatusBadGateway, "GATEWAY_ADMIN_FAILED")
	errTestFailed    = refusal.New(http.StatusBadGateway, "ANSWER_MODEL_TEST_FAILED")

	// 입력을 고쳐야 하는 실패는 422, 모델 제공자 쪽 실패는 502다.
	testFailures = map[gateway.Reason]*refusal.Error{
		gateway.ModelNotFound:   refusal.New(http.StatusUnprocessableEntity, "ANSWER_MODEL_NOT_FOUND"),
		gateway.AuthFailed:      refusal.New(http.StatusUnprocessableEntity, "ANSWER_MODEL_AUTH_FAILED"),
		gateway.RequestRejected: refusal.New(http.StatusBadGateway, "ANSWER_MODEL_REQUEST_REJECTED"),
		gateway.Unreachable:     refusal.New(http.StatusBadGateway, "ANSWER_MODEL_UNREACHABLE"),
	}
)

// Choice는 프로젝트가 실제로 쓸 모델·방식과 프로젝트가 직접 고른 값이다.
// Model이 비어 있으면 프로젝트와 시스템 어디에도 답변 모델이 없다.
type Choice struct {
	Model          string
	Mode           string
	CatalogModelID *uuid.UUID
	ChosenMode     *string
	QueryExpansion bool
	PageImages     bool
}

// System은 시스템 기본 선택이다. Setting은 관리자가 바꾼 적이 없으면 nil이다.
type System struct {
	Model   string
	Mode    string
	Setting *sqlcgen.FindAnswerModelSettingRow
}

// IsCustom은 관리자가 등록한 모델을 쓰는지 알려 준다.
func (s System) IsCustom() bool {
	return s.Setting != nil && s.Setting.Source == sourceCustom
}

// Service는 답변 모델의 조회·등록·선택을 처리한다.
type Service struct {
	store    *database.Store
	settings config.Answers
	client   *gateway.Client
	admin    *gateway.Admin
	logger   logging.Logger
}

// NewService는 서비스를 만든다. client는 시험 호출에만 쓴다.
func NewService(store *database.Store, settings config.Answers, client *gateway.Client, logger logging.Logger) *Service {
	return &Service{store: store, settings: settings, client: client, admin: gateway.NewAdmin(settings), logger: logger}
}

// system은 관리자 선택과 서버 설정에서 시스템 기본을 정한다.
func (s *Service) system(ctx context.Context, queries *sqlcgen.Queries) (System, error) {
	system := System{Model: s.settings.DefaultModel, Mode: s.settings.DefaultMode}
	setting, err := queries.FindAnswerModelSetting(ctx)
	if errors.Is(err, pgx.ErrNoRows) {
		return system, nil
	}
	if err != nil {
		return System{}, err
	}

	system.Setting = &setting
	if system.IsCustom() {
		system.Model = customModelName
	}
	if setting.AnswerMode != nil {
		system.Mode = *setting.AnswerMode
	}

	return system, nil
}

// choose는 프로젝트 선택이 있으면 그것을, 없으면 시스템 기본을 고른다.
func choose(ctx context.Context, queries *sqlcgen.Queries, system System, projectID uuid.UUID) (Choice, error) {
	choice := Choice{Model: system.Model, Mode: system.Mode}
	saved, err := queries.FindProjectChoice(ctx, projectID)
	if errors.Is(err, pgx.ErrNoRows) {
		return choice, nil
	}

	choice.CatalogModelID, choice.ChosenMode = saved.CatalogModelID, saved.AnswerMode
	choice.QueryExpansion, choice.PageImages = saved.QueryExpansion, saved.PageImages
	if saved.GatewayName != nil {
		choice.Model = *saved.GatewayName
	}
	if saved.AnswerMode != nil {
		choice.Mode = *saved.AnswerMode
	}

	return choice, err
}

// ProjectChoice는 프로젝트가 쓸 답변 모델과 방식을 정한다.
func (s *Service) ProjectChoice(ctx context.Context, projectID uuid.UUID) (Choice, error) {
	var choice Choice
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		system, err := s.system(ctx, queries)
		if err != nil {
			return err
		}
		choice, err = choose(ctx, queries, system, projectID)
		return err
	})

	return choice, err
}

// AgentChoice는 에이전트가 쓸 모델과 설정을 정한다. modelID가 nil이면 프로젝트의 선택을 그대로 쓴다.
// 페이지 이미지는 프로젝트 모델로만 시험했으므로 다른 모델을 고르면 끈다. 모델이 없으면 404 MODEL_NOT_FOUND다.
func (s *Service) AgentChoice(ctx context.Context, projectID uuid.UUID, modelID *uuid.UUID) (Choice, error) {
	choice, err := s.ProjectChoice(ctx, projectID)
	if err != nil || modelID == nil {
		return choice, err
	}

	var entry sqlcgen.ModelCatalog
	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		entry, err = findCatalogModel(ctx, queries, *modelID)
		return err
	})
	if err != nil {
		return Choice{}, err
	}
	if entry.GatewayName != choice.Model {
		choice.Model, choice.PageImages = entry.GatewayName, false
	}

	return choice, nil
}

// ProjectSettings는 프로젝트 설정 화면에 필요한 값이다. 이름은 Gateway 공개 이름 대신 사람이 읽는 이름이다.
type ProjectSettings struct {
	Choice     Choice
	ModelName  string
	SystemName string
	SystemMode string
	Catalog    []sqlcgen.ModelCatalog
}

// ProjectSettings는 프로젝트 선택·시스템 기본·고를 수 있는 모델을 읽는다.
func (s *Service) ProjectSettings(ctx context.Context, projectID uuid.UUID) (ProjectSettings, error) {
	var view ProjectSettings
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		system, err := s.system(ctx, queries)
		if err != nil {
			return err
		}
		if view.Choice, err = choose(ctx, queries, system, projectID); err != nil {
			return err
		}
		if view.Catalog, err = queries.ListCatalogModels(ctx); err != nil {
			return err
		}

		names := map[string]string{}
		for _, entry := range view.Catalog {
			names[entry.GatewayName] = entry.DisplayName
		}
		if system.IsCustom() && system.Setting.Model != nil {
			names[customModelName] = *system.Setting.Model
		}
		view.ModelName, view.SystemName, view.SystemMode = nameOf(names, view.Choice.Model), nameOf(names, system.Model), system.Mode
		return nil
	})

	return view, err
}

// nameOf는 Gateway 공개 이름을 사람이 읽는 이름으로 바꾼다. 모르는 이름은 그대로 둔다.
func nameOf(names map[string]string, alias string) string {
	if name, known := names[alias]; known {
		return name
	}

	return alias
}

// NewChoice는 프로젝트 관리자가 저장하려는 선택이다. ModelID와 Mode가 nil이면 시스템 기본이다.
type NewChoice struct {
	ModelID        *uuid.UUID
	Mode           *string
	QueryExpansion bool
	PageImages     bool
}

// SaveProjectChoice는 프로젝트의 선택을 감사 기록과 함께 저장한다.
// 페이지 이미지를 새로 켜거나 켠 채로 모델을 바꾸면 그 모델이 그림을 읽는지 먼저 시험하고, 읽지 못하면 저장하지 않는다.
func (s *Service) SaveProjectChoice(ctx context.Context, requestID, actorID, projectID uuid.UUID, chosen NewChoice) error {
	if chosen.PageImages {
		if err := s.testNewImages(ctx, requestID, projectID, chosen.ModelID); err != nil {
			return err
		}
	}

	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if chosen.ModelID != nil {
			if _, err := findCatalogModel(ctx, queries, *chosen.ModelID); err != nil {
				return err
			}
		}
		err := queries.SaveProjectChoice(ctx, sqlcgen.SaveProjectChoiceParams{
			ProjectID: projectID, CatalogModelID: chosen.ModelID, AnswerMode: chosen.Mode,
			QueryExpansion: chosen.QueryExpansion, PageImages: chosen.PageImages, UpdatedAt: time.Now().UTC(),
		})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.settings_changed", ActorUserID: &actorID, ProjectID: &projectID,
			Detail: audit.Detail{
				"model_id": chosen.ModelID, "answer_mode": chosen.Mode,
				"query_expansion": chosen.QueryExpansion, "page_images": chosen.PageImages,
			},
		})
	})
}

// findCatalogModel은 카탈로그의 모델을 읽는다. 없으면 404 MODEL_NOT_FOUND 거부 오류다.
func findCatalogModel(ctx context.Context, queries *sqlcgen.Queries, id uuid.UUID) (sqlcgen.ModelCatalog, error) {
	entry, err := queries.FindCatalogModel(ctx, id)
	if errors.Is(err, pgx.ErrNoRows) {
		return entry, errModelNotFound
	}

	return entry, err
}

// Synonyms는 프로젝트 동의어 사전을 읽는다.
func (s *Service) Synonyms(ctx context.Context, projectID uuid.UUID) ([][]string, error) {
	return s.store.Synonyms(ctx, projectID)
}

// SaveSynonyms는 동의어 사전을 정리해 통째로 바꾸고, 저장한 묶음을 돌려준다. 감사 기록에는 묶음 수만 남긴다.
func (s *Service) SaveSynonyms(ctx context.Context, actorID, projectID uuid.UUID, groups [][]string) ([][]string, error) {
	cleaned := cleanGroups(groups)
	encoded, err := json.Marshal(cleaned)
	if err != nil {
		return nil, err
	}

	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		err := queries.SaveProjectSynonyms(ctx, sqlcgen.SaveProjectSynonymsParams{
			ProjectID: projectID, Synonyms: encoded, UpdatedAt: time.Now().UTC(),
		})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.synonyms_changed", ActorUserID: &actorID, ProjectID: &projectID,
			Detail: audit.Detail{"groups": len(cleaned)},
		})
	})

	return cleaned, err
}

// cleanGroups는 단어의 공백을 정리하고 묶음 안의 중복과, 단어가 두 개 미만인 묶음을 뺀다.
func cleanGroups(groups [][]string) [][]string {
	cleaned := [][]string{}
	for _, group := range groups {
		var terms []string
		for _, term := range group {
			term = strings.Join(strings.Fields(term), " ")
			if term != "" && !slices.Contains(terms, term) {
				terms = append(terms, term)
			}
		}
		if len(terms) >= minGroupTerms {
			cleaned = append(cleaned, terms[:min(len(terms), maxGroupTerms)])
		}
	}

	return cleaned
}

// Overview는 관리 화면의 시스템 기본 선택과 최근 변경이다.
type Overview struct {
	System  System
	Changes []sqlcgen.ListAnswerModelChangesRow
}

// Overview는 현재 선택과 최근 변경을 읽는다.
func (s *Service) Overview(ctx context.Context) (Overview, error) {
	var overview Overview
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if overview.System, err = s.system(ctx, queries); err != nil {
			return err
		}
		overview.Changes, err = queries.ListAnswerModelChanges(ctx)
		return err
	})

	return overview, err
}

// SetSystemModel은 모델을 Gateway에 등록하고 시험 호출이 성공하면 시스템 기본으로 쓴다.
// 시험이 실패하면 등록을 지우고 서버 설정의 기본 모델로 되돌린다.
// 중간에 끊기면 Gateway와 DB가 어긋나므로 요청한 쪽이 연결을 끊어도 끝까지 처리한다.
func (s *Service) SetSystemModel(ctx context.Context, requestID, actorID uuid.UUID, custom Custom) error {
	if err := custom.checkPolicy(s.settings.ExternalAllowed); err != nil {
		return err
	}
	ctx = context.WithoutCancel(ctx)
	defer s.admin.Lock()()

	if err := s.admin.ReplaceModel(ctx, customModelName, custom.gatewayParameters()); err != nil {
		return s.adminFailure(requestID, err)
	}
	if err := s.test(ctx, requestID, customModelName); err != nil {
		if undoErr := s.admin.ReplaceModel(ctx, customModelName, nil); undoErr != nil {
			return s.adminFailure(requestID, undoErr)
		}
		if saveErr := s.saveSystemModel(ctx, nil, nil); saveErr != nil {
			return saveErr
		}
		s.logger.Event("ANSWER_MODEL_CHANGE_FAILED", "request_id", requestID, "stage", err.Error())
		return err
	}

	err := s.saveSystemModel(ctx, &custom, &audit.Event{
		Action: "system_model.changed", ActorUserID: &actorID,
		Detail: audit.Detail{"kind": custom.Kind, "scope": custom.Scope, "model": custom.Model},
	})
	if err == nil {
		s.logger.Event("ANSWER_MODEL_CHANGED", "request_id", requestID, "stage", "custom:"+custom.Kind+":"+custom.Scope)
	}

	return err
}

// ResetSystemModel은 관리자가 등록한 모델을 지우고 서버 설정의 기본 모델로 되돌린다.
func (s *Service) ResetSystemModel(ctx context.Context, requestID, actorID uuid.UUID) error {
	ctx = context.WithoutCancel(ctx)
	defer s.admin.Lock()()

	if err := s.admin.ReplaceModel(ctx, customModelName, nil); err != nil {
		return s.adminFailure(requestID, err)
	}
	err := s.saveSystemModel(ctx, nil, &audit.Event{Action: "system_model.reset", ActorUserID: &actorID})
	if err == nil {
		s.logger.Event("ANSWER_MODEL_CHANGED", "request_id", requestID, "stage", sourceDefault)
	}

	return err
}

// saveSystemModel은 선택과 변경 이력을 저장한다. custom이 nil이면 서버 설정의 기본 모델이다.
func (s *Service) saveSystemModel(ctx context.Context, custom *Custom, event *audit.Event) error {
	values := sqlcgen.SaveAnswerModelParams{Source: sourceDefault, UpdatedAt: time.Now().UTC()}
	if custom != nil {
		endpoint := custom.endpoint()
		values.Source, values.Kind, values.Scope = sourceCustom, &custom.Kind, &custom.Scope
		values.Endpoint, values.Model, values.HasApiKey = &endpoint, &custom.Model, custom.APIKey != ""
	}

	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if err := queries.SaveAnswerModel(ctx, values); err != nil {
			return err
		}
		return recordChange(ctx, queries, event)
	})
}

// recordChange는 저장한 선택을 변경 이력에 더하고, event가 있으면 감사 기록도 남긴다.
func recordChange(ctx context.Context, queries *sqlcgen.Queries, event *audit.Event) error {
	if err := queries.RecordAnswerModelChange(ctx, uuid.New()); err != nil || event == nil {
		return err
	}

	return audit.Record(ctx, queries, *event)
}

// SetSystemMode는 시스템 기본 답변 방식을 바꾼다. nil이면 서버 설정값으로 되돌린다.
func (s *Service) SetSystemMode(ctx context.Context, requestID, actorID uuid.UUID, mode *string) error {
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		err := queries.SaveAnswerMode(ctx, sqlcgen.SaveAnswerModeParams{AnswerMode: mode, UpdatedAt: time.Now().UTC()})
		if err != nil {
			return err
		}
		return recordChange(ctx, queries, &audit.Event{
			Action: "system_answer_mode.changed", ActorUserID: &actorID, Detail: audit.Detail{"mode": mode},
		})
	})
	if err != nil {
		return err
	}

	stage := sourceDefault
	if mode != nil {
		stage = *mode
	}
	s.logger.Event("ANSWER_MODE_CHANGED", "request_id", requestID, "stage", stage)

	return nil
}

// Catalog는 프로젝트가 고를 수 있는 모델을 이름순으로 읽는다.
func (s *Service) Catalog(ctx context.Context) ([]sqlcgen.ModelCatalog, error) {
	var entries []sqlcgen.ModelCatalog
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		entries, err = queries.ListCatalogModels(ctx)
		return err
	})

	return entries, err
}

// AddCatalogModel은 모델을 Gateway에 등록하고 시험 호출이 성공하면 카탈로그에 더한다.
// 실패하면 등록을 되돌리고 저장하지 않는다.
func (s *Service) AddCatalogModel(ctx context.Context, requestID, actorID uuid.UUID, displayName string, custom Custom) (sqlcgen.ModelCatalog, error) {
	if err := custom.checkPolicy(s.settings.ExternalAllowed); err != nil {
		return sqlcgen.ModelCatalog{}, err
	}
	ctx = context.WithoutCancel(ctx)
	defer s.admin.Lock()()

	id := uuid.New()
	gatewayName := catalogPrefix + strings.ReplaceAll(id.String(), "-", "")[:12]
	entry, err := s.registerCatalogModel(ctx, requestID, actorID, sqlcgen.InsertCatalogModelParams{
		ID: id, DisplayName: displayName, GatewayName: gatewayName, Kind: custom.Kind, Scope: custom.Scope,
		Endpoint: custom.endpoint(), Model: custom.Model, HasApiKey: custom.APIKey != "", CreatedAt: time.Now().UTC(),
	}, custom)
	if err != nil {
		if undoErr := s.unregister(ctx, gatewayName); undoErr != nil {
			return sqlcgen.ModelCatalog{}, s.adminFailure(requestID, undoErr)
		}
		return sqlcgen.ModelCatalog{}, err
	}
	s.logger.Event("CATALOG_MODEL_ADDED", "request_id", requestID, "stage", entry.Scope)

	return entry, nil
}

// registerCatalogModel은 등록·허용·시험·저장을 차례로 한다. 실패하면 되돌리는 것은 호출자의 책임이다.
func (s *Service) registerCatalogModel(
	ctx context.Context, requestID, actorID uuid.UUID, values sqlcgen.InsertCatalogModelParams, custom Custom,
) (sqlcgen.ModelCatalog, error) {
	if err := s.admin.ReplaceModel(ctx, values.GatewayName, custom.gatewayParameters()); err != nil {
		return sqlcgen.ModelCatalog{}, s.adminFailure(requestID, err)
	}
	if err := s.admin.AllowModel(ctx, values.GatewayName); err != nil {
		return sqlcgen.ModelCatalog{}, s.adminFailure(requestID, err)
	}
	if err := s.test(ctx, requestID, values.GatewayName); err != nil {
		s.logger.Event("CATALOG_MODEL_ADD_FAILED", "request_id", requestID, "stage", err.Error())
		return sqlcgen.ModelCatalog{}, err
	}

	var entry sqlcgen.ModelCatalog
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if entry, err = queries.InsertCatalogModel(ctx, values); err != nil {
			return err
		}
		return audit.Record(ctx, queries, audit.Event{
			Action: "model.added", ActorUserID: &actorID,
			Detail: audit.Detail{"name": entry.DisplayName, "kind": entry.Kind, "scope": entry.Scope, "model": entry.Model},
		})
	})

	return entry, err
}

// RemoveCatalogModel은 모델의 Gateway 등록과 행을 지운다. Gateway에서 지우지 못하면 행을 남긴다.
func (s *Service) RemoveCatalogModel(ctx context.Context, requestID, actorID, modelID uuid.UUID) error {
	ctx = context.WithoutCancel(ctx)
	defer s.admin.Lock()()

	var entry sqlcgen.ModelCatalog
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		entry, err = queries.FindCatalogModel(ctx, modelID)
		return err
	})
	if errors.Is(err, database.ErrNotFound) {
		return errModelNotFound
	}
	if err != nil {
		return err
	}
	if err := s.unregister(ctx, entry.GatewayName); err != nil {
		return s.adminFailure(requestID, err)
	}

	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if err := queries.DeleteCatalogModel(ctx, modelID); err != nil {
			return err
		}
		return audit.Record(ctx, queries, audit.Event{
			Action: "model.removed", ActorUserID: &actorID, Detail: audit.Detail{"name": entry.DisplayName},
		})
	})
}

// unregister는 모델의 허용과 Gateway 등록을 지운다.
func (s *Service) unregister(ctx context.Context, gatewayName string) error {
	if err := s.admin.DisallowModel(ctx, gatewayName); err != nil {
		return err
	}

	return s.admin.ReplaceModel(ctx, gatewayName, nil)
}

// adminFailure는 Gateway 관리 실패의 원인을 기록하고 고정 코드로 바꾼다.
func (s *Service) adminFailure(requestID uuid.UUID, err error) error {
	s.logger.Failure("GATEWAY_ADMIN_FAILED", err, "request_id", requestID)

	return errGatewayAdmin
}

// test는 등록한 모델에 짧은 요청을 보낸다. 프로젝트에 속하지 않은 호출이라 프로젝트는 0 UUID로 둔다.
func (s *Service) test(ctx context.Context, requestID uuid.UUID, gatewayName string) error {
	_, err := s.client.Chat(ctx, gateway.Request{
		RequestID: requestID, Model: gatewayName, MaxTokens: testMaxTokens,
		Messages: []gateway.Message{{Role: "user", Content: "Reply with the single word: ok"}},
	})
	if err == nil {
		return nil
	}
	var unavailable *gateway.UnavailableError
	if errors.As(err, &unavailable) {
		return testFailures[unavailable.Reason]
	}

	return errTestFailed
}
