package compare

import (
	"context"
	"math"
	"slices"
	"strings"
)

const (
	// similarSection보다 본문이 비슷하면 제목이 바뀐 같은 조로, similarText보다 비슷하면 고친 같은 문장으로 본다.
	similarSection = 0.6
	similarText    = 0.5
	// minPresentLength보다 짧은 글은 우연히 다른 곳에도 있을 수 있어 양쪽에 있다는 이유로 지우지 않는다.
	minPresentLength = 20
	// maxSectionText는 통째로 추가·삭제된 조에서 보여 주는 글자 수다.
	maxSectionText = 600
)

// pairing은 맞춘 두 항목의 번호다. 짝이 없는 쪽은 -1이다.
type pairing struct {
	before int
	after  int
}

// positioned는 문서 순서로 정렬하려고 위치를 붙인 바뀐 곳이다.
type positioned struct {
	Change
	section float64
	item    int
}

// compareBlocks는 두 문서의 블록을 비교한다. ctx가 끝나면 중단한다.
//
// 제목이 같은 조끼리, 남은 조는 본문이 비슷한 것끼리 맞춘다. 조 안에서는 같은 문장을 지우고 비슷한 문장끼리
// 짝지으며, 짝이 없으면 추가·삭제로 본다. 자리만 옮긴 같은 문장은 바뀐 곳으로 보지 않는다.
func compareBlocks(ctx context.Context, before, after []block) (Result, error) {
	oldSections, newSections := splitSections(before), splitSections(after)
	oldText, newText := wholeText(oldSections), wholeText(newSections)
	pairs, err := pairSections(ctx, oldSections, newSections)
	if err != nil {
		return Result{}, err
	}

	result := Result{Changes: []Change{}, UncheckedTables: []UncheckedTable{}}
	var found []positioned
	positions := sectionPositions(pairs, len(oldSections))
	for index, pair := range pairs {
		var old, new *section
		if pair.before >= 0 {
			old = &oldSections[pair.before]
		}
		if pair.after >= 0 {
			new = &newSections[pair.after]
		}
		if unchecked, skipped := skipTables(old, new); skipped {
			result.UncheckedTables = append(result.UncheckedTables, unchecked)
		}

		changes, err := compareSection(ctx, old, new)
		if err != nil {
			return Result{}, err
		}
		for _, change := range changes {
			change.section = positions[index]
			found = append(found, change)
		}
	}

	found = dropMoved(found)
	// 문단이 다르게 묶이는 일은 쪽을 보고 나눈 형식에만 있다. 다른 형식의 문단은 그대로 믿는다.
	if isPaged(before) || isPaged(after) {
		found = dropPresent(found, oldText, newText)
	}
	slices.SortStableFunc(found, func(a, b positioned) int {
		if a.section != b.section {
			return int(math.Copysign(1, a.section-b.section))
		}
		return a.item - b.item
	})

	result.Total = len(found)
	for _, change := range found[:min(len(found), maxChanges)] {
		result.Changes = append(result.Changes, change.Change)
	}

	return result, nil
}

// isPaged는 쪽을 보고 문단을 나눈 문서인지 본다.
func isPaged(blocks []block) bool {
	return len(blocks) > 0 && blocks[0].isPaged
}

// wholeText는 문서 전체의 비교용 글자다.
func wholeText(sections []section) string {
	var text strings.Builder
	for _, section := range sections {
		text.WriteString(bodyOf(section))
	}

	return text.String()
}

// bodyOf는 조 하나의 비교용 글자다.
func bodyOf(section section) string {
	var text strings.Builder
	for _, item := range section.items {
		text.WriteString(string(item.key))
	}

	return text.String()
}

// pairSections는 제목이 같은 조, 번호가 같고 제목을 고친 조, 본문이 비슷한 조 순서로 짝짓고 남은 조를 짝 없이 더한다.
func pairSections(ctx context.Context, before, after []section) ([]pairing, error) {
	var pairs []pairing
	usedAfter := make([]bool, len(after))
	titles := make([]string, len(after))
	for index := range after {
		titles[index] = normalized(after[index].title)
	}

	var unmatched, left, right []int
	for index := range before {
		title := normalized(before[index].title)
		match := -1
		for candidate := range after {
			if !usedAfter[candidate] && titles[candidate] == title {
				match = candidate
				break
			}
		}
		if match < 0 {
			unmatched = append(unmatched, index)
			continue
		}
		usedAfter[match] = true
		pairs = append(pairs, pairing{index, match})
	}
	for _, index := range unmatched {
		match := -1
		for candidate := range after {
			if !usedAfter[candidate] && isRenamed(before[index], after[candidate]) {
				match = candidate
				break
			}
		}
		if match < 0 {
			left = append(left, index)
			continue
		}
		usedAfter[match] = true
		pairs = append(pairs, pairing{index, match})
	}
	for index := range after {
		if !usedAfter[index] {
			right = append(right, index)
		}
	}

	oldBodies, newBodies := make([][]rune, len(left)), make([][]rune, len(right))
	for index, position := range left {
		oldBodies[index] = []rune(bodyOf(before[position]))
	}
	for index, position := range right {
		newBodies[index] = []rune(bodyOf(after[position]))
	}
	matched, err := matchBest(ctx, len(left), len(right), similarSection, func(a, b int) float64 {
		return similarity(oldBodies[a], newBodies[b], similarSection)
	})
	if err != nil {
		return nil, err
	}

	for _, match := range matched {
		pair := pairing{-1, -1}
		if match.before >= 0 {
			pair.before = left[match.before]
		}
		if match.after >= 0 {
			pair.after = right[match.after]
		}
		pairs = append(pairs, pair)
	}

	return pairs, nil
}

