// Package preview는 PDF 한 쪽이나 PNG·JPEG 원본을 화면용 PNG로 그린다.
//
// PDF는 PDFium WebAssembly로 그린다. 파일을 해석하는 코드가 WebAssembly 메모리 안에서만 돌아 서버 메모리와
// 파일에 접근하지 못하며, 볼 수 있는 파일은 글꼴뿐이다. 요청마다 새 인스턴스를 쓰고 끝나면 버린다.
package preview

import (
	"bytes"
	"context"
	"errors"
	"image"
	"image/png"
	"net/http"
	"slices"
	"strings"
	"time"

	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
)

const (
	// MaxPages는 미리보기를 제공하는 PDF의 최대 쪽수다. 시스템 설정 pdf_max_pages의 최대값과 같아야 한다.
	MaxPages      = 300
	maxSide       = 1600
	maxPNGBytes   = 5 << 20
	slotWait      = 100 * time.Millisecond
	renderTimeout = 5 * time.Second
)

// supportedExtensions는 쪽을 그릴 수 있는 형식이다.
var supportedExtensions = []string{".pdf", ".png", ".jpg", ".jpeg"}

var (
	errBusy    = refusal.New(http.StatusTooManyRequests, "PREVIEW_BUSY")
	errTimeout = refusal.New(http.StatusGatewayTimeout, "PREVIEW_TIMEOUT")
	// errUnavailable은 없는 쪽이거나 그릴 수 없는 파일이다.
	errUnavailable = refusal.New(http.StatusUnprocessableEntity, "PREVIEW_UNAVAILABLE")
	errSizeLimit   = refusal.New(http.StatusUnprocessableEntity, "PREVIEW_SIZE_LIMIT")
)

// Renderer는 한 번에 한 쪽만 그려 메모리 사용을 제한한다. 여러 요청에서 동시에 써도 된다.
type Renderer struct {
	pdf    *pdfEngine
	slot   chan struct{}
	logger logging.Logger
}

// New는 렌더러를 만들고 PDF 엔진을 뒤에서 준비한다. 준비에는 몇 초가 걸리며 그동안 온 PDF 요청은 기다린다.
// fontRoot는 usr/share/fonts 아래에 글꼴만 담은 폴더다. ctx가 끝나면 PDF 엔진도 멈춘다.
func New(ctx context.Context, fontRoot string, logger logging.Logger) *Renderer {
	return &Renderer{pdf: startPDFEngine(ctx, fontRoot, logger), slot: make(chan struct{}, 1), logger: logger}
}

// Page는 원본의 한 쪽을 긴 변 1600픽셀 이내의 PNG로 그린다. 그림 원본은 1쪽만 있다.
// 다른 쪽을 그리는 중이면 잠깐 기다린 뒤 거부하고, 5초 안에 끝나지 않으면 중단한다.
func (r *Renderer) Page(ctx context.Context, content []byte, pageNumber int) ([]byte, error) {
	select {
	case r.slot <- struct{}{}:
	case <-time.After(slotWait):
		return nil, errBusy
	}

	return r.drawInSlot(ctx, content, pageNumber, false)
}

// ModelPage는 답변 모델에 보낼 쪽을 그린다. PDF는 작은 글자도 읽히도록 긴 변을 1600픽셀로 맞춘다.
// 다른 쪽을 그리는 중이면 ctx가 끝날 때까지 기다린다.
func (r *Renderer) ModelPage(ctx context.Context, content []byte, pageNumber int) ([]byte, error) {
	select {
	case r.slot <- struct{}{}:
	case <-ctx.Done():
		return nil, ctx.Err()
	}

	return r.drawInSlot(ctx, content, pageNumber, true)
}

// Supports는 파일 이름이 쪽을 그릴 수 있는 형식인지 확인한다.
func Supports(filename string) bool {
	return slices.ContainsFunc(supportedExtensions, func(extension string) bool {
		return strings.HasSuffix(strings.ToLower(filename), extension)
	})
}

// drawInSlot은 잡아 둔 자리에서 한 쪽을 그리고 자리를 놓는다. fullSize면 PDF의 긴 변을 1600픽셀로 맞춘다.
func (r *Renderer) drawInSlot(ctx context.Context, content []byte, pageNumber int, fullSize bool) ([]byte, error) {
	defer func() { <-r.slot }()

	ctx, cancel := context.WithTimeout(ctx, renderTimeout)
	defer cancel()

	rendered, err := r.draw(ctx, content, pageNumber, fullSize)
	if ctx.Err() != nil {
		return nil, errTimeout
	}
	if errors.Is(err, errUnavailable) {
		return nil, err
	}
	if err != nil {
		r.logger.Failure("PREVIEW_FAILED", err, "page", pageNumber)
		return nil, errUnavailable
	}
	if len(rendered) > maxPNGBytes {
		return nil, errSizeLimit
	}

	return rendered, nil
}

// draw는 원본 형식에 맞는 방법으로 그린다.
func (r *Renderer) draw(ctx context.Context, content []byte, pageNumber int, fullSize bool) ([]byte, error) {
	if bytes.HasPrefix(content, []byte("%PDF-")) {
		return r.pdf.render(ctx, content, pageNumber, fullSize)
	}
	if pageNumber != 1 {
		return nil, errUnavailable
	}

	picture, err := decodeImage(content)
	if err != nil {
		return nil, err
	}

	return encodePNG(picture)
}

// encodePNG는 그림을 PNG bytes로 바꾼다.
func encodePNG(picture image.Image) ([]byte, error) {
	var output bytes.Buffer
	if err := png.Encode(&output, picture); err != nil {
		return nil, err
	}

	return output.Bytes(), nil
}
