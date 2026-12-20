package compare

import (
	"context"
	"errors"
	"strings"
	"testing"
)

// paragraphs는 문단마다 쪽과 출처가 다른 블록을 만든다.
func paragraphs(isPaged bool, texts ...string) []block {
	blocks := make([]block, 0, len(texts))
	for index, text := range texts {
		blocks = append(blocks, block{kind: "text", text: text, isPaged: isPaged, source: Source{
			PageNos: []int{index + 1}, SourceRefs: []string{"#/texts/" + string(rune('0'+index))},
		}})
	}

	return blocks
}

// table은 표 블록을 만든다.
func table(rows ...[]string) block {
	return block{kind: "table", rows: rows, source: Source{SourceRefs: []string{"#/tables/0"}}}
}

// mustCompare는 두 문서를 비교하고 실패하면 시험을 멈춘다.
func mustCompare(t *testing.T, before, after []block) Result {
	t.Helper()
	result, err := compareBlocks(context.Background(), before, after)
	if err != nil {
		t.Fatal(err)
	}

	return result
}

// rowsOf는 바뀐 곳을 "제목/이전/이후" 글로 바꾼다.
func rowsOf(result Result) []string {
	rows := make([]string, 0, len(result.Changes))
	for _, change := range result.Changes {
		rows = append(rows, change.Section+"/"+change.Before+"/"+change.After)
	}

	return rows
}

// assertRows는 바뀐 곳이 기대와 순서까지 같은지 확인한다.
func assertRows(t *testing.T, result Result, expected ...string) {
	t.Helper()
	if got := rowsOf(result); strings.Join(got, "\n") != strings.Join(expected, "\n") {
		t.Fatalf("got:\n%s\nexpected:\n%s", strings.Join(got, "\n"), strings.Join(expected, "\n"))
	}
}

// TestChangesFollowDocumentOrder는 고친 문장·삭제된 조·추가된 조가 문서 순서로 나오고 조 번호만 밀린 것은 무시하는지 확인한다.
func TestChangesFollowDocumentOrder(t *testing.T) {
	before := paragraphs(false,
		"제1조(목적) 이 규정은 출장비의 지급 기준을 정한다.",
		"제2조(신청) 출장 3일 전까지 신청한다.",
		"제3조(벌칙) 거짓으로 신청한 사람은 징계한다.",
		"제4조(보관) 서류는 5년 동안 보관한다.",
	)
	after := paragraphs(false,
		"제1조(목적) 이 규정은 출장비의 지급 기준을 정한다. <개정 2026.1.1>",
		"제2조(신청) 출장 5일 전까지 신청한다.",
		"제3조(보관) 서류는 5년 동안 보관한다.",
		"제4조(시행) 이 규정은 공포한 날부터 시행한다.",
	)

	result := mustCompare(t, before, after)

	assertRows(t, result,
		"신청/출장 3일 전까지 신청한다./출장 5일 전까지 신청한다.",
		"벌칙/거짓으로 신청한 사람은 징계한다./",
		"시행//이 규정은 공포한 날부터 시행한다.",
	)
	if source := result.Changes[0].AfterSource; len(source.PageNos) != 1 || source.PageNos[0] != 2 {
		t.Fatalf("source = %+v", source)
	}
}

// TestRenamedArticleIsOneTitleChange는 제목만 바뀐 조를 삭제·추가가 아닌 제목 변경 하나로 보는지 확인한다.
func TestRenamedArticleIsOneTitleChange(t *testing.T) {
	result := mustCompare(t,
		paragraphs(false, "제1조(여비 신청) 출장 3일 전까지 여비를 신청한다."),
		paragraphs(false, "제1조(출장비 청구) 출장 3일 전까지 여비를 신청한다."),
	)

	assertRows(t, result, "출장비 청구/여비 신청/출장비 청구")
}

// TestTableRowsMatchByFirstCell은 표 행을 첫 칸으로 맞추고 추가된 행을 따로 알리는지 확인한다.
func TestTableRowsMatchByFirstCell(t *testing.T) {
	before := append(paragraphs(false, "제1조(한도) 표와 같다."), table([]string{"구분", "한도"}, []string{"사원", "90,000원"}))
	after := append(paragraphs(false, "제1조(한도) 표와 같다."),
		table([]string{"구분", "한도"}, []string{"사원", "100,000원"}, []string{"임원", "150,000원"}))

	assertRows(t, mustCompare(t, before, after),
		"한도/사원 | 90,000원/사원 | 100,000원",
		"한도//임원 | 150,000원",
	)
}

