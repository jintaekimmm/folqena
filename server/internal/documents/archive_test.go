package documents

import (
	"archive/zip"
	"bytes"
	"errors"
	"fmt"
	"strings"
	"testing"
)

// TestArchiveFilename은 폴더·한글 이름을 바꾸고 운영체제가 넣은 파일을 빼는지 확인한다.
func TestArchiveFilename(t *testing.T) {
	for path, want := range map[string]string{
		"a.pdf":                    "a.pdf",
		"규정/인사/휴가.pdf":             "규정 › 인사 › 휴가.pdf",
		`규정\휴가.pdf`:                "규정 › 휴가.pdf",
		"../../etc/a.txt":          "etc › a.txt",
		"/절대/a.txt":                "절대 › a.txt",
		"\xc8\xde\xb0\xa1.txt":     "휴가.txt",
		"\u1112\u1172\u1100\u1161": "휴가",
		"__MACOSX/a/._b.pdf":       "",
		"docs/._b.pdf":             "",
		"docs/.DS_Store":           "",
		"docs/Thumbs.db":           "",
		"..":                       "",
	} {
		if got := archiveFilename(path); got != want {
			t.Errorf("%q: got %q, want %q", path, got, want)
		}
	}
}

// TestOpenArchiveKeepsDocumentsInOrder는 폴더와 시스템 파일을 빼고 원래 순서를 지키는지 확인한다.
func TestOpenArchiveKeepsDocumentsInOrder(t *testing.T) {
	files, err := openArchive(makeZIP(t, []part{
		{"b/", ""}, {"b/2.txt", "둘"}, {"__MACOSX/b/._2.txt", "x"}, {"1.txt", "하나"},
	}))
	if err != nil {
		t.Fatal(err)
	}

	names := []string{}
	for _, file := range files {
		names = append(names, file.name)
	}
	if strings.Join(names, ",") != "b › 2.txt,1.txt" {
		t.Fatalf("got %v", names)
	}
}

// TestOpenArchiveRejects는 손상·암호·빈 압축파일과 파일 수·해제 크기 상한을 넘는 압축파일을 거부하는지 확인한다.
func TestOpenArchiveRejects(t *testing.T) {
	many := []part{}
	for number := range maxArchiveFiles + 1 {
		many = append(many, part{fmt.Sprintf("%d.txt", number), "a"})
	}

	var encrypted bytes.Buffer
	writer := zip.NewWriter(&encrypted)
	if _, err := writer.CreateRaw(&zip.FileHeader{Name: "a.txt", Flags: encryptedFlag}); err != nil {
		t.Fatal(err)
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}

	for name, test := range map[string]struct {
		content []byte
		want    error
	}{
		"손상":    {[]byte("PK\x03\x04broken"), errArchiveInvalid},
		"암호":    {encrypted.Bytes(), errArchiveEncrypted},
		"빈 파일":  {makeZIP(t, []part{{"a/", ""}, {".DS_Store", "x"}}), errArchiveEmpty},
		"파일 수":  {makeZIP(t, many), errArchiveLimit},
		"해제 크기": {makeZIP(t, []part{{"a.txt", strings.Repeat("a", maxArchiveBytes+1)}}), errArchiveLimit},
	} {
		if _, err := openArchive(test.content); !errors.Is(err, test.want) {
			t.Errorf("%s: got %v, want %v", name, err, test.want)
		}
	}
}
