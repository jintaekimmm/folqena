"""
같은 논리 행에 겹쳐 배정된 셀을 실제 텍스트 좌표로 구분할 때만 행을 분리한다.
"""

from dataclasses import dataclass

from docling_core.types.doc.items.table.table_data import TableCell

MAX_REPAIR_CELLS = 2000
MAX_ROW_SPLITS = 8
MIN_VERTICAL_GAP = 0.25


@dataclass(frozen=True)
class RowSplit:
    """
    원문을 수정하지 않고 나눈 행과 좌상단 기준 분리 위치를 기록한다.
    """

    row: int
    cut_y: float
    upper_cell: int
    lower_cell: int


def overlapping_pairs(cells: list[TableCell]) -> set[tuple[int, int]]:
    """
    양쪽 행열 구간이 모두 교차하는 셀 쌍을 원래 인덱스로 반환한다.

    :param cells: 비교할 표 셀 목록.
    :return: 논리 범위가 겹치는 셀 인덱스 쌍.
    """

    pairs = set()
    for index, left in enumerate(cells):
        for other in range(index + 1, len(cells)):
            right = cells[other]
            if max(left.start_row_offset_idx, right.start_row_offset_idx) < min(
                left.end_row_offset_idx, right.end_row_offset_idx
            ) and max(left.start_col_offset_idx, right.start_col_offset_idx) < min(
                left.end_col_offset_idx, right.end_col_offset_idx
            ):
                pairs.add((index, other))

    return pairs


def split_row(
    cells: list[TableCell], row: int, cut_y: float, page_height: float
) -> list[TableCell]:
    """
    지정 행을 나누고 뒤쪽 행과 기존 병합 범위를 이동한 복사본을 만든다.

    경계를 가로지르는 글자나 좌표 없는 셀은 두 행에 걸친 상태로 보존한다.

    :param cells: 변경하지 않을 원래 셀 목록.
    :param row: 분리할 논리 행.
    :param cut_y: 좌상단 원점의 분리 위치.
    :param page_height: 좌표 원점 변환에 사용할 페이지 높이.
    :return: 문구·좌표·열 범위를 보존한 셀 복사본.
    """

    result = []
    for cell in cells:
        start = cell.start_row_offset_idx
        end = cell.end_row_offset_idx
        if start > row:
            start += 1
            end += 1
        elif end > row:
            end += 1
            if start == row and cell.end_row_offset_idx == row + 1 and cell.bbox:
                box = cell.bbox.to_top_left_origin(page_height=page_height)
                if box.b <= cut_y:
                    end -= 1
                elif box.t >= cut_y:
                    start += 1

        result.append(
            cell.model_copy(
                update={
                    "start_row_offset_idx": start,
                    "end_row_offset_idx": end,
                    "row_span": end - start,
                }
            )
        )

    return result


def repair_overlapping_rows(
    cells: list[TableCell], page_height: float
) -> tuple[list[TableCell], list[RowSplit]]:
    """
    단일 행 셀의 실제 좌표가 위아래로 떨어져 있고 겹침이 감소할 때만 행을 나눈다.

    새로운 겹침을 만들거나 병합 셀의 경계를 추측해야 하는 수정은 적용하지 않는다.
    셀 수와 반복 상한을 넘으면 남은 겹침을 그대로 반환한다.

    :param cells: 기본 표 모델이 출력한 셀 목록.
    :param page_height: 좌표 원점 변환에 사용할 페이지 높이.
    :return: 원문과 좌표를 보존한 셀 목록 및 적용한 분리 기록.
    """

    if len(cells) > MAX_REPAIR_CELLS:
        return cells, []

    result = cells
    repairs: list[RowSplit] = []

    for _ in range(MAX_ROW_SPLITS):
        conflicts = overlapping_pairs(result)
        for first, second in sorted(conflicts):
            left, right = result[first], result[second]
            if (
                left.start_row_offset_idx != right.start_row_offset_idx
                or left.end_row_offset_idx != left.start_row_offset_idx + 1
                or right.end_row_offset_idx != right.start_row_offset_idx + 1
                or left.bbox is None
                or right.bbox is None
            ):
                continue

            boxes = [
                left.bbox.to_top_left_origin(page_height=page_height),
                right.bbox.to_top_left_origin(page_height=page_height),
            ]
            upper, lower = (first, second) if boxes[0].t <= boxes[1].t else (second, first)
            upper_box, lower_box = sorted(boxes, key=lambda box: box.t)
            if lower_box.t - upper_box.b < MIN_VERTICAL_GAP:
                continue

            cut_y = (upper_box.b + lower_box.t) / 2
            row = left.start_row_offset_idx
            candidate = split_row(result, row, cut_y, page_height)
            remaining = overlapping_pairs(candidate)
            if remaining < conflicts and (first, second) not in remaining:
                result = candidate
                repairs.append(RowSplit(row, cut_y, upper, lower))
                break
        else:
            break

    return result, repairs
