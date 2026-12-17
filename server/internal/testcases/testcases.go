// Package testcases는 단위 검사가 쓰는 기준 JSON 파일을 읽는다. 서버 코드는 이 패키지를 쓰지 않는다.
package testcases

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// Load는 검사 중인 패키지의 testdata에서 JSON 파일을 읽는다.
func Load[T any](t *testing.T, name string) T {
	t.Helper()
	var cases T
	content, err := os.ReadFile(filepath.Join("testdata", name))
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(content, &cases); err != nil {
		t.Fatal(err)
	}

	return cases
}
