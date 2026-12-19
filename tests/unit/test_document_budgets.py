"""
문서당 OCR 픽셀·표 칸 상한이 쪽수를 따르고, 상한 오류가 실제 코드로 전달되는지 확인한다.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from domain.common.ooxml import InvalidDocument
from domain.common.system_settings import PDF_MAX_PAGES
from tests.fixtures.pdf import make_pdf
from worker.parse_pdf import MAX_OCR_PAGE_PIXELS, MAX_OCR_PIXELS, ocr_pixel_budget

A4_PIXELS_AT_300DPI = 2480 * 3508


def test_pixel_budget_covers_full_scans_and_never_shrinks() -> None:
    """
    짧은 문서는 기존 상한을 유지하고, 허용하는 최대 쪽수의 A4 전체 스캔도 상한 안에 든다.

    :return: 없음.
    """

    assert ocr_pixel_budget(1) == ocr_pixel_budget(3) == MAX_OCR_PIXELS
    assert ocr_pixel_budget(50) == 50 * MAX_OCR_PAGE_PIXELS

    for pages in (1, 10, 32, 58, PDF_MAX_PAGES.maximum):
        assert ocr_pixel_budget(pages) > pages * A4_PIXELS_AT_300DPI


def test_table_budgets_follow_page_count() -> None:
    """
    표 칸 OCR 횟수와 결과의 표 칸 수도 기존 값보다 작아지지 않고 쪽수에 따라 늘어난다.

    :return: 없음.
    """

    pytest.importorskip("cv2", reason="structure-checks image required")
    from worker.ruled_table_model import MAX_CELL_CALLS, cell_call_budget
    from worker.structure import MAX_TABLE_CELLS, table_cell_budget

    assert cell_call_budget(1) == MAX_CELL_CALLS
    assert cell_call_budget(50) == 25_000
    assert table_cell_budget(1) == MAX_TABLE_CELLS
    assert table_cell_budget(50) == 25_000


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("PDF_OCR_RESOURCE_LIMIT", "PDF_OCR_RESOURCE_LIMIT"),
        ("STRUCTURE_CELL_OCR_LIMIT", "STRUCTURE_CELL_OCR_LIMIT"),
        ("pipeline terminated early", "DOCUMENT_STRUCTURE_INCOMPLETE"),
    ],
)
def test_limit_errors_keep_their_code(tmp_path: Path, message: str, expected: str) -> None:
    """
    Docling이 쪽 오류로 모은 상한 코드는 그대로, 모르는 오류는 구조 분석 실패로 알린다.

    :param tmp_path: 합성 PDF를 쓸 임시 디렉터리.
    :param message: 가짜 변환기가 돌려줄 쪽 오류 문구.
    :param expected: 호출자가 받아야 할 오류 코드.
    :return: 없음.
    """

    pytest.importorskip("cv2", reason="structure-checks image required")
    from docling.datamodel.base_models import ConversionStatus

    from worker.structure import PreparedStructure, convert_structure_pdf

    result = SimpleNamespace(
        status=ConversionStatus.PARTIAL_SUCCESS, errors=[SimpleNamespace(error_message=message)]
    )
    converter = SimpleNamespace(convert=lambda source, raises_on_error: result)
    source = tmp_path / "source.pdf"
    source.write_bytes(make_pdf())

    with pytest.raises(InvalidDocument, match=f"^{expected}$"):
        convert_structure_pdf(
            source, PreparedStructure(converter=cast(Any, converter), evidence=tmp_path)
        )
