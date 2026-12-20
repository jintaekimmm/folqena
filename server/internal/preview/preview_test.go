package preview

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"image"
	"image/color"
	"image/jpeg"
	"image/png"
	"io"
	"os"
	"testing"

	"folqena/server/internal/logging"
	"folqena/server/internal/systemsettings"
)

// fontRoot는 검사 이미지에 넣은 글꼴 폴더다. docker/Dockerfile.server의 checks 단계에만 있다.
const fontRoot = "/app/preview-fonts"

// makePDF는 쪽마다 content를 그리는 PDF를 만든다. F1은 파일에 넣지 않은 한글 글꼴이다.
func makePDF(width, height, pages int, content string) []byte {
	objects := []string{
		"<</Type/Catalog/Pages 2 0 R>>",
		"",
		"<</Type/Font/Subtype/Type0/BaseFont/Dotum/Encoding/KSCms-UHC-H/DescendantFonts[4 0 R]>>",
		"<</Type/Font/Subtype/CIDFontType2/BaseFont/Dotum/CIDSystemInfo<</Registry(Adobe)/Ordering(Korea1)/Supplement 1>>/FontDescriptor 5 0 R/DW 1000>>",
		"<</Type/FontDescriptor/FontName/Dotum/Flags 4/FontBBox[0 -200 1000 900]/ItalicAngle 0/Ascent 858/Descent -142/CapHeight 700/StemV 80>>",
		fmt.Sprintf("<</Length %d>>stream\n%s\nendstream", len(content), content),
	}
	kids := ""
	for range pages {
		objects = append(objects, fmt.Sprintf(
			"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]/Contents 6 0 R/Resources<</Font<</F1 3 0 R>>>>>>", width, height))
		kids += fmt.Sprintf("%d 0 R ", len(objects))
	}
	objects[1] = fmt.Sprintf("<</Type/Pages/Kids[%s]/Count %d>>", kids, pages)

	var output bytes.Buffer
	output.WriteString("%PDF-1.4\n")
	offsets := []int{}
	for number, object := range objects {
		offsets = append(offsets, output.Len())
		fmt.Fprintf(&output, "%d 0 obj\n%s\nendobj\n", number+1, object)
	}
	start := output.Len()
	fmt.Fprintf(&output, "xref\n0 %d\n0000000000 65535 f \n", len(objects)+1)
	for _, offset := range offsets {
		fmt.Fprintf(&output, "%010d 00000 n \n", offset)
	}
	fmt.Fprintf(&output, "trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF", len(objects)+1, start)

	return output.Bytes()
}

// decode는 PNG를 그림으로 읽는다.
func decode(t *testing.T, content []byte) image.Image {
	t.Helper()
	picture, err := png.Decode(bytes.NewReader(content))
	if err != nil {
		t.Fatal(err)
	}

	return picture
}

// countDark는 영역 안의 어두운 픽셀 수를 센다.
func countDark(picture image.Image, area image.Rectangle) int {
	count := 0
	for y := area.Min.Y; y < area.Max.Y; y++ {
		for x := area.Min.X; x < area.Max.X; x++ {
			if color.GrayModel.Convert(picture.At(x, y)).(color.Gray).Y < 128 {
				count++
			}
		}
	}

	return count
}

// TestMaxPagesMatchesSetting은 관리자가 허용할 수 있는 모든 쪽에 미리보기를 제공하는지 확인한다.
func TestMaxPagesMatchesSetting(t *testing.T) {
	if maximum := systemsettings.Ranges["documents"]["pdf_max_pages"].Maximum; maximum != MaxPages {
		t.Errorf("pdf_max_pages maximum = %d, preview.MaxPages = %d", maximum, MaxPages)
	}
}

// TestPDFPages는 실제 PDFium으로 쪽 크기·글꼴 없는 한글·거부 조건을 확인한다.
func TestPDFPages(t *testing.T) {
	if _, err := os.Stat(fontRoot); err != nil {
		t.Skip("preview fonts are only in the checks image")
	}
	renderer := New(t.Context(), fontRoot, logging.New(io.Discard, false))
	<-renderer.pdf.ready
	if renderer.pdf.err != nil {
		t.Fatal(renderer.pdf.err)
	}

	// CP949로 적은 "한글"을 24포인트로 쓴다.
	korean := makePDF(400, 160, 2, "BT /F1 24 Tf 20 100 Td <c7d1b1db> Tj ET")
	rendered, err := renderer.Page(t.Context(), korean, 2)
	if err != nil {
		t.Fatal(err)
	}
	picture := decode(t, rendered)
	if size := picture.Bounds().Size(); size != image.Pt(600, 240) {
		t.Errorf("size = %v", size)
	}
	if dark := countDark(picture, image.Rect(20, 40, 120, 110)); dark < 100 {
		t.Errorf("Korean text without an embedded font is missing: %d dark pixels", dark)
	}

	rendered, err = renderer.Page(t.Context(), makePDF(4000, 2000, 1, ""), 1)
	if err != nil {
		t.Fatal(err)
	}
	if size := decode(t, rendered).Bounds().Size(); size != image.Pt(1600, 800) {
		t.Errorf("large page size = %v", size)
	}

	// 모델에 보낼 쪽은 작아도 긴 변을 1600픽셀로 키운다.
	rendered, err = renderer.ModelPage(t.Context(), korean, 1)
	if err != nil {
		t.Fatal(err)
	}
	if size := decode(t, rendered).Bounds().Size(); size != image.Pt(1600, 640) {
		t.Errorf("model page size = %v", size)
	}

	if _, err := renderer.Page(t.Context(), makePDF(100, 100, MaxPages, ""), MaxPages); err != nil {
		t.Errorf("last allowed page: %v", err)
	}

	rejected := map[string][]byte{
		"missing page":   makePDF(100, 100, 2, ""),
		"too many pages": makePDF(100, 100, MaxPages+1, ""),
		"huge page":      makePDF(9000, 100, 3, ""),
		"broken file":    []byte("%PDF-1.4 broken"),
	}
	for name, content := range rejected {
		if _, err := renderer.Page(t.Context(), content, 3); !errors.Is(err, errUnavailable) {
			t.Errorf("%s: error = %v", name, err)
		}
	}
}

