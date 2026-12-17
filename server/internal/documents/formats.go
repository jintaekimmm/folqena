package documents

import (
	"archive/zip"
	"bytes"
	"encoding/xml"
	"errors"
	"io"
	"path"
	"slices"
	"strings"
	"unicode/utf8"

	"golang.org/x/text/encoding/ianaindex"
	"golang.org/x/text/encoding/korean"
	"golang.org/x/text/encoding/unicode"
	"golang.org/x/text/transform"
)

const (
	contentTypesPart = "[Content_Types].xml"
	encryptedFlag    = 0x1
	// 그림과 반복 많은 시트 XML은 정상 파일도 100~250배로 압축된다. 압축 폭탄은 해제 크기 상한이 먼저 막는다.
	maxCompressionRatio = 300
	maxExpandedBytes    = 64 << 20
	unsupportedType     = "UNSUPPORTED_FILE_TYPE"
	unsupportedEncoding = "TEXT_ENCODING_NOT_SUPPORTED"
)

// textExtensions는 정해진 시작 bytes가 없는 글자 파일이다.
var textExtensions = []string{".txt", ".md", ".markdown", ".csv", ".html", ".htm"}

// signatures는 Office가 아닌 형식의 파일 시작 bytes다.
var signatures = map[string]string{
	".pdf":  "%PDF-",
	".png":  "\x89PNG\r\n\x1a\n",
	".jpg":  "\xff\xd8\xff",
	".jpeg": "\xff\xd8\xff",
}

// officeFormat은 Office Open XML 형식이나 HWPX 하나의 필수 파일과 크기 상한이다.
// 값은 worker가 분석 전에 쓰는 src/domain/common/ooxml.py와 같아야 한다.
type officeFormat struct {
	code            string
	requiredParts   []string
	contentTypePart string
	mainContentType string
	maxEntries      int
	maxEntryBytes   uint64
}

var officeFormats = map[string]officeFormat{
	".docx": {
		code:            "DOCX",
		requiredParts:   []string{contentTypesPart, "word/document.xml", "_rels/.rels"},
		contentTypePart: contentTypesPart,
		mainContentType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
		maxEntries:      1024,
		maxEntryBytes:   16 << 20,
	},
	".pptx": {
		code:            "PPTX",
		requiredParts:   []string{contentTypesPart, "ppt/presentation.xml", "_rels/.rels"},
		contentTypePart: contentTypesPart,
		mainContentType: "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
		maxEntries:      2048,
		maxEntryBytes:   8 << 20,
	},
	".xlsx": {
		code:            "XLSX",
		requiredParts:   []string{contentTypesPart, "xl/workbook.xml", "_rels/.rels"},
		contentTypePart: contentTypesPart,
		mainContentType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
		maxEntries:      1024,
		maxEntryBytes:   32 << 20,
	},
	".hwpx": {
		code:            "HWPX",
		requiredParts:   []string{"mimetype", "Contents/header.xml", "Contents/content.hpf"},
		contentTypePart: "mimetype",
		mainContentType: "application/hwp+zip",
		maxEntries:      2048,
		maxEntryBytes:   32 << 20,
	},
}

// oleFormats는 OLE 복합 파일로 저장하는 형식마다 파일 안에 있어야 하는 스트림 이름이다.
// 안의 구조와 암호는 worker가 확인한다.
var oleFormats = map[string][]string{
	".hwp": {"FileHeader"},
	".doc": {"WordDocument"},
	".ppt": {"PowerPoint Document"},
	".xls": {"Workbook", "Book"},
}

// invalidFile은 받을 수 없는 파일의 고정 오류 코드다. 파일 내용은 담지 않는다.
type invalidFile struct {
	code string
}

// Error는 고정 오류 코드를 돌려준다.
func (e invalidFile) Error() string {
	return e.code
}

// checkFormat은 확장자에 맞는 파일 서명이나 Office 구조인지 확인한다.
func checkFormat(filename string, content []byte) error {
	extension := extensionOf(filename)
	hasName := len(filename) > len(extension)
	if !hasName || strings.ContainsAny(filename, "/\\\x00") {
		return invalidFile{unsupportedType}
	}

	if format, isOffice := officeFormats[extension]; isOffice {
		return format.check(content)
	}

	if slices.Contains(textExtensions, extension) {
		return checkText(content)
	}

	if streams, isOLE := oleFormats[extension]; isOLE {
		return checkOLE(strings.ToUpper(extension[1:]), content, streams)
	}

	signature, supported := signatures[extension]
	if !supported || !bytes.HasPrefix(content, []byte(signature)) {
		return invalidFile{unsupportedType}
	}

	return nil
}

// checkText는 worker가 읽을 수 있는 인코딩(UTF-8, BOM이 있는 UTF-16, CP949)의 글자 파일인지 확인한다.
// UTF-16 내용이 올바른지는 worker가 확인한다.
func checkText(content []byte) error {
	isUTF16 := bytes.HasPrefix(content, []byte("\xff\xfe")) || bytes.HasPrefix(content, []byte("\xfe\xff"))
	if isUTF16 {
		return nil
	}
	if bytes.IndexByte(content, 0) >= 0 {
		return invalidFile{unsupportedType}
	}
	if utf8.Valid(content) {
		return nil
	}

	// 변환기는 CP949로 읽을 수 없는 bytes를 오류 없이 대체 문자로 바꾼다.
	decoded, err := korean.EUCKR.NewDecoder().Bytes(content)
	if err != nil || bytes.ContainsRune(decoded, utf8.RuneError) {
		return invalidFile{unsupportedEncoding}
	}

	return nil
}

