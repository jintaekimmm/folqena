package preview

import (
	"context"
	"errors"
	"fmt"
	"io"

	"github.com/klippa-app/go-pdfium"
	"github.com/klippa-app/go-pdfium/enums"
	"github.com/klippa-app/go-pdfium/requests"
	"github.com/klippa-app/go-pdfium/webassembly"
	"github.com/tetratelabs/wazero"
	"github.com/tetratelabs/wazero/api"
	"github.com/tetratelabs/wazero/experimental"

	"folqena/server/internal/logging"
)

const (
	// 1포인트를 1.5픽셀로 그린다(72 × 1.5).
	previewDPI    = 108
	pointsPerInch = 72
	maxPagePoints = 8000
	// WebAssembly 메모리 한 쪽은 64KiB다. PDF 하나를 그리는 데 최대 192MiB를 쓴다.
	memoryPages = 192 << 20 / (64 << 10)
)

// pdfEngine은 컴파일한 PDFium을 보관한다. ready가 닫힌 뒤에만 pool과 err를 읽는다.
type pdfEngine struct {
	ready chan struct{}
	pool  pdfium.Pool
	err   error
}

// startPDFEngine은 PDFium을 뒤에서 컴파일한다. 실패하면 기록하고 이후 PDF 미리보기를 모두 거부한다.
func startPDFEngine(ctx context.Context, fontRoot string, logger logging.Logger) *pdfEngine {
	engine := &pdfEngine{ready: make(chan struct{})}
	go func() {
		defer close(engine.ready)
		engine.pool, engine.err = webassembly.Init(webassembly.Config{
			Context:  ctx,
			MaxIdle:  1,
			MaxTotal: 1,
			// PDFium은 글꼴 폴더의 상위 항목까지 확인하므로 글꼴 폴더가 아니라 그 최상위를 연결한다.
			FSConfig: wazero.NewFSConfig().WithReadOnlyDirMount(fontRoot, "/"),
			RuntimeConfig: wazero.NewRuntimeConfig().
				WithCoreFeatures(api.CoreFeaturesV2 | experimental.CoreFeaturesExceptionHandling).
				WithCloseOnContextDone(true).
				WithMemoryLimitPages(memoryPages),
			Stdout: io.Discard,
			Stderr: io.Discard,
		})
		if engine.err != nil {
			logger.Failure("PREVIEW_ENGINE_FAILED", engine.err)
		}
	}()

	return engine
}

// render는 PDF 한 쪽을 그린다. ctx가 끝나면 그리던 인스턴스를 강제로 멈춘다.
func (e *pdfEngine) render(ctx context.Context, content []byte, pageNumber int, fullSize bool) ([]byte, error) {
	select {
	case <-e.ready:
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	if e.err != nil {
		return nil, e.err
	}

	instance, err := e.pool.GetInstanceWithContext(ctx)
	if err != nil {
		return nil, fmt.Errorf("start PDF renderer: %w", err)
	}

	type result struct {
		png []byte
		err error
	}
	finished := make(chan result, 1)
	go func() {
		rendered, err := renderPDFPage(instance, content, pageNumber, fullSize)
		finished <- result{png: rendered, err: err}
	}()

	select {
	case done := <-finished:
		if err := instance.Close(); done.err == nil && err != nil {
			return nil, fmt.Errorf("close PDF renderer: %w", err)
		}
		return done.png, done.err
	case <-ctx.Done():
		// 멈춘 호출이 끝난 것을 확인한 뒤 돌아가 다음 요청과 겹치지 않게 한다. 이미 실패한 요청이라
		// 정리 오류는 따로 알리지 않는다.
		_ = instance.Kill()
		<-finished
		return nil, ctx.Err()
	}
}

// renderPDFPage는 쪽수와 쪽 크기를 확인한 뒤 주석까지 그려 PNG로 바꾼다. 양식 필드와 링크는 실행하지 않는다.
// fullSize면 작은 쪽도 긴 변을 1600픽셀로 키워 그린다.
func renderPDFPage(instance pdfium.Pdfium, content []byte, pageNumber int, fullSize bool) ([]byte, error) {
	opened, err := instance.OpenDocument(&requests.OpenDocument{File: &content})
	if err != nil {
		return nil, fmt.Errorf("open PDF: %w", err)
	}
	count, err := instance.FPDF_GetPageCount(&requests.FPDF_GetPageCount{Document: opened.Document})
	if err != nil {
		return nil, fmt.Errorf("count PDF pages: %w", err)
	}
	if pageNumber < 1 || pageNumber > count.PageCount || count.PageCount > MaxPages {
		return nil, errUnavailable
	}

	page := requests.Page{ByIndex: &requests.PageByIndex{Document: opened.Document, Index: pageNumber - 1}}
	size, err := instance.GetPageSize(&requests.GetPageSize{Page: page})
	if err != nil {
		return nil, fmt.Errorf("read page size: %w", err)
	}
	if min(size.Width, size.Height) < 1 || max(size.Width, size.Height) > maxPagePoints {
		return nil, errors.New("page size out of range")
	}

	if !fullSize && max(size.Width, size.Height)*previewDPI/pointsPerInch <= maxSide {
		rendered, err := instance.RenderPageInDPI(&requests.RenderPageInDPI{
			Page: page, DPI: previewDPI, RenderFlags: enums.FPDF_RENDER_FLAG_ANNOT,
		})
		if err != nil {
			return nil, fmt.Errorf("render page: %w", err)
		}
		defer rendered.Cleanup()
		return encodePNG(rendered.Result.Image)
	}

	rendered, err := instance.RenderPageInPixels(&requests.RenderPageInPixels{
		Page: page, Width: maxSide, Height: maxSide, RenderFlags: enums.FPDF_RENDER_FLAG_ANNOT,
	})
	if err != nil {
		return nil, fmt.Errorf("render page: %w", err)
	}
	defer rendered.Cleanup()

	return encodePNG(rendered.Result.Image)
}