// isRenamed는 번호가 같고 제목 하나가 다른 제목을 담고 있는지 본다. 본문이 많이 달라도 제목을 고친 같은 조다.
func isRenamed(before, after section) bool {
	return before.number != "" && before.number == after.number &&
		containsEither(normalized(before.title), normalized(after.title))
}

// containsEither는 비어 있지 않은 두 글 중 하나가 다른 하나를 담고 있는지 본다.
func containsEither(first, second string) bool {
	return first != "" && second != "" && (strings.Contains(first, second) || strings.Contains(second, first))
}

// matchBest는 점수가 높은 짝부터 겹치지 않게 고르고, 짝이 없는 항목을 뒤에 붙인다.
func matchBest(ctx context.Context, before, after int, threshold float64, score func(before, after int) float64) ([]pairing, error) {
	type candidate struct {
		pairing
		score float64
	}
	var candidates []candidate
	for a := range before {
		for b := range after {
			if err := ctx.Err(); err != nil {
				return nil, err
			}
			if value := score(a, b); value >= threshold {
				candidates = append(candidates, candidate{pairing{a, b}, value})
			}
		}
	}
	slices.SortStableFunc(candidates, func(a, b candidate) int {
		switch {
		case a.score > b.score:
			return -1
		case a.score < b.score:
			return 1
		default:
			return 0
		}
	})

	var pairs []pairing
	usedBefore, usedAfter := make([]bool, before), make([]bool, after)
	for _, candidate := range candidates {
		if usedBefore[candidate.before] || usedAfter[candidate.after] {
			continue
		}
		usedBefore[candidate.before], usedAfter[candidate.after] = true, true
		pairs = append(pairs, candidate.pairing)
	}
	for index, used := range usedBefore {
		if !used {
			pairs = append(pairs, pairing{index, -1})
		}
	}
	for index, used := range usedAfter {
		if !used {
			pairs = append(pairs, pairing{-1, index})
		}
	}

	return pairs, nil
}

// sectionPositions는 짝마다 이후 문서에서의 위치를 정한다. 삭제된 조는 앞 조의 바로 뒤에 둔다.
func sectionPositions(pairs []pairing, before int) []float64 {
	placed := make([]float64, before)
	for index := range placed {
		placed[index] = -1
	}
	for _, pair := range pairs {
		if pair.before >= 0 && pair.after >= 0 {
			placed[pair.before] = float64(pair.after)
		}
	}

	positions := make([]float64, len(pairs))
	for index, pair := range pairs {
		if pair.after >= 0 {
			positions[index] = float64(pair.after)
			continue
		}
		positions[index] = -0.5
		for previous := pair.before - 1; previous >= 0; previous-- {
			if placed[previous] >= 0 {
				positions[index] = placed[previous] + 0.5
				break
			}
		}
	}

	return positions
}

// skipTables는 한쪽이라도 표를 잘못 읽은 조에서 양쪽 표 행을 모두 빼고 그 위치를 돌려준다.
func skipTables(old, new *section) (UncheckedTable, bool) {
	unchecked := UncheckedTable{BeforeSource: joinSources(), AfterSource: joinSources()}
	skipped := false
	for _, side := range []struct {
		section *section
		source  *Source
	}{{old, &unchecked.BeforeSource}, {new, &unchecked.AfterSource}} {
		if side.section == nil {
			continue
		}
		unchecked.Section = side.section.title
		if side.section.unreadable != nil {
			*side.source = joinSources(*side.section.unreadable)
			skipped = true
		}
	}
	if !skipped {
		return UncheckedTable{}, false
	}

	for _, section := range []*section{old, new} {
		if section != nil {
			section.items = slices.DeleteFunc(slices.Clone(section.items), func(item item) bool { return item.cells != nil })
		}
	}

	return unchecked, true
}

