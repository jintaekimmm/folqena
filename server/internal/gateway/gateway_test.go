package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/config"
)

const (
	testKey       = "sk-test-calling-key-0123456789abcdef"
	testMasterKey = "sk-test-master-key-0123456789abcdef"
	plainReply    = `{"choices":[{"message":{"content":"ok"}}]}`
)

// settingsFor는 handler를 실행하는 시험용 Gateway의 접속 설정을 만든다. 서버는 검사가 끝나면 닫힌다.
func settingsFor(t *testing.T, handler http.HandlerFunc) config.Answers {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	address, err := url.Parse(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	port, err := strconv.Atoi(address.Port())
	if err != nil {
		t.Fatal(err)
	}

	return config.Answers{Host: address.Hostname(), Port: port, APIKey: testKey, MasterKey: testMasterKey}
}

// question은 시험용 모델 호출 입력을 만든다.
func question() Request {
	return Request{ProjectID: uuid.New(), RequestID: uuid.New(), Model: "local-chat", MaxTokens: 10, Messages: []Message{{Role: "user", Content: "q"}}}
}

// TestChatSendsIdentifiersAndReadsUsage는 요청 본문·헤더와, 잘못된 사용량을 모르는 값으로 두는지 확인한다.
func TestChatSendsIdentifiersAndReadsUsage(t *testing.T) {
	request := question()
	request.Tools = json.RawMessage(`[{"type":"function"}]`)
	replies := []string{
		`{"choices":[{"message":{"content":"답"}}],"usage":{"prompt_tokens":12,"completion_tokens":0}}`,
		`{"choices":[{"message":{"content":null,"tool_calls":[{"id":"c1","function":{"name":"f","arguments":{"a":1}}},{"function":{}}]}}],"usage":{"prompt_tokens":-1,"completion_tokens":"3"}}`,
	}
	calls := 0
	client := NewClient(settingsFor(t, func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Error(err)
		}
		metadata := fmt.Sprintf(`{"project_id":"%s","request_id":"%s"}`, request.ProjectID, request.RequestID)
		if r.Header.Get("Authorization") != "Bearer "+testKey || r.Header.Get("x-litellm-spend-logs-metadata") != metadata {
			t.Errorf("headers = %v", r.Header)
		}
		if body["model"] != "local-chat" || body["temperature"] != 0.0 || body["tools"] == nil || body["stream"] != nil {
			t.Errorf("body = %v", body)
		}
		w.Header().Set("x-litellm-call-id", "call-1")
		w.Header().Set("x-litellm-response-cost", []string{"1.5e-05", "NaN"}[calls])
		_, _ = io.WriteString(w, replies[calls])
		calls++
	}))

	reply, err := client.Chat(context.Background(), request)
	if err != nil || reply.Content != "답" || *reply.PromptTokens != 12 || *reply.CompletionTokens != 0 ||
		*reply.CostUSD != "1.5e-05" || *reply.CallID != "call-1" {
		t.Fatalf("reply = %+v, %v", reply, err)
	}
	reply, err = client.Chat(context.Background(), request)
	if err != nil || reply.PromptTokens != nil || reply.CompletionTokens != nil || reply.CostUSD != nil {
		t.Fatalf("reply = %+v, %v", reply, err)
	}
	if len(reply.ToolCalls) != 1 || reply.ToolCalls[0].Function.Arguments != "{}" {
		t.Fatalf("tool calls = %+v", reply.ToolCalls)
	}
}

// TestFailuresKeepTheirReason은 Gateway 상태별 실패 원인을 확인한다.
func TestFailuresKeepTheirReason(t *testing.T) {
	status := 0
	client := NewClient(settingsFor(t, func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = io.WriteString(w, `{"choices":[]}`)
	}))
	for code, reason := range map[int]Reason{
		200: Unreachable, 400: RequestRejected, 401: AuthFailed, 403: AuthFailed, 404: ModelNotFound, 422: RequestRejected, 500: Unreachable,
	} {
		status = code
		_, err := client.Chat(context.Background(), question())
		var unavailable *UnavailableError
		if !errors.As(err, &unavailable) || unavailable.Reason != reason {
			t.Errorf("status %d: %v, want %s", code, err, reason)
		}
	}
	status = http.StatusTooManyRequests
	if _, err := client.Chat(context.Background(), question()); !errors.Is(err, ErrRateLimited) {
		t.Errorf("status 429: %v", err)
	}
}

