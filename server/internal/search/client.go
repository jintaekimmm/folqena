// Package search는 프로젝트 문서 chunk를 OpenSearch에서 찾고 PostgreSQL 상태로 다시 확인한다.
package search

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/config"
)

const (
	requestTimeout  = 120 * time.Second
	errorBodyLimit  = 64 << 10
	idleConnections = 32
	// OpenSearch를 재시작한 직후 모델 배포가 끝나기 전에 임베딩 요청이 받는 오류 문구다.
	modelNotReadyReason = "Model not ready"
)

var (
	// ErrUnavailable은 잠시 뒤 다시 시도하면 성공할 수 있는 실패다(연결 실패·429·5xx·모델 준비 중).
	ErrUnavailable = errors.New("search unavailable")
	// ErrRejected는 다시 시도해도 같은 결과가 나올 요청 거부나 잘못된 검색 설정이다.
	ErrRejected = errors.New("search rejected")
)

// hit는 검색 결과 하나의 점수와 저장 필드다.
type hit struct {
	Score  float64 `json:"_score"`
	Source struct {
		DocumentID     uuid.UUID `json:"document_id"`
		ResultKey      string    `json:"result_key"`
		ChunkIndex     int       `json:"chunk_index"`
		Kind           string    `json:"kind"`
		HeadingPath    []string  `json:"heading_path"`
		Body           string    `json:"body"`
		PageNos        []int     `json:"page_nos"`
		SourceRefs     []string  `json:"source_refs"`
		ReviewIssueIDs []string  `json:"review_issue_ids"`
		ContentSHA256  string    `json:"content_sha256"`
		// Deleted는 문단을 ID로 읽을 때만 온다. 검색은 삭제한 문단을 조건으로 뺀다.
		Deleted *bool `json:"deleted"`
	} `json:"_source"`
}

// client는 클라이언트 인증서로 OpenSearch에 JSON 요청을 보낸다.
type client struct {
	http *http.Client
	base string
}

// newClient는 인증서 디렉터리의 CA·클라이언트 인증서를 읽어 상호 TLS 클라이언트를 만든다.
func newClient(settings config.Search) (*client, error) {
	directory := settings.CertsDirectory
	authority, err := os.ReadFile(filepath.Join(directory, "ca.pem"))
	if err != nil {
		return nil, fmt.Errorf("read search CA: %w", err)
	}

	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(authority) {
		return nil, errors.New("search CA has no certificate")
	}

	certificate, err := tls.LoadX509KeyPair(filepath.Join(directory, "client.pem"), filepath.Join(directory, "client-key.pem"))
	if err != nil {
		return nil, fmt.Errorf("read search client certificate: %w", err)
	}

	return &client{
		http: &http.Client{
			Timeout: requestTimeout,
			Transport: &http.Transport{
				TLSClientConfig: &tls.Config{
					MinVersion:   tls.VersionTLS12,
					RootCAs:      roots,
					Certificates: []tls.Certificate{certificate},
				},
				MaxIdleConnsPerHost: idleConnections,
				IdleConnTimeout:     30 * time.Second,
			},
		},
		base: "https://" + net.JoinHostPort(settings.Host, strconv.Itoa(settings.Port)),
	}, nil
}

// send는 요청을 보내고 2xx 응답 JSON을 result에 담는다. body가 nil이면 본문 없이 보낸다.
// 응답 본문은 오류에 넣지 않는다.
func (c *client) send(ctx context.Context, method, path string, body, result any) error {
	var content io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			return fmt.Errorf("encode search request: %w", err)
		}
		content = bytes.NewReader(encoded)
	}

	request, err := http.NewRequestWithContext(ctx, method, c.base+path, content)
	if err != nil {
		return fmt.Errorf("%w: invalid path", ErrRejected)
	}
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}

	response, err := c.http.Do(request)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrUnavailable, err)
	}
	defer response.Body.Close()

	if response.StatusCode >= http.StatusMultipleChoices {
		return responseError(response)
	}

	if err := json.NewDecoder(response.Body).Decode(result); err != nil {
		return fmt.Errorf("%w: invalid response: %w", ErrRejected, err)
	}

	return nil
}

// responseError는 실패 응답을 다시 시도할 수 있는 실패와 거부로 나눈다.
func responseError(response *http.Response) error {
	reason, _ := io.ReadAll(io.LimitReader(response.Body, errorBodyLimit))
	status := response.StatusCode
	retryable := status == http.StatusTooManyRequests || status >= http.StatusInternalServerError ||
		strings.Contains(string(reason), modelNotReadyReason)
	if retryable {
		return fmt.Errorf("%w: status %d", ErrUnavailable, status)
	}

	return fmt.Errorf("%w: status %d", ErrRejected, status)
}

// search는 인덱스(또는 alias)에 검색 요청을 보내 점수 순 결과를 받는다.
func (c *client) search(ctx context.Context, index string, body map[string]any) ([]hit, error) {
	var response struct {
		Hits struct {
			Hits []hit `json:"hits"`
		} `json:"hits"`
	}
	if err := c.send(ctx, http.MethodPost, "/"+index+"/_search", body, &response); err != nil {
		return nil, err
	}

	return response.Hits.Hits, nil
}

// diskSpace는 모든 노드의 데이터 디스크 전체 용량과 남은 용량을 더한다.
func (c *client) diskSpace(ctx context.Context) (total, free int64, err error) {
	var stats struct {
		Nodes map[string]struct {
			FS struct {
				Total struct {
					TotalBytes     *int64 `json:"total_in_bytes"`
					AvailableBytes *int64 `json:"available_in_bytes"`
				} `json:"total"`
			} `json:"fs"`
		} `json:"nodes"`
	}
	if err := c.send(ctx, http.MethodGet, "/_nodes/stats/fs", nil, &stats); err != nil {
		return 0, 0, err
	}

	for _, node := range stats.Nodes {
		disk := node.FS.Total
		if disk.TotalBytes == nil || disk.AvailableBytes == nil {
			return 0, 0, fmt.Errorf("%w: disk size missing", ErrRejected)
		}
		total += *disk.TotalBytes
		free += *disk.AvailableBytes
	}
	if total <= 0 {
		return 0, 0, fmt.Errorf("%w: disk size missing", ErrRejected)
	}

	return total, free, nil
}
