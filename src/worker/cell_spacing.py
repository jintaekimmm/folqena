"""
같은 위치에서 글자가 일치하는 페이지 OCR로 셀 재인식이 잃은 단어 공백만 복원한다.
"""

from collections import Counter

from docling_core.types.doc.base import BoundingBox

from domain.common.recognition import RecognitionLine
from worker.cell_recognition import CellSpacingMatch
from worker.table_selection import coverage, line_box

CELL_TEXT_POLICY = "glyph_consensus_spacing_v1"
MIN_PAGE_CONFIDENCE = 0.9
MIN_LINE_ALIGNMENT = 0.8
MIN_CELL_CONTAINMENT = 0.98
MAX_PAGE_LINES = 2048
MAX_CELL_LINES = 128


def space_boundaries(text: str) -> tuple[str, set[int]] | None:
    """
    문자 순서를 유지하며 단일 ASCII 공백의 글자 경계 위치를 계산한다.

    :param text: 한 줄의 실제 인식 문구.
    :return: 공백 제외 문자와 단어 경계. 앞뒤/연속 공백·다른 공백 문자는 None.
    """

    if not text or text != text.strip() or "  " in text:
        return None

    if any(character.isspace() and character != " " for character in text):
        return None

    boundaries = set()
    glyphs: list[str] = []

    for character in text:
        if character == " ":
            boundaries.add(len(glyphs))
        else:
            glyphs.append(character)

    return "".join(glyphs), boundaries


def select_cell_spacing(
    box: BoundingBox,
    crop_lines: list[RecognitionLine],
    page_lines: list[RecognitionLine],
) -> tuple[list[RecognitionLine], list[CellSpacingMatch]]:
    """
    동일 줄의 글자 합의·고유 위치·단어 경계 포함을 확인한 경우에만 원래 공백을 선택한다.

    셀 재인식은 계속 실행한다. 페이지 줄로 셀 전체를 대체하거나 추가 관찰을 붙이지 않는다.
    기존 단어 경계는 제거하지 않으며 문자 차이·경계 교차·복수 관찰·이전 변경은 보존한다.

    :param box: 실제 물리 셀의 좌상단 영역.
    :param crop_lines: 변경 전 셀 재인식의 실제 줄.
    :param page_lines: 같은 페이지의 원래 OCR 줄.
    :return: 선택 줄과 사용한 원래 ID/변경 전 인덱스. 입력 객체는 수정하지 않는다.
    """

    if len(page_lines) > MAX_PAGE_LINES or len(crop_lines) > MAX_CELL_LINES:
        return crop_lines, []

    located = [
        (line, line_box(line))
        for line in page_lines
        if line.source == "page_ocr" and line.geometry_source == "ocr_detector"
    ]
    proposals: dict[int, RecognitionLine] = {}

    for index, crop in enumerate(crop_lines):
        if crop.source != "cell_ocr" or crop.original_text is not None:
            continue

        bounds = line_box(crop)
        candidates = [
            raw
            for raw, raw_box in located
            if raw.page_no == crop.page_no
            and coverage(raw_box, box) >= MIN_CELL_CONTAINMENT
            and coverage(raw_box, bounds) >= MIN_LINE_ALIGNMENT
            and coverage(bounds, raw_box) >= MIN_LINE_ALIGNMENT
        ]
        if len(candidates) != 1:
            continue

        raw = candidates[0]
        if (
            raw.confidence is None
            or raw.confidence < MIN_PAGE_CONFIDENCE
            or raw.original_text is not None
        ):
            continue

        before = space_boundaries(crop.text)
        original = space_boundaries(raw.text)
        if (
            before is None
            or original is None
            or before[0] != original[0]
            or not before[1] < original[1]
        ):
            continue

        proposals[index] = raw

    claims = Counter(raw.id for raw in proposals.values())
    selected = list(crop_lines)
    matches = []

    for index, raw in proposals.items():
        if claims[raw.id] != 1:
            continue

        crop = crop_lines[index]
        selected[index] = crop.model_copy(
            update={
                "text": raw.text,
                "confidence": raw.confidence,
                "source": "page_ocr",
                "selection_reason": "exact_raw_match",
                "related_raw_ids": [raw.id],
                "original_text": crop.text,
                "original_confidence": crop.confidence,
            }
        )
        matches.append(CellSpacingMatch(crop_line_index=index, raw_id=raw.id))

    return selected, matches
