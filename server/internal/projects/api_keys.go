package projects

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/audit"
	"folqena/server/internal/database/sqlcgen"
)

const (
	apiKeyPrefix        = "fq_"
	apiKeyRandomBytes   = 32
	apiKeyDisplayLength = 10
	maxKeysPerProject   = 50
)

// NewAPIKey는 만들 키의 이름·역할과 만료까지 일수다. ExpiresInDays가 nil이면 만료하지 않는다.
type NewAPIKey struct {
	Name          string
	Role          Role
	ExpiresInDays *int32
}

// APIKeys는 프로젝트의 키를 최근 만든 순으로 읽는다. 폐기한 키도 포함한다.
func (s *Service) APIKeys(ctx context.Context, projectID uuid.UUID) ([]sqlcgen.ProjectApiKey, error) {
	var keys []sqlcgen.ProjectApiKey
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		keys, err = queries.ListProjectAPIKeys(ctx, projectID)
		return err
	})

	return keys, err
}

// CreateAPIKey는 새 키를 만들고 원문을 함께 돌려준다. 원문은 저장하지 않으므로 다시 볼 수 없다.
func (s *Service) CreateAPIKey(ctx context.Context, access Access, input NewAPIKey) (sqlcgen.ProjectApiKey, string, error) {
	random := make([]byte, apiKeyRandomBytes)
	// crypto/rand.Read는 실패하면 프로세스를 멈추므로 오류를 돌려주지 않는다.
	_, _ = rand.Read(random)
	rawKey := apiKeyPrefix + base64.RawURLEncoding.EncodeToString(random)
	digest := sha256.Sum256([]byte(rawKey))

	now := time.Now().UTC()
	var expiresAt *time.Time
	if input.ExpiresInDays != nil {
		expires := now.AddDate(0, 0, int(*input.ExpiresInDays))
		expiresAt = &expires
	}

	var key sqlcgen.ProjectApiKey
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if _, err := lockProject(ctx, queries, access.ProjectID); err != nil {
			return err
		}
		existing, err := queries.CountUnrevokedAPIKeys(ctx, access.ProjectID)
		if err != nil {
			return err
		}
		if existing >= maxKeysPerProject {
			return ErrAPIKeyLimit
		}

		key, err = queries.InsertAPIKey(ctx, sqlcgen.InsertAPIKeyParams{
			ID:        uuid.New(),
			ProjectID: access.ProjectID,
			Name:      input.Name,
			Prefix:    rawKey[:apiKeyDisplayLength],
			KeyHash:   hex.EncodeToString(digest[:]),
			Role:      string(input.Role),
			CreatedBy: access.UserID,
			CreatedAt: now,
			ExpiresAt: expiresAt,
		})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.api_key_created", ActorUserID: &access.UserID, ProjectID: &access.ProjectID,
			Detail: audit.Detail{"key_id": key.ID, "name": key.Name, "role": key.Role},
		})
	})

	return key, rawKey, err
}

// RevokeAPIKey는 키를 폐기한다. 이미 폐기한 키는 그대로 둔다.
func (s *Service) RevokeAPIKey(ctx context.Context, access Access, keyID uuid.UUID) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		key, err := queries.LockProjectAPIKey(ctx, sqlcgen.LockProjectAPIKeyParams{ID: keyID, ProjectID: access.ProjectID})
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrAPIKeyNotFound
		}
		if err != nil || key.RevokedAt != nil {
			return err
		}

		if err := queries.RevokeAPIKey(ctx, sqlcgen.RevokeAPIKeyParams{ID: keyID, Now: time.Now().UTC()}); err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "project.api_key_revoked", ActorUserID: &access.UserID, ProjectID: &access.ProjectID,
			Detail: audit.Detail{"key_id": keyID, "name": key.Name},
		})
	})
}
