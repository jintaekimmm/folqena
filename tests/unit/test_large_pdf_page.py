"""
12M을 넘는 합성 PDF의 300dpi 페이지 전체 좌표와 24M 렌더 상한·대형 페이지 해상도 조정을 검사한다.
"""

from contextlib import closing
from io import BytesIO

import pypdfium2 as pdfium
import pytest
from PIL import Image

from domain.common.ooxml import InvalidDocument
from worker.ocr import PDFOCR, OCRLine
from worker.parse_pdf import (
    MAX_OCR_PAGE_PIXELS,
    MIN_RENDER_SCALE,
    RENDER_SCALE,
    page_render_scale,
    parse_pdf,
)


def blank_pdf(width: float, height: float) -> bytes:
    """
    지정한 물리 크기의 단일 합성 PDF를 메모리에 생성한다.

    :param width: 페이지 너비 point.
    :param height: 페이지 높이 point.
    :return: 원본이나 외부 파일을 사용하지 않는 PDF bytes.
    """

    with pdfium.PdfDocument.new() as document:
        with closing(document.new_page(width, height)) as page:
            page.gen_content()

        output = BytesIO()
        document.save(output)
        return output.getvalue()


class GeometryOCR(PDFOCR):
    """
    실제 인식 대신 렌더 크기와 오른쪽 아래 영역의 좌표 보존만 검사한다.
    """

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        """
        12M 초과 24M 이하 이미지의 오른쪽 아래에 합성 문구 좌표를 반환한다.

        :param image: PDFium이 300dpi 또는 상한에 맞춘 배율로 렌더한 전체 페이지.
        :return: 페이지 끝부분의 합성 행 한 개.
        """

        assert 12000000 < image.width * image.height <= 24000000
        return [
            OCRLine(
                text="SYNTHETIC A3 BOTTOM",
                confidence=1,
                polygon=[
                    (image.width - 240, image.height - 100),
                    (image.width - 10, image.height - 100),
                    (image.width - 10, image.height - 10),
                    (image.width - 240, image.height - 10),
                ],
            )
        ]


def test_a3_page_preserves_resolution_and_bottom_geometry() -> None:
    """
    A3급 페이지를 300dpi로 유지하고 오른쪽 아래 OCR 좌표가 원본 point로 복원되는지 확인한다.

    :return: 없음.
    """

    document = parse_pdf(blank_pdf(842, 1191), GeometryOCR())
    assert document.texts[0].text == "SYNTHETIC A3 BOTTOM"
    box = document.texts[0].prov[0].bbox
    assert 0.8 * 842 < box.l < box.r <= 842
    assert 0.8 * 1191 < box.t < box.b <= 1191


def test_page_above_24m_renders_at_reduced_resolution() -> None:
    """
    300dpi로 24M을 넘는 페이지는 상한 이하 배율로 렌더하고 좌표와 검토 사유를 남기는지 확인한다.

    :return: 없음.
    """

    ocr = GeometryOCR()
    document = parse_pdf(blank_pdf(2000, 2000), ocr)

    assert document.texts[0].text == "SYNTHETIC A3 BOTTOM"
    box = document.texts[0].prov[0].bbox
    assert 0.8 * 2000 < box.l < box.r <= 2000
    assert 0.8 * 2000 < box.t < box.b <= 2000
    reduced = [issue for issue in ocr.issues if issue["code"] == "PDF_OCR_REDUCED_RESOLUTION"]
    assert reduced == [{"code": "PDF_OCR_REDUCED_RESOLUTION", "page_no": 1, "dpi": 175}]


def test_page_needing_less_than_100dpi_is_rejected_before_render() -> None:
    """
    상한을 맞추려면 100dpi 미만이 필요한 페이지는 bitmap을 만들거나 OCR를 호출하기 전에 거부한다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="PDF_OCR_RESOURCE_LIMIT"):
        parse_pdf(blank_pdf(5000, 5000), GeometryOCR())


@pytest.mark.parametrize(
    ("width", "height"),
    [(595, 842), (1474, 992), (2316, 3141), (3500, 3500)],
)
def test_page_render_scale_fits_pixel_limit(width: float, height: float) -> None:
    """
    상한 안의 페이지는 300dpi를 유지하는지 확인한다.

    상한을 넘는 페이지는 상한 이하이면서 상한의 98%를 넘는 배율을 받아야 한다.

    :param width: 페이지 너비(pt).
    :param height: 페이지 높이(pt).
    :return: 없음.
    """

    scale = page_render_scale(width, height)
    pixels = int(width * scale + 1) * int(height * scale + 1)

    assert MIN_RENDER_SCALE <= scale <= RENDER_SCALE
    assert pixels <= MAX_OCR_PAGE_PIXELS

    if scale < RENDER_SCALE:
        assert pixels > 0.98 * MAX_OCR_PAGE_PIXELS
