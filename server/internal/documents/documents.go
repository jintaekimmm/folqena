// Package documents는 프로젝트 문서의 업로드·조회·취소·다시 처리·삭제·복원과 원본·분석 결과 읽기를 처리한다.
//
// 프로젝트 권한은 호출자가 먼저 확인한다. 문서는 언제나 프로젝트 ID와 함께 찾으므로 다른 프로젝트의 문서는
// 없는 것으로 보인다. 분석과 색인은 worker가 DB의 상태를 읽어 처리한다.
package documents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"net/http"
	"path/filepath"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
	"folqena/server/internal/storage"
)

// concurrentUploads는 원본을 메모리에 올려 검사·저장하는 업로드의 최대 수다. 컨테이너 메모리 안으로 제한한다.
const concurrentUploads = 4

var (
	// ErrNotFound는 없거나 삭제됐거나 다른 프로젝트의 문서다. 어느 쪽인지 알리지 않는다.
	ErrNotFound            = refusal.New(http.StatusNotFound, "DOCUMENT_NOT_FOUND")
	ErrJobNotFound         = refusal.New(http.StatusNotFound, "JOB_NOT_FOUND")
	ErrResultNotReady      = refusal.New(http.StatusConflict, "RESULT_NOT_READY")
	errResultPreparing     = refusal.New(http.StatusConflict, "RESULT_VIEW_PREPARING")
	errResultInvalid       = refusal.New(http.StatusServiceUnavailable, "RESULT_INVALID")
	errResultUnavailable   = refusal.New(http.StatusServiceUnavailable, "RESULT_UNAVAILABLE")
	errOriginalUnavailable = refusal.New(http.StatusServiceUnavailable, "ORIGINAL_UNAVAILABLE")
	errOriginalChanged     = refusal.New(http.StatusServiceUnavailable, "ORIGINAL_CHECKSUM_MISMATCH")
)

// maxListedTags는 프로젝트 태그 목록에 담는 최대 수다.
const maxListedTags = 500

// StateGroups는 화면의 상태 묶음과 그 묶음에 드는 문서 상태다.
var StateGroups = map[string][]string{
	"done":       {"succeeded", "needs_review"},
	"processing": {"uploading", "queued", "running"},
	"problem":    {"failed", "cancelled"},
}

// Filter는 문서 목록 조건이다. Filename과 StateGroup이 비어 있으면 그 조건으로 거르지 않는다.
type Filter struct {
	Filename   string
	StateGroup string
	Deleted    bool
	// Tag가 있으면 그 태그가 붙은 문서만 읽는다.
	Tag    string
	Offset int32
	Limit  int32
}

// Service는 문서 업무를 처리한다. 여러 요청에서 동시에 써도 된다.
type Service struct {
	store   *database.Store
	storage *storage.Client
	logger  logging.Logger
	uploads chan struct{}
}

// NewService는 문서 서비스를 만든다.
func NewService(store *database.Store, storage *storage.Client, logger logging.Logger) *Service {
	return &Service{store: store, storage: storage, logger: logger, uploads: make(chan struct{}, concurrentUploads)}
}

// IsReadable은 분석 결과를 읽을 수 있는 상태인지 확인한다.
func IsReadable(status string) bool {
	return status == "succeeded" || status == "needs_review"
}

