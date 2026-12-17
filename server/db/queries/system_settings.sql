-- name: FindSystemSettings :one
SELECT * FROM system_settings WHERE id = 1;

-- name: SaveDocumentSettings :exec
INSERT INTO system_settings (id, document_parse_timeout_seconds, document_parse_timeout_per_page_seconds, document_auto_retry,
                             document_max_upload_bytes, document_pdf_max_pages, document_pptx_max_slides,
                             document_office_max_images, updated_at)
VALUES (1, @parse_timeout_seconds, @parse_timeout_per_page_seconds, @auto_retry, @max_upload_bytes, @pdf_max_pages,
        @pptx_max_slides, @office_max_images, @now::timestamptz)
ON CONFLICT (id) DO UPDATE
SET document_parse_timeout_seconds = EXCLUDED.document_parse_timeout_seconds,
    document_parse_timeout_per_page_seconds = EXCLUDED.document_parse_timeout_per_page_seconds,
    document_auto_retry = EXCLUDED.document_auto_retry,
    document_max_upload_bytes = EXCLUDED.document_max_upload_bytes,
    document_pdf_max_pages = EXCLUDED.document_pdf_max_pages,
    document_pptx_max_slides = EXCLUDED.document_pptx_max_slides,
    document_office_max_images = EXCLUDED.document_office_max_images,
    updated_at = EXCLUDED.updated_at;

-- name: SaveUsageSettings :exec
INSERT INTO system_settings (id, usage_retention_days, updated_at)
VALUES (1, @retention_days, @now::timestamptz)
ON CONFLICT (id) DO UPDATE
SET usage_retention_days = EXCLUDED.usage_retention_days, updated_at = EXCLUDED.updated_at;

-- name: SaveSecuritySettings :exec
INSERT INTO system_settings (id, login_max_failures, login_lock_minutes, session_idle_hours, session_max_days, updated_at)
VALUES (1, @login_max_failures, @login_lock_minutes, @session_idle_hours, @session_max_days, @now::timestamptz)
ON CONFLICT (id) DO UPDATE
SET login_max_failures = EXCLUDED.login_max_failures,
    login_lock_minutes = EXCLUDED.login_lock_minutes,
    session_idle_hours = EXCLUDED.session_idle_hours,
    session_max_days = EXCLUDED.session_max_days,
    updated_at = EXCLUDED.updated_at;
