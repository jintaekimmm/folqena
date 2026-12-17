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
