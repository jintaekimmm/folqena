package accounts

import (
	"context"
	"errors"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/audit"
	"folqena/server/internal/database/sqlcgen"
)

// NewUser는 만들 계정이다.
type NewUser struct {
	Login         string
	DisplayName   string
	Password      string
	IsSystemAdmin bool
}

// UserChanges는 바꿀 항목이다. nil인 항목은 그대로 둔다.
type UserChanges struct {
	DisplayName   *string
	IsActive      *bool
	IsSystemAdmin *bool
}

// Users는 모든 계정을 로그인 ID 순으로 읽는다.
func (s *Service) Users(ctx context.Context) ([]sqlcgen.User, error) {
	var users []sqlcgen.User
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		users, err = queries.ListUsers(ctx)
		return err
	})

	return users, err
}

// CreateUser는 활성 계정을 만든다. 서버 명령으로 만들면 actorID는 nil이다.
func (s *Service) CreateUser(ctx context.Context, actorID *uuid.UUID, input NewUser) (sqlcgen.User, error) {
	login, err := NormalizeLogin(input.Login)
	if err != nil {
		return sqlcgen.User{}, err
	}
	passwordHash, err := s.hashNewPassword(ctx, input.Password)
	if err != nil {
		return sqlcgen.User{}, err
	}

	var user sqlcgen.User
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		user, err = queries.InsertUser(ctx, sqlcgen.InsertUserParams{
			ID:            uuid.New(),
			Login:         login,
			DisplayName:   strings.TrimSpace(input.DisplayName),
			PasswordHash:  passwordHash,
			IsSystemAdmin: input.IsSystemAdmin,
			Now:           time.Now().UTC(),
		})
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrLoginTaken
		}
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "user.created", ActorUserID: actorID, TargetUserID: &user.ID,
			Detail: audit.Detail{"login": login, "is_system_admin": input.IsSystemAdmin},
		})
	})

	return user, err
}

// UpdateUser는 계정의 이름·활성·시스템 관리자 여부를 바꾼다. 비활성화하면 그 사용자의 세션을 모두 지운다.
// 본인 비활성화와 마지막 활성 시스템 관리자 해제는 거부한다.
func (s *Service) UpdateUser(ctx context.Context, actorID, userID uuid.UUID, changes UserChanges) (sqlcgen.User, error) {
	deactivates := changes.IsActive != nil && !*changes.IsActive
	demotes := changes.IsSystemAdmin != nil && !*changes.IsSystemAdmin
	if deactivates && actorID == userID {
		return sqlcgen.User{}, ErrSelfDeactivation
	}

	detail := audit.Detail{}
	if changes.DisplayName != nil {
		trimmed := strings.TrimSpace(*changes.DisplayName)
		changes.DisplayName = &trimmed
		detail["display_name"] = trimmed
	}
	if changes.IsActive != nil {
		detail["is_active"] = *changes.IsActive
	}
	if changes.IsSystemAdmin != nil {
		detail["is_system_admin"] = *changes.IsSystemAdmin
	}

	var user sqlcgen.User
	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if deactivates || demotes {
			admins, err := queries.LockActiveAdmins(ctx)
			if err != nil {
				return err
			}
			if len(admins) == 1 && admins[0] == userID {
				return ErrLastSystemAdmin
			}
		}

		user, err = queries.UpdateUser(ctx, sqlcgen.UpdateUserParams{
			ID:            userID,
			DisplayName:   changes.DisplayName,
			IsActive:      changes.IsActive,
			IsSystemAdmin: changes.IsSystemAdmin,
			Now:           time.Now().UTC(),
		})
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrUserNotFound
		}
		if err != nil {
			return err
		}

		if deactivates {
			if err := queries.DeleteUserSessions(ctx, sqlcgen.DeleteUserSessionsParams{UserID: userID}); err != nil {
				return err
			}
		}

		return audit.Record(ctx, queries, audit.Event{
			Action: "user.updated", ActorUserID: &actorID, TargetUserID: &userID, Detail: detail,
		})
	})

	return user, err
}

// ChangePassword는 현재 비밀번호를 확인한 뒤 본인 비밀번호를 바꾼다. 지금 세션만 남기고 나머지는 지운다.
func (s *Service) ChangePassword(ctx context.Context, session Session, current, replacement string) error {
	release, err := s.takeHashSlot(ctx)
	if err != nil {
		return err
	}
	matched := passwordMatches(current, session.User.PasswordHash)
	release()
	if !matched {
		return ErrWrongCurrentPassword
	}

	return s.setPassword(ctx, session.User.ID, session.User.ID, &session.ID, "password.changed", replacement)
}

// ResetPassword는 시스템 관리자가 비밀번호를 다시 정한다. 잠금을 풀고 그 사용자의 세션을 모두 지운다.
func (s *Service) ResetPassword(ctx context.Context, actorID, userID uuid.UUID, replacement string) error {
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		_, err := queries.FindUser(ctx, userID)
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrUserNotFound
		}
		return err
	})
	if err != nil {
		return err
	}

	action := "password.reset"
	if actorID == userID {
		action = "password.changed"
	}

	return s.setPassword(ctx, actorID, userID, nil, action, replacement)
}

// setPassword는 새 비밀번호를 저장하고 keepSessionID를 뺀 사용자 세션을 지운다.
func (s *Service) setPassword(ctx context.Context, actorID, userID uuid.UUID, keepSessionID *uuid.UUID,
	action, replacement string) error {
	passwordHash, err := s.hashNewPassword(ctx, replacement)
	if err != nil {
		return err
	}

	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		changed, err := queries.SetPassword(ctx, sqlcgen.SetPasswordParams{
			ID: userID, PasswordHash: passwordHash, Now: time.Now().UTC(),
		})
		if err != nil {
			return err
		}
		if changed == 0 {
			return ErrUserNotFound
		}
		err = queries.DeleteUserSessions(ctx, sqlcgen.DeleteUserSessionsParams{UserID: userID, KeepID: keepSessionID})
		if err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{Action: action, ActorUserID: &actorID, TargetUserID: &userID})
	})
}
