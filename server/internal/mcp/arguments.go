package mcp

import (
	"encoding/json"
	"errors"
	"math"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/google/uuid"

	"folqena/server/internal/search"
)

// errInvalidArguments는 도구 인자가 입력 조건에 맞지 않는 경우다. 입력 원문은 넣지 않는다.
var errInvalidArguments = errors.New("invalid tool arguments")

type searchArguments struct {
	Query string
	Size  int
	Mode  search.Mode
	Scope search.Scope
}

type listArguments struct {
	Filename string
	Limit    int
	Offset   int
}

type readArguments struct {
	DocumentID uuid.UUID
	Start      int
	MaxBlocks  int
	// Page가 0이면 쪽으로 거르지 않는다.
	Page int
}

// argumentReader는 JSON 객체에서 값을 꺼내며 잘못된 값이 하나라도 있었는지 기억한다.
// 표준 json 디코더는 키 대소문자를 구분하지 않아 이름을 직접 비교한다.
type argumentReader struct {
	values  map[string]json.RawMessage
	invalid bool
}

// newArgumentReader는 allowed에 없는 이름이 있으면 잘못된 입력으로 표시한 reader를 만든다.
func newArgumentReader(values map[string]json.RawMessage, allowed ...string) *argumentReader {
	reader := &argumentReader{values: values}
	for name := range values {
		if !slices.Contains(allowed, name) {
			reader.invalid = true
		}
	}

	return reader
}

// text는 앞뒤 공백을 뺀 1자 이상 maximum자 이하 문자열을 읽는다.
func (r *argumentReader) text(name string, maximum int) string {
	var value *string
	if err := json.Unmarshal(r.values[name], &value); err != nil || value == nil {
		r.invalid = true
		return ""
	}

	trimmed := strings.TrimSpace(*value)
	if trimmed == "" || utf8.RuneCountInString(trimmed) > maximum {
		r.invalid = true
	}

	return trimmed
}

// texts는 앞뒤 공백을 뺀 1자 이상 maximum자 이하 문자열을 1개 이상 maxItems개까지 읽는다.
func (r *argumentReader) texts(name string, maxItems, maximum int) []string {
	var values []*string
	if err := json.Unmarshal(r.values[name], &values); err != nil || len(values) == 0 || len(values) > maxItems {
		r.invalid = true
		return nil
	}

	texts := make([]string, 0, len(values))
	for _, value := range values {
		if value == nil {
			r.invalid = true
			return nil
		}
		text := strings.TrimSpace(*value)
		if text == "" || utf8.RuneCountInString(text) > maximum || strings.ContainsRune(text, 0) {
			r.invalid = true
			return nil
		}
		texts = append(texts, text)
	}

	return texts
}

// number는 minimum 이상 maximum 이하 정수를 읽는다. 없으면 fallback이다. 5.0처럼 값이 정수인 소수도 받는다.
func (r *argumentReader) number(name string, fallback, minimum, maximum int) int {
	raw, given := r.values[name]
	if !given {
		return fallback
	}

	value, err := strconv.ParseFloat(string(raw), 64)
	inRange := err == nil && value == math.Trunc(value) && value >= float64(minimum) && value <= float64(maximum)
	if !inRange {
		r.invalid = true
		return fallback
	}

	return int(value)
}

// given은 값이 있고 null이 아닌지 확인한다.
func (r *argumentReader) given(name string) bool {
	raw, found := r.values[name]

	return found && string(raw) != "null"
}

// finish는 잘못된 값이 있었으면 errInvalidArguments를 돌려준다.
func (r *argumentReader) finish() error {
	if r.invalid {
		return errInvalidArguments
	}

	return nil
}

// parseSearchArguments는 search_documents 입력을 검증한다.
func parseSearchArguments(values map[string]json.RawMessage) (searchArguments, error) {
	reader := newArgumentReader(values, "query", "size", "mode", "document_ids", "tags")
	arguments := searchArguments{
		Query: reader.text("query", 500),
		Size:  reader.number("size", 8, 1, 20),
		Mode:  search.Hybrid,
	}

	if _, found := values["mode"]; found {
		arguments.Mode = search.Mode(reader.text("mode", 16))
		known := []search.Mode{search.Hybrid, search.Keyword, search.Vector}
		reader.invalid = reader.invalid || !slices.Contains(known, arguments.Mode)
	}
	if reader.given("tags") {
		arguments.Scope.Tags = reader.texts("tags", 10, 30)
	}
	if reader.given("document_ids") {
		for _, text := range reader.texts("document_ids", 50, 64) {
			id, err := uuid.Parse(text)
			if err != nil {
				return searchArguments{}, errInvalidArguments
			}
			arguments.Scope.DocumentIDs = append(arguments.Scope.DocumentIDs, id)
		}
	}

	return arguments, reader.finish()
}

// parseListArguments는 list_documents 입력을 검증한다.
func parseListArguments(values map[string]json.RawMessage) (listArguments, error) {
	reader := newArgumentReader(values, "filename", "limit", "offset")
	arguments := listArguments{
		Limit:  reader.number("limit", 20, 1, 50),
		Offset: reader.number("offset", 0, 0, 10_000),
	}
	if reader.given("filename") {
		arguments.Filename = reader.text("filename", 100)
	}

	return arguments, reader.finish()
}

// parseReadArguments는 read_document 입력을 검증한다.
func parseReadArguments(values map[string]json.RawMessage) (readArguments, error) {
	reader := newArgumentReader(values, "document_id", "start", "max_blocks", "page")
	arguments := readArguments{
		Start:     reader.number("start", 0, 0, 100_000),
		MaxBlocks: reader.number("max_blocks", 30, 1, 60),
	}
	if reader.given("page") {
		arguments.Page = reader.number("page", 0, 1, 10_000)
	}

	documentID, err := uuid.Parse(reader.text("document_id", 64))
	if err != nil {
		return readArguments{}, errInvalidArguments
	}
	arguments.DocumentID = documentID

	return arguments, reader.finish()
}
