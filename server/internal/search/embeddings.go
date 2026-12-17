package search

import (
	"container/list"
	"context"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	indexAlias = "folqena-chunks"
	// targetLifetime 동안은 alias가 가리키는 인덱스와 질의 모델을 다시 읽지 않는다.
	targetLifetime = 30 * time.Second
)

// target은 alias가 가리키는 실제 인덱스와 그 세대의 질문 임베딩 모델이다.
type target struct {
	index   string
	modelID string
}

type embeddingKey struct {
	modelID string
	text    string
}

type embeddingEntry struct {
	key    embeddingKey
	vector []float32
}

// queryEmbeddings는 질문 벡터를 최근 사용 순으로 최대 capacity개 메모리에 보관한다.
//
// 벡터를 만든 모델과 검색할 인덱스가 어긋나지 않도록 alias가 가리키는 인덱스와 모델을 함께 읽는다.
// 질문 문장과 벡터만 보관하고 검색 결과·권한은 보관하지 않는다. 질문 문장은 기록하지 않는다.
type queryEmbeddings struct {
	client   *client
	capacity int

	mutex     sync.Mutex
	entries   map[embeddingKey]*list.Element
	recent    *list.List
	current   target
	expiresAt time.Time
}

// newQueryEmbeddings는 빈 보관소를 만든다.
func newQueryEmbeddings(client *client, capacity int) *queryEmbeddings {
	return &queryEmbeddings{
		client:   client,
		capacity: capacity,
		entries:  map[embeddingKey]*list.Element{},
		recent:   list.New(),
	}
}

// searchPipelineName은 세대 인덱스 이름에서 그 세대의 검색 pipeline 이름을 만든다.
// 1세대는 세대별 이름을 쓰기 전에 만든 이름을 그대로 쓴다.
func searchPipelineName(index string) (string, error) {
	suffix, matched := strings.CutPrefix(index, indexAlias+"-g")
	generation, err := strconv.ParseUint(suffix, 10, 16)
	if !matched || err != nil || generation < 1 || generation > 9999 {
		return "", fmt.Errorf("%w: index name is not a generation", ErrRejected)
	}

	if generation == 1 {
		return indexAlias + "-search", nil
	}

	return fmt.Sprintf("%s-g%04d-search", indexAlias, generation), nil
}

// target은 검색할 인덱스와 질의 모델을 돌려준다. 읽은 값은 targetLifetime 동안 다시 쓴다.
func (e *queryEmbeddings) target(ctx context.Context) (target, error) {
	e.mutex.Lock()
	current, expiresAt := e.current, e.expiresAt
	e.mutex.Unlock()

	now := time.Now()
	if now.Before(expiresAt) {
		return current, nil
	}

	found, err := e.readTarget(ctx)
	if err != nil {
		return target{}, err
	}

	e.mutex.Lock()
	e.current, e.expiresAt = found, now.Add(targetLifetime)
	e.mutex.Unlock()

	return found, nil
}

// readTarget은 alias와 검색 pipeline을 OpenSearch에서 읽는다.
func (e *queryEmbeddings) readTarget(ctx context.Context) (target, error) {
	// 인덱스 이름 없이 /_alias/{이름}을 물으면 보안 플러그인이 모든 인덱스 권한을 요구한다.
	var aliases map[string]any
	if err := e.client.send(ctx, http.MethodGet, "/"+indexAlias+"/_alias", nil, &aliases); err != nil {
		return target{}, err
	}
	if len(aliases) != 1 {
		return target{}, fmt.Errorf("%w: alias must point to one index", ErrRejected)
	}

	var index string
	for name := range aliases {
		index = name
	}

	pipelineName, err := searchPipelineName(index)
	if err != nil {
		return target{}, err
	}

	var pipelines map[string]struct {
		RequestProcessors []struct {
			Enricher struct {
				DefaultModelID string `json:"default_model_id"`
			} `json:"neural_query_enricher"`
		} `json:"request_processors"`
	}
	if err := e.client.send(ctx, http.MethodGet, "/_search/pipeline/"+pipelineName, nil, &pipelines); err != nil {
		return target{}, err
	}

	for _, processor := range pipelines[pipelineName].RequestProcessors {
		if processor.Enricher.DefaultModelID != "" {
			return target{index: index, modelID: processor.Enricher.DefaultModelID}, nil
		}
	}

	return target{}, fmt.Errorf("%w: query model not found", ErrRejected)
}

// vector는 보관한 질문 벡터를 돌려주고, 없으면 OpenSearch의 모델로 만들어 보관한다.
func (e *queryEmbeddings) vector(ctx context.Context, modelID, text string) ([]float32, error) {
	key := embeddingKey{modelID: modelID, text: text}
	if vector, found := e.cached(key); found {
		return vector, nil
	}

	vector, err := e.predict(ctx, key)
	if err != nil {
		return nil, err
	}
	e.keep(key, vector)

	return vector, nil
}

// predict는 ML Commons 예측 API로 질문 임베딩 하나를 만든다.
func (e *queryEmbeddings) predict(ctx context.Context, key embeddingKey) ([]float32, error) {
	var response struct {
		InferenceResults []struct {
			Output []struct {
				Data []*float32 `json:"data"`
			} `json:"output"`
		} `json:"inference_results"`
	}
	body := map[string]any{"text_docs": []string{key.text}, "target_response": []string{"sentence_embedding"}}
	path := "/_plugins/_ml/_predict/text_embedding/" + key.modelID
	if err := e.client.send(ctx, http.MethodPost, path, body, &response); err != nil {
		return nil, err
	}

	results := response.InferenceResults
	if len(results) == 0 || len(results[0].Output) == 0 || len(results[0].Output[0].Data) == 0 {
		return nil, fmt.Errorf("%w: embedding missing", ErrRejected)
	}

	data := results[0].Output[0].Data
	vector := make([]float32, len(data))
	for position, value := range data {
		if value == nil {
			return nil, fmt.Errorf("%w: embedding has an empty value", ErrRejected)
		}
		vector[position] = *value
	}

	return vector, nil
}

// cached는 보관한 벡터를 찾고 가장 최근에 쓴 것으로 옮긴다.
func (e *queryEmbeddings) cached(key embeddingKey) ([]float32, bool) {
	e.mutex.Lock()
	defer e.mutex.Unlock()

	element, found := e.entries[key]
	if !found {
		return nil, false
	}
	e.recent.MoveToFront(element)

	return element.Value.(embeddingEntry).vector, true
}

// keep은 벡터를 보관하고, 상한을 넘으면 가장 오래 쓰지 않은 것을 버린다.
func (e *queryEmbeddings) keep(key embeddingKey, vector []float32) {
	e.mutex.Lock()
	defer e.mutex.Unlock()

	// 같은 질문이 동시에 들어와 먼저 보관됐으면 그대로 둔다.
	if _, found := e.entries[key]; found {
		return
	}

	e.entries[key] = e.recent.PushFront(embeddingEntry{key: key, vector: vector})
	if e.recent.Len() > e.capacity {
		oldest := e.recent.Remove(e.recent.Back()).(embeddingEntry)
		delete(e.entries, oldest.key)
	}
}