// checkOLE는 OLE 복합 파일이고 streams 중 하나의 이름이 들어 있으며, Word·Excel 매크로가 없는지 확인한다.
func checkOLE(code string, content []byte, streams []string) error {
	if !bytes.HasPrefix(content, []byte("\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")) {
		return invalidFile{unsupportedType}
	}

	// 이름은 UTF-16LE로 적고 NUL로 끝난다.
	hasStream := slices.ContainsFunc(streams, func(stream string) bool {
		return bytes.Contains(content, utf16Name(stream+"\x00"))
	})
	if !hasStream {
		return invalidFile{unsupportedType}
	}
	if bytes.Contains(content, utf16Name("_VBA_PROJECT")) {
		return invalidFile{code + "_FEATURE_NOT_SUPPORTED"}
	}

	return nil
}

// utf16Name은 ASCII 이름을 OLE 디렉터리가 쓰는 UTF-16LE로 바꾼다.
func utf16Name(name string) []byte {
	encoded := make([]byte, 0, 2*len(name))
	for _, char := range []byte(name) {
		encoded = append(encoded, char, 0)
	}

	return encoded
}

// check는 ZIP 구조·필수 파일·해제 크기·매크로·XML 문법을 확인한다. 압축은 메모리에서 흘려 읽고 저장하지 않는다.
func (f officeFormat) check(content []byte) error {
	if !bytes.HasPrefix(content, []byte("PK\x03\x04")) {
		return invalidFile{unsupportedType}
	}

	broken := invalidFile{"INVALID_" + f.code + "_STRUCTURE"}
	archive, err := zip.NewReader(bytes.NewReader(content), int64(len(content)))
	if err != nil {
		return broken
	}

	entries := map[string]*zip.File{}
	for _, entry := range archive.File {
		entries[entry.Name] = entry
	}
	if len(archive.File) > f.maxEntries || len(entries) != len(archive.File) {
		return invalidFile{f.code + "_ARCHIVE_LIMIT"}
	}
	for _, required := range f.requiredParts {
		if entries[required] == nil {
			return broken
		}
	}

	var expanded uint64
	for _, entry := range archive.File {
		expanded += entry.UncompressedSize64
		if err := f.checkEntry(entry, expanded); err != nil {
			return err
		}

		isXML := strings.HasSuffix(entry.Name, ".xml") || strings.HasSuffix(entry.Name, ".rels")
		if isXML && checkXML(entry) != nil {
			return broken
		}
	}

	contentTypes, err := readEntry(entries[f.contentTypePart])
	if err != nil {
		return broken
	}
	if !bytes.Contains(contentTypes, []byte(f.mainContentType)) {
		return invalidFile{unsupportedType}
	}

	return nil
}

// checkEntry는 ZIP 항목 하나의 경로·암호화·크기·압축률과 매크로 여부를 확인한다.
// expanded는 이 항목까지 더한 해제 크기다.
func (f officeFormat) checkEntry(entry *zip.File, expanded uint64) error {
	isUnsafePath := path.IsAbs(entry.Name) || strings.Contains(entry.Name, `\`) ||
		slices.Contains(strings.Split(entry.Name, "/"), "..")
	if isUnsafePath {
		return invalidFile{"INVALID_" + f.code + "_PATH"}
	}

	size := entry.UncompressedSize64
	isTooLarge := expanded > maxExpandedBytes || size > f.maxEntryBytes ||
		size > max(entry.CompressedSize64, 1)*maxCompressionRatio
	if isTooLarge || entry.Flags&encryptedFlag != 0 {
		return invalidFile{f.code + "_ARCHIVE_LIMIT"}
	}

	if strings.Contains(strings.ToLower(entry.Name), "vba") {
		return invalidFile{f.code + "_FEATURE_NOT_SUPPORTED"}
	}

	return nil
}

// readEntry는 크기를 확인한 ZIP 항목의 내용을 읽는다.
func readEntry(entry *zip.File) ([]byte, error) {
	reader, err := entry.Open()
	if err != nil {
		return nil, err
	}
	defer reader.Close()

	return io.ReadAll(io.LimitReader(reader, int64(entry.UncompressedSize64)+1))
}

// checkXML은 ZIP 항목이 올바른 XML인지 끝까지 읽어 확인한다. entity를 선언한 문서는 거부한다.
func checkXML(entry *zip.File) error {
	reader, err := entry.Open()
	if err != nil {
		return err
	}
	defer reader.Close()

	// UTF-16 문서는 BOM을 보고 UTF-8로 바꾼다. BOM이 없으면 그대로 읽는다.
	input := transform.NewReader(reader, unicode.BOMOverride(transform.Nop))
	decoder := xml.NewDecoder(input)
	decoder.CharsetReader = decodeCharset

	hasElement := false
	for {
		token, err := decoder.Token()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return err
		}

		switch value := token.(type) {
		case xml.StartElement:
			hasElement = true
		case xml.Directive:
			if bytes.Contains(value, []byte("<!ENTITY")) {
				return errors.New("entity declaration")
			}
		}
	}
	if !hasElement {
		return errors.New("no element")
	}

	return nil
}

// decodeCharset은 XML 선언에 적힌 문자 집합을 UTF-8로 바꾼다. UTF-16은 checkXML이 이미 바꿨다.
func decodeCharset(label string, input io.Reader) (io.Reader, error) {
	if strings.HasPrefix(strings.ToLower(label), "utf-16") {
		return input, nil
	}

	encoding, err := ianaindex.IANA.Encoding(label)
	if err != nil || encoding == nil {
		return nil, errors.New("unknown charset")
	}

	return encoding.NewDecoder().Reader(input), nil
}
