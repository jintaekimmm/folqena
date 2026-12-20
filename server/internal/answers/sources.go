// Package answers는 프로젝트 문서를 근거로 질문에 답한다.
//
// 검색으로 출처를 고르고(rag는 한 번, agentic은 모델이 반복), 번호를 붙여 모델에 넘긴 뒤, 답변의 인용 번호를
// 서버가 다시 확인한다. 유효한 인용이 없으면 모델 문장 대신 근거 부족을 돌려준다. 출처 본문은 자료일 뿐이라
// 그 안의 지시를 따르지 않게 지시하고 출처 경계 표식은 무력화한다. 질문·출처·답변 원문은 로그에 남기지 않는다.
package answers

import (
	"fmt"
	"regexp"
	"strings"

	"github.com/google/uuid"

	"folqena/server/internal/gateway"
	"folqena/server/internal/search"
)

const (
	// neighborSources는 앞뒤 문단을 붙이는 상위 출처 수다.
	neighborSources = 3
	// excerptLength는 모델 없이 보여 주는 문단 발췌의 최대 글자 수다.
	excerptLength = 300
)

// Source는 모델에 넘긴 출처 하나다. Body에는 앞뒤 문단이 붙어 있을 수 있다.
type Source struct {
	ID             string
	Passage        search.Result
	Body           string
	NeighborChunks []int
}

// SourceView는 응답과 대화 기록에 넣는 출처의 위치다. Excerpt는 모델 없이 문단만 보여 줄 때만 있다.
type SourceView struct {
	SourceID       string    `json:"source_id"`
	DocumentID     uuid.UUID `json:"document_id"`
	Filename       string    `json:"filename"`
	DocumentStatus string    `json:"document_status"`
	ChunkIndex     int       `json:"chunk_index"`
	NeighborChunks []int     `json:"neighbor_chunk_indexes"`
	HeadingPath    []string  `json:"heading_path"`
	PageNos        []int     `json:"page_nos"`
	SourceRefs     []string  `json:"source_refs"`
	Excerpt        *string   `json:"excerpt"`
}

// ViewSources는 출처를 응답 모양으로 바꾼다. withExcerpt가 참이면 본문 발췌를 넣는다.
func ViewSources(sources []Source, withExcerpt bool) []SourceView {
	views := make([]SourceView, 0, len(sources))
	for _, source := range sources {
		view := SourceView{
			SourceID:       source.ID,
			DocumentID:     source.Passage.DocumentID,
			Filename:       source.Passage.Filename,
			DocumentStatus: source.Passage.DocumentStatus,
			ChunkIndex:     source.Passage.ChunkIndex,
			NeighborChunks: source.NeighborChunks,
			HeadingPath:    source.Passage.HeadingPath,
			PageNos:        source.Passage.PageNos,
			SourceRefs:     source.Passage.SourceRefs,
		}
		if withExcerpt {
			excerpt := excerptOf(source.Body)
			view.Excerpt = &excerpt
		}
		view.fillEmpty()
		views = append(views, view)
	}

	return views
}

// fillEmpty는 없는 목록을 빈 목록으로 채운다. 예전에 저장한 대화 인용에는 일부 항목이 없다.
func (v *SourceView) fillEmpty() {
	if v.NeighborChunks == nil {
		v.NeighborChunks = []int{}
	}
	if v.HeadingPath == nil {
		v.HeadingPath = []string{}
	}
	if v.PageNos == nil {
		v.PageNos = []int{}
	}
	if v.SourceRefs == nil {
		v.SourceRefs = []string{}
	}
}

// FillEmpty는 저장된 인용의 없는 목록을 빈 목록으로 채운다.
func FillEmpty(views []SourceView) {
	for number := range views {
		views[number].fillEmpty()
	}
}

// excerptOf는 본문의 표를 줄 목록으로, 연속 공백을 하나로 바꾸고 최대 길이에서 자른다.
func excerptOf(body string) string {
	flat := []rune(strings.Join(strings.Fields(flattenTables(body)), " "))
	if len(flat) <= excerptLength {
		return string(flat)
	}

	return strings.TrimRight(string(flat[:excerptLength]), " ") + "…"
}

var boundaryPattern = regexp.MustCompile(`(?i)<(/?)source`)

// neutralize는 자료 안의 출처 경계 표식을 바꿔 출처 밖의 글처럼 읽히지 않게 한다.
func neutralize(text string) string {
	return boundaryPattern.ReplaceAllString(text, "(${1}source")
}

// answerMessages는 지시, 번호를 붙인 출처, 질문으로 모델 입력을 만든다. images는 출처의 원본 페이지 이미지다.
func answerMessages(question string, sources []Source, images [][]byte) []gateway.Message {
	blocks := make([]string, 0, len(sources))
	for _, source := range sources {
		pages := make([]string, 0, len(source.Passage.PageNos))
		for _, page := range source.Passage.PageNos {
			pages = append(pages, fmt.Sprint(page))
		}
		blocks = append(blocks, fmt.Sprintf("<source id=\"%s\" document=\"%s\" pages=\"%s\" heading=\"%s\">\n%s\n</source>",
			source.ID, neutralize(source.Passage.Filename), strings.Join(pages, ","),
			neutralize(strings.Join(source.Passage.HeadingPath, " > ")), neutralize(source.Body)))
	}

	rules := answerPrompt
	if len(images) > 0 {
		rules += pageImagesRule
	}

	return []gateway.Message{
		{Role: "system", Content: rules},
		{Role: "user", Content: "<sources>\n" + strings.Join(blocks, "\n") + "\n</sources>\n\n질문: " + question, Images: images},
	}
}
