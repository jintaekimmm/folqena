package search

import (
	"testing"

	"github.com/google/uuid"
)

// TestPlacementTable은 방식마다의 순위를 문단별로 모으고, 결합 검색 순위 다음에 키워드·의미 순위로 늘어놓는지 확인한다.
func TestPlacementTable(t *testing.T) {
	document := uuid.New()
	chunk := func(index int, score float64) Result {
		return Result{Location: Location{DocumentID: document, ChunkIndex: index}, Score: score}
	}
	table := newPlacementTable()
	table.add(Keyword, []Result{chunk(0, 9), chunk(1, 8), chunk(2, 7)}, []string{"old"})
	table.add(Vector, []Result{chunk(3, 0.9), chunk(1, 0.8)}, []string{"old"})
	table.add(Hybrid, []Result{chunk(1, 0.7), chunk(3, 0.5)}, nil)

	chunks := table.sorted()
	var order []int
	for _, found := range chunks {
		order = append(order, found.ChunkIndex)
	}
	if len(order) != 4 || order[0] != 1 || order[1] != 3 || order[2] != 0 || order[3] != 2 {
		t.Fatalf("unexpected order: %v", order)
	}
	if first := chunks[0]; *first.Hybrid != (Placement{1, 0.7}) || *first.Keyword != (Placement{2, 8}) || *first.Vector != (Placement{2, 0.8}) {
		t.Errorf("unexpected placements: %+v", first)
	}
	if chunks[2].Hybrid != nil || chunks[2].Vector != nil {
		t.Error("a chunk that was not a candidate must not have a rank")
	}
	if len(table.dropped) != 1 {
		t.Errorf("the same dropped chunk was counted twice: %v", table.dropped)
	}
}