// TestUnreadableTableIsReportedNotCompared는 칸이 쪼개진 표를 바뀐 곳으로 내지 않고 위치만 알리는지 확인한다.
func TestUnreadableTableIsReportedNotCompared(t *testing.T) {
	before := append(paragraphs(false, "제1조(한도) 표와 같다."), table([]string{"사원", "90,000원"}))
	after := append(paragraphs(false, "제1조(한도) 표와 같다."), table([]string{"사", "", "", "원"}, []string{"", "", "9", "9"}))

	result := mustCompare(t, before, after)

	if len(result.Changes) != 0 || len(result.UncheckedTables) != 1 || result.UncheckedTables[0].Section != "한도" {
		t.Fatalf("result = %+v", result)
	}
}

// TestParagraphsSplitByPagesAreJoined는 PDF에서 쪽이나 줄 때문에 갈라지거나 묶인 문단을 바뀐 곳으로 보지 않는지 확인한다.
func TestParagraphsSplitByPagesAreJoined(t *testing.T) {
	before := paragraphs(false,
		"제1조(지급) ① 여비는 별표에 따라 지급한다.",
		"② 가족을 동반하지 아니하는 경우에는 가족여비(이전비는 제외한다)를 지급하지 아니한다.",
		"1. 부임하는 사람",
		"2. 퇴직하는 사람",
	)
	after := paragraphs(true,
		"제1조(지급) ① 여비는 별표에 따라 지급한다. ② 가족을 동반하지 아니하는 경우에는 가족여비(이전비는 제외한",
		"다)를 지급하지 아니한다. 1. 부임하는 사람 2. 퇴직하는 사람",
	)

	assertRows(t, mustCompare(t, before, after))
}

// TestHeadingsSplitOrdinaryDocuments는 조가 없는 문서를 제목 문단으로 나누는지 확인한다.
func TestHeadingsSplitOrdinaryDocuments(t *testing.T) {
	document := func(limit string) []block {
		blocks := paragraphs(false, "신청 방법", "신청서를 제출한다.", "사용 한도", "하루에 "+limit+" 이하로 쓴다.")
		blocks[0].kind, blocks[2].kind = "section_header", "section_header"
		return blocks
	}

	assertRows(t, mustCompare(t, document("5만원"), document("7만원")), "사용 한도/하루에 5만원 이하로 쓴다./하루에 7만원 이하로 쓴다.")
}

// TestSimilarityCountsOrderedMatches는 순서대로 겹치는 글자로 점수를 내고 닿을 수 없는 글은 0으로 끝내는지 확인한다.
func TestSimilarityCountsOrderedMatches(t *testing.T) {
	cases := []struct {
		before, after string
		threshold     float64
		expected      float64
	}{
		{"", "", 0.5, 1},
		{"가나다라", "가나다라", 0.5, 1},
		{"가나다라", "가나마라", 0.5, 0.75},
		{"가나다라", "바사아자", 0.5, 0},
		{"가", "가나다라마바사아자", 0.5, 0},
	}
	for _, testCase := range cases {
		if got := similarity([]rune(testCase.before), []rune(testCase.after), testCase.threshold); got != testCase.expected {
			t.Errorf("%q %q = %v, expected %v", testCase.before, testCase.after, got, testCase.expected)
		}
	}
}

// TestCancelledComparisonStops는 시간이 끝난 비교가 결과 없이 멈추는지 확인한다.
func TestCancelledComparisonStops(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	_, err := compareBlocks(ctx, paragraphs(false, "첫 문장이다."), paragraphs(false, "둘째 글이다."))

	if !errors.Is(err, context.Canceled) {
		t.Fatalf("err = %v", err)
	}
}

