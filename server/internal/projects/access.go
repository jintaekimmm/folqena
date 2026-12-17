// Package projects는 프로젝트·구성원·API 키를 관리하고 사용자의 프로젝트 역할을 확인한다.
//
// 시스템 관리자는 구성원이 아니어도 모든 프로젝트에서 admin이다. 변경은 프로젝트 행을 잠근 트랜잭션에서
// 감사 기록과 함께 저장한다.
package projects

import (
	"context"
	"errors"
	"net/http"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
)

// Role은 프로젝트 안에서 사용자의 역할이다.
type Role string

const (
	Viewer Role = "viewer"
	Member Role = "member"
	Admin  Role = "admin"
)

var roleRanks = map[Role]int{Viewer: 1, Member: 2, Admin: 3}

var (
	// ErrNotFound는 없거나 삭제됐거나 구성원이 아닌 프로젝트다. 어느 쪽인지 알리지 않는다.
	ErrNotFound         = refusal.New(http.StatusNotFound, "PROJECT_NOT_FOUND")
	ErrRoleRequired     = refusal.New(http.StatusForbidden, "PROJECT_ROLE_REQUIRED")
	ErrArchived         = refusal.New(http.StatusConflict, "PROJECT_ARCHIVED")
	ErrNameMismatch     = refusal.New(http.StatusUnprocessableEntity, "PROJECT_NAME_MISMATCH")
	ErrMemberNotFound   = refusal.New(http.StatusNotFound, "MEMBER_NOT_FOUND")
	ErrAlreadyMember    = refusal.New(http.StatusConflict, "ALREADY_MEMBER")
	ErrLastProjectAdmin = refusal.New(http.StatusConflict, "LAST_PROJECT_ADMIN")
	ErrAPIKeyLimit      = refusal.New(http.StatusConflict, "API_KEY_LIMIT")
	ErrAPIKeyNotFound   = refusal.New(http.StatusNotFound, "API_KEY_NOT_FOUND")
	ErrAPIKeyInvalid    = refusal.New(http.StatusUnauthorized, "API_KEY_INVALID")
)

// Access는 프로젝트에서 확인한 사용자의 역할이다.
type Access struct {
	ProjectID uuid.UUID
	UserID    uuid.UUID
	Role      Role
}

// Requirement는 요청에 필요한 조건이다. Writable이면 보관한 프로젝트를 거부한다.
type Requirement struct {
	Minimum  Role
	Writable bool
}

// Service는 프로젝트 업무를 처리한다. 여러 요청에서 동시에 써도 된다.
type Service struct {
	store *database.Store
}

// NewService는 프로젝트 서비스를 만든다.
func NewService(store *database.Store) *Service {
	return &Service{store: store}
}

// allows는 역할이 minimum 이상인지 확인한다(viewer < member < admin).
func (r Role) allows(minimum Role) bool {
	return roleRanks[r] >= roleRanks[minimum]
}

// CheckAccess는 사용자가 프로젝트에서 조건을 만족하는지 확인한다.
func (s *Service) CheckAccess(ctx context.Context, user sqlcgen.User, projectID uuid.UUID, required Requirement) (Access, error) {
	var found sqlcgen.FindProjectAccessRow
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		found, err = queries.FindProjectAccess(ctx, sqlcgen.FindProjectAccessParams{ProjectID: projectID, UserID: user.ID})
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrNotFound
		}
		return err
	})
	if err != nil {
		return Access{}, err
	}

	role, isMember := effectiveRole(user.IsSystemAdmin, found.Role)
	if !isMember {
		return Access{}, ErrNotFound
	}
	if !role.allows(required.Minimum) {
		return Access{}, ErrRoleRequired
	}
	if required.Writable && found.ArchivedAt != nil {
		return Access{}, ErrArchived
	}

	return Access{ProjectID: projectID, UserID: user.ID, Role: role}, nil
}

// effectiveRole은 저장된 구성원 역할에 시스템 관리자 규칙을 적용한다. 볼 수 없는 프로젝트면 false다.
func effectiveRole(isSystemAdmin bool, stored *string) (Role, bool) {
	if isSystemAdmin {
		return Admin, true
	}
	if stored == nil {
		return "", false
	}

	return Role(*stored), true
}

// lockProject는 트랜잭션 동안 프로젝트를 잠근다. 없거나 삭제됐으면 ErrNotFound다.
func lockProject(ctx context.Context, queries *sqlcgen.Queries, projectID uuid.UUID) (sqlcgen.Project, error) {
	project, err := queries.LockProject(ctx, projectID)
	if errors.Is(err, pgx.ErrNoRows) {
		return sqlcgen.Project{}, ErrNotFound
	}

	return project, err
}
