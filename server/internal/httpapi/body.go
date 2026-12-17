package httpapi

import (
	"encoding/json"
	"io"
	"mime"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
)

// maxBodyBytes는 JSON 요청 본문의 최대 크기다.
const maxBodyBytes = 64 << 10

// Body는 JSON 객체 본문에서 값을 꺼내며 잘못된 값이 하나라도 있었는지 기억한다.
// 값을 모두 꺼낸 뒤 Accepted로 확인하고 나서 사용한다.
type Body struct {
	values  map[string]json.RawMessage
	invalid bool
}

// ReadBody는 JSON 객체 본문을 읽는다. Content-Type이 JSON이 아니거나, 너무 크거나, fields에 없는 이름이 있으면
// 잘못된 입력으로 표시한다. Content-Type 검사는 다른 사이트의 일반 form 전송을 막는다.
func ReadBody(c *gin.Context, fields ...string) *Body {
	body := &Body{}
	content, err := io.ReadAll(io.LimitReader(c.Request.Body, maxBodyBytes+1))
	if err != nil || len(content) > maxBodyBytes || !utf8.Valid(content) || !isJSON(c.GetHeader("Content-Type")) {
		body.invalid = true
		return body
	}
	if err := json.Unmarshal(content, &body.values); err != nil || body.values == nil {
		body.invalid = true
		return body
	}

	for name := range body.values {
		if !slices.Contains(fields, name) {
			body.invalid = true
		}
	}

	return body
}

// isJSON은 application/json 또는 application/*+json인지 확인한다.
func isJSON(contentType string) bool {
	mediaType, _, err := mime.ParseMediaType(contentType)
	if err != nil {
		return false
	}

	return mediaType == "application/json" ||
		strings.HasPrefix(mediaType, "application/") && strings.HasSuffix(mediaType, "+json")
}

// Accepted는 잘못된 값이 있었으면 422로 답하고 false를 돌려준다.
func (b *Body) Accepted(c *gin.Context) bool {
	if b.invalid {
		RejectInput(c)
	}

	return !b.invalid
}

// Has는 이름이 본문에 있고 값이 null이 아닌지 확인한다.
func (b *Body) Has(name string) bool {
	raw, given := b.values[name]

	return given && string(raw) != "null"
}

// Nullable은 이름이 없거나 null이면 nil, 아니면 read로 읽은 값을 돌려준다.
func Nullable[T any](b *Body, name string, read func() T) *T {
	if !b.Has(name) {
		return nil
	}
	value := read()

	return &value
}

// WithDefault는 이름이 없으면 fallback, 있으면 read로 읽은 값을 돌려준다. null은 잘못된 값이다.
func WithDefault[T any](b *Body, name string, fallback T, read func() T) T {
	if _, given := b.values[name]; !given {
		return fallback
	}

	return read()
}

// Text는 글자 수가 minimum 이상 maximum 이하인 문자열을 읽는다.
// PostgreSQL이 저장하지 못하는 NUL 문자는 거부한다.
func (b *Body) Text(name string, minimum, maximum int) string {
	var value *string
	if err := json.Unmarshal(b.values[name], &value); err != nil || value == nil {
		b.invalid = true
		return ""
	}

	length := utf8.RuneCountInString(*value)
	if length < minimum || length > maximum || strings.ContainsRune(*value, 0) {
		b.invalid = true
	}

	return *value
}

// VisibleText는 공백만으로 되지 않은 1자 이상 maximum자 이하 문자열을 읽는다.
func (b *Body) VisibleText(name string, maximum int) string {
	value := b.Text(name, 1, maximum)
	if strings.TrimSpace(value) == "" {
		b.invalid = true
	}

	return value
}

// TrimmedText는 앞뒤 공백을 뺀 글자 수가 1 이상 maximum 이하인 문자열을 읽는다.
func (b *Body) TrimmedText(name string, maximum int) string {
	value := strings.TrimSpace(b.Text(name, 1, maxBodyBytes))
	if value == "" || utf8.RuneCountInString(value) > maximum {
		b.invalid = true
	}

	return value
}

// Choice는 allowed 중 하나인 문자열을 읽는다.
func (b *Body) Choice(name string, allowed ...string) string {
	var value *string
	if err := json.Unmarshal(b.values[name], &value); err != nil || value == nil || !slices.Contains(allowed, *value) {
		b.invalid = true
		return ""
	}

	return *value
}

// Flag는 true 또는 false를 읽는다.
func (b *Body) Flag(name string) bool {
	var value *bool
	if err := json.Unmarshal(b.values[name], &value); err != nil || value == nil {
		b.invalid = true
		return false
	}

	return *value
}

// Integer는 minimum 이상 maximum 이하의 정수를 읽는다. 소수와 문자열은 거부한다.
func (b *Body) Integer(name string, minimum, maximum int32) int32 {
	var value *int32
	if err := json.Unmarshal(b.values[name], &value); err != nil || value == nil || *value < minimum || *value > maximum {
		b.invalid = true
		return 0
	}

	return *value
}
