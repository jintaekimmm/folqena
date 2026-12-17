package documents

import (
	"archive/zip"
	"bytes"
	"errors"
	"fmt"
	"strings"
	"testing"
	"unicode/utf16"
)

// part는 ZIP 항목 하나의 이름과 내용이다.
type part struct {
	name    string
	content string
}

// docxParts는 받을 수 있는 가장 작은 DOCX의 항목이다.
func docxParts() []part {
	contentType := officeFormats[".docx"].mainContentType

	return []part{
		{contentTypesPart, `<?xml version="1.0" encoding="UTF-8"?><Types><Override ContentType="` + contentType + `"/></Types>`},
		{"_rels/.rels", "<Relationships/>"},
		{"word/document.xml", "<w:document xmlns:w=\"urn:w\"><w:body/></w:document>"},
	}
}

// makeZIP은 항목을 압축한 ZIP을 만든다.
func makeZIP(t *testing.T, parts []part) []byte {
	t.Helper()
	var output bytes.Buffer
	archive := zip.NewWriter(&output)
	for _, item := range parts {
		writer, err := archive.Create(item.name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := writer.Write([]byte(item.content)); err != nil {
			t.Fatal(err)
		}
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}

	return output.Bytes()
}

// utf16Text는 BOM이 있는 UTF-16(little endian) bytes를 만든다.
func utf16Text(text string) string {
	encoded := []byte{0xff, 0xfe}
	for _, unit := range utf16.Encode([]rune(text)) {
		encoded = append(encoded, byte(unit), byte(unit>>8))
	}

	return string(encoded)
}

// TestCheckFormatAcceptsSupportedFiles는 받을 수 있는 형식과 XML 문자 집합을 확인한다.
func TestCheckFormatAcceptsSupportedFiles(t *testing.T) {
	with := func(extra ...part) []byte { return makeZIP(t, append(docxParts(), extra...)) }
	files := map[string][]byte{
		"문서.DOCX":    with(),
		"utf16.docx": with(part{"word/a.xml", utf16Text(`<?xml version="1.0" encoding="UTF-16"?><a>한글</a>`)}),
		"bom.docx":   with(part{"word/a.xml", "\ufeff<?xml version=\"1.0\" encoding=\"utf-8\"?><a/>"}),
		"euckr.docx": with(part{"word/a.xml", "<?xml version=\"1.0\" encoding=\"euc-kr\"?><a>\xc7\xd1</a>"}),
		"media.docx": with(part{"word/media/image1.bin", "x"}),
		"a.pdf":      []byte("%PDF-1.7"),
		"a.jpeg":     []byte("\xff\xd8\xff\xe0"),
		"a.png":      []byte("\x89PNG\r\n\x1a\n"),
	}
	for name, content := range files {
		if err := checkFormat(name, content); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// TestCheckFormatRejectsInvalidFiles는 거부하는 파일마다 고정 오류 코드를 확인한다.
func TestCheckFormatRejectsInvalidFiles(t *testing.T) {
	with := func(extra ...part) []byte { return makeZIP(t, append(docxParts(), extra...)) }
	tooMany := docxParts()
	for number := range officeFormats[".docx"].maxEntries {
		tooMany = append(tooMany, part{fmt.Sprintf("word/%d.txt", number), ""})
	}
	encrypted := with()
	// 중앙 목록 첫 항목의 일반 플래그에 암호화 표시를 켠다.
	encrypted[bytes.Index(encrypted, []byte("PK\x01\x02"))+8] |= encryptedFlag

	cases := []struct {
		name     string
		filename string
		content  []byte
		code     string
	}{
		{"no name", ".docx", with(), unsupportedType},
		{"path in name", "../a.docx", with(), unsupportedType},
		{"unknown type", "a.hwp", with(), unsupportedType},
		{"wrong signature", "a.pdf", with(), unsupportedType},
		{"not a ZIP", "a.docx", []byte("%PDF-1.7"), unsupportedType},
		{"other Office type", "a.xlsx", with(), "INVALID_XLSX_STRUCTURE"},
		{"cut file", "a.docx", with()[:60], "INVALID_DOCX_STRUCTURE"},
		{"missing part", "a.docx", makeZIP(t, docxParts()[:2]), "INVALID_DOCX_STRUCTURE"},
		{"wrong content type", "a.docx", makeZIP(t, append([]part{{contentTypesPart, "<Types/>"}}, docxParts()[1:]...)), unsupportedType},
		{"duplicate name", "a.docx", with(part{"_rels/.rels", "<a/>"}), "DOCX_ARCHIVE_LIMIT"},
		{"too many entries", "a.docx", makeZIP(t, tooMany), "DOCX_ARCHIVE_LIMIT"},
		{"compression bomb", "a.docx", with(part{"word/a.txt", strings.Repeat("0", 4<<20)}), "DOCX_ARCHIVE_LIMIT"},
		{"encrypted", "a.docx", encrypted, "DOCX_ARCHIVE_LIMIT"},
		{"parent path", "a.docx", with(part{"word/../../a", "x"}), "INVALID_DOCX_PATH"},
		{"absolute path", "a.docx", with(part{"/a", "x"}), "INVALID_DOCX_PATH"},
		{"backslash path", "a.docx", with(part{`word\a`, "x"}), "INVALID_DOCX_PATH"},
		{"macro", "a.docx", with(part{"word/vbaProject.bin", "x"}), "DOCX_FEATURE_NOT_SUPPORTED"},
		{"broken XML", "a.docx", with(part{"word/a.xml", "<a><b></a>"}), "INVALID_DOCX_STRUCTURE"},
		{"empty XML", "a.docx", with(part{"word/a.xml", ""}), "INVALID_DOCX_STRUCTURE"},
		{"entity", "a.docx", with(part{"word/a.xml", `<!DOCTYPE a [<!ENTITY b "c">]><a/>`}), "INVALID_DOCX_STRUCTURE"},
	}
	for _, test := range cases {
		var invalid invalidFile
		if err := checkFormat(test.filename, test.content); !errors.As(err, &invalid) || invalid.code != test.code {
			t.Errorf("%s: error = %v, want %s", test.name, err, test.code)
		}
	}
}

// TestCheckFormatAcceptsReadableText는 worker가 읽을 수 있는 인코딩의 글자 파일만 받는지 확인한다.
func TestCheckFormatAcceptsReadableText(t *testing.T) {
	cp949 := "\xc8\xde\xb0\xa1" // "휴가"
	for _, test := range []struct {
		filename string
		content  string
		code     string
	}{
		{"a.txt", "휴가 규정", ""},
		{"a.MD", "# 제목", ""},
		{"a.csv", cp949, ""},
		{"a.html", utf16Text("<p>휴가</p>"), ""},
		{"a.txt", "a\x00b", unsupportedType},
		{"a.txt", "\xff\xff\x80\x80", unsupportedEncoding},
		{"a.log", "text", unsupportedType},
	} {
		err := checkFormat(test.filename, []byte(test.content))
		code := ""
		if err != nil {
			code = err.Error()
		}
		if code != test.code {
			t.Errorf("%s %q: got %q, want %q", test.filename, test.content, code, test.code)
		}
	}
}

// TestCheckFormatAcceptsOLEAndHWPX는 OLE 파일(HWP·DOC·PPT·XLS)의 서명·스트림 이름·매크로와 HWPX의 형식 표시를 확인한다.
func TestCheckFormatAcceptsOLEAndHWPX(t *testing.T) {
	ole := func(names ...string) []byte {
		content := []byte("\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
		for _, name := range names {
			content = append(content, utf16Name(name+"\x00")...)
		}
		return content
	}
	hwpx := []part{
		{"mimetype", "application/hwp+zip"}, {"Contents/header.xml", "<head/>"},
		{"Contents/content.hpf", "<package/>"}, {"Contents/section0.xml", "<sec/>"},
	}

	for _, test := range []struct {
		filename string
		content  []byte
		code     string
	}{
		{"a.hwp", ole("FileHeader"), ""},
		{"a.doc", ole("WordDocument"), ""},
		{"a.PPT", ole("PowerPoint Document"), ""},
		{"a.xls", ole("Workbook"), ""},
		{"a.xls", ole("Book"), ""},
		{"a.hwp", ole("WordDocument"), unsupportedType},
		{"a.hwp", []byte("HWP Document File V3.00"), unsupportedType},
		{"a.xls", []byte("<html><table>"), unsupportedType},
		{"a.doc", ole("WordDocument", "_VBA_PROJECT"), "DOC_FEATURE_NOT_SUPPORTED"},
		{"a.xls", ole("Workbook", "_VBA_PROJECT_CUR"), "XLS_FEATURE_NOT_SUPPORTED"},
		{"a.hwpx", makeZIP(t, hwpx), ""},
		{"a.hwpx", makeZIP(t, append([]part{{"mimetype", "application/zip"}}, hwpx[1:]...)), unsupportedType},
		{"a.hwpx", makeZIP(t, hwpx[:2]), "INVALID_HWPX_STRUCTURE"},
	} {
		code := ""
		if err := checkFormat(test.filename, test.content); err != nil {
			code = err.Error()
		}
		if code != test.code {
			t.Errorf("%s: got %q, want %q", test.filename, code, test.code)
		}
	}
}
