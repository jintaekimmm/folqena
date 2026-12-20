package search

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
)

const (
	aliasPath    = "GET /folqena-chunks/_alias"
	pipelinePath = "GET /_search/pipeline/folqena-chunks-g0002-search"
	predictPath  = "POST /_plugins/_ml/_predict/text_embedding/model-a"
)

// fakeSearch는 "메서드 경로"별 고정 응답을 주고 받은 요청을 기록하는 OpenSearch 대역이다.
func fakeSearch(t *testing.T, responses map[string]string) (*client, *[]string) {
	t.Helper()
	requests := &[]string{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name := r.Method + " " + r.URL.Path
		*requests = append(*requests, name)
		response, found := responses[name]
		if !found {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = w.Write([]byte(response))
	}))
	t.Cleanup(server.Close)

	return &client{http: server.Client(), base: server.URL}, requests
}

// TestEmbeddingsAreReused는 같은 질문의 두 번째 검색이 alias·모델·임베딩을 다시 요청하지 않고,
// 상한을 넘으면 가장 오래 쓰지 않은 질문만 버리는지 확인한다.
func TestEmbeddingsAreReused(t *testing.T) {
	client, requests := fakeSearch(t, map[string]string{
		aliasPath:    `{"folqena-chunks-g0002":{"aliases":{}}}`,
		pipelinePath: `{"folqena-chunks-g0002-search":{"request_processors":[{"neural_query_enricher":{"default_model_id":"model-a"}}]}}`,
		predictPath:  `{"inference_results":[{"output":[{"data":[0.5,-0.25]}]}]}`,
	})
	embeddings := newQueryEmbeddings(client, 2)
	ctx := context.Background()

	ask := func(text string) {
		t.Helper()
		current, err := embeddings.target(ctx)
		if err != nil || current != (target{index: "folqena-chunks-g0002", modelID: "model-a"}) {
			t.Fatalf("unexpected target %v, %v", current, err)
		}
		vector, err := embeddings.vector(ctx, current.modelID, text)
		if err != nil || !slices.Equal(vector, []float32{0.5, -0.25}) {
			t.Fatalf("unexpected vector %v, %v", vector, err)
		}
	}

	ask("가")
	ask("가")
	if expected := []string{aliasPath, pipelinePath, predictPath}; !slices.Equal(*requests, expected) {
		t.Errorf("unexpected requests: %v", *requests)
	}

	ask("나")
	ask("가")
	ask("다")
	*requests = nil
	ask("가")
	if len(*requests) != 0 {
		t.Errorf("recent question was dropped: %v", *requests)
	}
	ask("나")
	if !slices.Equal(*requests, []string{predictPath}) {
		t.Errorf("oldest question was kept: %v", *requests)
	}
}

// TestInvalidSearchSettingsAreRejected는 alias가 여러 인덱스를 가리키거나, 질의 모델이 없거나, 벡터에 빈 값이
// 있으면 거부하는지 확인한다.
func TestInvalidSearchSettingsAreRejected(t *testing.T) {
	alias := `{"folqena-chunks-g0002":{}}`
	for name, responses := range map[string]map[string]string{
		"two indexes": {aliasPath: `{"folqena-chunks-g0001":{},"folqena-chunks-g0002":{}}`},
		"no model":    {aliasPath: alias, pipelinePath: `{"folqena-chunks-g0002-search":{"request_processors":[]}}`},
	} {
		client, _ := fakeSearch(t, responses)
		if _, err := newQueryEmbeddings(client, 1).target(context.Background()); !errors.Is(err, ErrRejected) {
			t.Errorf("%s: %v", name, err)
		}
	}

	for _, response := range []string{`{}`, `{"inference_results":[{"output":[{"data":[]}]}]}`, `{"inference_results":[{"output":[{"data":[1,null]}]}]}`} {
		client, _ := fakeSearch(t, map[string]string{predictPath: response})
		if _, err := newQueryEmbeddings(client, 1).vector(context.Background(), "model-a", "가"); !errors.Is(err, ErrRejected) {
			t.Errorf("%s: %v", response, err)
		}
	}
}

