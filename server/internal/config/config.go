// Package config는 프로세스 환경변수에서 Go 서버 설정을 읽고 검증한다.
//
// 변수 이름·기본값·허용 범위는 Python API(src/domain/common/config.py, src/api/config.py)와 같다.
// env 파일은 읽지 않는다(Compose가 환경변수로 넘긴다). 오류 문구에는 변수 이름만 넣고 값은 넣지 않는다.
package config

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strconv"
	"time"
)

const minPasswordLength = 24

// Database는 PostgreSQL 접속 정보와 연결 수·제한 시간이다.
type Database struct {
	Host     string
	Port     int
	Name     string
	Username string
	Password string
	PoolSize int
	Timeout  time.Duration
}

// Storage는 S3 호환 저장소(Garage)의 bucket 하나에 접속하는 정보다.
type Storage struct {
	Host            string
	Port            int
	UseTLS          bool
	Region          string
	Bucket          string
	AccessKeyID     string
	SecretAccessKey string
	ResultMaxBytes  int
}

// Search는 OpenSearch 접속 정보와 질문 임베딩 보관 개수다.
type Search struct {
	Enabled        bool
	Host           string
	Port           int
	CertsDirectory string
	QueryCacheSize int
}

// Settings는 서버 실행에 필요한 모든 설정이다.
type Settings struct {
	Environment      string
	AllowedHosts     []string
	DocumentsEnabled bool
	LogErrorMessages bool
	// SecureCookie는 세션 쿠키의 Secure 속성이다. HTTPS 프록시 없는 내부 검사에서만 끈다.
	SecureCookie bool
	// HeartbeatMaxAge 안에 신호를 보낸 worker를 응답 중으로 본다.
	HeartbeatMaxAge time.Duration
	Database        Database
	Storage         Storage
	Search          Search
}

// reader는 환경변수를 읽으면서 잘못된 변수 이름을 모은다.
type reader struct {
	problems []error
}

// reject는 값 없이 변수 이름과 조건만 오류로 남긴다.
func (r *reader) reject(name, condition string) {
	r.problems = append(r.problems, fmt.Errorf("%s %s", name, condition))
}

// text는 문자열 변수를 읽는다. 비어 있으면 fallback을 쓴다.
func (r *reader) text(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}

	return fallback
}

// required는 비어 있으면 안 되는 문자열 변수를 읽는다.
func (r *reader) required(name string) string {
	value := os.Getenv(name)
	if value == "" {
		r.reject(name, "is required")
	}

	return value
}

// number는 minimum 이상 maximum 이하의 정수 변수를 읽는다. 비어 있으면 fallback을 쓴다.
func (r *reader) number(name string, fallback, minimum, maximum int) int {
	raw := os.Getenv(name)
	if raw == "" {
		return fallback
	}

	value, err := strconv.Atoi(raw)
	if err != nil || value < minimum || value > maximum {
		r.reject(name, fmt.Sprintf("must be an integer from %d to %d", minimum, maximum))
		return fallback
	}

	return value
}

// flag는 true·false 변수를 읽는다. 비어 있으면 fallback을 쓴다.
func (r *reader) flag(name string, fallback bool) bool {
	raw := os.Getenv(name)
	if raw == "" {
		return fallback
	}

	value, err := strconv.ParseBool(raw)
	if err != nil {
		r.reject(name, "must be true or false")
	}

	return value
}

// hosts는 JSON 문자열 배열로 적은 허용 호스트를 읽는다.
func (r *reader) hosts(name string) []string {
	var hosts []string
	if err := json.Unmarshal([]byte(os.Getenv(name)), &hosts); err != nil || len(hosts) == 0 {
		r.reject(name, "must be a JSON array with at least one host")
	}

	return hosts
}

