package search

import (
	"context"
	"net/http"
	"slices"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
)

// maxScopeDocuments는 범위 하나로 검색하는 문서 수 상한이다. OpenSearch의 terms 조건 한도(65,536)보다 작다.
const maxScopeDocuments = 10_000

var errScopeTooLarge = refusal.New(http.StatusUnprocessableEntity, "SEARCH_SCOPE_TOO_LARGE")

// Scope는 검색할 문서를 좁히는 조건이다. 값이 있는 조건을 모두 만족하는 문서만 찾는다.
type Scope struct {
	DocumentIDs []uuid.UUID
	// Tags는 하나라도 붙어 있으면 맞는 것으로 본다.
	Tags []string
	// UploadedFrom은 포함하고 UploadedBefore는 포함하지 않는다.
	UploadedFrom   *time.Time
	UploadedBefore *time.Time
}

// IsEmpty는 조건이 하나도 없는지(프로젝트 전체) 확인한다.
func (s Scope) IsEmpty() bool {
	return len(s.DocumentIDs) == 0 && len(s.Tags) == 0 && s.UploadedFrom == nil && s.UploadedBefore == nil
}

// Area는 검색할 수 있는 프로젝트와 문서다. WholeProject나 Service.Resolve로 만든다.
type Area struct {
	ProjectID uuid.UUID
	isLimited bool
	documents []sqlcgen.FindDocumentsInScopeRow
}

// WholeProject는 프로젝트의 모든 문서다.
func WholeProject(projectID uuid.UUID) Area {
	return Area{ProjectID: projectID}
}

// IsEmpty는 범위를 좁혔는데 맞는 문서가 하나도 없는지 확인한다.
func (a Area) IsEmpty() bool {
	return a.isLimited && len(a.documents) == 0
}

// Filenames는 범위를 좁혔을 때 맞는 문서의 이름을 ID별로 돌려준다.
func (a Area) Filenames() map[uuid.UUID]string {
	names := make(map[uuid.UUID]string, len(a.documents))
	for _, document := range a.documents {
		names[document.ID] = document.Filename
	}

	return names
}

// contains는 문서가 범위에 드는지 확인한다.
func (a Area) contains(documentID uuid.UUID) bool {
	return !a.isLimited || slices.ContainsFunc(a.documents, func(document sqlcgen.FindDocumentsInScopeRow) bool {
		return document.ID == documentID
	})
}

// filters는 키워드와 벡터 후보 단계에 똑같이 넣는 프로젝트·삭제·문서 조건이다.
func (a Area) filters() []any {
	filters := projectFilters(a.ProjectID)
	if !a.isLimited {
		return filters
	}

	ids := make([]string, 0, len(a.documents))
	for _, document := range a.documents {
		ids = append(ids, document.ID.String())
	}

	return append(filters, map[string]any{"terms": map[string]any{"document_id": ids}})
}

// Resolve는 모든 조건에 맞는 문서를 DB에서 찾아 검색 범위를 정한다. 조건이 하나도 없으면 프로젝트 전체다.
//
// 다른 프로젝트의 문서와 삭제했거나 분석이 끝나지 않은 문서는 ID로 골라도 들어가지 않는다.
// 맞는 문서가 너무 많으면 422 SEARCH_SCOPE_TOO_LARGE 거부 오류다.
func (s *Service) Resolve(ctx context.Context, projectID uuid.UUID, scopes ...Scope) (Area, error) {
	area := WholeProject(projectID)
	for _, scope := range scopes {
		if scope.IsEmpty() {
			continue
		}
		found, err := s.resolveOne(ctx, projectID, scope)
		if err != nil {
			return Area{}, err
		}
		found.documents = slices.DeleteFunc(found.documents, func(document sqlcgen.FindDocumentsInScopeRow) bool {
			return !area.contains(document.ID)
		})
		area = found
	}

	return area, nil
}

// resolveOne은 비어 있지 않은 조건 하나에 맞는 문서를 찾는다.
func (s *Service) resolveOne(ctx context.Context, projectID uuid.UUID, scope Scope) (Area, error) {
	conditions := sqlcgen.FindDocumentsInScopeParams{
		ProjectID: projectID, UploadedFrom: scope.UploadedFrom, UploadedBefore: scope.UploadedBefore, RowLimit: maxScopeDocuments + 1,
	}
	// 빈 목록을 그대로 넘기면 "맞는 문서 없음"이 되므로 조건이 있을 때만 넣는다.
	if len(scope.DocumentIDs) > 0 {
		conditions.Ids = scope.DocumentIDs
	}
	if len(scope.Tags) > 0 {
		conditions.Tags = scope.Tags
	}

	area := Area{ProjectID: projectID, isLimited: true}
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		area.documents, err = queries.FindDocumentsInScope(ctx, conditions)
		return err
	})
	if err != nil {
		return Area{}, err
	}
	if len(area.documents) > maxScopeDocuments {
		return Area{}, errScopeTooLarge
	}

	return area, nil
}
