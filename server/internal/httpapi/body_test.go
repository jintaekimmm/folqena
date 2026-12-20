package httpapi

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
)

// readBody는 본문 하나로 검사용 요청을 만들어 읽는다.
func readBody(contentType, content string, fields ...string) *Body {
	context, _ := gin.CreateTestContext(httptest.NewRecorder())
	context.Request = httptest.NewRequest(http.MethodPost, "/", strings.NewReader(content))
	context.Request.Header.Set("Content-Type", contentType)

	return ReadBody(context, fields...)
}

// TestReadBody는 JSON 객체가 아니거나 정의하지 않은 이름이 있는 본문을 거부하는지 확인한다.
func TestReadBody(t *testing.T) {
	for _, contentType := range []string{"application/json", "application/json; charset=utf-8", "application/merge+json"} {
		if readBody(contentType, `{"name":"a"}`, "name").invalid {
			t.Errorf("%s was rejected", contentType)
		}
	}

	for _, item := range [][2]string{
		{"", `{"name":"a"}`}, {"text/plain", `{"name":"a"}`}, {"application/x-www-form-urlencoded", "name=a"},
		{"application/json", ""}, {"application/json", "null"}, {"application/json", `["name"]`},
		{"application/json", `{"Name":"a"}`}, {"application/json", `{"name":"a"} {}`}, {"application/json", "{\"name\":\"\xff\"}"},
		{"application/json", `{"name":"` + strings.Repeat("a", maxBodyBytes) + `"}`},
	} {
		if !readBody(item[0], item[1], "name").invalid {
			t.Errorf("%s %.40q was accepted", item[0], item[1])
		}
	}
}

// TestBodyValues는 값의 형식·범위를 확인하고, 없는 값과 null을 구분하는지 확인한다.
func TestBodyValues(t *testing.T) {
	readers := map[string]func(*Body){
		"text":    func(b *Body) { b.Text("value", 1, 3) },
		"visible": func(b *Body) { b.VisibleText("value", 3) },
		"choice":  func(b *Body) { b.Choice("value", "red", "blue") },
		"flag":    func(b *Body) { b.Flag("value") },
		"integer": func(b *Body) { b.Integer("value", 1, 9) },
	}
	accepted := map[string][]string{
		"text": {`"가나다"`, `" "`}, "visible": {`" a "`}, "choice": {`"red"`}, "flag": {`true`, `false`}, "integer": {`1`, `9`},
	}
	rejected := map[string][]string{
		"text":    {`""`, `"가나다라"`, `1`, `null`, `"\u0000"`},
		"visible": {`"  "`, `null`},
		"choice":  {`"RED"`, `"green"`, `null`},
		"flag":    {`"true"`, `1`, `null`},
		"integer": {`0`, `10`, `1.5`, `"5"`, `true`, `null`, `1e400`},
	}
	for name, read := range readers {
		for _, value := range accepted[name] {
			body := readBody("application/json", `{"value":`+value+`}`, "value")
			if read(body); body.invalid {
				t.Errorf("%s rejected %s", name, value)
			}
		}
		for _, value := range rejected[name] {
			body := readBody("application/json", `{"value":`+value+`}`, "value")
			if read(body); !body.invalid {
				t.Errorf("%s accepted %s", name, value)
			}
		}
		body := readBody("application/json", `{}`, "value")
		if read(body); !body.invalid {
			t.Errorf("%s accepted a missing value", name)
		}
	}

	body := readBody("application/json", `{"empty":null}`, "empty")
	read := func() string { return body.Text("empty", 1, 3) }
	if Nullable(body, "empty", read) != nil || WithDefault(body, "missing", "기본", read) != "기본" || body.invalid {
		t.Error("an optional value was not handled")
	}
	if WithDefault(body, "empty", "기본", read); !body.invalid {
		t.Error("null replaced a default value")
	}
}

// TestTimestamp는 기존 API와 같은 시각 표기인지 확인한다.
func TestTimestamp(t *testing.T) {
	seoul := time.FixedZone("KST", 9*60*60)
	for want, moment := range map[string]time.Time{
		`"2026-12-17T05:33:46.120000Z"`: time.Date(2026, 12, 17, 14, 33, 46, 120_000_999, seoul),
		`"2026-12-17T05:33:46Z"`:        time.Date(2026, 12, 17, 5, 33, 46, 0, time.UTC),
	} {
		got, err := json.Marshal(OptionalTimestamp(&moment))
		if err != nil || string(got) != want {
			t.Errorf("got %s, want %s (%v)", got, want, err)
		}
	}
	if got, _ := json.Marshal(OptionalTimestamp(nil)); string(got) != "null" {
		t.Errorf("unexpected missing time: %s", got)
	}
}

// TestAcceptedChecksNestedObjects는 안쪽 객체의 값만 잘못돼도 422로 답하고 처리를 멈추게 하는지 확인한다.
func TestAcceptedChecksNestedObjects(t *testing.T) {
	recorder := httptest.NewRecorder()
	context, _ := gin.CreateTestContext(recorder)
	body := readBody("application/json", `{"config":{"size":"큼"}}`, "config")
	body.Object("config", "size").Integer("size", 1, 9)

	if body.Accepted(context) || recorder.Code != http.StatusUnprocessableEntity {
		t.Errorf("accepted a body with an invalid nested value: %d", recorder.Code)
	}
}

// TestListValues는 문자열·UUID 배열과 시각의 정리·중복 제거·상한을 확인한다.
func TestListValues(t *testing.T) {
	body := readBody("application/json", `{"tags":[" 여비 ","여비","규정"],"ids":["11111111-2222-4333-8444-555555555555"],"at":"2026-12-20T09:00:00+09:00"}`, "tags", "ids", "at")
	tags, ids, at := body.Texts("tags", 3, 5), body.UUIDs("ids", 1), body.Time("at")
	if body.invalid || strings.Join(tags, ",") != "여비,규정" || len(ids) != 1 || at.UTC().Hour() != 0 {
		t.Errorf("unexpected values: %v %v %v", tags, ids, at)
	}

	for _, value := range []string{`null`, `"여비"`, `[""]`, `["  "]`, `[null]`, `[1]`, `["여섯글자태그"]`, `["a","b","c","d"]`, `["\u0000"]`} {
		rejected := readBody("application/json", `{"value":`+value+`}`, "value")
		if rejected.Texts("value", 3, 5); !rejected.invalid {
			t.Errorf("texts %s was accepted", value)
		}
	}
	for _, value := range []string{`"2026-12-20"`, `"2026-12-20T09:00:00"`, `null`, `1`} {
		rejected := readBody("application/json", `{"value":`+value+`}`, "value")
		if rejected.Time("value"); !rejected.invalid {
			t.Errorf("time %s was accepted", value)
		}
	}
}
