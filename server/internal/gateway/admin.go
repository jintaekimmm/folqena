package gateway

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"slices"
	"sync"
	"time"

	"folqena/server/internal/config"
)

const (
	adminTimeout = 30 * time.Second
	// Gateway의 DB 연결이 잠깐 끊기면 관리 요청이 5xx가 된다. 조회·삭제·변경만 한 번 더 보낸다.
	retryDelay = 2 * time.Second
	newModel   = "/model/new"
)

// ErrAdminFailed는 Gateway 관리 요청이 실패했음을 알린다.
var ErrAdminFailed = errors.New("gateway admin request failed")

// Admin은 관리자 키로 Gateway에 모델을 등록하고 서비스 호출 키의 허용 모델을 바꾼다.
type Admin struct {
	http *http.Client
	base string
	key  string
	// callingKeyHash는 서비스 호출 키의 SHA-256이다. Gateway가 이 값으로 키를 찾으므로 원문을 보내지 않는다.
	callingKeyHash string
	// changes는 모델 변경을 한 번에 하나만 하게 한다. 허용 목록은 읽고 고쳐 쓰기 때문에 겹치면 하나가 사라진다.
	changes sync.Mutex
}

// NewAdmin은 관리자 키로 관리 클라이언트를 만든다.
func NewAdmin(settings config.Answers) *Admin {
	digest := sha256.Sum256([]byte(settings.APIKey))

	return &Admin{
		http:           &http.Client{Timeout: adminTimeout, Transport: &http.Transport{IdleConnTimeout: 30 * time.Second}},
		base:           baseURL(settings),
		key:            settings.MasterKey,
		callingKeyHash: hex.EncodeToString(digest[:]),
	}
}

// Lock은 모델 변경 한 건이 끝날 때까지 다른 변경을 막는다. 돌려준 함수로 푸는 것은 호출자의 책임이다.
func (a *Admin) Lock() (unlock func()) {
	a.changes.Lock()

	return a.changes.Unlock
}

// ReplaceModel은 이름으로 등록한 모델을 지우고, parameters가 nil이 아니면 새로 등록한다.
func (a *Admin) ReplaceModel(ctx context.Context, name string, parameters map[string]any) error {
	var registered struct {
		Data []struct {
			Name string `json:"model_name"`
			Info struct {
				ID string `json:"id"`
				// 웹에서 등록한 모델만 DB에 있다. env로 정한 기본 모델은 지우지 않는다.
				InDatabase bool `json:"db_model"`
			} `json:"model_info"`
		} `json:"data"`
	}
	if err := a.send(ctx, http.MethodGet, "/model/info", nil, &registered); err != nil {
		return err
	}
	for _, model := range registered.Data {
		if model.Name != name || !model.Info.InDatabase {
			continue
		}
		if err := a.send(ctx, http.MethodPost, "/model/delete", map[string]any{"id": model.Info.ID}, nil); err != nil {
			return err
		}
	}
	if parameters == nil {
		return nil
	}

	return a.send(ctx, http.MethodPost, newModel, map[string]any{"model_name": name, "litellm_params": parameters}, nil)
}

// AllowModel은 서비스 호출 키가 부를 수 있는 모델에 이름을 더한다.
func (a *Admin) AllowModel(ctx context.Context, name string) error {
	return a.changeAllowed(ctx, func(names []string) []string {
		if slices.Contains(names, name) {
			return names
		}
		return append(slices.Clone(names), name)
	})
}

// DisallowModel은 서비스 호출 키가 부를 수 있는 모델에서 이름을 뺀다.
func (a *Admin) DisallowModel(ctx context.Context, name string) error {
	return a.changeAllowed(ctx, func(names []string) []string {
		return slices.DeleteFunc(slices.Clone(names), func(allowed string) bool { return allowed == name })
	})
}

// changeAllowed는 허용 모델 목록을 읽고, change의 결과가 다르면 저장한다.
func (a *Admin) changeAllowed(ctx context.Context, change func(names []string) []string) error {
	var key struct {
		Info struct {
			Models []string `json:"models"`
		} `json:"info"`
	}
	path := "/key/info?" + url.Values{"key": {a.callingKeyHash}}.Encode()
	if err := a.send(ctx, http.MethodGet, path, nil, &key); err != nil {
		return err
	}
	if key.Info.Models == nil {
		return fmt.Errorf("%w: key has no model list", ErrAdminFailed)
	}

	changed := change(key.Info.Models)
	if slices.Equal(changed, key.Info.Models) {
		return nil
	}

	return a.send(ctx, http.MethodPost, "/key/update", map[string]any{"key": a.callingKeyHash, "models": changed}, nil)
}

// send는 관리 요청을 보낸다. 연결 실패와 5xx는 한 번 더 보내되, 중복될 수 있는 모델 등록은 다시 보내지 않는다.
func (a *Admin) send(ctx context.Context, method, path string, body, result any) error {
	retryable, err := a.sendOnce(ctx, method, path, body, result)
	if err == nil || !retryable || path == newModel {
		return err
	}

	select {
	case <-time.After(retryDelay):
	case <-ctx.Done():
		return ctx.Err()
	}
	_, err = a.sendOnce(ctx, method, path, body, result)

	return err
}

// sendOnce는 요청을 한 번 보내고 2xx 응답을 result에 담는다. retryable은 다시 보내 볼 만한 실패인지다.
func (a *Admin) sendOnce(ctx context.Context, method, path string, body, result any) (retryable bool, err error) {
	var content io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			return false, err
		}
		content = bytes.NewReader(encoded)
	}
	request, err := http.NewRequestWithContext(ctx, method, a.base+path, content)
	if err != nil {
		return false, fmt.Errorf("%w: invalid request", ErrAdminFailed)
	}
	request.Header.Set("Authorization", "Bearer "+a.key)
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}

	response, err := a.http.Do(request)
	if err != nil {
		return true, fmt.Errorf("%w: unreachable", ErrAdminFailed)
	}
	defer response.Body.Close()
	if response.StatusCode >= http.StatusMultipleChoices {
		return response.StatusCode >= http.StatusInternalServerError, fmt.Errorf("%w: status %d", ErrAdminFailed, response.StatusCode)
	}
	if result == nil {
		return false, nil
	}
	if err := json.NewDecoder(response.Body).Decode(result); err != nil {
		return false, fmt.Errorf("%w: invalid response", ErrAdminFailed)
	}

	return false, nil
}
