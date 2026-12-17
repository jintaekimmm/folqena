// Package systemsettings는 관리 화면의 시스템 설정(문서 분석·사용량 기록·로그인 보안)을 읽고 저장한다.
//
// 값은 system_settings 한 행에 있고 worker(src/domain/common/system_settings.py)도 같은 행을 읽는다.
// 허용 범위와 기본값을 바꾸면 그 파일과 DB CHECK 제약도 함께 바꾼다.
package systemsettings

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"folqena/server/internal/audit"
	"folqena/server/internal/database"
	"folqena/server/internal/database/sqlcgen"
)

const megabyte = 1 << 20

// DocumentMaxAttempts는 자동 재시도를 켰을 때 문서 하나를 처리하는 최대 시도 수다(첫 시도 포함).
const DocumentMaxAttempts = 3

// Range는 정수 설정 하나의 허용 범위다.
type Range struct {
	Minimum int32 `json:"minimum"`
	Maximum int32 `json:"maximum"`
}

// Ranges는 구역과 항목 이름별 허용 범위다.
var Ranges = map[string]map[string]Range{
	"documents": {
		"parse_timeout_seconds":          {60, 3600},
		"parse_timeout_per_page_seconds": {0, 600},
		"max_upload_bytes":               {1 * megabyte, 10 * megabyte},
		"pdf_max_pages":                  {1, 300},
		"pptx_max_slides":                {1, 1000},
		"office_max_images":              {0, 512},
	},
	"usage": {"retention_days": {0, 3650}},
	"security": {
		"login_max_failures": {3, 20},
		"login_lock_minutes": {1, 1440},
		"session_idle_hours": {1, 24},
		"session_max_days":   {1, 30},
	},
}

// Documents는 문서 분석 설정이다.
type Documents struct {
	ParseTimeoutSeconds        int32 `json:"parse_timeout_seconds"`
	ParseTimeoutPerPageSeconds int32 `json:"parse_timeout_per_page_seconds"`
	AutoRetry                  bool  `json:"auto_retry"`
	MaxUploadBytes             int32 `json:"max_upload_bytes"`
	PDFMaxPages                int32 `json:"pdf_max_pages"`
	PPTXMaxSlides              int32 `json:"pptx_max_slides"`
	OfficeMaxImages            int32 `json:"office_max_images"`
}

// Usage는 사용량 기록 설정이다. RetentionDays가 0이면 지우지 않는다.
type Usage struct {
	RetentionDays int32 `json:"retention_days"`
}

// Security는 로그인 잠금과 로그인 유지 시간 설정이다.
type Security struct {
	LoginMaxFailures int32 `json:"login_max_failures"`
	LoginLockMinutes int32 `json:"login_lock_minutes"`
	SessionIdleHours int32 `json:"session_idle_hours"`
	SessionMaxDays   int32 `json:"session_max_days"`
}

// Values는 세 구역의 값이다.
type Values struct {
	Documents Documents `json:"documents"`
	Usage     Usage     `json:"usage"`
	Security  Security  `json:"security"`
}

// Defaults는 설정 행이 없을 때 쓰고 화면의 "기본값으로"가 보여 주는 값이다.
var Defaults = Values{
	Documents: Documents{
		ParseTimeoutSeconds:        300,
		ParseTimeoutPerPageSeconds: 30,
		MaxUploadBytes:             5 * megabyte,
		PDFMaxPages:                50,
		PPTXMaxSlides:              300,
		OfficeMaxImages:            64,
	},
	Security: Security{LoginMaxFailures: 5, LoginLockMinutes: 15, SessionIdleHours: 8, SessionMaxDays: 7},
}

