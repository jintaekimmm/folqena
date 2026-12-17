package chat

import (
	"context"
	"sync"

	"github.com/google/uuid"
)

// runningAnswers는 이 프로세스에서 진행 중인 답변을 대화별로 기억한다. 빈 값을 그대로 쓸 수 있다.
//
// 답변을 멈춰도 모델 호출은 응답 헤더를 받을 때까지 자리를 잡고 있다. 화면은 정리가 끝날 때까지 다음 질문을
// 막아야 하므로 멈춤 요청이 끝을 기다릴 수 있게 한다.
type runningAnswers struct {
	mutex sync.Mutex
	jobs  map[uuid.UUID]map[*runningAnswer]struct{}
}

// runningAnswer는 답변 하나를 멈추는 함수와 끝났음을 알리는 채널이다.
type runningAnswer struct {
	stop func()
	done chan struct{}
}

// add는 답변을 기록한다. 답변이 완전히 끝났을 때 돌려준 함수를 부르는 것은 호출자의 책임이다.
func (r *runningAnswers) add(conversationID uuid.UUID, stop func()) (finished func()) {
	job := &runningAnswer{stop: stop, done: make(chan struct{})}
	r.mutex.Lock()
	defer r.mutex.Unlock()
	if r.jobs == nil {
		r.jobs = map[uuid.UUID]map[*runningAnswer]struct{}{}
	}
	if r.jobs[conversationID] == nil {
		r.jobs[conversationID] = map[*runningAnswer]struct{}{}
	}
	r.jobs[conversationID][job] = struct{}{}

	return func() {
		r.mutex.Lock()
		defer r.mutex.Unlock()
		delete(r.jobs[conversationID], job)
		if len(r.jobs[conversationID]) == 0 {
			delete(r.jobs, conversationID)
		}
		close(job.done)
	}
}

// stop은 대화의 답변을 모두 멈추고 끝나기를 기다린다. ctx가 먼저 끝나면 참을 돌려준다.
func (r *runningAnswers) stop(ctx context.Context, conversationID uuid.UUID) (stillRunning bool) {
	r.mutex.Lock()
	jobs := make([]*runningAnswer, 0, len(r.jobs[conversationID]))
	for job := range r.jobs[conversationID] {
		jobs = append(jobs, job)
	}
	r.mutex.Unlock()

	for _, job := range jobs {
		job.stop()
	}
	for _, job := range jobs {
		select {
		case <-job.done:
		case <-ctx.Done():
			return true
		}
	}

	return false
}
