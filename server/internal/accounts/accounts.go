// Package accounts는 로그인·세션·비밀번호와 사용자 계정 변경을 처리한다.
//
// 비밀번호는 scrypt 해시만, 세션 토큰은 SHA-256 해시만 저장한다. 잠금 횟수·시간과 로그인 유지 시간은 관리
// 화면의 시스템 설정을 쓴다. 변경은 감사 기록과 한 트랜잭션으로 저장하며 비밀번호·토큰은 기록하지 않는다.
package accounts

import (
	"net/http"
	"regexp"
	"strings"

	"folqena/server/internal/database"
	"folqena/server/internal/refusal"
)

var (
	// ErrInvalidCredentials는 없는 계정·틀린 비밀번호·비활성 계정이다. 어느 쪽인지 알리지 않는다.
	ErrInvalidCredentials = refusal.New(http.StatusUnauthorized, "INVALID_CREDENTIALS")
	// ErrWrongCurrentPassword는 로그인한 사용자가 현재 비밀번호를 틀린 경우다. 로그인은 유지하므로 403이다.
	ErrWrongCurrentPassword = refusal.New(http.StatusForbidden, "INVALID_CREDENTIALS")
	ErrAccountLocked        = refusal.New(http.StatusLocked, "ACCOUNT_LOCKED")
	ErrInvalidLogin         = refusal.New(http.StatusUnprocessableEntity, "INVALID_LOGIN")
	ErrWeakPassword         = refusal.New(http.StatusUnprocessableEntity, "WEAK_PASSWORD")
	ErrLoginTaken           = refusal.New(http.StatusConflict, "LOGIN_TAKEN")
	ErrLastSystemAdmin      = refusal.New(http.StatusConflict, "LAST_SYSTEM_ADMIN")
	ErrSelfDeactivation     = refusal.New(http.StatusConflict, "SELF_DEACTIVATION")
	ErrUserNotFound         = refusal.New(http.StatusNotFound, "USER_NOT_FOUND")
)

var loginPattern = regexp.MustCompile(`^[a-z0-9._-]{3,64}$`)

// Service는 계정 업무를 처리한다. 여러 요청에서 동시에 써도 된다.
type Service struct {
	store     *database.Store
	hashSlots chan struct{}
	// unknownUserHash는 없는 계정의 로그인도 같은 계산 시간이 걸리게 비교할 해시다.
	unknownUserHash string
}

// NewService는 계정 서비스를 만든다. 비교용 해시를 만드느라 수십 ms가 걸린다.
func NewService(store *database.Store) (*Service, error) {
	unknownUserHash, err := hashPassword(newToken())
	if err != nil {
		return nil, err
	}

	return &Service{
		store:           store,
		hashSlots:       make(chan struct{}, maxConcurrentHashes),
		unknownUserHash: unknownUserHash,
	}, nil
}

// NormalizeLogin은 로그인 ID의 앞뒤 공백을 빼고 소문자로 바꾼다. 형식이 틀리면 ErrInvalidLogin이다.
func NormalizeLogin(raw string) (string, error) {
	login := strings.ToLower(strings.TrimSpace(raw))
	if !loginPattern.MatchString(login) {
		return "", ErrInvalidLogin
	}

	return login, nil
}