// List는 조건에 맞는 문서의 전체 수와 최근 올린 순 한 쪽을 읽는다.
// Filename은 앞뒤 공백을 빼고, 대소문자를 무시하며 글자 그대로 찾는다.
func (s *Service) List(ctx context.Context, projectID uuid.UUID, filter Filter) (total int64, rows []sqlcgen.Document, err error) {
	var pattern *string
	if text := strings.TrimSpace(filter.Filename); text != "" {
		escaped := database.ContainsPattern(text)
		pattern = &escaped
	}
	statuses := StateGroups[filter.StateGroup]
	var tag *string
	if filter.Tag != "" {
		tag = &filter.Tag
	}

	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		total, err = queries.CountDocuments(ctx, sqlcgen.CountDocumentsParams{
			ProjectID: projectID, Deleted: filter.Deleted, FilenamePattern: pattern, Statuses: statuses, Tag: tag,
		})
		if err != nil {
			return err
		}

		rows, err = queries.ListDocuments(ctx, sqlcgen.ListDocumentsParams{
			ProjectID: projectID, Deleted: filter.Deleted, FilenamePattern: pattern, Statuses: statuses, Tag: tag,
			RowLimit: filter.Limit, RowOffset: filter.Offset,
		})
		return err
	})

	return total, rows, err
}

// CountByStatus는 삭제 여부가 같은 프로젝트 문서를 상태별로 센다.
func (s *Service) CountByStatus(ctx context.Context, projectID uuid.UUID, deleted bool) (map[string]int64, error) {
	counts := map[string]int64{}
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		rows, err := queries.CountDocumentsByStatus(ctx, sqlcgen.CountDocumentsByStatusParams{ProjectID: projectID, Deleted: deleted})
		for _, row := range rows {
			counts[row.Status] = row.Total
		}
		return err
	})

	return counts, err
}

// Find는 삭제하지 않은 문서를 읽는다.
func (s *Service) Find(ctx context.Context, projectID, documentID uuid.UUID) (sqlcgen.Document, error) {
	document, err := s.FindWithDeleted(ctx, projectID, documentID)
	if err == nil && document.DeletedAt != nil {
		return sqlcgen.Document{}, ErrNotFound
	}

	return document, err
}

// FindWithDeleted는 삭제한 문서도 포함해 문서를 읽는다(상태 조회용).
func (s *Service) FindWithDeleted(ctx context.Context, projectID, documentID uuid.UUID) (document sqlcgen.Document, err error) {
	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		document, err = queries.FindDocument(ctx, sqlcgen.FindDocumentParams{ID: documentID, ProjectID: projectID})
		return missingAs(err, ErrNotFound)
	})

	return document, err
}

// FindJob은 작업 ID로 문서를 읽는다. 삭제한 문서도 돌려준다.
func (s *Service) FindJob(ctx context.Context, projectID, jobID uuid.UUID) (document sqlcgen.Document, err error) {
	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		document, err = queries.FindDocumentByJob(ctx, sqlcgen.FindDocumentByJobParams{JobID: jobID, ProjectID: projectID})
		return missingAs(err, ErrJobNotFound)
	})

	return document, err
}

// missingAs는 행이 없다는 오류만 업무 규칙의 거부로 바꾼다.
func missingAs(err error, refused error) error {
	if errors.Is(err, pgx.ErrNoRows) {
		return refused
	}

	return err
}

// Cancel은 끝나지 않은 작업을 취소해 worker가 늦은 결과를 게시하지 못하게 한다.
// 이미 끝난 작업은 바꾸지 않는다. 원본은 남아 있어 다시 처리할 수 있다.
func (s *Service) Cancel(ctx context.Context, requestID, projectID, jobID uuid.UUID) (document sqlcgen.Document, err error) {
	err = s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		if err := queries.CancelDocumentJob(ctx, sqlcgen.CancelDocumentJobParams{JobID: jobID, ProjectID: projectID}); err != nil {
			return err
		}
		document, err = queries.FindDocumentByJob(ctx, sqlcgen.FindDocumentByJobParams{JobID: jobID, ProjectID: projectID})
		return missingAs(err, ErrJobNotFound)
	})
	if err == nil {
		s.record("DOCUMENT_CANCEL_REQUESTED", requestID, document)
	}

	return document, err
}