// Load는 현재 값과 마지막 변경 시각을 읽는다. 행이 없으면 기본값, 바꾼 적이 없으면 시각은 nil이다.
func Load(ctx context.Context, queries *sqlcgen.Queries) (Values, *time.Time, error) {
	row, err := queries.FindSystemSettings(ctx)
	if errors.Is(err, pgx.ErrNoRows) {
		return Defaults, nil, nil
	}
	if err != nil {
		return Values{}, nil, err
	}

	return Values{
		Documents: Documents{
			ParseTimeoutSeconds:        row.DocumentParseTimeoutSeconds,
			ParseTimeoutPerPageSeconds: row.DocumentParseTimeoutPerPageSeconds,
			AutoRetry:                  row.DocumentAutoRetry,
			MaxUploadBytes:             row.DocumentMaxUploadBytes,
			PDFMaxPages:                row.DocumentPdfMaxPages,
			PPTXMaxSlides:              row.DocumentPptxMaxSlides,
			OfficeMaxImages:            row.DocumentOfficeMaxImages,
		},
		Usage: Usage{RetentionDays: row.UsageRetentionDays},
		Security: Security{
			LoginMaxFailures: row.LoginMaxFailures,
			LoginLockMinutes: row.LoginLockMinutes,
			SessionIdleHours: row.SessionIdleHours,
			SessionMaxDays:   row.SessionMaxDays,
		},
	}, row.UpdatedAt, nil
}

// Service는 관리 화면의 설정 조회와 변경을 처리한다.
type Service struct {
	store *database.Store
}

// NewService는 설정 서비스를 만든다.
func NewService(store *database.Store) *Service {
	return &Service{store: store}
}

// Current는 현재 값과 마지막 변경 시각을 읽는다.
func (s *Service) Current(ctx context.Context) (Values, *time.Time, error) {
	var values Values
	var updatedAt *time.Time
	err := s.store.Read(ctx, func(ctx context.Context, queries *sqlcgen.Queries) (err error) {
		values, updatedAt, err = Load(ctx, queries)
		return err
	})

	return values, updatedAt, err
}

// SaveDocuments는 문서 분석 설정을 감사 기록과 함께 저장한다. 값의 범위는 호출자가 확인한다.
func (s *Service) SaveDocuments(ctx context.Context, actorID uuid.UUID, values Documents) error {
	return s.save(ctx, actorID, "documents", values, func(ctx context.Context, queries *sqlcgen.Queries, now time.Time) error {
		return queries.SaveDocumentSettings(ctx, sqlcgen.SaveDocumentSettingsParams{
			ParseTimeoutSeconds:        values.ParseTimeoutSeconds,
			ParseTimeoutPerPageSeconds: values.ParseTimeoutPerPageSeconds,
			AutoRetry:                  values.AutoRetry,
			MaxUploadBytes:             values.MaxUploadBytes,
			PdfMaxPages:                values.PDFMaxPages,
			PptxMaxSlides:              values.PPTXMaxSlides,
			OfficeMaxImages:            values.OfficeMaxImages,
			Now:                        now,
		})
	})
}

// SaveUsage는 사용량 기록 설정을 감사 기록과 함께 저장한다. 값의 범위는 호출자가 확인한다.
func (s *Service) SaveUsage(ctx context.Context, actorID uuid.UUID, values Usage) error {
	return s.save(ctx, actorID, "usage", values, func(ctx context.Context, queries *sqlcgen.Queries, now time.Time) error {
		return queries.SaveUsageSettings(ctx, sqlcgen.SaveUsageSettingsParams{RetentionDays: values.RetentionDays, Now: now})
	})
}

// SaveSecurity는 로그인 보안 설정을 감사 기록과 함께 저장한다. 값의 범위는 호출자가 확인한다.
func (s *Service) SaveSecurity(ctx context.Context, actorID uuid.UUID, values Security) error {
	return s.save(ctx, actorID, "security", values, func(ctx context.Context, queries *sqlcgen.Queries, now time.Time) error {
		return queries.SaveSecuritySettings(ctx, sqlcgen.SaveSecuritySettingsParams{
			LoginMaxFailures: values.LoginMaxFailures,
			LoginLockMinutes: values.LoginLockMinutes,
			SessionIdleHours: values.SessionIdleHours,
			SessionMaxDays:   values.SessionMaxDays,
			Now:              now,
		})
	})
}

// save는 한 구역의 저장과 감사 기록을 트랜잭션 하나로 실행한다.
func (s *Service) save(ctx context.Context, actorID uuid.UUID, section string, values any,
	write func(ctx context.Context, queries *sqlcgen.Queries, now time.Time) error) error {
	return s.store.Write(ctx, func(ctx context.Context, queries *sqlcgen.Queries) error {
		if err := write(ctx, queries, time.Now().UTC()); err != nil {
			return err
		}

		return audit.Record(ctx, queries, audit.Event{
			Action:      "system_settings." + section + "_changed",
			ActorUserID: &actorID,
			Detail:      values,
		})
	})
}
