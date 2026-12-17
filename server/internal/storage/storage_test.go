package storage

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"testing"

	"folqena/server/internal/config"
)

// TestReadSignsAndLimits는 서명 헤더와 경로, projects/ 밖 키·실패 상태·크기 상한 거부를 확인한다.
// 실제 Garage의 서명 검증은 통합 검사(docker/test-mcp)가 확인한다.
func TestReadSignsAndLimits(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/bucket/projects/ok.json":
			if !strings.HasPrefix(r.Header.Get("Authorization"), "AWS4-HMAC-SHA256 Credential=id/") {
				w.WriteHeader(http.StatusForbidden)
				return
			}
			_, _ = w.Write([]byte("내용"))
		case "/bucket/projects/large.json":
			_, _ = w.Write(make([]byte, maxUploadBytes+1))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()

	address, err := url.Parse(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	port, err := strconv.Atoi(address.Port())
	if err != nil {
		t.Fatal(err)
	}
	client := New(config.Storage{
		Host: address.Hostname(), Port: port, Region: "garage", Bucket: "bucket", AccessKeyID: "id", SecretAccessKey: "secret",
	})

	var content string
	err = client.Read(context.Background(), "projects/ok.json", func(body []byte) error {
		content = string(body)
		return nil
	})
	if err != nil || content != "내용" {
		t.Errorf("unexpected content %q, %v", content, err)
	}

	for _, key := range []string{"other/ok.json", "projects/missing.json", "projects/large.json"} {
		err := client.Read(context.Background(), key, func([]byte) error {
			t.Errorf("%s was passed to the caller", key)
			return nil
		})
		if err == nil {
			t.Errorf("%s was accepted", key)
		}
	}
}
