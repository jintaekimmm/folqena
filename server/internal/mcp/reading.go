package mcp

import (
	"cmp"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"unicode/utf8"
)

// maxReadCharacters는 read_document가 한 번에 돌려주는 최대 글자 수다. 첫 블록은 넘어도 돌려준다.
const maxReadCharacters = 20_000

var errReadingMissing = errors.New("analysis result has no reading blocks")

// block은 문서에서 읽은 문단이나 표 하나다.
type block struct {
	Index   int    `json:"index"`
	Kind    string `json:"kind"`
	PageNos []int  `json:"page_nos"`
	Text    string `json:"text"`
}

// analysisResult는 worker가 저장한 분석 결과 JSON 중 읽기에 쓰는 부분이다.
type analysisResult struct {
	Document struct {
		Tables []struct {
			SelfRef string `json:"self_ref"`
			Data    struct {
				Cells []tableCell `json:"table_cells"`
			} `json:"data"`
		} `json:"tables"`
	} `json:"document"`
	Reading *struct {
		Blocks []struct {
			Kind       string   `json:"kind"`
			PageNos    []int    `json:"page_nos"`
			Text       string   `json:"text"`
			SourceRefs []string `json:"source_refs"`
		} `json:"blocks"`
	} `json:"reading"`
}

type tableCell struct {
	Row    int    `json:"start_row_offset_idx"`
	Column int    `json:"start_col_offset_idx"`
	Text   string `json:"text"`
}

// tableText는 표의 셀 글자를 행마다 " | "로, 행 사이는 줄바꿈으로 잇는다.
func tableText(cells []tableCell) string {
	ordered := slices.Clone(cells)
	slices.SortFunc(ordered, func(left, right tableCell) int {
		return cmp.Or(
			cmp.Compare(left.Row, right.Row),
			cmp.Compare(left.Column, right.Column),
			strings.Compare(left.Text, right.Text),
		)
	})

	var text strings.Builder
	for position, cell := range ordered {
		if position > 0 && cell.Row == ordered[position-1].Row {
			text.WriteString(" | ")
		} else if position > 0 {
			text.WriteString("\n")
		}
		text.WriteString(cell.Text)
	}

	return text.String()
}

// readingBlocks는 분석 결과 JSON의 읽기 블록을 순서대로 만든다. 표 블록은 셀 글자를 채운다.
func readingBlocks(content []byte) ([]block, error) {
	var result analysisResult
	if err := json.Unmarshal(content, &result); err != nil {
		return nil, err
	}
	if result.Reading == nil {
		return nil, errReadingMissing
	}

	tables := map[string][]tableCell{}
	for _, table := range result.Document.Tables {
		tables[table.SelfRef] = table.Data.Cells
	}

	blocks := make([]block, 0, len(result.Reading.Blocks))
	for index, source := range result.Reading.Blocks {
		text := source.Text
		if source.Kind == "table" && len(source.SourceRefs) > 0 {
			if cells, found := tables[source.SourceRefs[0]]; found {
				text = tableText(cells)
			}
		}
		blocks = append(blocks, block{Index: index, Kind: source.Kind, PageNos: source.PageNos, Text: text})
	}

	return blocks, nil
}

// selectBlocks는 start부터 개수·글자 수 상한 안의 블록과, 남은 블록이 있으면 다음에 읽을 번호를 돌려준다.
func selectBlocks(blocks []block, arguments readArguments) ([]block, *int) {
	selected := []block{}
	used := 0
	for _, candidate := range blocks {
		otherPage := arguments.Page != 0 && !slices.Contains(candidate.PageNos, arguments.Page)
		if candidate.Index < arguments.Start || otherPage {
			continue
		}

		characters := utf8.RuneCountInString(candidate.Text)
		isFull := len(selected) >= arguments.MaxBlocks || (len(selected) > 0 && used+characters > maxReadCharacters)
		if isFull {
			next := candidate.Index
			return selected, &next
		}

		selected = append(selected, candidate)
		used += characters
	}

	return selected, nil
}
