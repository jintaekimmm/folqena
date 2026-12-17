// Package refusal은 업무 규칙으로 요청을 거부할 때 쓰는 오류를 정한다.
package refusal

// Error는 거부 이유의 고정 코드와 HTTP 상태다. 입력값이나 내부 사정은 담지 않는다.
type Error struct {
	Status int
	Code   string
}

// New는 거부 오류를 만든다. 패키지 변수로 한 번 만들어 errors.Is로 비교해 쓴다.
func New(status int, code string) *Error {
	return &Error{Status: status, Code: code}
}

// Error는 고정 코드를 돌려준다.
func (e *Error) Error() string {
	return e.Code
}
