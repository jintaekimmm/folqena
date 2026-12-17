package projects

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/accounts"
	"folqena/server/internal/audit"
	"folqena/server/internal/database/sqlcgen"
)

// ProjectMember는 구성원 한 명의 계정 정보와 역할이다.
type ProjectMember struct {
	UserID      uuid.UUID `json:"user_id"`
	Login       string    `json:"login"`
	DisplayName string    `json:"display_name"`
	IsActive    bool      `json:"is_active"`
	Role        Role      `json:"role"`
}

// Members는 구성원을 로그인 ID 순으로 읽는다.
func (s *Service) Members(ctx context.Context, projectID uuid.UUID) ([]ProjectMember, error) {
	var rows []sqlcgen.ListProjectMembersRow
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		rows, err = queries.ListProjectMembers(ctx, projectID)
		return err
	})
	if err != nil {
		return nil, err
	}

	members := make([]ProjectMember, 0, len(rows))
	for _, row := range rows {
		members = append(members, ProjectMember{
			UserID: row.ID, Login: row.Login, DisplayName: row.DisplayName, IsActive: row.IsActive, Role: Role(row.Role),
		})
	}

	return members, nil
}

// AddMember는 로그인 ID로 찾은 활성 사용자를 구성원으로 더한다.
func (s *Service) AddMember(ctx context.Context, access Access, rawLogin string, role Role) (ProjectMember, error) {
	login, err := accounts.NormalizeLogin(rawLogin)
	if err != nil {
		return ProjectMember{}, err
	}

	var added ProjectMember
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if _, err := lockProject(ctx, queries, access.ProjectID); err != nil {
			return err
		}

		user, err := queries.FindUserByLogin(ctx, login)
		if errors.Is(err, pgx.ErrNoRows) || err == nil && !user.IsActive {
			return accounts.ErrUserNotFound
		}
		if err != nil {
			return err
		}

		inserted, err := queries.InsertProjectMember(ctx, sqlcgen.InsertProjectMemberParams{
			ProjectID: access.ProjectID, UserID: user.ID, Role: string(role), Now: time.Now().UTC(),
		})
		if err != nil {
			return err
		}
		if inserted == 0 {
			return ErrAlreadyMember
		}

		added = ProjectMember{UserID: user.ID, Login: user.Login, DisplayName: user.DisplayName, IsActive: user.IsActive, Role: role}

		return audit.Record(ctx, queries, audit.Event{
			Action: "member.added", ActorUserID: &access.UserID, ProjectID: &access.ProjectID, TargetUserID: &user.ID,
			Detail: audit.Detail{"role": role},
		})
	})

	return added, err
}

// ChangeMemberRole은 구성원의 역할을 바꾼다. 마지막 admin 구성원은 낮출 수 없다.
func (s *Service) ChangeMemberRole(ctx context.Context, access Access, userID uuid.UUID, role Role) (ProjectMember, error) {
	var changed ProjectMember
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		member, err := lockMember(ctx, queries, access.ProjectID, userID, role != Admin)
		if err != nil {
			return err
		}

		err = queries.UpdateProjectMemberRole(ctx, sqlcgen.UpdateProjectMemberRoleParams{
			ProjectID: access.ProjectID, UserID: userID, Role: string(role),
		})
		if err != nil {
			return err
		}

		changed = ProjectMember{
			UserID: userID, Login: member.Login, DisplayName: member.DisplayName, IsActive: member.IsActive, Role: role,
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "member.role_changed", ActorUserID: &access.UserID, ProjectID: &access.ProjectID, TargetUserID: &userID,
			Detail: audit.Detail{"role": role},
		})
	})

	return changed, err
}

// RemoveMember는 구성원을 뺀다. 마지막 admin 구성원은 뺄 수 없다.
func (s *Service) RemoveMember(ctx context.Context, access Access, userID uuid.UUID) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if _, err := lockMember(ctx, queries, access.ProjectID, userID, true); err != nil {
			return err
		}

		err := queries.DeleteProjectMember(ctx, sqlcgen.DeleteProjectMemberParams{ProjectID: access.ProjectID, UserID: userID})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "member.removed", ActorUserID: &access.UserID, ProjectID: &access.ProjectID, TargetUserID: &userID,
		})
	})
}

// lockMember는 프로젝트를 잠그고 구성원을 읽는다. losesAdmin이면 마지막 admin 구성원인 경우 거부한다.
func lockMember(ctx context.Context, queries *sqlcgen.Queries, projectID, userID uuid.UUID, losesAdmin bool) (sqlcgen.FindProjectMemberRow, error) {
	if _, err := lockProject(ctx, queries, projectID); err != nil {
		return sqlcgen.FindProjectMemberRow{}, err
	}

	member, err := queries.FindProjectMember(ctx, sqlcgen.FindProjectMemberParams{ProjectID: projectID, UserID: userID})
	if errors.Is(err, pgx.ErrNoRows) {
		return member, ErrMemberNotFound
	}
	if err != nil || Role(member.Role) != Admin || !losesAdmin {
		return member, err
	}

	admins, err := queries.CountProjectAdmins(ctx, projectID)
	if err != nil {
		return member, err
	}
	if admins <= 1 {
		return member, ErrLastProjectAdmin
	}

	return member, nil
}
