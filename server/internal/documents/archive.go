package documents

import (
	"archive/zip"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/google/uuid"
	"golang.org/x/text/encoding/korean"
	"golang.org/x/text/unicode/norm"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
)

const (
	// maxArchiveFiles와 maxArchiveBytes는 압축파일 하나에서 풀 수 있는 파일 수와 전체 해제 크기다.
	maxArchiveFiles = 100
	maxArchiveBytes = 100 << 20
	maxNameLength   = 255
	// folderSeparator는 압축파일 안의 폴더를 파일 이름에 표시하는 구분자다. 파일 이름에는 "/"를 쓸 수 없다.
	folderSeparator = " › "
)

var (
	errArchiveInvalid   = refusal.New(http.StatusUnsupportedMediaType, "INVALID_ARCHIVE_STRUCTURE")
	errArchiveEncrypted = refusal.New(http.StatusUnsupportedMediaType, "ARCHIVE_ENCRYPTED")
	errArchiveEmpty     = refusal.New(http.StatusUnsupportedMediaType, "ARCHIVE_EMPTY")
	errArchiveLimit     = refusal.New(http.StatusRequestEntityTooLarge, "ARCHIVE_LIMIT")
	errFilenameTooLong  = refusal.New(http.StatusUnprocessableEntity, "FILENAME_TOO_LONG")
)

// systemFiles는 운영체제가 압축할 때 넣는 파일이다. 문서가 아니므로 알리지 않고 뺀다.
var systemFiles = []string{".ds_store", "thumbs.db", "desktop.ini"}

// SavedFile은 압축파일에서 등록한 문서와 내용이 같은 다른 문서의 ID다.
type SavedFile struct {
	Document            sqlcgen.Document
	SameFileDocumentIDs []uuid.UUID
}

// SkippedFile은 압축파일에서 등록하지 않은 파일의 이름과 이유다.
type SkippedFile struct {
	Filename string
	Code     string
}

// archiveFile은 등록할 압축파일 항목 하나다. number는 압축파일 안의 순서이며 멱등성 키를 만들 때 쓴다.
type archiveFile struct {
	entry  *zip.File
	name   string
	number int
}

// SaveArchive는 ZIP을 풀어 안의 파일마다 문서 하나로 저장하고 분석 작업을 대기시킨다.
//
// 지원하지 않거나 너무 큰 파일은 건너뛰고 이유를 돌려준다. ZIP 안의 ZIP은 풀지 않는다.
// 저장소나 DB 오류로 중간에 멈추면 그때까지 저장한 문서는 남고, 같은 IdempotencyKey로 다시 보내면 이어서 저장한다.
func (s *Service) SaveArchive(ctx context.Context, upload Upload) ([]SavedFile, []SkippedFile, error) {
	release, err := s.waitForUpload(ctx)
	if err != nil {
		return nil, nil, err
	}
	defer release()

	limit, err := s.maxUploadBytes(ctx)
	if err != nil {
		return nil, nil, err
	}
	content, err := readUpload(upload.Content, limit)
	if err != nil {
		return nil, nil, err
	}
	files, err := openArchive(content)
	if err != nil {
		return nil, nil, err
	}

	// 파일을 다 받았으면 사용자가 창을 닫아도 저장과 작업 등록을 끝낸다.
	ctx = context.WithoutCancel(ctx)

	saved := []SavedFile{}
	skipped := []SkippedFile{}
	for _, file := range files {
		document, sameFile, err := s.saveArchiveFile(ctx, upload, file, limit)
		var refused *refusal.Error
		if errors.As(err, &refused) && refused.Status < http.StatusInternalServerError && refused != errIdempotencyConflict {
			skipped = append(skipped, SkippedFile{Filename: file.name, Code: refused.Code})
			continue
		}
		if err != nil {
			return nil, nil, err
		}
		saved = append(saved, SavedFile{Document: document, SameFileDocumentIDs: sameFile})
	}

	return saved, skipped, nil
}

// saveArchiveFile은 압축파일 항목 하나를 limit bytes까지 풀어 문서로 저장한다.
func (s *Service) saveArchiveFile(ctx context.Context, archive Upload, file archiveFile, limit int64) (sqlcgen.Document, []uuid.UUID, error) {
	if utf8.RuneCountInString(file.name) > maxNameLength {
		return sqlcgen.Document{}, nil, errFilenameTooLong
	}

	reader, err := file.entry.Open()
	if err != nil {
		return sqlcgen.Document{}, nil, errArchiveInvalid
	}
	defer reader.Close()

	// 선언한 크기를 믿지 않고 실제로 푸는 양을 제한한다.
	content, err := io.ReadAll(io.LimitReader(reader, limit+1))
	if err != nil {
		return sqlcgen.Document{}, nil, errArchiveInvalid
	}
	if len(content) == 0 || int64(len(content)) > limit {
		return sqlcgen.Document{}, nil, errUploadSize
	}

	upload := archive
	upload.Filename = file.name
	upload.IdempotencyKey = uuid.NewSHA1(archive.IdempotencyKey, fmt.Appendf(nil, "%d/%s", file.number, file.entry.Name))

	return s.saveContent(ctx, upload, content)
}

// openArchive는 ZIP의 파일 수·해제 크기·암호 여부를 확인하고 등록할 항목을 원래 순서로 돌려준다.
func openArchive(content []byte) ([]archiveFile, error) {
	archive, err := zip.NewReader(bytes.NewReader(content), int64(len(content)))
	if err != nil {
		return nil, errArchiveInvalid
	}

	files := []archiveFile{}
	var expanded uint64
	for number, entry := range archive.File {
		name := archiveFilename(entry.Name)
		if entry.FileInfo().IsDir() || name == "" {
			continue
		}
		if entry.Flags&encryptedFlag != 0 {
			return nil, errArchiveEncrypted
		}

		// 항목마다 크기를 먼저 확인해, 합계가 정수 범위를 넘어 작은 값이 되지 않게 한다.
		if entry.UncompressedSize64 > maxArchiveBytes {
			return nil, errArchiveLimit
		}
		expanded += entry.UncompressedSize64
		files = append(files, archiveFile{entry: entry, name: name, number: number})
		if expanded > maxArchiveBytes || len(files) > maxArchiveFiles {
			return nil, errArchiveLimit
		}
	}
	if len(files) == 0 {
		return nil, errArchiveEmpty
	}

	return files, nil
}

// archiveFilename은 압축파일 안의 경로를 화면에 보일 파일 이름으로 바꾼다. 운영체제가 넣은 파일이면 빈 글자다.
//
// Windows에서 만든 ZIP은 한글 이름을 CP949로 적기도 한다. macOS는 한글을 자모로 풀어 적으므로 합친다.
func archiveFilename(path string) string {
	if !utf8.ValidString(path) {
		decoded, err := korean.EUCKR.NewDecoder().String(path)
		if err != nil {
			decoded = strings.ToValidUTF8(path, "_")
		}
		path = decoded
	}
	path = norm.NFC.String(strings.ReplaceAll(path, "\x00", ""))

	parts := strings.FieldsFunc(path, func(char rune) bool { return char == '/' || char == '\\' })
	parts = slices.DeleteFunc(parts, func(part string) bool { return part == "." || part == ".." })
	if len(parts) == 0 {
		return ""
	}

	base := parts[len(parts)-1]
	isSystemFile := parts[0] == "__MACOSX" || strings.HasPrefix(base, "._") || slices.Contains(systemFiles, strings.ToLower(base))
	if isSystemFile {
		return ""
	}

	return strings.Join(parts, folderSeparator)
}
