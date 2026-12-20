package compare

// similarity는 두 글의 비슷한 정도를 0~1로 잰다: 순서대로 겹치는 글자 수 × 2 ÷ 두 글의 길이 합.
//
// 가장 긴 공통 부분을 찾고 그 앞뒤에서 되풀이한다(Python difflib의 SequenceMatcher와 같은 방법).
// 점수가 threshold에 닿을 수 없는 글은 자세히 재지 않고 0을 돌려준다.
func similarity(before, after []rune, threshold float64) float64 {
	total := len(before) + len(after)
	if total == 0 {
		return 1
	}
	if float64(2*min(len(before), len(after)))/float64(total) < threshold {
		return 0
	}
	if float64(2*sharedCharacters(before, after))/float64(total) < threshold {
		return 0
	}

	positions := map[rune][]int{}
	for index, character := range after {
		positions[character] = append(positions[character], index)
	}

	return float64(2*matchedCharacters(before, after, positions)) / float64(total)
}

// sharedCharacters는 순서를 보지 않고 겹치는 글자 수를 센다. 실제로 겹치는 수의 상한이다.
func sharedCharacters(before, after []rune) int {
	counts := map[rune]int{}
	for _, character := range after {
		counts[character]++
	}
	shared := 0
	for _, character := range before {
		if counts[character] > 0 {
			counts[character]--
			shared++
		}
	}

	return shared
}

// span은 아직 맞추지 않은 두 글의 구간이다. 끝은 포함하지 않는다.
type span struct {
	beforeStart, beforeEnd int
	afterStart, afterEnd   int
}

// matchedCharacters는 순서대로 겹치는 글자 수를 센다. positions는 after의 글자별 위치다.
func matchedCharacters(before, after []rune, positions map[rune][]int) int {
	matched := 0
	waiting := []span{{0, len(before), 0, len(after)}}
	// lengths[j+1]은 before의 바로 앞 글자까지 after[j]에서 끝나는 공통 길이다. 구간마다 다시 지운다.
	lengths, next := make([]int, len(after)+1), make([]int, len(after)+1)

	for len(waiting) > 0 {
		current := waiting[len(waiting)-1]
		waiting = waiting[:len(waiting)-1]

		startBefore, startAfter, size := current.beforeStart, current.afterStart, 0
		clear(lengths[current.afterStart : current.afterEnd+1])
		clear(next[current.afterStart : current.afterEnd+1])
		for index := current.beforeStart; index < current.beforeEnd; index++ {
			for _, position := range positions[before[index]] {
				if position < current.afterStart {
					continue
				}
				if position >= current.afterEnd {
					break
				}
				length := 1
				if position > current.afterStart {
					length += lengths[position]
				}
				next[position+1] = length
				if length > size {
					startBefore, startAfter, size = index-length+1, position-length+1, length
				}
			}
			lengths, next = next, lengths
			clear(next[current.afterStart : current.afterEnd+1])
		}
		if size == 0 {
			continue
		}

		matched += size
		if current.beforeStart < startBefore && current.afterStart < startAfter {
			waiting = append(waiting, span{current.beforeStart, startBefore, current.afterStart, startAfter})
		}
		if startBefore+size < current.beforeEnd && startAfter+size < current.afterEnd {
			waiting = append(waiting, span{startBefore + size, current.beforeEnd, startAfter + size, current.afterEnd})
		}
	}

	return matched
}