// TestParseBlocksReadsTextAndTables는 저장된 결과에서 본문·표·출처를 읽고 잘못된 결과를 거부하는지 확인한다.
func TestParseBlocksReadsTextAndTables(t *testing.T) {
	content := `{"reading":{"blocks":[
		{"kind":"text","text":" 본문 ","page_nos":[2],"source_refs":["#/texts/0"]},
		{"kind":"table","text":"사원","page_nos":[2],"source_refs":["#/tables/0"]}]},
		"document":{"texts":[{"self_ref":"#/texts/0","marker":"2."}],"tables":[{"self_ref":"#/tables/0","data":{"num_rows":2,"num_cols":2,"table_cells":[
			{"text":" 사원 ","start_row_offset_idx":0,"end_row_offset_idx":2,"start_col_offset_idx":0,"end_col_offset_idx":1},
			{"text":"9","start_row_offset_idx":1,"end_row_offset_idx":2,"start_col_offset_idx":1,"end_col_offset_idx":2}]}}]}}`

	blocks, err := parseBlocks([]byte(content), true)
	if err != nil || len(blocks) != 2 || blocks[0].text != "2. 본문" || blocks[0].rows != nil || strings.Join(append(blocks[1].rows[0], blocks[1].rows[1]...), "|") != "사원||사원|9" {
		t.Fatalf("blocks = %+v, err = %v", blocks, err)
	}

	for content, expected := range map[string]error{
		`{}`:                        errInvalid,
		`잘못된 JSON`:                  errInvalid,
		`{"reading":{"blocks":[]}}`: errNoText,
		`{"reading":{"blocks":[{"kind":"text","text":"` + strings.Repeat("가", maxCharacters+1) + `","source_refs":["#/texts/0"]}]}}`: errTooLarge,
	} {
		if _, err := parseBlocks([]byte(content), false); !errors.Is(err, expected) {
			t.Errorf("%.40s = %v, expected %v", content, err, expected)
		}
	}
}

// TestRewrittenArticleKeepsItsPair는 번호가 같고 제목에 말을 더한 조를 본문이 크게 달라도 삭제·추가로 보지 않는지 확인한다.
func TestRewrittenArticleKeepsItsPair(t *testing.T) {
	result := mustCompare(t,
		paragraphs(false, "제57조의2(육아휴직) 육아휴직은 나누어 쓸 수 있다."),
		paragraphs(false, "제57조의2(육아휴직 및 난임휴직) 육아휴직은 나누어 쓸 수 있다.", "② 치료는 보조생식술과 이에 준하는 난임치료를 말하며 자세한 기준은 따로 정한다."),
	)

	assertRows(t, result,
		"육아휴직 및 난임휴직/육아휴직/육아휴직 및 난임휴직",
		"육아휴직 및 난임휴직//② 치료는 보조생식술과 이에 준하는 난임치료를 말하며 자세한 기준은 따로 정한다.",
	)
}

// TestSplitUnitsFindsMergedItems는 한 문단으로 묶인 조·항·호·목·장을 나누고 문장 끝 "다."는 나누지 않는지 확인한다.
func TestSplitUnitsFindsMergedItems(t *testing.T) {
	cases := map[string][]string{
		"제26조 삭제 <1981.6.10> 제27조 삭제 <1981.6.10>": {"제26조 삭제 <1981.6.10>", "제27조 삭제 <1981.6.10>"},
		"나. 감봉: 12개월 다. 견책: 6개월":                  {"나. 감봉: 12개월", "다. 견책: 6개월"},
		"1. 휴직한 사람 2. 5등급 외무공무원":                  {"1. 휴직한 사람", "2. 5등급 외무공무원"},
		"다음과 같다. 1) 해당 기관 2) 상급 기관":               {"다음과 같다.", "1) 해당 기관", "2) 상급 기관"},
		"연봉으로 한다. 제7장 공무원의 보수 <신설 2006.6.12>":     {"연봉으로 한다.", "제7장 공무원의 보수 <신설 2006.6.12>"},
		"지급하지 아니한 다. 이 경우 제3조 및 제4조에 따른다.":        {"지급하지 아니한 다. 이 경우 제3조 및 제4조에 따른다."},
	}
	for text, expected := range cases {
		if got := splitUnits(text); strings.Join(got, "|") != strings.Join(expected, "|") {
			t.Errorf("%q = %q", text, got)
		}
	}
}

// TestInsertedWordKeepsBothSides는 PDF에서 이전 글이 이후 글 안에 그대로 들어 있어도 추가로 보지 않는지 확인한다.
func TestInsertedWordKeepsBothSides(t *testing.T) {
	result := mustCompare(t,
		paragraphs(true, "제1조(합격) 9급 공개경쟁시험은 총득점이 높은 사람부터 합격자를 정한다."),
		paragraphs(true, "제1조(합격) 8급ㆍ9급 공개경쟁시험은 총득점이 높은 사람부터 합격자를 정한다."),
	)

	assertRows(t, result, "합격/9급 공개경쟁시험은 총득점이 높은 사람부터 합격자를 정한다./8급ㆍ9급 공개경쟁시험은 총득점이 높은 사람부터 합격자를 정한다.")
}