// Reprocess는 분석이 끝난 문서를 같은 원본으로 다시 분석하도록 대기시킨다.
// 이미 대기·처리 중이면 바꾸지 않고 지금 상태를 돌려주므로 같은 요청을 다시 보내도 된다.
func (s *Service) Reprocess(ctx context.Context, requestID, projectID, documentID uuid.UUID) (document sqlcgen.Document, err error) {
	event := "DOCUMENT_REPROCESS_REQUESTED"
	err = s.changeLocked(ctx, projectID, documentID, func(ctx context.Context, queries *sqlcgen.Queries, current sqlcgen.Document) (err error) {
		if current.DeletedAt != nil {
			return ErrNotFound
		}

		document, err = queries.RequeueDocument(ctx, documentID)
		if errors.Is(err, pgx.ErrNoRows) {
			event = "DOCUMENT_REPROCESS_ALREADY_ACTIVE"
			document = current
			return nil
		}
		return err
	})
	if err == nil {
		s.record(event, requestID, document)
	}

	return document, err
}

// SetTags는 문서의 태그를 바꾼다. 검색 범위는 DB에서 바로 정하므로 색인은 다시 만들지 않는다.
func (s *Service) SetTags(ctx context.Context, requestID, projectID, documentID uuid.UUID, tags []string) (document sqlcgen.Document, err error) {
	err = s.changeLocked(ctx, projectID, documentID, func(ctx context.Context, queries *sqlcgen.Queries, current sqlcgen.Document) (err error) {
		if current.DeletedAt != nil {
			return ErrNotFound
		}
		document, err = queries.SetDocumentTags(ctx, sqlcgen.SetDocumentTagsParams{ID: documentID, Tags: tags})
		return err
	})
	if err == nil {
		s.record("DOCUMENT_TAGS_CHANGED", requestID, document, "total", len(tags))
	}

	return document, err
}

// Tags는 프로젝트 문서에 붙은 태그와 문서 수를 이름 순으로 읽는다.
func (s *Service) Tags(ctx context.Context, projectID uuid.UUID) (rows []sqlcgen.ListDocumentTagsRow, err error) {
	err = s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		rows, err = queries.ListDocumentTags(ctx, sqlcgen.ListDocumentTagsParams{ProjectID: projectID, RowLimit: maxListedTags})
		return err
	})

	return rows, err
}

// Delete는 문서를 삭제로 표시해 목록·조회·검색에서 바로 뺀다. 원본과 분석 결과는 보존한다.
//
// removeSearchData가 참이면 worker가 검색 데이터를 지우고, 거짓이면 삭제 표시만 한다.
// 이미 삭제한 문서는 처음 고른 방식을 유지하고 그대로 돌려준다.
func (s *Service) Delete(ctx context.Context, requestID, projectID, documentID uuid.UUID, removeSearchData bool) (document sqlcgen.Document, err error) {
	err = s.changeLocked(ctx, projectID, documentID, func(ctx context.Context, queries *sqlcgen.Queries, current sqlcgen.Document) (err error) {
		document = current
		if current.DeletedAt != nil {
			return nil
		}

		document, err = queries.MarkDocumentDeleted(ctx, sqlcgen.MarkDocumentDeletedParams{ID: documentID, SearchDataRemoved: removeSearchData})
		if err != nil {
			return err
		}
		return queries.RequeueSearchIndexJobs(ctx, documentID)
	})
	if err == nil {
		s.record("DOCUMENT_DELETED", requestID, document, "search_data_removed", document.SearchDataRemoved)
	}

	return document, err
}

// Restore는 삭제한 문서를 되살린다. 검색 데이터는 worker가 다시 반영한다. 삭제하지 않은 문서는 그대로 둔다.
func (s *Service) Restore(ctx context.Context, requestID, projectID, documentID uuid.UUID) (document sqlcgen.Document, err error) {
	err = s.changeLocked(ctx, projectID, documentID, func(ctx context.Context, queries *sqlcgen.Queries, current sqlcgen.Document) (err error) {
		document = current
		if current.DeletedAt == nil {
			return nil
		}

		document, err = queries.MarkDocumentRestored(ctx, documentID)
		if err != nil {
			return err
		}
		return queries.RequeueSearchIndexJobs(ctx, documentID)
	})
	if err == nil {
		s.record("DOCUMENT_RESTORED", requestID, document)
	}

	return document, err
}

