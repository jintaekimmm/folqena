// Package keywords는 질의와 관련된 문서 용어를 고르고, 모델이 제안한 용어를 문서 근거와 대조한다.
//
// 문서 용어는 검색 상위 문단을 프로젝트 전체와 비교해 유난히 많이 나오는 말이고, 부족하면 여러 문단에 나온 말로
// 채운다. 함께 나왔다는 사실만으로 용어 사이의 관계를 단정하지 않는다. 질의·본문·용어는 로그에 남기지 않는다.
package keywords

import (
	"context"
	"net/http"
	"slices"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/answermodels"
	"folqena/server/internal/database"
	"folqena/server/internal/gateway"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
	"folqena/server/internal/search"
	"folqena/server/internal/usage"
)

const (
	// sourceChunks는 용어를 뽑을 상위 문단 수다.
	sourceChunks = 30
	// candidateFactor는 근거 없는 용어를 빼고도 요청 수를 채우도록 더 고르는 배수다.
	candidateFactor     = 3
	suggestionMaxTokens = 768
)

var errModelNotConfigured = refusal.New(http.StatusConflict, "KEYWORD_MODEL_NOT_CONFIGURED")

// Request는 확인한 프로젝트 안의 질의다. Size는 문서 용어의 최대 수이며 모델 제안에는 쓰지 않는다.
type Request struct {
	ID        uuid.UUID
	ProjectID uuid.UUID
	UserID    uuid.UUID
	Query     string
	Size      int
}

// Found는 문서 용어와 용어를 뽑은 문단 수다.
type Found struct {
	SourceChunks int
	Terms        []Term
}

// Suggested는 모델 제안과 자료로 쓴 문단 수, 관측한 토큰 수다. 모델을 부르지 않았으면 토큰은 nil이다.
type Suggested struct {
	SourceChunks     int
	Suggestions      []Suggestion
	PromptTokens     *int32
	CompletionTokens *int32
}

// Service는 연관 키워드를 찾는다.
type Service struct {
	store  *database.Store
	search *search.Service
	models *answermodels.Service
	client *gateway.Client
	logger logging.Logger
}

// NewService는 서비스를 만든다. client는 답변을 쓰지 않는 설치면 nil이고, 그때 Suggest를 부르면 안 된다.
func NewService(
	store *database.Store, searchService *search.Service, models *answermodels.Service, client *gateway.Client, logger logging.Logger,
) *Service {
	return &Service{store: store, search: searchService, models: models, client: client, logger: logger}
}

// Find는 질의와 관련된 문서 용어를 근거와 함께 찾고 실행 한 건을 사용량에 남긴다. 모델을 부르지 않는다.
func (s *Service) Find(ctx context.Context, request Request) (Found, error) {
	started := time.Now()
	var found Found
	err := usage.Track(ctx, s.store, s.logger, request.execution("keywords"), func(*usage.Tracker) error {
		passages, err := s.passages(ctx, request)
		if err != nil || len(passages) == 0 {
			return err
		}
		found.SourceChunks = len(passages)
		found.Terms, err = s.documentTerms(ctx, request, passages)
		return err
	})
	if err != nil {
		return Found{}, err
	}
	s.logger.Event("KEYWORDS_COMPLETED",
		"request_id", request.ID, "total", len(found.Terms), "elapsed_ms", time.Since(started).Milliseconds())

	return found, nil
}

// execution은 사용량에 남길 실행 정보를 만든다.
func (r Request) execution(kind string) usage.Execution {
	return usage.Execution{ID: r.ID, ProjectID: r.ProjectID, UserID: r.UserID, Kind: kind}
}

// passages는 hybrid 검색의 상위 문단을 고른다.
func (s *Service) passages(ctx context.Context, request Request) ([]passage, error) {
	synonyms, err := s.search.Synonyms(ctx, request.ProjectID, request.Query)
	if err != nil {
		return nil, err
	}
	chunks, err := s.search.Chunks(ctx, search.WholeProject(request.ProjectID), request.Query, synonyms)
	if err != nil {
		return nil, err
	}

	return preparePassages(chunks[:min(len(chunks), sourceChunks)]), nil
}

// documentTerms는 두드러진 용어를 고르고, 부족하면 자주 나온 용어로 채운다.
func (s *Service) documentTerms(ctx context.Context, request Request, passages []passage) ([]Term, error) {
	chunks := make([]search.Result, 0, len(passages))
	for _, item := range passages {
		chunks = append(chunks, item.Result)
	}
	candidateSize := request.Size * candidateFactor
	candidates, err := s.search.SignificantTerms(ctx, request.ProjectID, chunks, candidateSize, true)
	if err != nil {
		return nil, err
	}
	if len(candidates) < request.Size {
		// 반복 문구가 많은 소수 문서에 몰리면 후보가 거의 남지 않으므로 반복을 포함해 다시 센다.
		if candidates, err = s.search.SignificantTerms(ctx, request.ProjectID, chunks, candidateSize, false); err != nil {
			return nil, err
		}
	}

	queryTokens, err := s.search.Tokens(ctx, request.Query)
	if err != nil {
		return nil, err
	}
	terms := selectDistinctive(candidates, passages, queryTokens[0], request.Size)
	if len(terms) == request.Size {
		return terms, nil
	}

	chunkTokens, err := s.search.Tokens(ctx, withoutRepeatedLines(passages)...)
	if err != nil {
		return nil, err
	}
	excluded := slices.Clone(queryTokens[0])
	for _, term := range terms {
		excluded = append(excluded, term.Text)
	}

	return append(terms, selectFrequent(chunkTokens, passages, excluded, request.Size-len(terms))...), nil
}

// Suggest는 상위 문단을 자료로 모델의 제안을 받아 문서 근거와 대조한다. 관련 문단이 없으면 모델을 부르지 않는다.
func (s *Service) Suggest(ctx context.Context, request Request) (Suggested, error) {
	started := time.Now()
	var suggested Suggested
	err := usage.Track(ctx, s.store, s.logger, request.execution("keyword_suggestions"), func(run *usage.Tracker) error {
		passages, err := s.passages(ctx, request)
		if err != nil || len(passages) == 0 {
			return err
		}
		choice, err := s.models.ProjectChoice(ctx, request.ProjectID)
		if err != nil {
			return err
		}
		if choice.Model == "" {
			return errModelNotConfigured
		}

		caller := gateway.NewCaller(s.client, run, choice.Model, "KEYWORD")
		reply, err := caller.Ask(ctx, suggestionMessages(request.Query, passages), suggestionMaxTokens, nil)
		if err != nil {
			return err
		}
		suggested = Suggested{
			SourceChunks: len(passages), Suggestions: parseSuggestions(reply.Content),
			PromptTokens: reply.PromptTokens, CompletionTokens: reply.CompletionTokens,
		}
		attachEvidence(suggested.Suggestions, passages)
		return nil
	})
	if err != nil {
		return Suggested{}, err
	}
	s.logger.Event("KEYWORD_SUGGESTIONS_COMPLETED",
		"request_id", request.ID, "total", len(suggested.Suggestions), "elapsed_ms", time.Since(started).Milliseconds())

	return suggested, nil
}
