package documents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"

	"github.com/google/uuid"

	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/refusal"
	"folqena/server/internal/systemsettings"
)

const sameFileLimit = 10

var (
	errUploadSize          = refusal.New(http.StatusRequestEntityTooLarge, "UPLOAD_SIZE_LIMIT")
	errUploadInterrupted   = refusal.New(http.StatusBadRequest, "UPLOAD_INTERRUPTED")
	errIdempotencyConflict = refusal.New(http.StatusConflict, "IDEMPOTENCY_CONFLICT")
	errStorageUnavailable  = refusal.New(http.StatusServiceUnavailable, "OBJECT_STORAGE_UNAVAILABLE")
)

// Upload는 업로드 한 건이다. 같은 IdempotencyKey로 같은 파일을 다시 보내면 처음 만든 문서를 돌려준다.
type Upload struct {
	RequestID      uuid.UUID
	ProjectID      uuid.UUID
	IdempotencyKey uuid.UUID
	Filename       string
	Content        io.Reader
}

// Save는 원본을 검사해 저장하고 분석 작업을 대기시킨다. 내용이 같은 다른 문서의 ID도 최대 10개 돌려준다.
//
// 문서 행을 먼저 만들고 원본을 저장하므로, 중간에 실패하면 uploading 상태로 남아 worker가 복구한다.
func (s *Service) Save(ctx context.Context, upload Upload) (sqlcgen.Document, []uuid.UUID, error) {
	release, err := s.waitForUpload(ctx)
	if err != nil {
		return sqlcgen.Document{}, nil, err
	}
	defer release()

	limit, err := s.maxUploadBytes(ctx)
	if err != nil {
		return sqlcgen.Document{}, nil, err
	}
	content, err := readUpload(upload.Content, limit)
	if err != nil {
		return sqlcgen.Document{}, nil, err
	}

	// 파일을 다 받았으면 사용자가 창을 닫아도 저장과 작업 등록을 끝낸다. 저장소와 DB에는 각각 제한 시간이 있다.
	return s.saveContent(context.WithoutCancel(ctx), upload, content)
}

// waitForUpload는 동시 업로드 자리가 날 때까지 기다린다. 성공하면 자리를 돌려주는 함수를 반환한다.
func (s *Service) waitForUpload(ctx context.Context) (release func(), err error) {
	select {
	case s.uploads <- struct{}{}:
		return func() { <-s.uploads }, nil
	case <-ctx.Done():
		return nil, errUploadInterrupted
	}
}

// saveContent는 다 받은 파일을 검사해 저장하고 분석 작업을 대기시킨다.
func (s *Service) saveContent(ctx context.Context, upload Upload, content []byte) (sqlcgen.Document, []uuid.UUID, error) {
	if err := checkFile(upload.Filename, content); err != nil {
		return sqlcgen.Document{}, nil, err
	}

	digest := sha256.Sum256(content)
	checksum := hex.EncodeToString(digest[:])
	document, created, err := s.reserve(ctx, upload, checksum, int64(len(content)))
	if err != nil {
		return sqlcgen.Document{}, nil, err
	}

	if created {
		document, err = s.storeOriginal(ctx, upload.RequestID, document, content)
		if err != nil {
			return sqlcgen.Document{}, nil, err
		}
	} else {
		s.record("DOCUMENT_UPLOAD_REUSED", upload.RequestID, document)
	}

	sameFile, err := s.sameFileDocuments(ctx, document)

	return document, sameFile, err
}

// maxUploadBytes는 시스템 설정의 업로드 최대 크기를 읽는다.
func (s *Service) maxUploadBytes(ctx context.Context) (int64, error) {
	settings, _, err := systemsettings.NewService(s.store).Current(ctx)
	if err != nil {
		return 0, err
	}

	return int64(settings.Documents.MaxUploadBytes), nil
}

