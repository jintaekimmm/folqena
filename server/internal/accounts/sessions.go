package accounts

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/audit"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/systemsettings"
)

const (
	tokenBytes = 32
	// lastSeenInterval보다 오래됐을 때만 마지막 사용 시각을 바꿔 요청마다 쓰지 않게 한다.
	lastSeenInterval = time.Minute
)

// Session은 로그인한 사용자와 세션이다. CSRFToken은 변경 요청의 헤더와 비교한다.
type Session struct {
	ID        uuid.UUID
	CSRFToken string
	User      sqlcgen.User
}

// NewSession은 방금 만든 세션이다. Token 원문은 쿠키로만 보내고 저장하지 않는다.
type NewSession struct {
	Session
	Token     string
	ExpiresAt time.Time
}

// newToken은 URL에 쓸 수 있는 32바이트 난수 문자열을 만든다.
func newToken() string {
	random := make([]byte, tokenBytes)
	// crypto/rand.Read는 실패하면 프로세스를 멈추므로 오류를 돌려주지 않는다.
	_, _ = rand.Read(random)

	return base64.RawURLEncoding.EncodeToString(random)
}

// tokenHash는 세션 토큰을 저장·조회용 SHA-256 16진 문자열로 바꾼다.
func tokenHash(token string) string {
	digest := sha256.Sum256([]byte(token))

	return hex.EncodeToString(digest[:])
}

// Login은 로그인 ID와 비밀번호를 확인하고 세션을 만든다. 실패 횟수·잠금과 감사 기록은 거부할 때도 저장한다.
func (s *Service) Login(ctx context.Context, rawLogin, password string) (NewSession, error) {
	// DB 연결을 잡기 전에 차례를 기다려, 로그인이 몰려도 다른 요청이 쓸 연결을 남긴다.
	release, err := s.takeHashSlot(ctx)
	if err != nil {
		return NewSession{}, err
	}
	defer release()

	var created NewSession
	var refused error
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		settings, _, err := systemsettings.Load(ctx, queries)
		if err != nil {
			return err
		}

		user, err := queries.LockUserByLogin(ctx, strings.ToLower(strings.TrimSpace(rawLogin)))
		if errors.Is(err, pgx.ErrNoRows) {
			passwordMatches(password, s.unknownUserHash)
			refused = ErrInvalidCredentials
			return recordLoginFailure(ctx, queries, nil, "unknown_login")
		}
		if err != nil {
			return err
		}

		now := time.Now().UTC()
		if user.LockedUntil != nil && user.LockedUntil.After(now) {
			refused = ErrAccountLocked
			return recordLoginFailure(ctx, queries, &user.ID, "locked")
		}

		if !passwordMatches(password, user.PasswordHash) {
			refused = ErrInvalidCredentials
			failures, lockedUntil, reason := afterWrongPassword(user, settings.Security, now)
			err := queries.SetLoginFailures(ctx, sqlcgen.SetLoginFailuresParams{
				ID: user.ID, FailedLogins: failures, LockedUntil: lockedUntil,
			})
			if err != nil {
				return err
			}
			return recordLoginFailure(ctx, queries, &user.ID, reason)
		}

		if !user.IsActive {
			refused = ErrInvalidCredentials
			return recordLoginFailure(ctx, queries, &user.ID, "inactive")
		}

		created, err = startSession(ctx, queries, user, settings.Security, now)

		return err
	})
	if err != nil {
		return NewSession{}, err
	}

	return created, refused
}

// afterWrongPassword는 비밀번호를 틀린 뒤의 실패 횟수·잠금 시각과 감사 기록의 이유를 정한다.
func afterWrongPassword(user sqlcgen.User, security systemsettings.Security, now time.Time) (int32, *time.Time, string) {
	failures := user.FailedLogins + 1
	if failures < security.LoginMaxFailures {
		return failures, user.LockedUntil, "wrong_password"
	}

	lockedUntil := now.Add(time.Duration(security.LoginLockMinutes) * time.Minute)

	return 0, &lockedUntil, "locked_now"
}

