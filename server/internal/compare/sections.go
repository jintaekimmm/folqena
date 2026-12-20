package compare

import (
	"regexp"
	"strings"
	"unicode"
)

const (
	// minArticles만큼 "제N조"가 있으면 규정으로 보고, 제목 모양의 다른 문단은 조 경계로 쓰지 않는다.
	minArticles = 3
	// minCutLength·minCutListLength보다 짧은 문단은 문장 끝이 없어도 온전한 한 줄로 본다.
	minCutLength     = 40
	minCutListLength = 100
	// unreadableShare보다 많은 칸이 비었거나 왼쪽 칸과 같으면 표를 잘못 읽은 것으로 본다.
	unreadableShare = 0.4
	// space는 전각 공백과 줄바꿈 없는 공백까지 포함한 공백 한 글자다. Go 정규식의 \s는 ASCII만 본다.
	space = `[\s\p{Z}]`
)

var (
	articleNumber = regexp.MustCompile(`^제` + space + `*\d+` + space + `*조(?:` + space + `*의` + space + `*\d+)?`)
	articleTitle  = regexp.MustCompile(`^` + space + `*[(\[（]` + space + `*([^()]*(?:\([^()]*\)[^()]*)*)[)\]）]`)
	chapter       = regexp.MustCompile(`^제` + space + `*\d+` + space + `*[편장절]` + space)
	// revision은 <개정 2026.6.30>, [전문개정 2011.2.9]처럼 본문이 아닌 이력 표시다.
	revision    = regexp.MustCompile(`[<〈\[]` + space + `*(?:개` + space + `*정|신` + space + `*설|전문개정|본조신설|제목개정|타법개정|종전|제\d+조[^\]>]*이동)[^>〉\]]*[>〉\]]`)
	sentenceEnd = regexp.MustCompile(`[.>\]:다]$`)
	marker      = regexp.MustCompile(`^(?:[①-⑳]|\(?\d{1,2}[.)]|[가나다라마바사아자차카타파하][.)]|[-•·])` + space + `*`)
	ignored     = regexp.MustCompile(`(?:` + space + `|[.,·ㆍ:;'"“”‘’()\[\]<>])+`)
	spaces      = regexp.MustCompile(space + `+`)

	// unitStart는 한 덩어리로 묶인 문단에서 새 조·항·호·목이나 장이 시작하는 글이다.
	unitStart = regexp.MustCompile(`^(?:제` + space + `*\d+` + space + `*조(?:` + space + `*의` + space + `*\d+)?` + space + `*(?:\([^)]*\)` + space + `|삭제)` +
		`|[①-⑳]` + space + `*[^\s\p{Z}]` +
		`|\d{1,2}(?:의\d+)?\.` + space + `+(?:[^\d\s\p{Z}]|\d+[가-힣])` +
		`|\d{1,2}\)` + space + `+[^\s\p{Z}]` +
		`|[가나라마바사아자차카타파하]\.` + space + `+[^\s\p{Z}]` +
		`|제` + space + `*\d+` + space + `*[편장절]` + space + `[^.<]{1,40}(?:$|<|제` + space + `*\d+` + space + `*조` + space + `*\())`)
	// thirdItem은 목 "다."다. "한 다."처럼 줄이 바뀌며 떨어진 문장 끝과 구분하려고 앞 글을 따로 본다.
	thirdItem  = regexp.MustCompile(`^다\.` + space + `+[^\s\p{Z}]`)
	secondItem = regexp.MustCompile(`^나\.` + space)
)

// item은 비교할 문장 또는 표 행 하나다. cells는 표 행일 때만 있다.
type item struct {
	text   string
	key    []rune
	cells  []string
	source Source
}

// section은 제목 하나와 그 아래의 문장·표 행이다.
type section struct {
	title string
	// number는 "제57조의2"처럼 공백을 뺀 조 번호다. 조가 아니면 비어 있다.
	number string
	items  []item
	// unreadable은 잘못 읽은 표의 출처다. 없으면 nil이다.
	unreadable *Source
	source     Source
}

// normalized는 비교용 글자만 남긴다. 항목 기호·이력 표시·공백·문장부호를 지운다.
func normalized(text string) string {
	text = strings.TrimLeftFunc(revision.ReplaceAllString(text, ""), unicode.IsSpace)
	return ignored.ReplaceAllString(marker.ReplaceAllString(text, ""), "")
}

// isUnreadable은 표를 잘못 읽었는지 본다. 칸이 잘게 쪼개지면 빈 칸과 왼쪽과 같은 칸이 많아진다.
func isUnreadable(rows [][]string) bool {
	useless, total := 0, 0
	for _, row := range rows {
		for index, cell := range row {
			total++
			if cell == "" || (index > 0 && cell == row[index-1]) {
				useless++
			}
		}
	}

	return float64(useless) > unreadableShare*float64(total)
}

