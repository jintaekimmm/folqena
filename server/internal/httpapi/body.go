package httpapi

import (
	"encoding/json"
	"io"
	"mime"
	"net/http"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
)

// maxBodyBytes는 JSON 요청 본문의 최대 크기다.
const maxBodyBytes = 64 << 10

// Body는 JSON 객체 본문에서 값을 꺼내며 잘못된 값이 하나라도 있었는지 기억한다.
// 값을 모두 꺼낸 뒤 Accepted로 확인하고 나서 사용한다.
type Body struct {
	values  map[string]json.RawMessage
	nested  []*Body
	invalid bool
}

// ReadBody는 64KB까지의 JSON 객체 본문을 읽는다. Content-Type이 JSON이 아니거나, 너무 크거나, fields에 없는
// 이름이 있으면 잘못된 입력으로 표시한다. Content-Type 검사는 다른 사이트의 일반 form 전송을 막는다.
func ReadBody(c *gin.Context, fields ...string) *Body {
	return ReadBodyUpTo(c, maxBodyBytes, fields...)
}

// ReadBodyUpTo는 ReadBody와 같지만 본문을 limit bytes까지 받는다.
func ReadBodyUpTo(c *gin.Context, limit int64, fields ...string) *Body {
	content, err := io.ReadAll(io.LimitReader(c.Request.Body, limit+1))
	// 서버의 읽기 제한 시간은 본문을 받는 동안만 필요하다. 그대로 두면 오래 걸리는 답변이 중간에 취소된다.
	_ = http.NewResponseController(c.Writer).SetReadDeadline(time.Time{})
	if err != nil || int64(len(content)) > limit || !utf8.Valid(content) || !isJSON(c.GetHeader("Content-Type")) {
		return &Body{invalid: true}
	}

	return parseObject(content, fields)
}

// parseObject는 JSON 객체를 읽는다. 객체가 아니거나 fields에 없는 이름이 있으면 잘못된 입력으로 표시한다.
func parseObject(content []byte, fields []string) *Body {
	body := &Body{}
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

// Object는 본문 안의 JSON 객체를 읽는다. 그 안의 잘못된 값도 바깥 본문의 Accepted가 함께 확인한다.
func (b *Body) Object(name string, fields ...string) *Body {
	nested := parseObject(b.values[name], fields)
	b.nested = append(b.nested, nested)

	return nested
}

// Reject는 호출자가 따로 확인한 조건에 맞지 않는 입력으로 표시한다.
func (b *Body) Reject() {
	b.invalid = true
}

// Require는 null이어도 되지만 반드시 있어야 하는 이름을 확인한다.
func (b *Body) Require(names ...string) {
	for _, name := range names {
		if _, given := b.values[name]; !given {
			b.invalid = true
		}
	}
}

// isInvalid는 이 본문이나 안쪽 객체에 잘못된 값이 있었는지 확인한다.
func (b *Body) isInvalid() bool {
	return b.invalid || slices.ContainsFunc(b.nested, (*Body).isInvalid)
}

// UUID는 UUID 문자열을 읽는다.
func (b *Body) UUID(name string) uuid.UUID {
	id, err := uuid.Parse(b.Text(name, 1, maxBodyBytes))
	if err != nil {
		b.invalid = true
	}

	return id
}

// TextGroups는 문자열 배열의 배열을 읽는다. 배열 수와 문자열 글자 수를 제한한다.
func (b *Body) TextGroups(name string, maxGroups, maxLength int) [][]string {
	var groups [][]*string
	if err := json.Unmarshal(b.values[name], &groups); err != nil || groups == nil || len(groups) > maxGroups {
		b.invalid = true
		return nil
	}

	texts := make([][]string, len(groups))
	for number, group := range groups {
		if group == nil {
			b.invalid = true
		}
		for _, text := range group {
			if text == nil || utf8.RuneCountInString(*text) > maxLength || strings.ContainsRune(*text, 0) {
				b.invalid = true
				return nil
			}
			texts[number] = append(texts[number], *text)
		}
	}

	return texts
}

// Texts는 문자열 배열을 읽는다. 앞뒤 공백을 빼고 같은 값은 한 번만 남긴다.
// 빈 값, maximum자를 넘는 값, maxItems개를 넘는 배열은 잘못된 입력이다.
func (b *Body) Texts(name string, maxItems, maximum int) []string {
	var values []*string
	if err := json.Unmarshal(b.values[name], &values); err != nil || values == nil || len(values) > maxItems {
		b.invalid = true
		return nil
	}

	texts := []string{}
	for _, value := range values {
		if value == nil {
			b.invalid = true
			return nil
		}
		text := strings.TrimSpace(*value)
		if text == "" || utf8.RuneCountInString(text) > maximum || strings.ContainsRune(text, 0) {
			b.invalid = true
			return nil
		}
		if !slices.Contains(texts, text) {
			texts = append(texts, text)
		}
	}

	return texts
}

// UUIDs는 UUID 문자열 배열을 읽는다. 같은 값은 한 번만 남긴다.
func (b *Body) UUIDs(name string, maxItems int) []uuid.UUID {
	ids := []uuid.UUID{}
	for _, text := range b.Texts(name, maxItems, uuidLength) {
		id, err := uuid.Parse(text)
		if err != nil {
			b.invalid = true
			return nil
		}
		if !slices.Contains(ids, id) {
			ids = append(ids, id)
		}
	}

	return ids
}

// Time은 시간대가 있는 RFC 3339 시각을 읽는다.
func (b *Body) Time(name string) time.Time {
	value, err := time.Parse(time.RFC3339, b.Text(name, 1, maxBodyBytes))
	if err != nil || value.Year() < 1 || value.Year() > 9999 {
		b.invalid = true
	}

	return value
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
	if b.isInvalid() {
		RejectInput(c)
		return false
	}

	return true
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