// changeLocked는 문서 행을 잠근 트랜잭션에서 change를 실행한다. 삭제한 문서도 넘긴다.
func (s *Service) changeLocked(ctx context.Context, projectID, documentID uuid.UUID,
	change func(ctx context.Context, queries *sqlcgen.Queries, current sqlcgen.Document) error) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		current, err := queries.LockDocument(ctx, sqlcgen.LockDocumentParams{ID: documentID, ProjectID: projectID})
		if err != nil {
			return missingAs(err, ErrNotFound)
		}

		return change(ctx, queries, current)
	})
}

// record는 문서 상태 변화를 식별자와 상태만으로 기록한다. 파일 이름은 남기지 않는다.
func (s *Service) record(event string, requestID uuid.UUID, document sqlcgen.Document, fields ...any) {
	s.logger.Event(event, append([]any{
		"request_id", requestID, "document_id", document.ID, "job_id", document.JobID, "status", document.Status,
	}, fields...)...)
}

// ReadOriginal은 원본을 읽어 업로드할 때의 checksum과 같은지 확인한 뒤 use에 넘긴다.
// content는 use가 끝난 뒤 쓰지 않는다.
func (s *Service) ReadOriginal(ctx context.Context, document sqlcgen.Document, use func(content []byte) error) error {
	return s.readObject(ctx, document.ObjectKey, errOriginalUnavailable, func(content []byte) error {
		digest := sha256.Sum256(content)
		if hex.EncodeToString(digest[:]) != document.Checksum {
			return errOriginalChanged
		}

		return use(content)
	})
}

// ReadStoredResult는 worker가 저장한 분석 결과 JSON을 use에 넘긴다.
func (s *Service) ReadStoredResult(ctx context.Context, document sqlcgen.Document, use func(content []byte) error) error {
	if !IsReadable(document.Status) || document.ResultKey == nil {
		return ErrResultNotReady
	}

	return s.readObject(ctx, *document.ResultKey, errResultUnavailable, use)
}

// ReadResultView는 화면용 항목까지 든 분석 결과 JSON을 use에 넘긴다.
// 이 항목이 생기기 전에 분석한 문서는 worker가 채울 때까지 RESULT_VIEW_PREPARING으로 거부한다.
func (s *Service) ReadResultView(ctx context.Context, document sqlcgen.Document, use func(content []byte) error) error {
	version := document.ResultViewVersion
	isReady := IsReadable(document.Status) && document.ResultKey != nil
	if isReady && version == nil {
		return errResultPreparing
	}
	if isReady && *version == 0 {
		return errResultInvalid
	}

	return s.ReadStoredResult(ctx, document, use)
}

// readObject는 저장소에서 읽지 못하면 unavailable로 거부하고, use의 오류는 그대로 돌려준다.
func (s *Service) readObject(ctx context.Context, key string, unavailable error, use func(content []byte) error) error {
	wasRead := false
	err := s.storage.Read(ctx, key, func(content []byte) error {
		wasRead = true
		return use(content)
	})
	if err != nil && !wasRead {
		return unavailable
	}

	return err
}

// extensionOf는 파일 이름의 확장자를 소문자로 돌려준다.
func extensionOf(filename string) string {
	return strings.ToLower(filepath.Ext(filename))
}

// DownloadName은 원본을 내려받을 때 쓰는 이름이다. 업로드한 파일 이름은 HTTP 헤더에 넣지 않는다.
func DownloadName(document sqlcgen.Document) string {
	return document.ID.String() + extensionOf(document.Filename)
}