// compareSection은 맞춘 두 조의 바뀐 곳을 찾는다. 한쪽이 nil이면 조 전체를 한 곳으로 돌려준다.
func compareSection(ctx context.Context, old, new *section) ([]positioned, error) {
	if old == nil || new == nil {
		return wholeSection(old, new), nil
	}

	var changes []positioned
	if normalized(old.title) != normalized(new.title) {
		changes = append(changes, positioned{item: -1, Change: Change{
			Section: new.title, Before: old.title, After: new.title,
			BeforeSource: joinSources(old.source), AfterSource: joinSources(new.source),
		}})
	}

	left, right := withoutEqual(old.items, new.items)
	matched, err := matchBest(ctx, len(left), len(right), similarText, func(a, b int) float64 {
		return itemSimilarity(old.items[left[a]], new.items[right[b]])
	})
	if err != nil {
		return nil, err
	}
	for _, match := range matched {
		change := positioned{Change: Change{Section: new.title, BeforeSource: joinSources(), AfterSource: joinSources()}}
		if match.before >= 0 {
			change.item = left[match.before]
			change.Before = old.items[left[match.before]].text
			change.BeforeSource = joinSources(old.items[left[match.before]].source)
		}
		if match.after >= 0 {
			change.item = right[match.after]
			change.After = new.items[right[match.after]].text
			change.AfterSource = joinSources(new.items[right[match.after]].source)
		}
		changes = append(changes, change)
	}

	return changes, nil
}

// wholeSection은 통째로 추가되거나 삭제된 조를 바뀐 곳 하나로 만든다. 본문이 없으면 만들지 않는다.
func wholeSection(old, new *section) []positioned {
	only := new
	if only == nil {
		only = old
	}
	if len(only.items) == 0 {
		return nil
	}

	texts := make([]string, 0, len(only.items))
	sources := make([]Source, 0, len(only.items))
	for _, item := range only.items {
		texts = append(texts, item.text)
		sources = append(sources, item.source)
	}
	text := []rune(strings.Join(texts, " "))
	if len(text) > maxSectionText {
		text = append(text[:maxSectionText], '…')
	}

	change := Change{Section: only.title, BeforeSource: joinSources(), AfterSource: joinSources()}
	if new == nil {
		change.Before, change.BeforeSource = string(text), joinSources(sources...)
	} else {
		change.After, change.AfterSource = string(text), joinSources(sources...)
	}

	return []positioned{{Change: change}}
}

// withoutEqual은 비교용 글자가 같은 항목을 하나씩 맞춰 지우고 남은 항목 번호를 돌려준다.
func withoutEqual(before, after []item) (left, right []int) {
	waiting := map[string][]int{}
	for index, item := range after {
		key := string(item.key)
		waiting[key] = append(waiting[key], index)
	}
	matched := make([]bool, len(after))
	for index, item := range before {
		key := string(item.key)
		if same := waiting[key]; len(same) > 0 {
			matched[same[0]] = true
			waiting[key] = same[1:]
			continue
		}
		left = append(left, index)
	}
	for index := range after {
		if !matched[index] {
			right = append(right, index)
		}
	}

	return left, right
}

// itemSimilarity는 두 항목을 짝지을 점수다. 표 행은 첫 칸이 같을 때만 짝이 된다.
func itemSimilarity(before, after item) float64 {
	if (before.cells == nil) != (after.cells == nil) {
		return 0
	}
	if len(before.cells) > 0 && len(after.cells) > 0 {
		if normalized(before.cells[0]) == normalized(after.cells[0]) {
			return 1
		}
		return 0
	}

	return similarity(before.key, after.key, similarText)
}

// dropMoved는 한 조에서 삭제되고 다른 조에 똑같이 추가된 글을 뺀다(제목을 놓쳐 조 경계가 달라진 경우).
func dropMoved(changes []positioned) []positioned {
	removed, added := map[string]bool{}, map[string]bool{}
	for _, change := range changes {
		if change.After == "" {
			removed[normalized(change.Before)] = true
		}
		if change.Before == "" {
			added[normalized(change.After)] = true
		}
	}

	return slices.DeleteFunc(changes, func(change positioned) bool {
		if change.Before != "" && change.After != "" {
			return false
		}
		key := normalized(change.Before + change.After)
		return removed[key] && added[key]
	})
}

// dropPresent는 문단이 다르게 묶였을 뿐 양쪽 문서에 같은 횟수로 있는 글을 뺀다.
// 한쪽만 그대로 있으면(두 문단이 하나로 묶여 짝이 잘못된 행) 그쪽을 비우고 나머지만 남긴다.
func dropPresent(changes []positioned, before, after string) []positioned {
	isUnchanged := func(text string) bool {
		key := normalized(text)
		if len([]rune(key)) < minPresentLength {
			return false
		}
		count := strings.Count(before, key)
		return count > 0 && count == strings.Count(after, key)
	}

	kept := changes[:0]
	for _, change := range changes {
		sameBefore, sameAfter := isUnchanged(change.Before), isUnchanged(change.After)
		if (sameBefore || change.Before == "") && (sameAfter || change.After == "") {
			continue
		}

		// "9급 …"이 "8급ㆍ9급 …"으로 바뀌면 이전 글이 이후 글 안에 그대로 있다. 고친 문장이므로 양쪽을 남긴다.
		if !containsEither(normalized(change.Before), normalized(change.After)) {
			if sameBefore {
				change.Before, change.BeforeSource = "", joinSources()
			}
			if sameAfter {
				change.After, change.AfterSource = "", joinSources()
			}
		}
		kept = append(kept, change)
	}

	return kept
}
