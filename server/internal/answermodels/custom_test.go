package answermodels

import (
	"errors"
	"reflect"
	"strings"
	"testing"
)

// TestCustomValidation은 연결 방식마다 필요한 값과 주소 형식을 확인한다.
func TestCustomValidation(t *testing.T) {
	ollama := Custom{Kind: KindOllama, Scope: ScopeInternal, Model: "qwen3:8b", Host: "model.internal", Port: 11434}
	openAI := Custom{Kind: KindOpenAI, Scope: ScopeExternal, Model: "gpt", BaseURL: "https://api.example.com/v1/", APIKey: "key"}
	claude := Custom{Kind: KindAnthropic, Scope: ScopeExternal, Model: "claude", APIKey: "key"}
	for _, custom := range []Custom{ollama, openAI, claude} {
		if !custom.IsValid() {
			t.Errorf("%s was refused", custom.Kind)
		}
	}

	refused := map[string]func() Custom{
		"model":          func() Custom { c := ollama; c.Model = "a b"; return c },
		"missing host":   func() Custom { c := ollama; c.Host = ""; return c },
		"host with path": func() Custom { c := ollama; c.Host = "a/b"; return c },
		"missing port":   func() Custom { c := ollama; c.Port = 0; return c },
		"missing key":    func() Custom { c := openAI; c.APIKey = ""; return c },
		"long key":       func() Custom { c := openAI; c.APIKey = strings.Repeat("k", 513); return c },
		"missing url":    func() Custom { c := openAI; c.BaseURL = ""; return c },
		"file url":       func() Custom { c := openAI; c.BaseURL = "file:///etc"; return c },
		"url account":    func() Custom { c := openAI; c.BaseURL = "https://user:pw@example.com"; return c },
		"url query":      func() Custom { c := openAI; c.BaseURL = "https://example.com?a=1"; return c },
		"internal claude": func() Custom {
			c := claude
			c.Scope = ScopeInternal
			return c
		},
	}
	for name, change := range refused {
		if change().IsValid() {
			t.Errorf("%s was accepted", name)
		}
	}
}

// TestExternalPolicy는 외부 제공자에 서버 허용과 https가 모두 필요한지 확인한다.
func TestExternalPolicy(t *testing.T) {
	external := Custom{Kind: KindOpenAI, Scope: ScopeExternal, BaseURL: "https://example.com"}
	if err := external.checkPolicy(false); !errors.Is(err, errExternalNotAllowed) {
		t.Errorf("not allowed = %v", err)
	}
	if err := external.checkPolicy(true); err != nil {
		t.Errorf("https = %v", err)
	}
	external.BaseURL = "http://example.com"
	if err := external.checkPolicy(true); !errors.Is(err, errExternalNeedsHTTPS) {
		t.Errorf("http = %v", err)
	}
	external.Scope = ScopeInternal
	if err := external.checkPolicy(false); err != nil {
		t.Errorf("internal = %v", err)
	}
}

// TestGatewayParameters는 연결 방식별 등록 값과, 외부 모델의 비용을 모르는 값으로 두는지 확인한다.
func TestGatewayParameters(t *testing.T) {
	ollama := Custom{Kind: KindOllama, Scope: ScopeInternal, Model: "m", Host: "h", Port: 1, TLS: true}.gatewayParameters()
	want := map[string]any{
		"api_base": "https://h:1", "max_tokens": 1024, "temperature": 0, "timeout": 180, "model": "ollama_chat/m",
		"num_ctx": 16384, "reasoning_effort": "none", "input_cost_per_token": 0, "output_cost_per_token": 0,
	}
	if !reflect.DeepEqual(ollama, want) {
		t.Errorf("ollama = %v, want %v", ollama, want)
	}
	claude := Custom{Kind: KindAnthropic, Scope: ScopeExternal, Model: "m", APIKey: "k"}.gatewayParameters()
	want = map[string]any{
		"api_base": anthropicURL, "max_tokens": 1024, "temperature": 0, "timeout": 180, "model": "anthropic/m",
		"api_key": "k", "drop_params": true,
	}
	if !reflect.DeepEqual(claude, want) {
		t.Errorf("claude = %v, want %v", claude, want)
	}
}

// TestCleanGroups는 공백·중복을 정리하고 단어가 두 개 미만인 묶음을 빼는지 확인한다.
func TestCleanGroups(t *testing.T) {
	long := make([]string, 25)
	for number := range long {
		long[number] = strings.Repeat("가", number+1)
	}
	got := cleanGroups([][]string{{" 출장비 ", "여비  규정", "출장비", " "}, {"하나"}, {}, long})
	want := [][]string{{"출장비", "여비 규정"}, long[:20]}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("groups = %q, want %q", got, want)
	}
}
