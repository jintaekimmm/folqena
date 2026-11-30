"""
Office 그림 OCR(worker.office_images)의 배율·삽입 위치·검토 사유를 실제 OCR 모델 없이 검사한다.
OCR 엔진은 고정 줄을 돌려주는 가짜로 바꾼다.
"""

from typing import Any, cast

from docling_core.types.doc.common.reference import ImageRef
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.picture.meta import PictureMeta, TabularChartMetaField
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel
from PIL import Image

from domain.common.images import MAX_IMAGE_PIXELS
from domain.common.ocr import OCRLine
from domain.common.system_settings import OFFICE_MAX_IMAGES
from worker.ocr import PDFOCR
from worker.office_images import (
    add_chart_tables,
    add_picture_text,
    image_text_issues,
    ocr_scale,
)

SQUARE = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


class FixedOCR:
    """
    호출마다 같은 줄을 돌려주는 가짜 OCR 엔진이다.
    """

    def __init__(self, lines: list[OCRLine]) -> None:
        """
        돌려줄 줄과 호출 기록을 준비한다.

        :param lines: recognize가 돌려줄 줄.
        :return: 없음.
        """

        self.lines = lines
        self.calls: list[tuple[int, int]] = []

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        """
        받은 이미지 크기를 기록하고 고정 줄을 돌려준다.

        :param image: OCR 입력 이미지.
        :return: 고정 줄.
        """

        self.calls.append(image.size)
        return self.lines


def document_with_pictures(sizes: list[tuple[int, int]]) -> DoclingDocument:
    """
    본문 문단 하나 뒤에 주어진 크기의 흰 그림들이 있는 문서를 만든다.

    :param sizes: 그림 크기 목록(너비, 높이).
    :return: 합성 문서.
    """

    document = DoclingDocument(name="synthetic")
    document.add_text(label=DocItemLabel.TEXT, text="본문 첫 문단")

    for width, height in sizes:
        image = Image.new("RGB", (width, height), "white")
        document.add_picture(image=ImageRef.from_pil(image=image, dpi=72))

    document.add_text(label=DocItemLabel.TEXT, text="본문 마지막 문단")

    return document


def test_scale_enlarges_small_images_and_caps_pixels() -> None:
    """
    짧은 변이 작으면 최대 3배까지 키우고, 큰 그림은 1200만 픽셀 안으로 줄이는지 확인한다.

    :return: 없음.
    """

    assert ocr_scale(376, 48) == 3.0
    assert ocr_scale(1600, 1600) == 1.0
    big = ocr_scale(8000, 6000)
    assert big < 1.0
    assert 8000 * 6000 * big * big <= MAX_IMAGE_PIXELS + 1


def test_picture_text_is_inserted_right_after_picture_with_issues() -> None:
    """
    읽은 줄을 그림 바로 뒤 TextItem 하나로 넣고,
    낮은 신뢰도·작은 그림을 검토 사유로 세는지 확인한다.

    :return: 없음.
    """

    lines = [
        OCRLine(text="회사 이름", confidence=0.95, polygon=SQUARE),
        OCRLine(text="흐린 글자", confidence=0.3, polygon=SQUARE),
        OCRLine(text="  ", confidence=0.9, polygon=SQUARE),
    ]
    document = document_with_pictures([(200, 40), (8, 8)])
    ocr = FixedOCR(lines)

    summary = add_picture_text(document, cast(PDFOCR, ocr))

    assert len(ocr.calls) == 1
    assert ocr.calls[0] == (600, 120)
    order = [item for item, _ in document.iterate_items()]
    texts = [getattr(item, "text", None) for item in order]
    picture_index = next(
        index for index, item in enumerate(order) if item.self_ref == "#/pictures/0"
    )
    assert texts[picture_index + 1] == "회사 이름\n흐린 글자"
    assert texts[-1] == "본문 마지막 문단"

    issues: list[dict[str, Any]] = image_text_issues(summary, "DOCX")
    counts = {issue["code"]: issue["count"] for issue in issues}
    assert counts == {
        "DOCX_IMAGE_TEXT_FROM_OCR": 1,
        "DOCX_IMAGE_TEXT_LOW_CONFIDENCE": 1,
        "DOCX_IMAGES_NOT_READ": 1,
    }


def test_pictures_over_limit_are_counted_not_read() -> None:
    """
    문서당 상한을 넘는 그림은 OCR하지 않고 읽지 않은 그림으로 세는지 확인한다.

    :return: 없음.
    """

    document = document_with_pictures([(40, 40)] * (OFFICE_MAX_IMAGES.default + 3))
    ocr = FixedOCR([])

    summary = add_picture_text(document, cast(PDFOCR, ocr))

    assert len(ocr.calls) == OFFICE_MAX_IMAGES.default
    assert summary.skipped == 3
    assert summary.pictures == []

    # 관리 화면에서 상한을 낮추면 그만큼만 읽는다.
    document = document_with_pictures([(40, 40)] * 5)
    ocr = FixedOCR([])
    summary = add_picture_text(document, cast(PDFOCR, ocr), max_images=2)
    assert len(ocr.calls) == 2
    assert summary.skipped == 3


def test_chart_data_becomes_table_after_chart_and_is_not_ocr_input() -> None:
    """
    차트 데이터가 있는 그림은 그 데이터를 표로 그림 바로 뒤에 넣고,
    OCR 대상에서는 빠지는지 확인한다.

    :return: 없음.
    """

    document = DoclingDocument(name="synthetic")
    data = TableData(num_rows=2, num_cols=2)

    for row, values in enumerate([("연도", "매출"), ("2025", "120")]):
        for column, value in enumerate(values):
            data.table_cells.append(
                TableCell(
                    text=value,
                    start_row_offset_idx=row,
                    end_row_offset_idx=row + 1,
                    start_col_offset_idx=column,
                    end_col_offset_idx=column + 1,
                )
            )

    chart = document.add_picture()
    chart.meta = PictureMeta(tabular_chart=TabularChartMetaField(chart_data=data))
    document.add_text(label=DocItemLabel.TEXT, text="차트 뒤 문단")

    tables = add_chart_tables(document)
    ocr = FixedOCR([])
    summary = add_picture_text(document, cast(PDFOCR, ocr))

    order = [item.self_ref for item, _ in document.iterate_items()]
    assert tables == ["#/tables/0"]
    assert order.index("#/tables/0") == order.index(chart.self_ref) + 1
    assert [cell.text for cell in document.tables[0].data.table_cells] == [
        "연도",
        "매출",
        "2025",
        "120",
    ]
    assert ocr.calls == []
    assert summary.skipped == 0
