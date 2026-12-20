package chat

import (
	"encoding/json"
	"net/http"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/refusal"
	"folqena/server/internal/search"
)

// errScopeEmpty는 고른 범위에 검색할 수 있는 문서가 없다는 뜻이다.
var errScopeEmpty = refusal.New(http.StatusConflict, "SEARCH_SCOPE_EMPTY")

// ScopeView는 질문할 때 고른 검색 범위다. 메시지와 함께 저장해 나중에 무엇에서 찾은 답인지 보여 준다.
type ScopeView struct {
	Documents      []ScopeDocument `json:"documents"`
	Tags           []string        `json:"tags"`
	UploadedFrom   *time.Time      `json:"uploaded_from"`
	UploadedBefore *time.Time      `json:"uploaded_before"`
}

// ScopeDocument는 고른 문서와 질문할 때의 파일 이름이다.
type ScopeDocument struct {
	ID       uuid.UUID `json:"id"`
	Filename string    `json:"filename"`
}

// encodeScope는 고른 범위를 저장할 JSON으로 바꾼다. 프로젝트 전체면 nil이다.
// 고른 문서 중 검색할 수 없는 것(삭제했거나 분석 전)은 실제로 찾은 범위가 아니므로 뺀다.
func encodeScope(scope search.Scope, area search.Area) ([]byte, error) {
	if scope.IsEmpty() {
		return nil, nil
	}

	names := area.Filenames()
	view := ScopeView{
		Documents: []ScopeDocument{}, Tags: append([]string{}, scope.Tags...),
		UploadedFrom: scope.UploadedFrom, UploadedBefore: scope.UploadedBefore,
	}
	for _, id := range scope.DocumentIDs {
		if name, found := names[id]; found {
			view.Documents = append(view.Documents, ScopeDocument{ID: id, Filename: name})
		}
	}

	return json.Marshal(view)
}
