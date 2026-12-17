// Package storage는 SigV4로 서명한 HTTP 요청으로 지정한 bucket의 원본과 분석 결과를 읽고 쓴다.
package storage

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	signer "github.com/aws/aws-sdk-go-v2/aws/signer/v4"

	"folqena/server/internal/config"
)

const (
	requestTimeout = 10 * time.Second
	// 업로드 원본의 최대 크기(src/domain/common/system_settings.py의 MAX_UPLOAD_BYTES 최대치)다.
	// 결과 크기 상한을 낮춘 뒤에도 이전에 저장한 결과를 읽을 수 있게 Python API와 같은 값까지 받는다.
	maxUploadBytes = 10 << 20
	// 저장소에서 동시에 읽을 객체 수. 결과 JSON을 메모리에 모두 올리므로 컨테이너 메모리 안으로 제한한다.
	concurrentReads = 4
)

// Client는 bucket 하나를 읽고 쓴다. 여러 요청에서 동시에 써도 된다.
type Client struct {
	http        *http.Client
	signer      *signer.Signer
	credentials aws.Credentials
	bucketURL   url.URL
	region      string
	limit       int
	slots       chan struct{}
}

// New는 설정한 bucket용 클라이언트를 만든다. 환경변수의 HTTP 프록시는 쓰지 않는다.
func New(settings config.Storage) *Client {
	scheme := "http"
	if settings.UseTLS {
		scheme = "https"
	}

	return &Client{
		http: &http.Client{
			Timeout:   requestTimeout,
			Transport: &http.Transport{MaxIdleConnsPerHost: concurrentReads, IdleConnTimeout: 30 * time.Second},
		},
		signer: signer.NewSigner(func(options *signer.SignerOptions) {
			// S3는 경로를 한 번만 인코딩해 서명한다.
			options.DisableURIPathEscaping = true
		}),
		credentials: aws.Credentials{AccessKeyID: settings.AccessKeyID, SecretAccessKey: settings.SecretAccessKey},
		bucketURL: url.URL{
			Scheme: scheme,
			Host:   net.JoinHostPort(settings.Host, strconv.Itoa(settings.Port)),
			Path:   "/" + settings.Bucket,
		},
		region: settings.Region,
		limit:  max(maxUploadBytes, settings.ResultMaxBytes),
		slots:  make(chan struct{}, concurrentReads),
	}
}

// Read는 객체를 읽어 use에 넘긴다. use가 끝날 때까지 동시 읽기 자리 하나를 차지한다.
// key가 projects/ 아래가 아니거나, 요청이 실패하거나, 크기 상한을 넘으면 use를 부르지 않고 오류를 돌려준다.
func (c *Client) Read(ctx context.Context, key string, use func([]byte) error) error {
	select {
	case c.slots <- struct{}{}:
		defer func() { <-c.slots }()
	case <-ctx.Done():
		return ctx.Err()
	}

	content, err := c.get(ctx, key)
	if err != nil {
		return err
	}

	return use(content)
}

// Write는 객체를 저장한다. 같은 key가 있으면 덮어쓴다. key는 projects/ 아래여야 한다.
func (c *Client) Write(ctx context.Context, key string, content []byte) error {
	response, err := c.send(ctx, http.MethodPut, key, content)
	if err != nil {
		return err
	}

	return response.Body.Close()
}

// get은 객체 bytes를 받는다.
func (c *Client) get(ctx context.Context, key string) ([]byte, error) {
	response, err := c.send(ctx, http.MethodGet, key, nil)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()

	content, err := io.ReadAll(io.LimitReader(response.Body, int64(c.limit)+1))
	if err != nil {
		return nil, fmt.Errorf("read object: %w", err)
	}
	if len(content) > c.limit {
		return nil, errors.New("object exceeds size limit")
	}

	return content, nil
}

// send는 서명한 요청을 보내고 200 응답만 돌려준다. 응답 본문은 호출자가 닫는다.
func (c *Client) send(ctx context.Context, method, key string, body []byte) (*http.Response, error) {
	if !strings.HasPrefix(key, "projects/") {
		return nil, errors.New("object key outside projects/")
	}

	address := c.bucketURL
	address.Path += "/" + key
	request, err := http.NewRequestWithContext(ctx, method, address.String(), bytes.NewReader(body))
	if err != nil {
		return nil, errors.New("invalid object URL")
	}

	digest := sha256.Sum256(body)
	payloadHash := hex.EncodeToString(digest[:])
	request.Header.Set("X-Amz-Content-Sha256", payloadHash)
	if err := c.signer.SignHTTP(ctx, c.credentials, request, payloadHash, "s3", c.region, time.Now()); err != nil {
		return nil, fmt.Errorf("sign object request: %w", err)
	}

	response, err := c.http.Do(request)
	if err != nil {
		return nil, fmt.Errorf("send object request: %w", err)
	}
	if response.StatusCode != http.StatusOK {
		response.Body.Close()
		return nil, fmt.Errorf("object request: status %d", response.StatusCode)
	}

	return response, nil
}
