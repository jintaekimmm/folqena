package mcp

import (
	"encoding/json"
	"errors"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

// objectOf는 검사용 JSON 객체를 인자 형식으로 읽는다.
func objectOf(t *testing.T, text string) map[string]json.RawMessage {
	t.Helper()
	var values map[string]json.RawMessage
	if err := json.Unmarshal([]byte(text), &values); err != nil {
		t.Fatal(err)
	}

	return values
}

// TestArgumentsAreStrict는 이름 대소문자·null·소수·큰 수처럼 HTTP 검사에 없는 잘못된 인자를 거부하는지 확인한다.
func TestArgumentsAreStrict(t *testing.T) {
	for _, text := range []string{
		`{"Query":"출장비"}`, `{"query":null}`, `{"query":1}`, `{"query":"a","size":null}`,
		`{"query":"a","size":1.5}`, `{"query":"a","size":true}`, `{"query":"a","size":1e400}`, `{"query":"a","mode":null}`,
		`{"query":"a","tags":[]}`, `{"query":"a","tags":[" "]}`, `{"query":"a","tags":[null]}`, `{"query":"a","tags":"규정"}`,
		`{"query":"a","document_ids":["x"]}`, `{"query":"a","document_ids":[]}`,
	} {
		if _, err := parseSearchArguments(objectOf(t, text)); !errors.Is(err, errInvalidArguments) {
			t.Errorf("%s was accepted", text)
		}
	}

	searching, err := parseSearchArguments(objectOf(t, `{"query":" 출장비 ","size":5.0}`))
	if err != nil || !reflect.DeepEqual(searching, searchArguments{Query: "출장비", Size: 5, Mode: "hybrid"}) {
		t.Errorf("unexpected search arguments: %v, %v", searching, err)
	}
	scoped, err := parseSearchArguments(objectOf(t,
		`{"query":"출장비","tags":[" 규정 "],"document_ids":["11111111-2222-4333-8444-555555555555"]}`))
	if err != nil || len(scoped.Scope.DocumentIDs) != 1 || !slices.Equal(scoped.Scope.Tags, []string{"규정"}) {
		t.Errorf("unexpected scope: %+v, %v", scoped.Scope, err)
	}
	listing, err := parseListArguments(objectOf(t, `{"filename":null}`))
	if err != nil || listing != (listArguments{Limit: 20}) {
		t.Errorf("unexpected list arguments: %v, %v", listing, err)
	}
	reading, err := parseReadArguments(objectOf(t, `{"document_id":"11111111-2222-4333-8444-555555555555","page":null}`))
	if err != nil || reading.Page != 0 || reading.MaxBlocks != 30 {
		t.Errorf("unexpected read arguments: %v, %v", reading, err)
	}
}

// TestParseMessage는 JSON 오류와 요청 형식 오류를 나누고 id를 받은 표기 그대로 남기는지 확인한다.
func TestParseMessage(t *testing.T) {
	for _, body := range []string{"", "{", "\"\xff\"", `{} {}`} {
		if _, err := parseMessage([]byte(body)); !errors.Is(err, errNotJSON) {
			t.Errorf("%q: %v", body, err)
		}
	}
	for _, body := range []string{
		`null`, `1`, `{"JSONRPC":"2.0","id":1,"method":"ping"}`, `{"jsonrpc":"2.0","id":{},"method":"ping"}`,
		`{"jsonrpc":"2.0","id":1,"method":""}`, `{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}`,
	} {
		if _, err := parseMessage([]byte(body)); !errors.Is(err, errNotRequest) {
			t.Errorf("%q: %v", body, err)
		}
	}

	for _, id := range []string{`9007199254740993`, `"가"`} {
		received, err := parseMessage([]byte(`{"jsonrpc":"2.0","id":` + id + `,"method":"ping","extra":1}`))
		if err != nil || string(received.id) != id {
			t.Errorf("id %s: %s, %v", id, received.id, err)
		}
	}
	notification, err := parseMessage([]byte(`{"jsonrpc":"2.0","id":null,"method":"ping"}`))
	if err != nil || notification.id != nil {
		t.Errorf("null id is not a notification: %v", err)
	}
}

// TestReadingBlocks는 표 셀을 행·열 순서로 잇고, 읽기 블록이 없는 결과를 거부하는지 확인한다.
func TestReadingBlocks(t *testing.T) {
	blocks, err := readingBlocks([]byte(`{
		"document": {"tables": [{"self_ref": "#/tables/0", "data": {"table_cells": [
			{"start_row_offset_idx": 1, "start_col_offset_idx": 1, "text": "1200"},
			{"start_row_offset_idx": 0, "start_col_offset_idx": 0, "text": "항목"},
			{"start_row_offset_idx": 1, "start_col_offset_idx": 0, "text": "인건비"},
			{"start_row_offset_idx": 0, "start_col_offset_idx": 1, "text": ""}]}}]},
		"reading": {"blocks": [
			{"kind": "table", "page_nos": [1], "text": "대체 글자", "source_refs": ["#/tables/0"]},
			{"kind": "table", "page_nos": [2], "text": "표 없음", "source_refs": ["#/tables/9"]}]}}`))
	if err != nil || len(blocks) != 2 {
		t.Fatalf("unexpected blocks: %v, %v", blocks, err)
	}
	if blocks[0].Text != "항목 | \n인건비 | 1200" || blocks[1].Text != "표 없음" {
		t.Errorf("unexpected text: %q, %q", blocks[0].Text, blocks[1].Text)
	}

	if _, err := readingBlocks([]byte(`{"document":{}}`)); !errors.Is(err, errReadingMissing) {
		t.Errorf("missing reading was accepted: %v", err)
	}
}

// TestSelectBlocks는 첫 블록은 글자 수 상한을 넘어도 주고, 쪽으로 거를 때도 다음 번호를 맞게 주는지 확인한다.
func TestSelectBlocks(t *testing.T) {
	blocks := []block{
		{Index: 0, PageNos: []int{1}, Text: strings.Repeat("가", maxReadCharacters+1)},
		{Index: 1, PageNos: []int{2}, Text: "나"},
		{Index: 2, PageNos: []int{1}, Text: "다"},
	}

	selected, next := selectBlocks(blocks, readArguments{MaxBlocks: 30})
	if len(selected) != 1 || next == nil || *next != 1 {
		t.Errorf("unexpected first part: %d blocks, next %v", len(selected), next)
	}
	selected, next = selectBlocks(blocks, readArguments{MaxBlocks: 1, Page: 1})
	if len(selected) != 1 || next == nil || *next != 2 {
		t.Errorf("unexpected page part: %d blocks, next %v", len(selected), next)
	}
	selected, next = selectBlocks(blocks, readArguments{MaxBlocks: 30, Start: 9})
	if selected == nil || len(selected) != 0 || next != nil {
		t.Errorf("unexpected end: %v, next %v", selected, next)
	}
}

// TestOriginAllowed는 포트·대소문자를 무시하고 호스트만 비교하며 읽을 수 없는 Origin을 거부하는지 확인한다.
func TestOriginAllowed(t *testing.T) {
	hosts := []string{"localhost"}
	for origin, expected := range map[string]bool{
		"https://localhost:9443": true, "https://LOCALHOST": true, "https://localhost.evil.example": false,
		"null": false, "://": false, "": false,
	} {
		if originAllowed([]string{origin}, hosts) != expected {
			t.Errorf("origin %q: expected %v", origin, expected)
		}
	}
	if !originAllowed(nil, hosts) || !originAllowed([]string{"null"}, []string{"*"}) {
		t.Error("missing origin or wildcard host was refused")
	}
}

// TestIsoTime은 마이크로초가 0이면 생략하는지 확인한다.
func TestIsoTime(t *testing.T) {
	value := time.Date(2026, 12, 17, 9, 0, 0, 1000, time.FixedZone("KST", 9*3600))
	if text := isoTime(value); text != "2026-12-17T00:00:00.000001+00:00" {
		t.Error(text)
	}
	if text := isoTime(value.Truncate(time.Second)); text != "2026-12-17T00:00:00+00:00" {
		t.Error(text)
	}
}