// continues는 next가 previous에서 잘려 나온 나머지인지 본다. 쪽을 보고 문단을 나눈 형식에만 있는 일이다.
func continues(previous, next block) bool {
	if !previous.isPaged || previous.rows != nil || next.rows != nil || previous.text == "" || next.text == "" ||
		len(previous.source.PageNos) == 0 || len(next.source.PageNos) == 0 {
		return false
	}

	// "여비는 제외한" 뒤의 "다)를 지급한다"처럼 괄호가 열린 채 끝나면 항목 기호로 보이는 글자도 이어지는 글이다.
	for _, pair := range [][2]string{{"(", ")"}, {"<", ">"}, {"「", "」"}} {
		if strings.Count(previous.text, pair[0]) > strings.Count(previous.text, pair[1]) {
			return true
		}
	}
	if _, _, isArticle := splitArticle(next.text); isArticle || sentenceEnd.MatchString(previous.text) ||
		marker.MatchString(next.text) || chapter.MatchString(next.text) {
		return false
	}
	if previous.source.PageNos[len(previous.source.PageNos)-1] < next.source.PageNos[0] {
		return true
	}

	limit := minCutLength
	if next.kind == "list_item" {
		limit = minCutListLength
	}

	return len([]rune(previous.text)) > limit
}

// joinContinued는 둘로 나뉜 문단을 잇는다. 받은 블록은 바꾸지 않는다.
func joinContinued(blocks []block) []block {
	joined := make([]block, 0, len(blocks))
	for _, next := range blocks {
		if last := len(joined) - 1; last >= 0 && continues(joined[last], next) {
			joined[last].text += " " + next.text
			joined[last].source = joinSources(joined[last].source, next.source)
			continue
		}
		joined = append(joined, next)
	}

	return joined
}

// splitArticle은 "제7조(제목) ① 본문"을 제목과 본문으로 나눈다.
// 제목이 없는 조(번호뿐이거나 삭제된 조)는 조 번호를 제목으로 돌려준다.
func splitArticle(text string) (title, body string, isArticle bool) {
	number := articleNumber.FindString(text)
	if number == "" {
		return "", "", false
	}

	rest := text[len(number):]
	if found := articleTitle.FindStringSubmatchIndex(rest); found != nil {
		title = rest[found[2]:found[3]]
		if title == "" {
			title = number
		}
		return title, strings.TrimSpace(rest[found[1]:]), true
	}

	body = strings.TrimSpace(rest)
	return number, body, body == "" || strings.HasPrefix(body, "삭제")
}

// splitUnits는 한 문단으로 묶인 글을 조·항·호·목 앞에서 나눈다. 두 문서에 똑같이 적용한다.
// "다."는 앞이 문장부호로 끝났거나 지금 글이 "나."로 시작할 때만 항목으로 본다.
func splitUnits(text string) []string {
	var units []string
	start := 0
	for _, gap := range spaces.FindAllStringIndex(text, -1) {
		current, rest := text[start:gap[0]], text[gap[1]:]
		if current == "" {
			continue
		}
		isThird := thirdItem.MatchString(rest) &&
			(strings.ContainsRune(".:;)>]", rune(current[len(current)-1])) || secondItem.MatchString(current))
		if isThird || unitStart.MatchString(rest) {
			units = append(units, current)
			start = gap[1]
		}
	}

	return append(units, text[start:])
}

// unitsOf는 블록을 잇고 다시 나눠 비교 단위로 만든다.
func unitsOf(blocks []block) []block {
	var units []block
	for _, joined := range joinContinued(blocks) {
		if joined.rows != nil {
			units = append(units, joined)
			continue
		}
		for _, text := range splitUnits(joined.text) {
			unit := joined
			unit.text = text
			units = append(units, unit)
		}
	}

	return units
}

// splitSections는 블록을 제목 단위로 나눈다. 첫 제목 앞의 글은 제목이 빈 조에 넣는다.
func splitSections(blocks []block) []section {
	units := unitsOf(blocks)
	articles := 0
	for _, unit := range units {
		if _, _, isArticle := splitArticle(unit.text); isArticle {
			articles++
		}
	}

	sections := []section{{}}
	for _, unit := range units {
		current := &sections[len(sections)-1]
		if unit.rows != nil {
			current.addTable(unit)
			continue
		}

		text := unit.text
		isHeading := articles < minArticles && (unit.kind == "section_header" || unit.kind == "title")
		if title, body, isArticle := splitArticle(text); isArticle {
			sections = append(sections, section{title: title, number: spaces.ReplaceAllString(articleNumber.FindString(text), ""), source: unit.source})
			current = &sections[len(sections)-1]
			text = body
		} else if chapter.MatchString(text) || isHeading {
			sections = append(sections, section{title: text, source: unit.source})
			continue
		}
		if key := normalized(text); key != "" {
			current.items = append(current.items, item{text: text, key: []rune(key), source: unit.source})
		}
	}

	filled := sections[:0]
	for _, candidate := range sections {
		if candidate.title != "" || len(candidate.items) > 0 || candidate.unreadable != nil {
			filled = append(filled, candidate)
		}
	}

	return filled
}

// addTable은 표를 행마다 항목으로 넣는다. 잘못 읽은 표는 넣지 않고 출처만 적는다.
func (s *section) addTable(table block) {
	if isUnreadable(table.rows) {
		source := table.source
		if s.unreadable != nil {
			source = joinSources(*s.unreadable, table.source)
		}
		s.unreadable = &source
		return
	}

	for _, cells := range table.rows {
		s.items = append(s.items, item{
			text: strings.Join(cells, " | "), key: []rune(normalized(strings.Join(cells, " "))), cells: cells, source: table.source,
		})
	}
}
