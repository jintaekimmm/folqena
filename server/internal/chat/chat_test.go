package chat

import (
	"context"
	"reflect"
	"testing"
	"time"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/gateway"
	"folqena/server/internal/testcases"
)

// TestTitlesAndRewrites는 대화 제목과 검색용 질문 읽기를 기준 결과와 비교한다.
func TestTitlesAndRewrites(t *testing.T) {
	type titleCase struct{ Question, Title string }
	for _, item := range testcases.Load[[]titleCase](t, "titles.json") {
		if got := makeTitle(item.Question); got != item.Title {
			t.Errorf("makeTitle(%q) = %q, want %q", item.Question, got, item.Title)
		}
	}

	type rewriteCase struct{ Content, Question string }
	for _, item := range testcases.Load[[]rewriteCase](t, "rewrites.json") {
		if got := parseRewrite(item.Content, "원래"); got != item.Question {
			t.Errorf("parseRewrite(%q) = %q, want %q", item.Content, got, item.Question)
		}
	}
}

// TestRewriteMessages는 이전 대화에서 인용을 빼고 길이를 줄인 모델 입력을 기준 결과와 비교한다.
func TestRewriteMessages(t *testing.T) {
	long := "답 [S1]. "
	for range 700 {
		long += "가"
	}
	got := rewriteMessages([]sqlcgen.ListRecentMessagesRow{
		{Question: "q1", Answer: long}, {Question: "q2", Answer: "근거 없음"},
	}, "그건?")
	if want := testcases.Load[[]gateway.Message](t, "rewrite_messages.json"); !reflect.DeepEqual(got, want) {
		t.Errorf("messages = %q, want %q", got, want)
	}
}

// TestStopWaitsForRunningAnswer는 멈춤이 답변을 멈추고, 정리가 끝날 때까지 기다리는지 확인한다.
func TestStopWaitsForRunningAnswer(t *testing.T) {
	var running runningAnswers
	conversation := uuid.New()
	if running.stop(context.Background(), conversation) {
		t.Fatal("stop of an idle conversation reported a running answer")
	}

	stopped := make(chan struct{})
	finished := running.add(conversation, func() {
		select {
		case <-stopped:
		default:
			close(stopped)
		}
	})
	short, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if !running.stop(short, conversation) {
		t.Fatal("stop returned before the answer finished")
	}
	<-stopped

	go finished()
	if running.stop(context.Background(), conversation) {
		t.Fatal("finished answer still reported as running")
	}
	if len(running.jobs) != 0 {
		t.Fatalf("jobs left: %d", len(running.jobs))
	}
}
