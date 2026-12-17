package accounts

import (
	"errors"
	"strings"
	"testing"
	"time"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/systemsettings"
)

// pythonHash는 Python API(hash_password)가 만든 해시다. 기존 계정이 Go 서버에서도 로그인되는지 확인한다.
const pythonHash = "scrypt$32768$8$1$mUy4EBGGcWvFPdoveoyqtw==$2ZHsnHT8IBL88cz1CmnPiOrpbHXAFWGkgsr2ddwFwso="

// TestPasswordHash는 Python이 만든 해시와 새 해시를 확인하고, 틀린 비밀번호와 깨진 해시를 거부하는지 확인한다.
func TestPasswordHash(t *testing.T) {
	const password = "올바른 비밀번호 예시 1234"
	first, err := hashPassword(password)
	if err != nil {
		t.Fatal(err)
	}
	second, err := hashPassword(password)
	if err != nil || first == second || !strings.HasPrefix(first, "scrypt$32768$8$1$") {
		t.Errorf("unexpected hashes: %v", err)
	}
	if !passwordMatches(password, pythonHash) || !passwordMatches(password, first) {
		t.Error("the correct password was rejected")
	}

	for _, stored := range []string{first, pythonHash, "", "plain-text", "scrypt$1$1$1$!!$!!", "scrypt$32768$8$1$$"} {
		if passwordMatches(password+"5", stored) {
			t.Errorf("a wrong password matched %q", stored)
		}
	}
}

// TestAccountPolicy는 로그인 ID 정리와 비밀번호 길이(글자 수 기준)를 확인한다.
func TestAccountPolicy(t *testing.T) {
	if login, err := NormalizeLogin("  Kim.Admin_01 "); err != nil || login != "kim.admin_01" {
		t.Errorf("unexpected login: %q, %v", login, err)
	}
	for _, login := range []string{"ab", "한글아이디", "a b c", strings.Repeat("x", 65), "admin@example", "admin\n."} {
		if _, err := NormalizeLogin(login); !errors.Is(err, ErrInvalidLogin) {
			t.Errorf("%q was accepted", login)
		}
	}

	if checkPasswordPolicy(strings.Repeat("가", 12)) != nil || checkPasswordPolicy(strings.Repeat("가", 128)) != nil {
		t.Error("a valid length was rejected")
	}
	for _, length := range []int{11, 129} {
		if err := checkPasswordPolicy(strings.Repeat("가", length)); !errors.Is(err, ErrWeakPassword) {
			t.Errorf("%d characters were accepted", length)
		}
	}
}

// TestLockoutAndExpiry는 실패 횟수가 상한에 닿으면 잠그고, 유휴·최대 유지 시간에 닿으면 만료하는지 확인한다.
func TestLockoutAndExpiry(t *testing.T) {
	security := systemsettings.Defaults.Security
	now := time.Date(2026, 11, 24, 12, 0, 0, 0, time.UTC)

	failures, lockedUntil, reason := afterWrongPassword(sqlcgen.User{FailedLogins: 3}, security, now)
	if failures != 4 || lockedUntil != nil || reason != "wrong_password" {
		t.Errorf("unexpected fourth failure: %d, %v, %s", failures, lockedUntil, reason)
	}
	failures, lockedUntil, reason = afterWrongPassword(sqlcgen.User{FailedLogins: 4}, security, now)
	if failures != 0 || lockedUntil == nil || !lockedUntil.Equal(now.Add(15*time.Minute)) || reason != "locked_now" {
		t.Errorf("unexpected fifth failure: %d, %v, %s", failures, lockedUntil, reason)
	}

	for _, item := range []struct {
		idle, remaining time.Duration
		expired         bool
	}{
		{time.Hour, time.Hour, false},
		{8 * time.Hour, time.Hour, true},
		{0, 0, true},
	} {
		session := sqlcgen.UserSession{LastSeenAt: now.Add(-item.idle), ExpiresAt: now.Add(item.remaining)}
		if sessionExpired(session, security, now) != item.expired {
			t.Errorf("idle %v, remaining %v: want expired=%v", item.idle, item.remaining, item.expired)
		}
	}
}