// readUpload는 본문을 limit bytes까지만 읽는다. 비었거나 더 크면 거부한다.
func readUpload(body io.Reader, limit int64) ([]byte, error) {
	content, err := io.ReadAll(io.LimitReader(body, limit+1))
	if err != nil {
		return nil, errUploadInterrupted
	}
	if len(content) == 0 || int64(len(content)) > limit {
		return nil, errUploadSize
	}

	return content, nil
}

// reserve는 uploading 상태의 문서 행을 만든다. 같은 멱등성 키의 문서가 있으면 그 문서와 false를 돌려주고,
// 그 문서의 파일이나 이름이 다르면 충돌로 거부한다.
func (s *Service) reserve(ctx context.Context, upload Upload, checksum string, size int64) (document sqlcgen.Document, created bool, err error) {
	documentID := uuid.New()
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		inserted, err := queries.InsertUploadingDocument(ctx, sqlcgen.InsertUploadingDocumentParams{
			ID:             documentID,
			JobID:          uuid.New(),
			ProjectID:      upload.ProjectID,
			IdempotencyKey: upload.IdempotencyKey,
			Filename:       upload.Filename,
			Checksum:       checksum,
			SizeBytes:      size,
			ObjectKey:      fmt.Sprintf("projects/%s/documents/%s/original%s", upload.ProjectID, documentID, extensionOf(upload.Filename)),
		})
		if err != nil {
			return err
		}

		created = inserted == 1
		document, err = queries.FindDocumentByIdempotencyKey(ctx, sqlcgen.FindDocumentByIdempotencyKeyParams{
			ProjectID: upload.ProjectID, IdempotencyKey: upload.IdempotencyKey,
		})
		return err
	})
	if err != nil {
		return sqlcgen.Document{}, false, err
	}
	if document.Checksum != checksum || document.Filename != upload.Filename {
		return sqlcgen.Document{}, false, errIdempotencyConflict
	}

	return document, created, nil
}

// storeOriginal은 예약한 문서의 원본을 저장하고 대기 상태로 바꾼다.
// 저장에 실패해도 행을 지우지 않는다. 응답만 잃고 실제로는 저장됐을 수 있어 worker가 확인한다.
func (s *Service) storeOriginal(ctx context.Context, requestID uuid.UUID, document sqlcgen.Document, content []byte) (sqlcgen.Document, error) {
	s.record("DOCUMENT_UPLOAD_STARTED", requestID, document, "bytes", len(content), "stage", "upload")
	if err := s.storage.Write(ctx, document.ObjectKey, content); err != nil {
		s.logger.Failure("DOCUMENT_UPLOAD_INTERRUPTED", err, "request_id", requestID, "document_id", document.ID,
			"job_id", document.JobID, "status", document.Status, "error_code", errStorageUnavailable.Code)
		return sqlcgen.Document{}, errStorageUnavailable
	}

	err := s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		return queries.QueueUploadedDocument(ctx, document.ID)
	})
	if err != nil {
		return sqlcgen.Document{}, err
	}

	stored, err := s.Find(ctx, document.ProjectID, document.ID)
	if err != nil {
		return sqlcgen.Document{}, err
	}
	s.record("DOCUMENT_QUEUED", requestID, stored)

	return stored, nil
}

// sameFileDocuments는 같은 프로젝트에서 내용이 같은 다른 문서를 찾는다. 업로드를 막지 않고 알리는 데만 쓴다.
func (s *Service) sameFileDocuments(ctx context.Context, document sqlcgen.Document) (ids []uuid.UUID, err error) {
	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		ids, err = queries.FindSameFileDocuments(ctx, sqlcgen.FindSameFileDocumentsParams{
			ProjectID: document.ProjectID, Checksum: document.Checksum, ExcludeID: document.ID, RowLimit: sameFileLimit,
		})
		return err
	})

	return ids, err
}

// checkFile은 이름과 실제 내용이 받을 수 있는 형식인지 확인한다. 확장자만 믿지 않는다.
func checkFile(filename string, content []byte) error {
	err := checkFormat(filename, content)
	var invalid invalidFile
	if errors.As(err, &invalid) {
		return refusal.New(http.StatusUnsupportedMediaType, invalid.code)
	}

	return err
}
