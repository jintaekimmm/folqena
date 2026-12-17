package accounts

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"fmt"
	"strconv"
	"strings"
	"unicode/utf8"

	"golang.org/x/crypto/scrypt"
)

const (
	scryptN        = 1 << 15
	scryptR        = 8
	scryptP        = 1
	scryptKeyBytes = 32
	saltBytes      = 16

	passwordMinLength = 12
	passwordMaxLength = 128
	// maxConcurrentHashes는 동시에 계산할 비밀번호 해시 수다. 한 번에 약 32MiB를 쓰므로 로그인 요청이 몰려도
	// 컨테이너 메모리 상한을 넘지 않게 한다.
	maxConcurrentHashes = 2
)

// takeHashSlot은 해시를 계산할 차례를 기다린다. 돌려준 함수로 차례를 넘기는 것은 호출자의 책임이다.
func (s *Service) takeHashSlot(ctx context.Context) (func(), error) {
	select {
	case s.hashSlots <- struct{}{}:
		return func() { <-s.hashSlots }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// hashNewPassword는 정책을 확인한 새 비밀번호의 해시를 차례를 지켜 계산한다.
func (s *Service) hashNewPassword(ctx context.Context, password string) (string, error) {
	if err := checkPasswordPolicy(password); err != nil {
		return "", err
	}

	release, err := s.takeHashSlot(ctx)
	if err != nil {
		return "", err
	}
	defer release()

	return hashPassword(password)
}

// checkPasswordPolicy는 새 비밀번호가 12~128자인지 확인한다.
func checkPasswordPolicy(password string) error {
	length := utf8.RuneCountInString(password)
	if length < passwordMinLength || length > passwordMaxLength {
		return ErrWeakPassword
	}

	return nil
}

// hashPassword는 비밀번호를 무작위 솔트의 scrypt로 해시해 `scrypt$N$r$p$솔트$해시` 문자열로 만든다.
// Python 관리 명령(src/api/services/accounts.py)과 같은 형식이다.
func hashPassword(password string) (string, error) {
	salt := make([]byte, saltBytes)
	// crypto/rand.Read는 실패하면 프로세스를 멈추므로 오류를 돌려주지 않는다.
	_, _ = rand.Read(salt)
	digest, err := scrypt.Key([]byte(password), salt, scryptN, scryptR, scryptP, scryptKeyBytes)
	if err != nil {
		return "", err
	}

	return fmt.Sprintf("scrypt$%d$%d$%d$%s$%s", scryptN, scryptR, scryptP,
		base64.StdEncoding.EncodeToString(salt), base64.StdEncoding.EncodeToString(digest)), nil
}

// passwordMatches는 비밀번호가 저장된 해시와 같은지 상수 시간으로 비교한다. 형식이 틀린 해시는 거짓이다.
func passwordMatches(password, stored string) bool {
	parts := strings.Split(stored, "$")
	if len(parts) != 6 || parts[0] != "scrypt" {
		return false
	}

	n, errN := strconv.Atoi(parts[1])
	r, errR := strconv.Atoi(parts[2])
	p, errP := strconv.Atoi(parts[3])
	salt, errSalt := base64.StdEncoding.DecodeString(parts[4])
	expected, errExpected := base64.StdEncoding.DecodeString(parts[5])
	for _, err := range []error{errN, errR, errP, errSalt, errExpected} {
		if err != nil {
			return false
		}
	}
	if len(expected) != scryptKeyBytes {
		return false
	}

	digest, err := scrypt.Key([]byte(password), salt, n, r, p, scryptKeyBytes)

	return err == nil && subtle.ConstantTimeCompare(digest, expected) == 1
}
