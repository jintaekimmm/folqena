package mcp

import (
	"bytes"
	"encoding/json"
	"errors"
	"strconv"
	"unicode/utf8"
)

const (
	parseError     = -32700
	invalidRequest = -32600
	methodNotFound = -32601
	invalidParams  = -32602

	maxNameLength = 100
)

var (
	errNotJSON    = errors.New("body is not JSON")
	errNotRequest = errors.New("body is not a JSON-RPC request")
)

// message는 받은 JSON-RPC 2.0 메시지다. id가 nil이면 알림이다. id는 받은 표기 그대로 돌려준다.
type message struct {
	id     json.RawMessage
	method string
	params map[string]json.RawMessage
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type rpcResponse struct {
	Version string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

// parseMessage는 본문을 JSON-RPC 요청으로 읽는다. JSON이 아니면 errNotJSON, 요청 형식이 아니면 errNotRequest다.
func parseMessage(body []byte) (message, error) {
	if !utf8.Valid(body) || !json.Valid(body) {
		return message{}, errNotJSON
	}

	var fields map[string]json.RawMessage
	if err := json.Unmarshal(body, &fields); err != nil || fields == nil {
		return message{}, errNotRequest
	}

	var version, method string
	versionErr := json.Unmarshal(fields["jsonrpc"], &version)
	methodErr := json.Unmarshal(fields["method"], &method)
	if versionErr != nil || version != "2.0" || methodErr != nil || !isName(method) {
		return message{}, errNotRequest
	}

	params, validParams := optionalObject(fields["params"])
	id, validID := messageID(fields["id"])
	if !validParams || !validID {
		return message{}, errNotRequest
	}

	return message{id: id, method: method, params: params}, nil
}

// messageID는 정수나 문자열 id를 그대로 돌려준다. 없거나 null이면 알림이므로 nil이다.
func messageID(raw json.RawMessage) (json.RawMessage, bool) {
	if len(raw) == 0 || string(raw) == "null" {
		return nil, true
	}
	if raw[0] == '"' {
		return raw, true
	}
	_, err := strconv.ParseInt(string(raw), 10, 64)

	return raw, err == nil
}

// optionalObject는 JSON 객체를 읽는다. 없거나 null이면 빈 객체다. 다른 형식이면 false다.
func optionalObject(raw json.RawMessage) (map[string]json.RawMessage, bool) {
	fields := map[string]json.RawMessage{}
	if len(raw) == 0 || string(raw) == "null" {
		return fields, true
	}
	err := json.Unmarshal(raw, &fields)

	return fields, err == nil
}

// parseToolCall은 tools/call의 params에서 도구 이름과 인자를 읽는다.
func parseToolCall(params map[string]json.RawMessage) (string, map[string]json.RawMessage, bool) {
	var name string
	if err := json.Unmarshal(params["name"], &name); err != nil || !isName(name) {
		return "", nil, false
	}

	raw, given := params["arguments"]
	if given && string(raw) == "null" {
		return "", nil, false
	}
	arguments, valid := optionalObject(raw)

	return name, arguments, valid
}

// isName은 메서드·도구 이름이 1~100자인지 확인한다.
func isName(name string) bool {
	length := utf8.RuneCountInString(name)

	return length >= 1 && length <= maxNameLength
}

// encode는 HTML 문자를 바꾸지 않고 JSON bytes를 만든다.
func encode(value any) ([]byte, error) {
	var output bytes.Buffer
	encoder := json.NewEncoder(&output)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		return nil, err
	}

	return bytes.TrimSuffix(output.Bytes(), []byte("\n")), nil
}