// Load는 환경변수를 읽어 검증한 설정을 돌려준다. 잘못된 변수가 있으면 모두 모아 오류로 알린다.
func Load() (Settings, error) {
	r := &reader{}
	settings := Settings{
		Environment:      r.text("APP_ENV", "PRODUCTION"),
		AllowedHosts:     r.hosts("ALLOWED_HOSTS"),
		DocumentsEnabled: r.flag("DOCUMENTS_ENABLED", false),
		LogErrorMessages: os.Getenv("LOG_EXCEPTION_MESSAGES") == "true",
		SecureCookie:     r.flag("SESSION_COOKIE_SECURE", true),
		HeartbeatMaxAge:  time.Duration(r.number("HEARTBEAT_MAX_AGE_SECONDS", 45, 5, 300)) * time.Second,
		Database: Database{
			Host:     r.required("DB_HOST"),
			Port:     r.number("DB_PORT", 5432, 1, 65535),
			Name:     r.text("DB_NAME", "folqena"),
			Username: r.text("DB_USERNAME", "folqena_app"),
			Password: r.required("DB_PASSWORD"),
			PoolSize: r.number("DB_POOL_SIZE", 5, 1, 20),
			Timeout:  time.Duration(r.number("DB_TIMEOUT_SECONDS", 5, 1, 30)) * time.Second,
		},
		Storage: Storage{
			Host:            os.Getenv("S3_HOST"),
			Port:            r.number("S3_PORT", 3900, 1, 65535),
			UseTLS:          r.flag("S3_USE_TLS", false),
			Region:          r.text("S3_REGION", "garage"),
			Bucket:          os.Getenv("S3_BUCKET"),
			AccessKeyID:     os.Getenv("S3_ACCESS_KEY_ID"),
			SecretAccessKey: os.Getenv("S3_SECRET_ACCESS_KEY"),
			ResultMaxBytes:  r.number("DOCUMENT_RESULT_MAX_BYTES", 8<<20, 1024, 16<<20),
		},
		Search: Search{
			Enabled:        r.flag("SEARCH_ENABLED", false),
			Host:           os.Getenv("OPENSEARCH_HOST"),
			Port:           r.number("OPENSEARCH_PORT", 9200, 1, 65535),
			CertsDirectory: r.text("OPENSEARCH_CLIENT_CERTS_DIR", "/run/search-client"),
			QueryCacheSize: r.number("SEARCH_QUERY_CACHE_SIZE", 1024, 0, 100_000),
		},
	}
	r.validatePolicy(settings)

	return settings, errors.Join(r.problems...)
}

// validatePolicy는 변수 여러 개를 함께 봐야 하는 조건을 검사한다.
func (r *reader) validatePolicy(settings Settings) {
	switch settings.Environment {
	case "LOCAL", "DEVELOPMENT", "PRODUCTION":
	default:
		r.reject("APP_ENV", "must be LOCAL, DEVELOPMENT, or PRODUCTION")
	}

	if settings.Environment == "PRODUCTION" && !settings.SecureCookie {
		r.reject("SESSION_COOKIE_SECURE", "must be true in PRODUCTION")
	}

	if password := settings.Database.Password; password != "" && len(password) < minPasswordLength {
		r.reject("DB_PASSWORD", fmt.Sprintf("must have at least %d characters", minPasswordLength))
	}

	storage := settings.Storage
	storageReady := storage.Host != "" && storage.Bucket != "" && storage.AccessKeyID != "" && storage.SecretAccessKey != ""
	if settings.DocumentsEnabled && !storageReady {
		r.reject("DOCUMENTS_ENABLED", "requires S3_HOST, S3_BUCKET, S3_ACCESS_KEY_ID, and S3_SECRET_ACCESS_KEY")
	}

	if settings.Search.Enabled && (!settings.DocumentsEnabled || settings.Search.Host == "") {
		r.reject("SEARCH_ENABLED", "requires DOCUMENTS_ENABLED=true and OPENSEARCH_HOST")
	}
}
