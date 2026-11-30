"""
문구를 변경하지 않고 실제 위아래 위치로 구분할 수 있는 논리 행 충돌만 수정하는지 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.items.table.table_data import TableCell

from worker.table_rows import MAX_REPAIR_CELLS, overlapping_pairs, repair_overlapping_rows


def cell(row: int, column: int, top: float, bottom: float) -> TableCell:
    """
    공개 가능한 합성 문구와 좌표가 있는 단일 셀을 생성한다.

    :param row: 논리 행 번호.
    :param column: 논리 열 번호.
    :param top: 위쪽 좌표.
    :param bottom: 아래쪽 좌표.
    :return: 검사용 새 셀.
    """

    return TableCell(
        text="합성 문구",
        bbox=BoundingBox(l=10, t=top, r=30, b=bottom, coord_origin=CoordOrigin.TOPLEFT),
        start_row_offset_idx=row,
        end_row_offset_idx=row + 1,
        start_col_offset_idx=column,
        end_col_offset_idx=column + 1,
    )


@pytest.mark.parametrize("bottom_left", [False, True])
def test_split_preserves_text_coordinates_spans_and_input(bottom_left: bool) -> None:
    """
    위아래 충돌을 나누면서 경계를 가로지르는 셀·기존 병합·원본을 보존한다.

    :param bottom_left: 좌하단 원점으로 변환해 동일한 동작을 검사할지 여부.
    :return: 없음.
    """

    cells = [cell(0, 0, 10, 20), cell(0, 0, 21, 30), cell(0, 1, 10, 30)]
    cells.append(cell(1, 0, 40, 50))
    cells.append(cell(0, 2, 10, 50).model_copy(update={"end_row_offset_idx": 2, "row_span": 2}))

    if bottom_left:
        for item in cells:
            assert item.bbox is not None
            item.bbox = item.bbox.to_bottom_left_origin(page_height=100)

    original = [item.model_dump() for item in cells]

    updated, repairs = repair_overlapping_rows(cells, 100)

    assert len(repairs) == 1
    assert repairs[0].cut_y == 20.5
    assert not overlapping_pairs(updated)
    assert [(item.start_row_offset_idx, item.end_row_offset_idx) for item in updated] == [
        (0, 1),
        (1, 2),
        (0, 2),
        (2, 3),
        (0, 3),
    ]

    for before, after in zip(cells, updated, strict=True):
        assert before.text == after.text
        assert before.bbox == after.bbox
        assert before.start_col_offset_idx == after.start_col_offset_idx
        assert before.end_col_offset_idx == after.end_col_offset_idx
        assert after.row_span == after.end_row_offset_idx - after.start_row_offset_idx

    assert [item.model_dump() for item in cells] == original


@pytest.mark.parametrize("failure", ["touching", "overlap", "missing", "merged", "other_conflict"])
def test_ambiguous_conflicts_are_not_guessed(failure: str) -> None:
    """
    위치가 불확실하거나 새 충돌을 만드는 행 분리는 적용하지 않는다.

    :param failure: 분리 거절 조건.
    :return: 없음.
    """

    cells = [cell(0, 0, 10, 20), cell(0, 0, 21, 30)]
    if failure == "touching":
        cells[1] = cell(0, 0, 20, 30)
    elif failure == "overlap":
        cells[1] = cell(0, 0, 15, 30)
    elif failure == "missing":
        cells[1].bbox = None
    elif failure == "merged":
        cells[1].end_row_offset_idx = 2
        cells[1].row_span = 2
    else:
        cells.append(cell(0, 1, 10, 20))
        cells.append(
            cell(1, 1, 10, 30).model_copy(update={"start_row_offset_idx": 0, "row_span": 2})
        )

    updated, repairs = repair_overlapping_rows(cells, 100)

    if failure == "other_conflict":
        assert len(repairs) == 1
        assert overlapping_pairs(updated) == {(2, 3)}
    else:
        assert updated == cells
        assert repairs == []


def test_cell_limit_skips_quadratic_comparison() -> None:
    """
    상한을 넘는 표는 이차 비교 전에 원본 그대로 반환한다.

    :return: 없음.
    """

    cells = [cell(0, 0, 10, 20)] * (MAX_REPAIR_CELLS + 1)
    updated, repairs = repair_overlapping_rows(cells, 100)
    assert updated is cells
    assert repairs == []