// TestFailuresAreClassified는 응답 상태와 모델 준비 문구로 일시적 실패와 거부를 나누는지 확인한다.
func TestFailuresAreClassified(t *testing.T) {
	for _, item := range []struct {
		status   int
		body     string
		expected error
	}{
		{http.StatusTooManyRequests, "", ErrUnavailable},
		{http.StatusBadGateway, "", ErrUnavailable},
		{http.StatusBadRequest, "Model not ready yet", ErrUnavailable},
		{http.StatusBadRequest, "parsing_exception", ErrRejected},
		{http.StatusOK, "not json", ErrRejected},
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(item.status)
			_, _ = w.Write([]byte(item.body))
		}))
		client := &client{http: server.Client(), base: server.URL}
		if _, err := client.search(context.Background(), indexAlias, map[string]any{}); !errors.Is(err, item.expected) {
			t.Errorf("status %d %q: %v", item.status, item.body, err)
		}
		server.Close()
		if _, err := client.search(context.Background(), indexAlias, map[string]any{}); !errors.Is(err, ErrUnavailable) {
			t.Errorf("closed server: %v", err)
		}
	}
}

// TestCurrentResults는 확인되지 않은 문서·이전 분석 결과를 빼고 같은 본문을 합친 뒤 개수를 제한하는지 확인한다.
func TestCurrentResults(t *testing.T) {
	known, unknown := uuid.New(), uuid.New()
	resultKey := "projects/current.json"
	documents := map[uuid.UUID]sqlcgen.FindSearchableDocumentsRow{known: {ID: known, Filename: "규정.docx", ResultKey: &resultKey}}

	newHit := func(document uuid.UUID, key, content string) hit {
		var item hit
		item.Source.DocumentID = document
		item.Source.ResultKey = key
		item.Source.Body = content
		item.Source.ContentSHA256 = content
		return item
	}
	hits := []hit{
		newHit(unknown, resultKey, "다른 프로젝트"),
		newHit(known, "projects/old.json", "이전 결과"),
		newHit(known, resultKey, "첫째"),
		newHit(known, resultKey, "첫째"),
		newHit(known, resultKey, "둘째"),
		newHit(known, resultKey, "셋째"),
	}

	chunks, dropped := verify(hits, documents)
	if len(dropped) != 2 {
		t.Errorf("expected 2 dropped chunks, got %v", dropped)
	}
	results := collapse(chunks, 2)
	if len(results) != 2 || results[0].Body != "첫째" || results[1].Body != "둘째" {
		t.Fatalf("unexpected results: %v", results)
	}
	if len(results[0].Duplicates) != 1 || len(results[1].Duplicates) != 0 {
		t.Errorf("unexpected duplicates: %v", results)
	}
}

// TestDiskSpace는 노드별 디스크를 더하고, 크기가 빠진 응답을 0으로 보지 않고 거부하는지 확인한다.
func TestDiskSpace(t *testing.T) {
	const statsPath = "GET /_nodes/stats/fs"
	client, _ := fakeSearch(t, map[string]string{statsPath: `{"nodes":{
		"a":{"fs":{"total":{"total_in_bytes":100,"available_in_bytes":40}}},
		"b":{"fs":{"total":{"total_in_bytes":50,"available_in_bytes":0}}}}}`})
	total, free, err := client.diskSpace(context.Background())
	if err != nil || total != 150 || free != 40 {
		t.Errorf("unexpected disk: %d, %d, %v", total, free, err)
	}

	for _, response := range []string{
		`{"nodes":{}}`,
		`{"nodes":{"a":{"fs":{"total":{"total_in_bytes":100}}}}}`,
	} {
		client, _ := fakeSearch(t, map[string]string{statsPath: response})
		if _, _, err := client.diskSpace(context.Background()); !errors.Is(err, ErrRejected) {
			t.Errorf("%s: unexpected error %v", response, err)
		}
	}
}
