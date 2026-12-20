// Package compare는 분석을 마친 두 문서를 조·문단·표 행 단위로 맞춰 바뀐 곳을 찾는다.
//
// 모델을 쓰지 않고 worker가 저장한 분석 결과만 읽는다. 비교 결과는 저장하지 않는다.
// 프로젝트 권한은 호출자가 먼저 확인한다.
package compare

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/documents"
	"folqena/server/internal/logging"
	"folqena/server/internal/preview"
	"folqena/server/internal/refusal"
)

const (
	// maxCharacters는 문서 하나에서 비교하는 글자 수 상한이다. 넘으면 비교하지 않는다.
	maxCharacters = 400_000
	// maxTableCells는 표 하나를 행으로 펼 때의 칸 수 상한이다.
	maxTableCells = 1_000_000
	// timeLimit은 비교 한 번의 최대 시간이다. 내용이 거의 다른 큰 문서끼리는 맞춰 볼 조합이 많다.
	timeLimit = 20 * time.Second
	// maxChanges는 응답에 담는 바뀐 곳의 최대 수다. 전체 수는 따로 알린다.
	maxChanges = 1000
)

var (
	errSameDocument = refusal.New(http.StatusBadRequest, "COMPARISON_SAME_DOCUMENT")
	errNoText       = refusal.New(http.StatusConflict, "COMPARISON_TEXT_REQUIRED")
	errTooLarge     = refusal.New(http.StatusUnprocessableEntity, "COMPARISON_TOO_LARGE")
	errInvalid      = refusal.New(http.StatusServiceUnavailable, "RESULT_INVALID")
)

// Source는 글의 출처다. PageNos는 쪽이 없는 형식(DOCX 등)이면 비어 있다.
type Source struct {
	PageNos    []int    `json:"page_nos"`
	SourceRefs []string `json:"source_refs"`
}

// Change는 바뀐 곳 하나다. 추가된 곳은 Before가, 삭제된 곳은 After가 비어 있다.
type Change struct {
	// Section은 바뀐 곳이 든 조나 제목이다. 첫 제목 앞의 글이면 비어 있다.
	Section      string `json:"section"`
	Before       string `json:"before"`
	After        string `json:"after"`
	BeforeSource Source `json:"before_source"`
	AfterSource  Source `json:"after_source"`
}

// UncheckedTable은 칸을 제대로 읽지 못해 비교하지 않은 표가 있는 곳이다.
type UncheckedTable struct {
	Section      string `json:"section"`
	BeforeSource Source `json:"before_source"`
	AfterSource  Source `json:"after_source"`
}

// Result는 두 문서를 비교한 결과다.
type Result struct {
	Changes []Change
	// Total은 상한으로 자르기 전의 바뀐 곳 수다.
	Total           int
	UncheckedTables []UncheckedTable
	// Approximate는 쪽을 보고 문단을 나눈 문서(PDF·이미지)가 있어 잘못 찾은 곳이 섞일 수 있다는 뜻이다.
	Approximate bool
}

// Service는 문서 비교를 실행한다. 여러 요청에서 동시에 써도 되며, 계산은 한 번에 하나씩 한다.
type Service struct {
	documents *documents.Service
	logger    logging.Logger
	running   chan struct{}
}

// NewService는 문서 비교 서비스를 만든다.
func NewService(documents *documents.Service, logger logging.Logger) *Service {
	return &Service{documents: documents, logger: logger, running: make(chan struct{}, 1)}
}

// Compare는 before에서 after로 바뀐 곳을 문서 순서로 돌려준다.
//
// 분석을 마치지 않은 문서, 글자가 없는 문서, 상한을 넘는 문서는 고정 코드로 거부한다.
func (s *Service) Compare(ctx context.Context, requestID uuid.UUID, before, after sqlcgen.Document) (Result, error) {
	if before.ID == after.ID {
		return Result{}, errSameDocument
	}

	ctx, cancel := context.WithTimeout(ctx, timeLimit)
	defer cancel()
	select {
	case s.running <- struct{}{}:
		defer func() { <-s.running }()
	case <-ctx.Done():
		return Result{}, tooLargeOr(ctx)
	}

	started := time.Now()
	oldBlocks, err := s.readBlocks(ctx, before)
	if err != nil {
		return Result{}, err
	}
	newBlocks, err := s.readBlocks(ctx, after)
	if err != nil {
		return Result{}, err
	}

	result, err := compareBlocks(ctx, oldBlocks, newBlocks)
	if err != nil {
		return Result{}, tooLargeOr(ctx)
	}
	result.Approximate = preview.Supports(before.Filename) || preview.Supports(after.Filename)
	s.logger.Event("DOCUMENTS_COMPARED", "request_id", requestID, "before_document_id", before.ID, "after_document_id", after.ID,
		"changes", result.Total, "unchecked_tables", len(result.UncheckedTables), "duration_ms", time.Since(started).Milliseconds())

	return result, nil
}

// tooLargeOr는 시간 상한에 걸렸으면 고정 코드로, 요청이 끊겼으면 그 오류로 바꾼다.
func tooLargeOr(ctx context.Context) error {
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return errTooLarge
	}

	return ctx.Err()
}

// block은 분석 결과의 읽기 본문 블록 하나다. rows는 표일 때만 있다.
type block struct {
	kind    string
	text    string
	rows    [][]string
	source  Source
	isPaged bool
}

