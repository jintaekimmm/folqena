// Package answermodels는 답변 모델의 등록과 선택을 처리한다.
//
// 시스템 기본은 서버 설정의 모델(local-chat)이나 관리자가 등록한 모델(custom-chat)이고, 프로젝트는 카탈로그의
// 모델(catalog-…)을 고를 수 있다. 접속 키는 Gateway에만 넘기고 이 서버의 DB에는 유무만 남긴다.
package answermodels

import (
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"

	"folqena/server/internal/refusal"
)

const (
	KindOllama    = "ollama"
	KindOpenAI    = "openai_compatible"
	KindAnthropic = "anthropic"

	ScopeInternal = "internal"
	ScopeExternal = "external"

	// 관리자가 Anthropic 주소를 비우면 쓰는 공식 주소다.
	anthropicURL = "https://api.anthropic.com"

	maxHostLength  = 253
	maxModelLength = 128
	maxURLLength   = 512
	maxKeyLength   = 512
)

var (
	modelPattern = regexp.MustCompile(`^[A-Za-z0-9._:/@+-]+$`)
	hostPattern  = regexp.MustCompile(`^[a-zA-Z0-9.-]+$`)

	errExternalNotAllowed = refusal.New(http.StatusForbidden, "EXTERNAL_UPSTREAM_NOT_ALLOWED")
	errExternalNeedsHTTPS = refusal.New(http.StatusUnprocessableEntity, "EXTERNAL_UPSTREAM_REQUIRES_HTTPS")
)

// Custom은 관리자가 입력한 모델 접속 설정이다. Ollama는 Host·Port·TLS, OpenAI 호환은 BaseURL·APIKey를 쓴다.
// Anthropic은 APIKey를 쓰고 BaseURL이 비어 있으면 공식 주소를 쓴다. String으로 출력하지 않는다(접속 키가 있다).
type Custom struct {
	Kind    string
	Scope   string
	Model   string
	Host    string
	Port    int32
	TLS     bool
	BaseURL string
	APIKey  string
}

// IsValid는 연결 방식에 필요한 값이 있고 형식이 맞는지 확인한다.
func (c Custom) IsValid() bool {
	if len(c.Model) > maxModelLength || !modelPattern.MatchString(c.Model) {
		return false
	}
	if c.Host != "" && (len(c.Host) > maxHostLength || !hostPattern.MatchString(c.Host)) {
		return false
	}
	if c.Kind == KindOllama {
		return c.Host != "" && c.Port != 0
	}
	if c.Kind == KindAnthropic && c.Scope != ScopeExternal {
		return false
	}
	if len(c.BaseURL) > maxURLLength || len(c.APIKey) < 1 || len(c.APIKey) > maxKeyLength {
		return false
	}

	address, err := url.Parse(c.endpoint())
	if err != nil {
		return false
	}
	isWeb := address.Scheme == "http" || address.Scheme == "https"

	return isWeb && address.Hostname() != "" && address.User == nil && address.RawQuery == "" && address.Fragment == ""
}

// endpoint는 Gateway가 접속할 주소를 만든다.
func (c Custom) endpoint() string {
	switch {
	case c.Kind == KindOllama:
		scheme := "http"
		if c.TLS {
			scheme = "https"
		}
		return scheme + "://" + net.JoinHostPort(c.Host, strconv.Itoa(int(c.Port)))
	case c.Kind == KindAnthropic && c.BaseURL == "":
		return anthropicURL
	}

	return strings.TrimRight(c.BaseURL, "/")
}

// checkPolicy는 외부 제공자를 서버 설정이 허용하고 주소가 https인지 확인한다.
func (c Custom) checkPolicy(externalAllowed bool) error {
	switch {
	case c.Scope != ScopeExternal:
		return nil
	case !externalAllowed:
		return errExternalNotAllowed
	case !strings.HasPrefix(c.endpoint(), "https://"):
		return errExternalNeedsHTTPS
	}

	return nil
}

// gatewayParameters는 Gateway에 등록할 litellm_params를 만든다.
func (c Custom) gatewayParameters() map[string]any {
	parameters := map[string]any{"api_base": c.endpoint(), "max_tokens": 1024, "temperature": 0, "timeout": 180}
	switch c.Kind {
	case KindOllama:
		parameters["model"] = "ollama_chat/" + c.Model
		parameters["num_ctx"] = 16384
		parameters["reasoning_effort"] = "none"
	case KindAnthropic:
		parameters["model"] = "anthropic/" + c.Model
	default:
		parameters["model"] = "openai/" + c.Model
	}
	if c.Kind != KindOllama {
		parameters["api_key"] = c.APIKey
		// 모델마다 받는 매개변수가 달라 지원하지 않는 것은 빼고 보낸다.
		parameters["drop_params"] = true
	}
	// 조직 안의 모델은 비용이 없다. 외부 모델은 단가를 정하지 않아 모르는 비용으로 남긴다.
	if c.Scope == ScopeInternal {
		parameters["input_cost_per_token"] = 0
		parameters["output_cost_per_token"] = 0
	}

	return parameters
}