// TestStreamJoinsPieces는 조각을 순서대로 넘기고 이어 붙이며 마지막 사용량을 읽는지 확인한다.
func TestStreamJoinsPieces(t *testing.T) {
	client := NewClient(settingsFor(t, func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, ": comment\n\ndata: {\"choices\":[{\"delta\":{\"role\":\"assistant\",\"content\":null}}]}\n\n"+
			"data: {\"choices\":[{\"delta\":{\"content\":\"가\"}}]}\n\ndata: {\"choices\":[{\"delta\":{\"content\":\"나\"}}]}\n\n"+
			"data: {\"choices\":[],\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":2}}\n\ndata: [DONE]\n\n")
	}))
	var pieces []string
	reply, err := client.Stream(context.Background(), question(), func(text string) { pieces = append(pieces, text) })
	if err != nil || reply.Content != "가나" || strings.Join(pieces, "|") != "가|나" || *reply.PromptTokens != 3 || *reply.CompletionTokens != 2 {
		t.Fatalf("reply = %+v, pieces = %q, %v", reply, pieces, err)
	}
}

// TestOneCallAtATime은 여러 요청이 함께 와도 Gateway 호출이 겹치지 않는지 확인한다.
func TestOneCallAtATime(t *testing.T) {
	var active, most atomic.Int32
	client := NewClient(settingsFor(t, func(w http.ResponseWriter, _ *http.Request) {
		most.Store(max(most.Load(), active.Add(1)))
		time.Sleep(20 * time.Millisecond)
		active.Add(-1)
		_, _ = io.WriteString(w, plainReply)
	}))
	failed := make(chan error, 5)
	for range 5 {
		go func() {
			_, err := client.Chat(context.Background(), question())
			failed <- err
		}()
	}
	for range 5 {
		if err := <-failed; err != nil {
			t.Error(err)
		}
	}
	if most.Load() != 1 {
		t.Errorf("concurrent calls = %d", most.Load())
	}
}

// TestCancelledCallKeepsTheSlotUntilTheResponse는 취소한 호출이 응답 헤더를 받을 때까지 연결과 자리를 놓지
// 않고, 그동안 기다리던 다른 요청은 취소로 바로 끝낼 수 있는지 확인한다.
func TestCancelledCallKeepsTheSlotUntilTheResponse(t *testing.T) {
	arrived, release := make(chan struct{}, 2), make(chan struct{})
	client := NewClient(settingsFor(t, func(w http.ResponseWriter, r *http.Request) {
		arrived <- struct{}{}
		select {
		case <-release:
			_, _ = io.WriteString(w, plainReply)
		case <-r.Context().Done():
			t.Error("connection closed before the response")
		}
	}))

	ctx, cancel := context.WithCancel(context.Background())
	first := make(chan error, 1)
	go func() {
		_, err := client.Chat(ctx, question())
		first <- err
	}()
	<-arrived
	cancel()

	waiting, giveUp := context.WithTimeout(context.Background(), 30*time.Millisecond)
	defer giveUp()
	if _, err := client.Chat(waiting, question()); !errors.Is(err, context.DeadlineExceeded) {
		t.Errorf("waiting call = %v", err)
	}
	select {
	case err := <-first:
		t.Fatalf("cancelled call ended before the response: %v", err)
	default:
	}

	close(release)
	if err := <-first; !errors.Is(err, context.Canceled) {
		t.Errorf("cancelled call = %v", err)
	}
	if _, err := client.Chat(context.Background(), question()); err != nil {
		t.Errorf("next call = %v", err)
	}
}

// TestCancelledStreamClosesTheConnection은 조각을 받는 중에 취소하면 연결을 바로 끊는지 확인한다.
func TestCancelledStreamClosesTheConnection(t *testing.T) {
	closed := make(chan struct{})
	client := NewClient(settingsFor(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"가\"}}]}\n\n")
		w.(http.Flusher).Flush()
		<-r.Context().Done()
		close(closed)
	}))
	ctx, cancel := context.WithCancel(context.Background())
	_, err := client.Stream(ctx, question(), func(string) { cancel() })
	if !errors.Is(err, context.Canceled) {
		t.Errorf("stream = %v", err)
	}
	select {
	case <-closed:
	case <-time.After(5 * time.Second):
		t.Error("connection was not closed")
	}
}

