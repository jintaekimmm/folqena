package search

import (
	"context"

	"github.com/google/uuid"
)

// probeQuery는 검색 준비 확인에만 쓰는 문구다.
const probeQuery = "readiness probe"

// CheckReady는 존재하지 않는 프로젝트로 의미 검색을 한 번 보낸다. 결과는 항상 0건이지만 질문을 벡터로
// 바꿔야 하므로, 검색 엔진이 막 시작해 임베딩 모델을 올리는 중이면 실패한다. DB는 쓰지 않는다.
func (s *Service) CheckReady(ctx context.Context) error {
	_, err := s.client.search(ctx, indexAlias, buildBody(probeQuery, Vector, WholeProject(uuid.New()), nil, nil))

	return asRefusal(ctx, err)
}
