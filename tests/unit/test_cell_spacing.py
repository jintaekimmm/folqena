"""
글자/위치 합의가 있는 원래 단어 공백만 선택하고 두 후보의 실제 근거를 보존하는지 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin

from domain.common.recognition import RecognitionLine
from worker.cell_spacing import select_cell_spacing, space_boundaries


def sample() -> tuple[BoundingBox, RecognitionLine, RecognitionLine]:
    """
    점수가 더 높지만 단어 공백이 빠진 셀 후보와 같은 위치의 페이지 후보를 생성한다.

    :return: 셀 영역·셀 줄·페이지 줄.
    """

    box = BoundingBox(l=0, t=0, r=100, b=100, coord_origin=CoordOrigin.TOPLEFT)
    crop = RecognitionLine(
        id="crop:0",
        page_no=1,
        text="계약기간2026년",
        confidence=0.999,
        polygon=[(10.0, 10.0), (80.0, 10.0), (80.0, 20.0), (10.0, 20.0)],
        source="cell_ocr",
        geometry_source="ink_projection",
        selection_reason="cell_input",
    )
    raw = crop.model_copy(
        update={
            "id": "raw:0",
            "text": "계약 기간 2026년",
            "confidence": 0.94,
            "source": "page_ocr",
            "geometry_source": "ocr_detector",
            "selection_reason": "page_result",
        }
    )

    return box, crop, raw


def test_glyph_and_location_consensus_can_restore_spaces_despite_crop_score() -> None:
    """
    높은 셀 점수만 고르지 않고 원래 공백/다각형/점수를 선택하며 입력과 거절한 문구를 보존한다.

    :return: 없음.
    """

    box, crop, raw = sample()
    original_crop, original_raw = crop.model_dump(), raw.model_dump()
    chosen, matches = select_cell_spacing(box, [crop], [raw])
    assert chosen[0].text == raw.text
    assert chosen[0].confidence == raw.confidence
    assert chosen[0].polygon == raw.polygon
    assert chosen[0].source == "page_ocr"
    assert chosen[0].related_raw_ids == [raw.id]
    assert chosen[0].original_text == crop.text
    assert chosen[0].original_confidence == crop.confidence
    assert [(m.crop_line_index, m.raw_id) for m in matches] == [(0, raw.id)]
    assert crop.model_dump() == original_crop
    assert raw.model_dump() == original_raw


def test_text_source_does_not_move_existing_cell_geometry() -> None:
    """
    페이지 감지 여백이 더 커도 글자/점수만 선택하고 기존 셀 글자 다각형을 유지한다.

    :return: 없음.
    """

    box, crop, raw = sample()
    raw.polygon = [(9.0, 9.0), (81.0, 9.0), (81.0, 21.0), (9.0, 21.0)]
    chosen, matches = select_cell_spacing(box, [crop], [raw])
    assert matches
    assert chosen[0].text == raw.text
    assert chosen[0].polygon == crop.polygon
    assert chosen[0].geometry_source == "ink_projection"
    assert chosen[0].source == "page_ocr"


@pytest.mark.parametrize(
    "failure",
    [
        "glyph",
        "removed_boundary",
        "moved_boundary",
        "low_score",
        "foreign_page",
        "outside",
        "cross_cell",
        "ambiguous",
        "prior_crop_change",
        "prior_raw_change",
        "legacy_geometry",
    ],
)
def test_unproven_spacing_keeps_cell_result(failure: str) -> None:
    """
    문자 차이·기존 경계 제거·위치/원래 관찰 모호성은 기존 셀 결과를 유지한다.

    :param failure: 선택을 거절할 조건.
    :return: 없음.
    """

    box, crop, raw = sample()
    candidates = [raw]

    if failure == "glyph":
        raw.text = "계약 기간 2027년"
    elif failure == "removed_boundary":
        crop.text = "계약 기간 2026년"
        raw.text = "계약기간2026년"
    elif failure == "moved_boundary":
        crop.text = "계약기 간2026년"
    elif failure == "low_score":
        raw.confidence = 0.89
    elif failure == "foreign_page":
        raw.page_no = 2
    elif failure == "outside":
        raw.polygon = [(10.0, 50.0), (80.0, 50.0), (80.0, 60.0), (10.0, 60.0)]
    elif failure == "cross_cell":
        box.r = 40
    elif failure == "ambiguous":
        candidates.append(raw.model_copy(update={"id": "raw:other", "text": "다른 문구"}))
    elif failure == "prior_crop_change":
        crop.original_text = "이전 후보"
    elif failure == "prior_raw_change":
        raw.original_text = "이전 후보"
    else:
        raw.geometry_source = "legacy_bbox"

    chosen, matches = select_cell_spacing(box, [crop], candidates)
    assert chosen == [crop]
    assert matches == []


@pytest.mark.parametrize("text", [" 앞", "뒤 ", "두  칸", "줄\n바꿈", "탭\t문자"])
def test_spacing_boundary_parser_rejects_layout_whitespace(text: str) -> None:
    """
    문단/들여쓰기/연속 공백을 단어 공백 복원으로 바꾸지 않는다.

    :param text: 단일 단어 경계로 취급하지 않을 문구.
    :return: 없음.
    """

    assert space_boundaries(text) is None


def test_one_raw_line_cannot_replace_two_crop_lines() -> None:
    """
    같은 원래 줄을 요구하는 셀 후보 둘 중 먼저 처리한 하나를 임의로 고르지 않는다.

    :return: 없음.
    """

    box, crop, raw = sample()
    other = crop.model_copy(update={"id": "crop:other"})
    chosen, matches = select_cell_spacing(box, [crop, other], [raw])
    assert chosen == [crop, other] and matches == []


def test_selected_page_line_keeps_its_exact_raw_reference() -> None:
    """
    실제 페이지 후보를 기록 줄로 전달해도 비교 영역의 다른 줄 전체를 출처로 붙이지 않는다.

    :return: 없음.
    """

    from worker.recognition_result import selected_item_lines

    box, crop, raw = sample()
    other = raw.model_copy(
        update={
            "id": "raw:other",
            "text": "다른 줄",
            "polygon": [(10.0, 50.0), (80.0, 50.0), (80.0, 60.0), (10.0, 60.0)],
        }
    )
    chosen, _ = select_cell_spacing(box, [crop], [raw, other])
    selected = selected_item_lines(
        "#/tables/0/data/table_cells/0", raw.text, 1, box, [raw, other], chosen
    )
    assert len(selected) == 1 and selected[0].related_raw_ids == [raw.id]
