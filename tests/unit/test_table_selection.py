"""
부분 표의 고유 문구·실제 줄·전체 셀의 원래 근거가 빠질 때 중복 선택을 거절하는지 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.items.table.table_data import TableCell

from domain.common.recognition import RecognitionLine
from worker.table_selection import CellEvidence, LineMatch, match_partial_table


def box(left: float, top: float, right: float, bottom: float) -> BoundingBox:
    """
    합성 표의 좌상단 원점 사각형을 생성한다.

    :param left: 왼쪽 좌표.
    :param top: 위쪽 좌표.
    :param right: 오른쪽 좌표.
    :param bottom: 아래쪽 좌표.
    :return: 새 사각형.
    """

    return BoundingBox(l=left, t=top, r=right, b=bottom, coord_origin=CoordOrigin.TOPLEFT)


def sample() -> tuple[
    BoundingBox, BoundingBox, list[CellEvidence], list[TableCell], list[RecognitionLine]
]:
    """
    같은 실제 위치의 문구 두 개를 포함한 부분 격자와 전체 표를 생성한다.

    :return: 부분 영역·전체 영역·셀 근거·전체 셀·원래 줄.
    """

    records = []
    cells = []
    raw = []

    for index, text in enumerate(("합성 항목", "123")):
        bounds = box(index * 50, 45, index * 50 + 40, 55)
        line = RecognitionLine(
            id=f"raw:{index}",
            page_no=1,
            text=text,
            polygon=[
                (bounds.l, bounds.t),
                (bounds.r, bounds.t),
                (bounds.r, bounds.b),
                (bounds.l, bounds.b),
            ],
            source="native_text",
            geometry_source="native_text",
            selection_reason="native_text",
        )
        cells.append(
            TableCell(
                text=text,
                bbox=bounds,
                start_row_offset_idx=1,
                end_row_offset_idx=2,
                start_col_offset_idx=index,
                end_col_offset_idx=index + 1,
            )
        )
        records.append(
            CellEvidence(
                cell=index,
                text=text,
                bbox=bounds,
                confidence=None,
                original_text=None,
                original_confidence=None,
                ink_detected=False,
                source="native_text",
                lines=[line.model_copy(deep=True)],
            )
        )
        raw.append(line)

    return box(0, 40, 100, 100), box(0, 0, 100, 100), records, cells, raw


@pytest.mark.parametrize("bottom_left", [False, True])
def test_same_content_and_location_preserve_every_input(bottom_left: bool) -> None:
    """
    대응 목록만 만들고 원문·줄 다각형·점수·표 구조는 변경하지 않는다.

    :param bottom_left: 표 bbox를 좌하단 원점으로 비교할지 여부.
    :return: 없음.
    """

    partial, complete, records, cells, raw = sample()
    if bottom_left:
        partial = partial.to_bottom_left_origin(page_height=100)
        complete = complete.to_bottom_left_origin(page_height=100)
        for cell in cells:
            assert cell.bbox is not None
            cell.bbox = cell.bbox.to_bottom_left_origin(page_height=100)

    before = (
        [record.model_dump() for record in records],
        [cell.model_dump() for cell in cells],
        [line.model_dump() for line in raw],
    )

    result = match_partial_table(partial, complete, records, cells, raw, 100)

    assert result == [LineMatch(0, 0, 0), LineMatch(1, 0, 1)]
    assert before == (
        [record.model_dump() for record in records],
        [cell.model_dump() for cell in cells],
        [line.model_dump() for line in raw],
    )


@pytest.mark.parametrize(
    "missing",
    ["unique_text", "line", "original", "wrong_location", "foreign_page", "ambiguous", "empty_ink"],
)
def test_missing_or_ambiguous_content_keeps_partial(missing: str) -> None:
    """
    근거 누락·위치 모호성·잉크가 남은 빈 셀은 부분 표 제외를 막는다.

    :param missing: 보존 검증이 실패해야 하는 조건.
    :return: 없음.
    """

    partial, complete, records, cells, raw = sample()
    if missing == "unique_text":
        records[0].text = "고유 문구"
        records[0].lines[0].text = "고유 문구"
    elif missing == "line":
        records[0].lines.clear()
    elif missing == "original":
        raw[0].text = "다른 원래 문구"
    elif missing == "wrong_location":
        records[0].lines[0].polygon = [(0.0, 80.0), (40.0, 80.0), (40.0, 90.0), (0.0, 90.0)]
    elif missing == "foreign_page":
        raw[0].page_no = 2
    elif missing == "ambiguous":
        cells.append(cells[0].model_copy(deep=True))
    else:
        records[0].text = ""
        records[0].lines.clear()
        records[0].ink_detected = True

    assert match_partial_table(partial, complete, records, cells, raw, 100) is None


def test_independent_small_nested_grid_is_retained() -> None:
    """
    문구가 반복되더라도 작은 내부 격자를 넓은 본문 중복으로 판단하지 않는다.

    :return: 없음.
    """

    _, complete, records, cells, raw = sample()
    assert match_partial_table(box(0, 40, 40, 100), complete, records, cells, raw, 100) is None


def test_candidate_spacing_is_not_rewritten() -> None:
    """
    공백만 다른 후보도 원래 문구/좌표를 유지하며 전체 셀은 원래 관찰로 검증한다.

    :return: 없음.
    """

    partial, complete, records, cells, raw = sample()
    records[1].text = "1 23"
    records[1].lines[0].text = "1 23"
    assert match_partial_table(partial, complete, records, cells, raw, 100) is not None
    assert records[1].text == "1 23" and cells[1].text == "123"