// recordLoginFailure는 로그인 실패를 감사 기록에 남긴다. 없는 계정이면 userID가 nil이다.
func recordLoginFailure(ctx context.Context, queries *sqlcgen.Queries, userID *uuid.UUID, reason string) error {
	return audit.Record(ctx, queries, audit.Event{
		Action: "login.failed", TargetUserID: userID, Detail: audit.Detail{"reason": reason},
	})
}

// startSession은 실패 횟수를 지우고 새 세션과 로그인 성공 기록을 저장한다.
func startSession(ctx context.Context, queries *sqlcgen.Queries, user sqlcgen.User,
	security systemsettings.Security, now time.Time) (NewSession, error) {
	if err := queries.SetLoginFailures(ctx, sqlcgen.SetLoginFailuresParams{ID: user.ID}); err != nil {
		return NewSession{}, err
	}

	created := NewSession{
		Session:   Session{ID: uuid.New(), CSRFToken: newToken(), User: user},
		Token:     newToken(),
		ExpiresAt: now.AddDate(0, 0, int(security.SessionMaxDays)),
	}
	err := queries.InsertSession(ctx, sqlcgen.InsertSessionParams{
		ID:        created.ID,
		TokenHash: tokenHash(created.Token),
		CsrfToken: created.CSRFToken,
		UserID:    user.ID,
		Now:       now,
		ExpiresAt: created.ExpiresAt,
	})
	if err != nil {
		return NewSession{}, err
	}

	return created, audit.Record(ctx, queries, audit.Event{
		Action: "login.succeeded", ActorUserID: &user.ID, TargetUserID: &user.ID,
	})
}

// FindSession은 쿠키 토큰의 유효한 세션과 활성 사용자를 찾는다. 만료된 세션은 지우고, 마지막 사용 시각은 1분에
// 한 번만 바꾼다. 없거나 만료됐거나 비활성 사용자면 database.ErrNotFound다.
func (s *Service) FindSession(ctx context.Context, token string) (Session, error) {
	var found Session
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		row, err := queries.FindSession(ctx, tokenHash(token))
		if err != nil {
			return err
		}
		settings, _, err := systemsettings.Load(ctx, queries)
		if err != nil {
			return err
		}

		now := time.Now().UTC()
		if sessionExpired(row.UserSession, settings.Security, now) {
			if err := queries.DeleteSession(ctx, row.UserSession.ID); err != nil {
				return err
			}
			return pgx.ErrNoRows
		}
		if !row.User.IsActive {
			return pgx.ErrNoRows
		}

		found = Session{ID: row.UserSession.ID, CSRFToken: row.UserSession.CsrfToken, User: row.User}
		if now.Sub(row.UserSession.LastSeenAt) < lastSeenInterval {
			return nil
		}

		return queries.TouchSession(ctx, sqlcgen.TouchSessionParams{ID: found.ID, Now: now})
	})
	if err != nil {
		return Session{}, err
	}

	return found, nil
}

// sessionExpired는 로그인할 때 정한 만료 시각이나 유휴 로그아웃 시간에 닿았는지 확인한다.
func sessionExpired(session sqlcgen.UserSession, security systemsettings.Security, now time.Time) bool {
	idleLimit := session.LastSeenAt.Add(time.Duration(security.SessionIdleHours) * time.Hour)

	return !session.ExpiresAt.After(now) || !idleLimit.After(now)
}

// Logout은 세션 하나를 지운다.
func (s *Service) Logout(ctx context.Context, sessionID uuid.UUID) error {
	return s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		return queries.DeleteSession(ctx, sessionID)
	})
}

// IsSignedOut은 세션을 찾지 못한 오류인지 확인한다.
func IsSignedOut(err error) bool {
	return errors.Is(err, database.ErrNotFound)
}
