// Package database는 PostgreSQL 연결 풀을 만들고, 서버가 쓰는 조회·기록을 제한 시간과 함께 제공한다.
//
// SQL은 db/queries에 있고 sqlcgen은 sqlc가 생성한다. DB 구조는 db/migrations의 새 파일로만 바꾼다.
// 연결은 쿼리마다 풀에서 빌려 바로 돌려주므로, 검색 엔진·저장소를 기다리는 동안 연결을 쥐지 않는다.
package database

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"folqena/server/internal/config"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
)

var (
	// ErrUnavailable은 연결·제한 시간·SQL 실패다. HTTP 503 DATABASE_UNAVAILABLE로 알린다.
	ErrUnavailable = errors.New("database unavailable")
	// errInvalidSettings에는 비밀번호가 섞일 수 있는 원래 오류를 넣지 않는다.
	errInvalidSettings = errors.New("invalid database settings")
	// ErrNotFound는 조건에 맞는 행이 없는 경우다.
	ErrNotFound = errors.New("row not found")
)

// lastUsedInterval보다 오래됐을 때만 키의 마지막 사용 시각을 바꿔 요청마다 쓰지 않게 한다.
const lastUsedInterval = time.Minute

var likeEscaper = strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`)

// Store는 공유 연결 풀과 쿼리 제한 시간을 가진다. 여러 요청에서 동시에 써도 된다.
type Store struct {
	pool    *pgxpool.Pool
	queries *sqlcgen.Queries
	timeout time.Duration
}

// APIKey는 확인한 프로젝트 API 키의 프로젝트·역할과 발급자다.
type APIKey struct {
	ProjectID       uuid.UUID
	CreatedBy       uuid.UUID
	Role            string
	ProjectArchived bool
}

// Run은 사용량에 남길 실행 한 건이다. ErrorCode가 비어 있으면 성공이다.
type Run struct {
	ID        uuid.UUID
	ProjectID uuid.UUID
	UserID    uuid.UUID
	Kind      string
	ErrorCode string
	StartedAt time.Time
	Elapsed   time.Duration
	Calls     []ModelCall
}

// ModelCall은 실행 안의 모델 호출 시도 하나다. 관측하지 못한 토큰·비용은 nil이다.
// Model은 Gateway 공개 이름이며, 저장할 때 등록된 실제 모델 이름으로 바꾼다.
type ModelCall struct {
	Model            string
	GatewayCallID    *string
	ErrorCode        string
	PromptTokens     *int32
	CompletionTokens *int32
	CostUSD          *string
	Latency          time.Duration
}

// Open은 연결 풀을 만든다. 실제 연결은 첫 쿼리 때 맺는다. 다 쓴 뒤 Close는 호출자가 한다.
func Open(ctx context.Context, settings config.Database) (*Store, error) {
	poolConfig, err := pgxpool.ParseConfig(address(settings))
	if err != nil {
		return nil, errInvalidSettings
	}

	poolConfig.MaxConns = int32(settings.PoolSize)
	poolConfig.ConnConfig.ConnectTimeout = settings.Timeout
	poolConfig.ConnConfig.RuntimeParams["application_name"] = "folqena"

	pool, err := pgxpool.NewWithConfig(ctx, poolConfig)
	if err != nil {
		return nil, unavailable(err)
	}

	return &Store{pool: pool, queries: sqlcgen.New(pool), timeout: settings.Timeout}, nil
}

// ConnectionConfig는 풀 없이 직접 연결하는 명령(migrate)의 접속 설정을 만든다.
func ConnectionConfig(settings config.Database) (*pgx.ConnConfig, error) {
	connectionConfig, err := pgx.ParseConfig(address(settings))
	if err != nil {
		return nil, errInvalidSettings
	}
	connectionConfig.ConnectTimeout = settings.Timeout
	connectionConfig.RuntimeParams["application_name"] = "folqena"

	return connectionConfig, nil
}

// address는 접속 정보를 PostgreSQL URL로 만든다. 비밀번호가 들어 있으므로 오류나 로그에 넣지 않는다.
func address(settings config.Database) string {
	location := url.URL{
		Scheme: "postgres",
		User:   url.UserPassword(settings.Username, settings.Password),
		Host:   net.JoinHostPort(settings.Host, strconv.Itoa(settings.Port)),
		Path:   settings.Name,
	}

	return location.String()
}

// Close는 연결 풀을 닫는다.
func (s *Store) Close() {
	s.pool.Close()
}

// Read는 조회를 제한 시간 안에서 실행한다. run은 실행한 쿼리의 오류를 그대로 돌려주면 된다.
func (s *Store) Read(ctx context.Context, run func(ctx context.Context, queries *sqlcgen.Queries) error) error {
	ctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	return classify(run(ctx, s.queries))
}

// Write는 run의 쿼리를 트랜잭션 하나로 실행한다. run이 오류를 돌려주면 모두 되돌린다.
func (s *Store) Write(ctx context.Context, run func(ctx context.Context, queries *sqlcgen.Queries) error) error {
	ctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	return classify(pgx.BeginFunc(ctx, s.pool, func(transaction pgx.Tx) error {
		return run(ctx, s.queries.WithTx(transaction))
	}))
}

// classify는 업무 규칙으로 거부한 오류는 그대로 두고 나머지를 DB 오류로 바꾼다.
func classify(err error) error {
	var refused *refusal.Error
	if err == nil || errors.As(err, &refused) {
		return err
	}

	return unavailable(err)
}

// ContainsPattern은 검색어가 어디든 들어 있는지 찾는 ILIKE 패턴을 만든다. %·_도 글자 그대로 찾는다.
func ContainsPattern(text string) string {
	return "%" + likeEscaper.Replace(text) + "%"
}

// unavailable은 DB 오류를 ErrUnavailable로 감싼다. 행이 없는 경우는 ErrNotFound로 바꾼다.
func unavailable(err error) error {
	if errors.Is(err, pgx.ErrNoRows) {
		return ErrNotFound
	}

	return fmt.Errorf("%w: %w", ErrUnavailable, err)
}

// UsableAPIKey는 해시로 쓸 수 있는 키를 찾고, 마지막 사용 시각이 1분 넘게 지났으면 갱신한다.
// 없거나 폐기·만료됐거나 프로젝트가 삭제됐으면 ErrNotFound다.
func (s *Store) UsableAPIKey(ctx context.Context, keyHash string) (APIKey, error) {
	ctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	now := time.Now().UTC()
	key, err := s.queries.FindUsableAPIKey(ctx, sqlcgen.FindUsableAPIKeyParams{KeyHash: keyHash, Now: now})
	if err != nil {
		return APIKey{}, unavailable(err)
	}

	stale := key.LastUsedAt == nil || key.LastUsedAt.Before(now.Add(-lastUsedInterval))
	if stale {
		if err := s.queries.TouchAPIKey(ctx, sqlcgen.TouchAPIKeyParams{ID: key.ID, Now: now}); err != nil {
			return APIKey{}, unavailable(err)
		}
	}

	return APIKey{
		ProjectID: key.ProjectID, CreatedBy: key.CreatedBy, Role: key.Role, ProjectArchived: key.ProjectArchivedAt != nil,
	}, nil
}

// SearchableDocuments는 ids 중 같은 프로젝트의 삭제하지 않은 분석 완료 문서를 ID별로 돌려준다.
func (s *Store) SearchableDocuments(ctx context.Context, projectID uuid.UUID, ids []uuid.UUID) (map[uuid.UUID]sqlcgen.FindSearchableDocumentsRow, error) {
	ctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	rows, err := s.queries.FindSearchableDocuments(ctx, sqlcgen.FindSearchableDocumentsParams{Ids: ids, ProjectID: projectID})
	if err != nil {
		return nil, unavailable(err)
	}

	documents := make(map[uuid.UUID]sqlcgen.FindSearchableDocumentsRow, len(rows))
	for _, row := range rows {
		documents[row.ID] = row
	}

	return documents, nil
}

// Synonyms는 프로젝트 동의어 묶음을 읽는다. 설정이 없으면 빈 목록이다.
func (s *Store) Synonyms(ctx context.Context, projectID uuid.UUID) ([][]string, error) {
	ctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	raw, err := s.queries.FindProjectSynonyms(ctx, projectID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, unavailable(err)
	}

	var groups [][]string
	if err := json.Unmarshal(raw, &groups); err != nil {
		return nil, fmt.Errorf("decode synonyms: %w", err)
	}

	return groups, nil
}

// RecordRun은 실행 한 건과 모델 호출 시도를 사용량에 저장한다. 요청이 취소돼도 기록은 남도록 취소만 무시한다.
func (s *Store) RecordRun(ctx context.Context, run Run) error {
	return s.Write(context.WithoutCancel(ctx), func(ctx context.Context, queries *sqlcgen.Queries) error {
		status, errorCode := outcome(run.ErrorCode)
		err := queries.InsertUsageRun(ctx, sqlcgen.InsertUsageRunParams{
			ID:        run.ID,
			ProjectID: run.ProjectID,
			UserID:    &run.UserID,
			Kind:      run.Kind,
			Status:    status,
			ErrorCode: errorCode,
			ElapsedMs: int32(run.Elapsed.Milliseconds()),
			StartedAt: run.StartedAt,
		})
		if err != nil || len(run.Calls) == 0 {
			return err
		}

		return recordCalls(ctx, queries, run)
	})
}

// outcome은 오류 코드로 저장할 상태를 정한다. 빈 코드는 성공이다.
func outcome(code string) (status string, errorCode *string) {
	if code == "" {
		return "succeeded", nil
	}

	return "failed", &code
}

// recordCalls는 모델 호출 시도를 순서대로 저장한다.
func recordCalls(ctx context.Context, queries *sqlcgen.Queries, run Run) error {
	aliases := make([]string, 0, len(run.Calls))
	for _, call := range run.Calls {
		aliases = append(aliases, call.Model)
	}
	rows, err := queries.ListUsageModelNames(ctx, aliases)
	if err != nil {
		return err
	}
	names := map[string]string{}
	for _, row := range rows {
		names[row.GatewayName] = row.Model
	}

	for number, call := range run.Calls {
		model, known := names[call.Model]
		if !known {
			model = call.Model
		}
		status, errorCode := outcome(call.ErrorCode)
		err := queries.InsertUsageModelCall(ctx, sqlcgen.InsertUsageModelCallParams{
			ID:               uuid.New(),
			RunID:            run.ID,
			Attempt:          int32(number + 1),
			Model:            model,
			GatewayCallID:    call.GatewayCallID,
			Status:           status,
			ErrorCode:        errorCode,
			PromptTokens:     call.PromptTokens,
			CompletionTokens: call.CompletionTokens,
			CostUsd:          call.CostUSD,
			LatencyMs:        int32(call.Latency.Milliseconds()),
			CreatedAt:        run.StartedAt,
		})
		if err != nil {
			return err
		}
	}

	return nil
}
