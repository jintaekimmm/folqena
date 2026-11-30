"""
부분 격자의 모든 줄이 같은 위치의 전체 표와 원래 관찰에 포함될 때 중복 여부를 판정한다.
"""

from dataclasses import dataclass
from typing import Literal

from docling_core.types.doc.base import BoundingBox
from docling_core.types.doc.items.table.table_data import TableCell
from pydantic import BaseModel, ConfigDict

from domain.common.recognition import RecognitionLine
from worker.cell_recognition import CropCandidate

MIN_PARTIAL_COVERAGE = 0.98
MIN_BODY_AREA_RATIO = 0.5
MAX_BODY_AREA_RATIO = 0.8
MIN_BODY_WIDTH_RATIO = 0.8
MIN_LINE_COVERAGE = 0.5
MIN_SOURCE_COVERAGE = 0.8
MAX_SELECTION_CELLS = 2000
MAX_SELECTION_LINES = 10000


class CellEvidence(BaseModel):
    """
    셀 인식 때 기록한 문구·실제 줄·선택 전 점수를 내부 선택 경계에서 검증한다.
    """

    model_config = ConfigDict(extra="forbid")
    cell: int
    confidence: float | None
    original_text: str | None
    original_confidence: float | None
    text: str
    bbox: BoundingBox
    ink_detected: bool
    source: Literal["native_text", "cell_ocr", "page_ocr"]
    lines: list[RecognitionLine]
    crop_candidate: CropCandidate | None = None


@dataclass(frozen=True)
class LineMatch:
    """
    보존할 부분 격자의 줄과 전체 표의 원래 셀 인덱스를 연결한다.
    """

    source_cell: int
    source_line: int
    target_cell: int


def coverage(inner: BoundingBox, outer: BoundingBox) -> float:
    """
    좌상단 원점의 안쪽 사각형 중 바깥 영역에 포함된 면적 비율을 계산한다.

    :param inner: 포함 여부를 검사할 영역.
    :param outer: 비교할 영역.
    :return: 면적이 양수일 때 포함 비율. 퇴화 영역은 0.
    """

    area = (inner.r - inner.l) * (inner.b - inner.t)
    if area <= 0:
        return 0.0

    overlap = max(0.0, min(inner.r, outer.r) - max(inner.l, outer.l)) * max(
        0.0, min(inner.b, outer.b) - max(inner.t, outer.t)
    )

    return overlap / area


def line_box(line: RecognitionLine) -> BoundingBox:
    """
    실제 줄 다각형의 외접 사각형을 위치 비교용으로 계산한다.

    :param line: 원래 좌표를 보존한 줄. 다각형 자체는 수정하지 않는다.
    :return: 좌상단 원점의 외접 사각형.
    """

    from docling_core.types.doc.base import CoordOrigin

    xs = [point[0] for point in line.polygon]
    ys = [point[1] for point in line.polygon]

    return BoundingBox(l=min(xs), t=min(ys), r=max(xs), b=max(ys), coord_origin=CoordOrigin.TOPLEFT)


def exact_join(lines: list[RecognitionLine], text: str) -> bool:
    """
    기록된 줄을 허용된 구분자로 합쳐 최종 문구를 정확히 재현할 수 있는지 검사한다.

    :param lines: 원래 순서의 실제 줄.
    :param text: 변경하지 않을 최종 문구.
    :return: 비어 있지 않은 줄 목록이 문구를 정확히 재현하면 True.
    """

    return bool(lines) and any(
        joiner.join(line.text for line in lines) == text for joiner in ("\n", " ", "")
    )


def match_partial_table(
    partial_box: BoundingBox,
    complete_box: BoundingBox,
    evidence: list[CellEvidence],
    complete_cells: list[TableCell],
    raw_lines: list[RecognitionLine],
    page_height: float,
) -> list[LineMatch] | None:
    """
    넓은 부분 본문 격자의 모든 줄이 전체 표 셀과 원래 관찰에 보존되는지 검사한다.

    공백만 정규화해 포함 문구를 찾되 최종 셀 문구는 원래 줄로 정확히 재현해야 한다.
    빈 잉크 셀·다른 문구·위치 모호성·누락된 줄은 중복 판정을 거절한다.

    :param partial_box: 부분 격자의 좌상단 영역.
    :param complete_box: 기본 모델의 전체 표 좌상단 영역.
    :param evidence: 부분 격자의 모든 셀과 실제 줄 근거.
    :param complete_cells: 수정하지 않을 전체 표의 셀 목록.
    :param raw_lines: 같은 페이지의 원래 OCR/내장 텍스트 관찰.
    :param page_height: 셀 bbox 원점 변환에 사용할 높이.
    :return: 모든 줄의 대응 목록. 근거가 부족하거나 상한 초과면 None.
    """

    if (
        not evidence
        or len(evidence) > MAX_SELECTION_CELLS
        or len(complete_cells) > MAX_SELECTION_CELLS
        or len(raw_lines) > MAX_SELECTION_LINES
        or sum(len(cell.lines) for cell in evidence) > MAX_SELECTION_LINES
    ):
        return None

    partial = partial_box.to_top_left_origin(page_height=page_height)
    complete = complete_box.to_top_left_origin(page_height=page_height)
    ratio = coverage(complete, partial)

    if (
        coverage(partial, complete) < MIN_PARTIAL_COVERAGE
        or not MIN_BODY_AREA_RATIO <= ratio < MAX_BODY_AREA_RATIO
        or partial.r - partial.l < (complete.r - complete.l) * MIN_BODY_WIDTH_RATIO
    ):
        return None

    located = [
        (index, cell, cell.bbox.to_top_left_origin(page_height=page_height))
        for index, cell in enumerate(complete_cells)
        if cell.bbox is not None and cell.text.strip()
    ]
    matches: list[LineMatch] = []
    verified: set[int] = set()
    raw_bounds = [(line, line_box(line)) for line in raw_lines]

    for cell in evidence:
        if not cell.text.strip():
            if cell.ink_detected or cell.lines:
                return None

            continue

        if not exact_join(cell.lines, cell.text):
            return None

        for line_index, line in enumerate(cell.lines):
            compact = "".join(line.text.split())
            bounds = line_box(line)
            candidates = [
                (index, target, box)
                for index, target, box in located
                if compact in "".join(target.text.split())
                and coverage(bounds, box) >= MIN_LINE_COVERAGE
            ]
            if len(candidates) != 1:
                return None

            index, target, box = candidates[0]
            if index not in verified:
                original = [
                    raw
                    for raw, raw_box in raw_bounds
                    if raw.page_no == line.page_no and coverage(raw_box, box) >= MIN_SOURCE_COVERAGE
                ]
                if not exact_join(original, target.text):
                    return None

                verified.add(index)

            matches.append(LineMatch(cell.cell, line_index, index))

    return matches or None
