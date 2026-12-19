"""
셀 내부의 여러 줄 위치를 원본 좌표로 옮기고 다른 문구의 좌표를 빌려 쓰지 않는지 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from PIL import Image, ImageDraw

from domain.common.ocr import OCRLine


def test_cell_recognition_returns_distinct_line_positions(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    한 셀의 두 줄을 서로 다른 글자 영역으로 반환하고 원본 셀 크기를 보존한다.

    :param monkeypatch: 실제 모델 호출 대신 검증된 합성 결과를 전달한다.
    :return: 없음.
    """

    pytest.importorskip("cv2", reason="structure-checks image required")
    from worker.ocr import PDFOCR
    from worker.recognition_result import cell_result_lines
    from worker.ruled_table_model import MAX_CELL_CALLS, RuledTableModel

    answers = iter(("FIRST", "SECOND"))

    def recognize(image: Image.Image) -> OCRLine:
        """
        인식 입력의 크기를 사용한 합성 단일 줄을 반환한다.

        :param image: 호출자가 만든 실제 줄 crop.
        :return: 고정된 문구와 모델 점수.
        """

        return OCRLine(
            text=next(answers),
            confidence=0.99,
            polygon=[
                (0.0, 0.0),
                (float(image.width), 0.0),
                (float(image.width), float(image.height)),
                (0.0, float(image.height)),
            ],
        )

    model = object.__new__(RuledTableModel)
    model.ocr = PDFOCR()
    model.calls = model.compact_calls = 0
    model.call_budget = MAX_CELL_CALLS
    monkeypatch.setattr(model.ocr, "recognize_crop", recognize)

    with Image.new("RGB", (200, 140), "white") as image:
        draw = ImageDraw.Draw(image)
        draw.rectangle((40, 20, 100, 40), fill="black")
        draw.rectangle((60, 90, 120, 110), fill="black")
        result = model.read_cell(image)
        box = BoundingBox(l=100, t=200, r=200, b=270, coord_origin=CoordOrigin.TOPLEFT)
        lines = cell_result_lines(result, box, image.size, 1, 0, 0)

    assert result.text == "FIRST\nSECOND"
    assert model.calls == 2
    assert len(lines) == 2
    assert lines[0]["polygon"] != lines[1]["polygon"]
    assert lines[0]["polygon"] == [[118.5, 208.5], [152.0, 208.5], [152.0, 222.0], [118.5, 222.0]]
    assert all(line["geometry_source"] == "ink_projection" for line in lines)


def test_different_final_text_does_not_borrow_raw_location() -> None:
    """
    최종 문구가 원래 OCR과 다르면 큰 셀 경계를 줄 좌표로 만들어 반환하지 않는다.

    :return: 없음.
    """

    from tests.fixtures.recognition import recognition_fixture
    from worker.recognition_result import selected_item_lines

    _, result = recognition_fixture()
    box = BoundingBox(l=0, t=0, r=600, b=800, coord_origin=CoordOrigin.TOPLEFT)
    assert selected_item_lines("#/texts/0", "DIFFERENT", 1, box, result.raw_lines, None) == []
