package config

import (
	"strings"
	"testing"
)

// setValid는 문서·검색을 켠 올바른 환경변수를 준비한다.
func setValid(t *testing.T) {
	t.Helper()
	for name, value := range map[string]string{
		"APP_ENV": "LOCAL", "ALLOWED_HOSTS": `["localhost"]`, "DB_HOST": "db", "DB_PASSWORD": strings.Repeat("p", 24),
		"DOCUMENTS_ENABLED": "true", "S3_HOST": "garage", "S3_BUCKET": "bucket", "S3_ACCESS_KEY_ID": "id",
		"S3_SECRET_ACCESS_KEY": "secret", "SEARCH_ENABLED": "true", "OPENSEARCH_HOST": "search",
	} {
		t.Setenv(name, value)
	}
}

// TestLoad는 올바른 설정을 받고, 잘못된 값은 변수 이름만 알리며 거부하는지 확인한다.
func TestLoad(t *testing.T) {
	setValid(t)
	settings, err := Load()
	if err != nil || settings.Database.PoolSize != 5 || settings.Search.QueryCacheSize != 1024 || !settings.SecureCookie {
		t.Fatalf("unexpected settings: %v", err)
	}

	for name, value := range map[string]string{
		"APP_ENV": "wrong-value", "ALLOWED_HOSTS": "wrong-value", "DB_HOST": "", "DB_PASSWORD": "wrong-value",
		"DB_PORT": "wrong-value", "S3_BUCKET": "", "SEARCH_ENABLED": "wrong-value", "OPENSEARCH_HOST": "", "SESSION_COOKIE_SECURE": "wrong-value",
	} {
		t.Run(name, func(t *testing.T) {
			setValid(t)
			t.Setenv(name, value)
			_, err := Load()
			if err == nil || strings.Contains(err.Error(), "wrong-value") {
				t.Errorf("unexpected error: %v", err)
			}
		})
	}

	setValid(t)
	t.Setenv("SESSION_COOKIE_SECURE", "false")
	if settings, err := Load(); err != nil || settings.SecureCookie {
		t.Errorf("an internal HTTP setup was rejected: %v", err)
	}
	t.Setenv("APP_ENV", "PRODUCTION")
	if _, err := Load(); err == nil {
		t.Error("an insecure cookie was accepted in PRODUCTION")
	}
}