// TestAdminReplacesOnlyDatabaseModels는 웹에서 등록한 같은 이름의 모델만 지우고 새로 등록하는지 확인한다.
func TestAdminReplacesOnlyDatabaseModels(t *testing.T) {
	var changes []string
	admin := NewAdmin(settingsFor(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+testMasterKey {
			t.Errorf("authorization = %q", r.Header.Get("Authorization"))
		}
		if r.URL.Path == "/model/info" {
			_, _ = io.WriteString(w, `{"data":[{"model_name":"custom-chat","model_info":{"id":"old","db_model":true}},
				{"model_name":"custom-chat","model_info":{"id":"env","db_model":false}},{"model_name":"other","model_info":{"id":"x","db_model":true}}]}`)
			return
		}
		body, _ := io.ReadAll(r.Body)
		changes = append(changes, r.URL.Path+string(body))
		_, _ = io.WriteString(w, `{}`)
	}))
	if err := admin.ReplaceModel(context.Background(), "custom-chat", map[string]any{"model": "m"}); err != nil {
		t.Fatal(err)
	}
	want := `/model/delete{"id":"old"} /model/new{"litellm_params":{"model":"m"},"model_name":"custom-chat"}`
	if got := strings.Join(changes, " "); got != want {
		t.Errorf("changes = %s, want %s", got, want)
	}
}

// TestAdminRetriesOnlySafeRequests는 일시 실패한 조회는 한 번 더 보내고 모델 등록은 다시 보내지 않는지 확인한다.
func TestAdminRetriesOnlySafeRequests(t *testing.T) {
	calls := map[string]int{}
	admin := NewAdmin(settingsFor(t, func(w http.ResponseWriter, r *http.Request) {
		calls[r.URL.Path]++
		if r.URL.Path == "/model/info" && calls[r.URL.Path] > 1 {
			_, _ = io.WriteString(w, `{"data":[]}`)
			return
		}
		w.WriteHeader(http.StatusInternalServerError)
	}))
	err := admin.ReplaceModel(context.Background(), "custom-chat", map[string]any{})
	if !errors.Is(err, ErrAdminFailed) || calls["/model/info"] != 2 || calls[newModel] != 1 {
		t.Errorf("err = %v, calls = %v", err, calls)
	}
}

// TestAllowedModels는 허용 목록에 이름을 더하고 빼며, 바뀐 것이 없으면 저장하지 않는지 확인한다.
func TestAllowedModels(t *testing.T) {
	names := []string{"local-chat"}
	updates := 0
	var admin *Admin
	admin = NewAdmin(settingsFor(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/key/info" {
			if r.URL.Query().Get("key") != admin.callingKeyHash || strings.Contains(r.URL.RawQuery, testKey) {
				t.Errorf("query = %s", r.URL.RawQuery)
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"info": map[string]any{"models": names}})
			return
		}
		var body struct{ Models []string }
		_ = json.NewDecoder(r.Body).Decode(&body)
		names = body.Models
		updates++
		_, _ = io.WriteString(w, `{}`)
	}))
	ctx := context.Background()
	for _, change := range []func() error{
		func() error { return admin.AllowModel(ctx, "catalog-1") },
		func() error { return admin.AllowModel(ctx, "catalog-1") },
		func() error { return admin.DisallowModel(ctx, "catalog-1") },
		func() error { return admin.DisallowModel(ctx, "catalog-1") },
	} {
		if err := change(); err != nil {
			t.Fatal(err)
		}
	}
	if updates != 2 || strings.Join(names, ",") != "local-chat" {
		t.Errorf("updates = %d, names = %v", updates, names)
	}
}

// TestMessageWithImages는 그림이 있는 메시지만 글과 data URL 조각의 목록으로 바꾸는지 확인한다.
func TestMessageWithImages(t *testing.T) {
	for want, message := range map[string]Message{
		`{"role":"user","content":"q"}`: {Role: "user", Content: "q"},
		`{"role":"user","content":[{"type":"text","text":"q"},{"type":"image_url","image_url":{"url":"data:image/png;base64,AQI="}}]}`: {
			Role: "user", Content: "q", Images: [][]byte{{1, 2}},
		},
	} {
		got, err := json.Marshal([]Message{message})
		if err != nil || string(got) != "["+want+"]" {
			t.Errorf("message = %s, %v, want %s", got, err, want)
		}
	}
}
