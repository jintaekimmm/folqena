package answers

import (
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"golang.org/x/net/html"
)

const (
	maxHeaderRows = 3
	// maxSpan은 잘못된 병합 값 때문에 격자가 지나치게 커지지 않게 하는 상한이다.
	maxSpan = 1000
)

var tablePattern = regexp.MustCompile(`(?s)<table>.*?</table>`)

// tableCell은 표의 칸 하나다.
type tableCell struct {
	isHeader bool
	text     string
}

// spannedCell은 병합 범위가 있는 칸이다.
type spannedCell struct {
	tableCell
	rows, columns int
}

// flattenTables는 본문의 표 HTML을 "행 이름: 열 이름=값" 줄 목록으로 바꾼다. 표 밖의 글은 그대로 둔다.
func flattenTables(body string) string {
	return tablePattern.ReplaceAllStringFunc(body, flattenTable)
}

// flattenTable은 표 하나를 줄 목록으로 바꾼다. 앞쪽의 모든 칸이 머리글인 행은 열 이름, 각 행 앞쪽의 머리글 칸은
// 행 이름이다. 읽을 칸이 없으면 원래 HTML을 돌려준다.
func flattenTable(table string) string {
	grid := tableGrid(readRows(table))
	if len(grid) == 0 {
		return table
	}

	headerRows := 0
	for headerRows < min(maxHeaderRows, len(grid)-1) && allHeaders(grid[headerRows]) {
		headerRows++
	}
	width := len(grid[0])
	names := make([]string, width)
	for column := range width {
		var texts []string
		for _, row := range grid[:headerRows] {
			texts = append(texts, row[column].text)
		}
		names[column] = joinUnique(texts)
		if names[column] == "" {
			names[column] = fmt.Sprintf("열%d", column+1)
		}
	}

	lines := []string{"[표]"}
	for _, row := range grid[headerRows:] {
		if line := rowLine(row, names); line != "" {
			lines = append(lines, line)
		}
	}

	return strings.Join(lines, "\n")
}

// rowLine은 행 하나를 줄로 만든다. 값이 있는 칸이 없으면 빈 문자열이다.
func rowLine(row []tableCell, names []string) string {
	labels := 0
	for labels < len(row)-1 && row[labels].isHeader {
		labels++
	}

	var labelTexts, values []string
	for column, cell := range row {
		if column < labels {
			labelTexts = append(labelTexts, cell.text)
		} else if cell.text != "" {
			values = append(values, names[column]+"="+cell.text)
		}
	}
	if len(values) == 0 {
		return ""
	}
	if label := joinUnique(labelTexts); label != "" {
		return "- " + label + ": " + strings.Join(values, "; ")
	}

	return "- " + strings.Join(values, "; ")
}

// allHeaders는 행의 모든 칸이 머리글인지 확인한다.
func allHeaders(row []tableCell) bool {
	return !slices.ContainsFunc(row, func(cell tableCell) bool { return !cell.isHeader })
}

// joinUnique는 빈 글과 중복을 빼고 " / "로 잇는다. 병합한 머리글이 반복되지 않게 한다.
func joinUnique(texts []string) string {
	var kept []string
	for _, text := range texts {
		if text != "" && !slices.Contains(kept, text) {
			kept = append(kept, text)
		}
	}

	return strings.Join(kept, " / ")
}

// readRows는 표 HTML에서 행별 칸을 읽는다.
func readRows(table string) [][]spannedCell {
	var rows [][]spannedCell
	var cell *spannedCell
	tokens := html.NewTokenizer(strings.NewReader(table))

	for {
		kind := tokens.Next()
		token := tokens.Token()
		isCell := token.Data == "th" || token.Data == "td"
		switch {
		case kind == html.ErrorToken:
			return rows
		case kind == html.TextToken && cell != nil:
			cell.text += token.Data
		case kind == html.StartTagToken && token.Data == "tr":
			rows = append(rows, nil)
		case kind == html.StartTagToken && isCell:
			cell = &spannedCell{
				tableCell: tableCell{isHeader: token.Data == "th"},
				rows:      span(token, "rowspan"), columns: span(token, "colspan"),
			}
		case kind == html.EndTagToken && isCell && cell != nil && len(rows) > 0:
			cell.text = strings.Join(strings.Fields(cell.text), " ")
			rows[len(rows)-1] = append(rows[len(rows)-1], *cell)
			cell = nil
		}
	}
}

// span은 병합 칸 수를 읽는다. 없거나 잘못된 값은 1이다.
func span(token html.Token, name string) int {
	for _, attribute := range token.Attr {
		if count, err := strconv.Atoi(attribute.Val); attribute.Key == name && err == nil {
			return min(max(count, 1), maxSpan)
		}
	}

	return 1
}

// tableGrid는 병합한 칸을 펼쳐, 차지하는 모든 자리에 같은 값을 둔 격자를 만든다.
func tableGrid(rows [][]spannedCell) [][]tableCell {
	type position struct{ row, column int }
	cells := map[position]tableCell{}
	height, width := 0, 0
	for rowNumber, row := range rows {
		column := 0
		for _, cell := range row {
			for {
				if _, taken := cells[position{rowNumber, column}]; !taken {
					break
				}
				column++
			}
			for rowOffset := range cell.rows {
				for columnOffset := range cell.columns {
					cells[position{rowNumber + rowOffset, column + columnOffset}] = cell.tableCell
				}
			}
			column += cell.columns
			height, width = max(height, rowNumber+cell.rows), max(width, column)
		}
	}

	grid := make([][]tableCell, height)
	for row := range grid {
		grid[row] = make([]tableCell, width)
		for column := range grid[row] {
			grid[row][column] = cells[position{row, column}]
		}
	}

	return grid
}
