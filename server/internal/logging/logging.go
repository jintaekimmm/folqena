// Package logging은 고정 이벤트 이름과 식별자·수치만 JSON 한 줄로 표준 출력에 기록한다.
//
// 형식은 Python API의 로그(src/domain/common/logging.py)와 같다. 질의·문서 본문·파일 이름·인증 헤더를
// 넘기지 않는 것은 호출자의 책임이다. 오류 문구는 입력값이 섞일 수 있어 설정으로 켰을 때만 기록한다.
package logging

import (
	"errors"
	"fmt"
	"io"
	"log/slog"
	"strings"

	"github.com/jackc/pgx/v5/pgconn"
)

const maxMessageLength = 500

// Logger는 컴포넌트 하나의 이벤트를 기록한다.
type Logger struct {
	base          *slog.Logger
	errorMessages bool
}

// New는 output에 JSON 줄을 쓰는 기록기를 만든다. errorMessages가 true면 오류 문구도 남긴다.
func New(output io.Writer, errorMessages bool) Logger {
	handler := slog.NewJSONHandler(output, &slog.HandlerOptions{ReplaceAttr: renameStandardFields})

	return Logger{base: slog.New(handler), errorMessages: errorMessages}
}

// renameStandardFields는 slog 기본 필드를 기존 로그의 이름·형식(timestamp·level·event)으로 바꾼다.
func renameStandardFields(groups []string, attribute slog.Attr) slog.Attr {
	if len(groups) > 0 {
		return attribute
	}

	switch attribute.Key {
	case slog.TimeKey:
		return slog.String("timestamp", attribute.Value.Time().UTC().Format("2006-01-02T15:04:05.000+00:00"))
	case slog.MessageKey:
		return slog.String("event", attribute.Value.String())
	}

	return attribute
}

// Component는 로그에 컴포넌트 이름을 붙인 기록기를 만든다.
func (l Logger) Component(name string) Logger {
	return Logger{base: l.base.With("component", name), errorMessages: l.errorMessages}
}

// Event는 정상 처리 이벤트를 기록한다. fields는 이름과 값을 번갈아 적는다.
func (l Logger) Event(event string, fields ...any) {
	l.base.Info(event, fields...)
}

// Failure는 오류 종류(PostgreSQL 오류면 SQLSTATE 포함)와 함께 실패 이벤트를 기록한다.
func (l Logger) Failure(event string, err error, fields ...any) {
	fields = append(fields, "exception_type", errorType(err))
	if l.errorMessages {
		message := strings.Join(strings.Fields(err.Error()), " ")
		fields = append(fields, "exception_message", truncate(message, maxMessageLength))
	}

	l.base.Error(event, fields...)
}

// errorType은 감싼 오류의 가장 안쪽 종류를 돌려준다. 문구는 넣지 않는다.
func errorType(err error) string {
	var postgres *pgconn.PgError
	if errors.As(err, &postgres) {
		return "postgresql:" + postgres.Code
	}

	for {
		inner := errors.Unwrap(err)
		if inner == nil {
			return fmt.Sprintf("%T", err)
		}
		err = inner
	}
}

// truncate는 문자열을 글자 수 기준으로 자른다.
func truncate(text string, limit int) string {
	runes := []rune(text)
	if len(runes) <= limit {
		return text
	}

	return string(runes[:limit])
}
