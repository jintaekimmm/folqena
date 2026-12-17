package preview

import (
	"bytes"
	"encoding/binary"
	"errors"
	"image"
	"image/color"
	"image/jpeg"
	"image/png"

	"golang.org/x/image/draw"
)

const (
	maxImagePixels = 12_000_000
	pngSignature   = "\x89PNG\r\n\x1a\n"
	exifHeader     = "Exif\x00\x00"
	// orientationTag는 사진을 찍은 방향을 적은 EXIF 항목 번호다.
	orientationTag = 0x0112
	uprightImage   = 1
)

// decodeImage는 PNG·JPEG를 흰 바탕에 긴 변 1600픽셀 이내로 줄이고 EXIF 방향대로 돌린다.
// 분석 결과의 좌표가 돌린 그림을 기준으로 하므로 방향을 맞춰야 표시 위치가 맞는다.
func decodeImage(content []byte) (image.Image, error) {
	decodeConfig, decode, readExif := jpeg.DecodeConfig, jpeg.Decode, jpegExif
	if bytes.HasPrefix(content, []byte(pngSignature)) {
		decodeConfig, decode, readExif = png.DecodeConfig, png.Decode, pngExif
	}

	config, err := decodeConfig(bytes.NewReader(content))
	if err != nil {
		return nil, err
	}
	if config.Width < 1 || config.Height < 1 || config.Width*config.Height > maxImagePixels {
		return nil, errors.New("image size out of range")
	}
	source, err := decode(bytes.NewReader(content))
	if err != nil {
		return nil, err
	}

	return orient(shrink(source), orientation(readExif(content))), nil
}

// shrink는 그림을 흰 바탕에 그리고, 긴 변이 1600픽셀보다 길면 비율을 유지해 줄인다.
func shrink(source image.Image) *image.RGBA {
	width, height := source.Bounds().Dx(), source.Bounds().Dy()
	if longest := max(width, height); longest > maxSide {
		width = max(1, (width*maxSide+longest/2)/longest)
		height = max(1, (height*maxSide+longest/2)/longest)
	}

	target := image.NewRGBA(image.Rect(0, 0, width, height))
	draw.Draw(target, target.Bounds(), image.NewUniform(color.White), image.Point{}, draw.Src)
	draw.CatmullRom.Scale(target, target.Bounds(), source, source.Bounds(), draw.Over, nil)

	return target
}

// orient는 EXIF 방향 값(1~8)에 맞게 그림을 돌리거나 뒤집는다.
func orient(source *image.RGBA, direction uint16) image.Image {
	if direction <= uprightImage || direction > 8 {
		return source
	}

	width, height := source.Bounds().Dx(), source.Bounds().Dy()
	swapsSides := direction >= 5
	target := image.NewRGBA(image.Rect(0, 0, width, height))
	if swapsSides {
		target = image.NewRGBA(image.Rect(0, 0, height, width))
	}

	for y := range height {
		for x := range width {
			right, bottom := width-1-x, height-1-y
			var targetX, targetY int
			switch direction {
			case 2:
				targetX, targetY = right, y
			case 3:
				targetX, targetY = right, bottom
			case 4:
				targetX, targetY = x, bottom
			case 5:
				targetX, targetY = y, x
			case 6:
				targetX, targetY = bottom, x
			case 7:
				targetX, targetY = bottom, right
			case 8:
				targetX, targetY = y, right
			}
			target.SetRGBA(targetX, targetY, source.RGBAAt(x, y))
		}
	}

	return target
}

// jpegExif는 JPEG의 APP1 구역에서 EXIF 내용을 찾는다. 없으면 nil이다.
func jpegExif(content []byte) []byte {
	const (
		startOfScan = 0xda
		app1        = 0xe1
	)

	for position := 2; position+4 <= len(content) && content[position] == 0xff; {
		marker := content[position+1]
		length := int(binary.BigEndian.Uint16(content[position+2:]))
		end := position + 2 + length
		if marker == startOfScan || length < 2 || end > len(content) {
			return nil
		}

		segment := content[position+4 : end]
		if marker == app1 && bytes.HasPrefix(segment, []byte(exifHeader)) {
			return segment[len(exifHeader):]
		}
		position = end
	}

	return nil
}

// pngExif는 PNG의 eXIf 구역을 찾는다. 없으면 nil이다.
func pngExif(content []byte) []byte {
	const chunkOverhead = 12

	for position := len(pngSignature); position+chunkOverhead <= len(content); {
		length := int(binary.BigEndian.Uint32(content[position:]))
		if length > len(content)-position-chunkOverhead {
			return nil
		}
		if string(content[position+4:position+8]) == "eXIf" {
			return content[position+8 : position+8+length]
		}
		position += chunkOverhead + length
	}

	return nil
}

// orientation은 EXIF(TIFF 구조)의 첫 항목 묶음에서 방향 값을 읽는다. 없거나 깨졌으면 1(그대로)이다.
func orientation(exif []byte) uint16 {
	const (
		headerSize = 8
		entrySize  = 12
	)

	if len(exif) < headerSize {
		return uprightImage
	}

	var order binary.ByteOrder = binary.BigEndian
	if string(exif[:2]) == "II" {
		order = binary.LittleEndian
	}
	start := uint64(order.Uint32(exif[4:]))
	if start+2 > uint64(len(exif)) {
		return uprightImage
	}

	entries := exif[start+2:]
	for range order.Uint16(exif[start:]) {
		if len(entries) < entrySize {
			return uprightImage
		}
		if order.Uint16(entries) == orientationTag {
			return order.Uint16(entries[8:])
		}
		entries = entries[entrySize:]
	}

	return uprightImage
}