// tableData는 저장된 표다. 끝 번호는 포함하지 않는다.
type tableData struct {
	Rows    int `json:"num_rows"`
	Columns int `json:"num_cols"`
	Cells   []struct {
		Text        string `json:"text"`
		StartRow    int    `json:"start_row_offset_idx"`
		EndRow      int    `json:"end_row_offset_idx"`
		StartColumn int    `json:"start_col_offset_idx"`
		EndColumn   int    `json:"end_col_offset_idx"`
	} `json:"table_cells"`
}

// toRows는 칸 목록을 행으로 편다. 합친 칸의 글은 그 칸이 덮는 모든 자리에 넣는다.
// 격자(grid) 항목은 형식에 따라 저장되지 않으므로 쓰지 않는다.
func (t tableData) toRows() ([][]string, error) {
	if t.Rows < 0 || t.Columns < 0 {
		return nil, errInvalid
	}
	if t.Columns > 0 && t.Rows > maxTableCells/t.Columns {
		return nil, errTooLarge
	}

	rows := make([][]string, t.Rows)
	for index := range rows {
		rows[index] = make([]string, t.Columns)
	}
	for _, cell := range t.Cells {
		if cell.StartRow < 0 || cell.StartColumn < 0 {
			return nil, errInvalid
		}
		for row := cell.StartRow; row < min(cell.EndRow, t.Rows); row++ {
			for column := cell.StartColumn; column < min(cell.EndColumn, t.Columns); column++ {
				rows[row][column] = strings.TrimSpace(cell.Text)
			}
		}
	}

	return rows, nil
}

// storedResult는 저장된 분석 결과에서 비교에 쓰는 항목이다.
type storedResult struct {
	Reading *struct {
		Blocks []struct {
			Kind       string   `json:"kind"`
			Text       string   `json:"text"`
			PageNos    []int    `json:"page_nos"`
			SourceRefs []string `json:"source_refs"`
		} `json:"blocks"`
	} `json:"reading"`
	Document struct {
		// Texts의 Marker는 목록 항목의 번호("2.")다. Docling이 본문에서 떼어 따로 저장한다.
		Texts []struct {
			SelfRef string `json:"self_ref"`
			Marker  string `json:"marker"`
		} `json:"texts"`
		Tables []struct {
			SelfRef string    `json:"self_ref"`
			Data    tableData `json:"data"`
		} `json:"tables"`
	} `json:"document"`
}

// readBlocks는 문서의 분석 결과를 비교용 블록으로 읽는다.
func (s *Service) readBlocks(ctx context.Context, document sqlcgen.Document) ([]block, error) {
	var blocks []block
	err := s.documents.ReadResultView(ctx, document, func(content []byte) (err error) {
		blocks, err = parseBlocks(content, preview.Supports(document.Filename))
		return err
	})

	return blocks, err
}

// countCharacters는 표에 든 글자 수를 센다.
func countCharacters(rows [][]string) int {
	count := 0
	for _, row := range rows {
		for _, cell := range row {
			count += len([]rune(cell))
		}
	}

	return count
}

// withMarker는 본문에서 떼어 낸 목록 번호를 글 앞에 되붙인다. 없으면 새 항목이 앞 글의 나머지로 보인다.
// 이미 번호로 시작하는 글과, 번호로 볼 수 없는 표시는 그대로 둔다.
func withMarker(mark, text string) string {
	if mark == "" || marker.FindString(mark) != mark || strings.HasPrefix(text, mark) {
		return text
	}

	return mark + " " + text
}

// parseBlocks는 분석 결과 JSON에서 블록을 만든다. isPaged는 쪽을 보고 문단을 나눈 형식(PDF·이미지)이다.
func parseBlocks(content []byte, isPaged bool) ([]block, error) {
	var stored storedResult
	if err := json.Unmarshal(content, &stored); err != nil || stored.Reading == nil {
		return nil, errInvalid
	}

	tables := map[string][][]string{}
	for _, table := range stored.Document.Tables {
		rows, err := table.Data.toRows()
		if err != nil {
			return nil, err
		}
		tables[table.SelfRef] = rows
	}

	markers := map[string]string{}
	for _, text := range stored.Document.Texts {
		markers[text.SelfRef] = strings.TrimSpace(text.Marker)
	}

	characters := 0
	blocks := make([]block, 0, len(stored.Reading.Blocks))
	for _, read := range stored.Reading.Blocks {
		if len(read.SourceRefs) == 0 {
			return nil, errInvalid
		}

		text, rows := strings.TrimSpace(read.Text), tables[read.SourceRefs[0]]
		if rows == nil {
			text = withMarker(markers[read.SourceRefs[0]], text)
		}
		characters += len([]rune(text)) + countCharacters(rows)
		blocks = append(blocks, block{
			kind: read.Kind, text: text, rows: rows,
			source: Source{PageNos: read.PageNos, SourceRefs: read.SourceRefs}, isPaged: isPaged,
		})
	}
	if characters == 0 {
		return nil, errNoText
	}
	if characters > maxCharacters {
		return nil, errTooLarge
	}

	return blocks, nil
}

// joinSources는 출처를 겹치지 않게 순서대로 합친다.
func joinSources(sources ...Source) Source {
	joined := Source{PageNos: []int{}, SourceRefs: []string{}}
	for _, source := range sources {
		for _, page := range source.PageNos {
			if !slices.Contains(joined.PageNos, page) {
				joined.PageNos = append(joined.PageNos, page)
			}
		}
		for _, ref := range source.SourceRefs {
			if !slices.Contains(joined.SourceRefs, ref) {
				joined.SourceRefs = append(joined.SourceRefs, ref)
			}
		}
	}

	return joined
}
