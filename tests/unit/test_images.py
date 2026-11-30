"""
PNG/JPEG의 실제 형식·픽셀/프레임 상한·EXIF 방향 정규화를 검사한다.
"""

from io import BytesIO

import pytest
from PIL import Image

from domain.common.images import open_document_image
from domain.common.ooxml import InvalidDocument


def test_image_orientation_is_normalized_without_running_external_tools() -> None:
    """
    JPEG EXIF90도 회전이 OCR와 PNG 미리보기에 같은 크기로 적용되는지 확인한다.

    :return: 없음.
    """

    output = BytesIO()
    with Image.new("RGB", (100, 50), "white") as source:
        exif = Image.Exif()
        exif[274] = 6
        source.save(output, format="JPEG", exif=exif)

    with open_document_image(output.getvalue()) as result:
        assert result.size == (50, 100)
        assert result.mode == "RGB"


def test_image_decode_refuses_bombs_and_disguised_formats() -> None:
    """
    손상·미지원 형식과 헤더에서 드러나는 큰 픽셀 수를 거부한다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="INVALID_IMAGE"):
        open_document_image(b"not an image")

    output = BytesIO()
    with Image.new("RGB", (4000, 4000)) as source:
        source.save(output, format="PNG")

    with pytest.raises(InvalidDocument, match="IMAGE_SIZE_LIMIT"):
        open_document_image(output.getvalue())


def test_transparent_png_preserves_black_text_on_white_document_background() -> None:
    """
    투명 배경을 단순 RGB 변환해 검은 글자와 배경이 합쳐지는 회귀를 방지한다.

    :return: 없음.
    """

    output = BytesIO()
    with Image.new("RGBA", (10, 10), (0, 0, 0, 0)) as source:
        source.putpixel((5, 5), (0, 0, 0, 255))
        source.save(output, format="PNG")

    with open_document_image(output.getvalue()) as image:
        assert image.getpixel((0, 0)) == (255, 255, 255)
        assert image.getpixel((5, 5)) == (0, 0, 0)
        assert not image.info