// TestPDFTimeout은 제한 시간을 넘긴 렌더를 멈추고 다음 요청을 그릴 수 있는지 확인한다.
func TestPDFTimeout(t *testing.T) {
	if _, err := os.Stat(fontRoot); err != nil {
		t.Skip("preview fonts are only in the checks image")
	}
	renderer := New(t.Context(), fontRoot, logging.New(io.Discard, false))
	<-renderer.pdf.ready

	// 겹친 투명 사각형을 아주 많이 그려 오래 걸리게 한다.
	slow := makePDF(1000, 1000, 1, string(bytes.Repeat([]byte("0 0 999 999 re f*\n0 0 m 999 999 l 3 0 l h f\n"), 200_000)))
	ctx, cancel := context.WithTimeout(t.Context(), renderTimeout/10)
	defer cancel()
	if _, err := renderer.Page(ctx, slow, 1); !errors.Is(err, errTimeout) {
		t.Errorf("error = %v", err)
	}
	if _, err := renderer.Page(t.Context(), makePDF(100, 100, 1, ""), 1); err != nil {
		t.Errorf("render after timeout: %v", err)
	}
}

// TestBusyRenderer는 다른 쪽을 그리는 동안 온 요청을 짧게 기다린 뒤 거부하는지 확인한다.
func TestBusyRenderer(t *testing.T) {
	renderer := &Renderer{slot: make(chan struct{}, 1), logger: logging.New(io.Discard, false)}
	renderer.slot <- struct{}{}
	if _, err := renderer.Page(t.Context(), nil, 1); !errors.Is(err, errBusy) {
		t.Errorf("error = %v", err)
	}

	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := renderer.ModelPage(ctx, nil, 1); !errors.Is(err, context.Canceled) {
		t.Errorf("model page error = %v", err)
	}
}

// exifWithOrientation은 방향 항목 하나만 있는 EXIF를 만든다.
func exifWithOrientation(order binary.AppendByteOrder, header string, direction uint16) []byte {
	exif := append([]byte(header), 0, 0)
	order.(binary.ByteOrder).PutUint16(exif[2:], 42)
	exif = order.AppendUint32(exif, 8)
	exif = order.AppendUint16(exif, 1)
	exif = order.AppendUint16(exif, orientationTag)
	exif = order.AppendUint16(exif, 3)
	exif = order.AppendUint32(exif, 1)
	exif = order.AppendUint16(exif, direction)

	return append(exif, 0, 0)
}

// TestImageOrientation은 EXIF 방향 여덟 가지에서 왼쪽 위 표시가 있어야 할 모서리로 가는지 확인한다.
func TestImageOrientation(t *testing.T) {
	source := image.NewRGBA(image.Rect(0, 0, 40, 20))
	for y := range 20 {
		for x := range 40 {
			shade := color.RGBA{255, 255, 255, 255}
			if x < 8 && y < 8 {
				shade = color.RGBA{0, 0, 0, 255}
			}
			source.SetRGBA(x, y, shade)
		}
	}
	var encoded bytes.Buffer
	if err := jpeg.Encode(&encoded, source, &jpeg.Options{Quality: 100}); err != nil {
		t.Fatal(err)
	}

	corners := map[uint16]image.Point{
		1: {0, 0}, 2: {32, 0}, 3: {32, 12}, 4: {0, 12}, 5: {0, 0}, 6: {12, 0}, 7: {12, 32}, 8: {0, 32},
	}
	for direction, corner := range corners {
		for header, order := range map[string]binary.AppendByteOrder{"II": binary.LittleEndian, "MM": binary.BigEndian} {
			segment := append([]byte(exifHeader), exifWithOrientation(order, header, direction)...)
			content := append([]byte{0xff, 0xd8, 0xff, 0xe1}, binary.BigEndian.AppendUint16(nil, uint16(len(segment)+2))...)
			content = append(append(content, segment...), encoded.Bytes()[2:]...)

			picture, err := decodeImage(content)
			if err != nil {
				t.Fatal(err)
			}
			area := image.Rectangle{Min: corner, Max: corner.Add(image.Pt(8, 8))}
			if dark, total := countDark(picture, area), countDark(picture, picture.Bounds()); dark < 50 || dark != total {
				t.Errorf("orientation %d (%s): %d of %d dark pixels at %v", direction, header, dark, total, corner)
			}
		}
	}
}

// TestImageLimits는 투명한 부분을 흰색으로 채우고, 큰 그림은 줄이고, 너무 큰 그림은 거부하는지 확인한다.
func TestImageLimits(t *testing.T) {
	encode := func(width, height int) []byte {
		content, err := encodePNG(image.NewNRGBA(image.Rect(0, 0, width, height)))
		if err != nil {
			t.Fatal(err)
		}
		return content
	}

	picture, err := decodeImage(encode(3200, 800))
	if err != nil {
		t.Fatal(err)
	}
	if size := picture.Bounds().Size(); size != image.Pt(1600, 400) {
		t.Errorf("size = %v", size)
	}
	if picture.At(10, 10) != (color.RGBA{255, 255, 255, 255}) {
		t.Errorf("transparent pixel = %v", picture.At(10, 10))
	}
	if _, err := decodeImage(encode(4001, 3000)); err == nil {
		t.Error("image over the pixel limit was accepted")
	}
}
