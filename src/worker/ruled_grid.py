"""
문서의 수평·수직 표선으로 닫힌 셀을 찾아 행열과 병합 범위를 계산한다.

네 변이 확인되는 표만 반환하며 표선 없는 표는 모델 기반 구조 인식에 남긴다.
"""

from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np
import numpy.typing as npt
from PIL import ImageOps
from PIL.Image import Image

BORDER_SEARCH_RADIUS = 32
MAX_GRID_CELL_CANDIDATES = 2000
MIN_GRID_CELL_COUNT = 4


@dataclass(frozen=True)
class GridCell:
    """
    표선 안쪽 픽셀 사각형과 표 전체 격자의 행열 범위를 보존한다.
    """

    box: tuple[int, int, int, int]
    row: int
    column: int
    row_span: int
    column_span: int


@dataclass(frozen=True)
class RuledGrid:
    """
    서로 연결된 실제 표선으로 확인한 셀 집합을 표현한다.
    """

    box: tuple[int, int, int, int]
    rows: int
    columns: int
    cells: tuple[GridCell, ...]
    nested_candidates_removed: int = 0
    assignment: Literal["border_centers", "contour_edges"] = "border_centers"


def remove_nested_cell_boxes(
    boxes: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """
    같은 표선 연결 그룹에서 큰 셀 안에 완전히 포함된 닫힌 윤곽을 제외한다.

    한쪽 경계를 공유하는 안쪽 기호도 포함한다. 글자 구멍·닫힌 기호가 셀로
    중복 배정되지 않게 한다. 큰 셀의 이미지 영역은
    유지하므로 내부 문구를 OCR 입력에서 잘라내지 않는다. 독립된 안쪽 표는
    다른 연결 그룹에서 검출하므로 이 함수에 함께 전달하지 않는다.

    :param boxes: 같은 연결 그룹에서 네 변을 확인한 셀 후보.
    :return: 원래 순서와 실제 crop을 유지한 바깥 셀 후보.
    """

    result = []
    for left, top, right, bottom in boxes:
        nested = any(
            outer_left <= left
            and outer_top <= top
            and right <= outer_right
            and bottom <= outer_bottom
            and (outer_left, outer_top, outer_right, outer_bottom) != (left, top, right, bottom)
            for outer_left, outer_top, outer_right, outer_bottom in boxes
        )
        if not nested:
            result.append((left, top, right, bottom))

    return result


def aligned_cuts(values: list[int]) -> list[int]:
    """
    선 두께 때문에 6픽셀 이내로 달라진 경계 좌표를 한 격자선으로 모은다.

    :param values: 셀 좌우 또는 상하 경계 좌표.
    :return: 오름차순으로 정렬한 대표 격자선 좌표.
    """

    groups: list[list[int]] = []
    for value in sorted(values):
        if not groups or value - groups[-1][0] > 6:
            groups.append([value])
        else:
            groups[-1].append(value)

    return [round(sum(group) / len(group)) for group in groups]


def border_line_center(mask: npt.NDArray[np.uint8], boundary: int, start: int, stop: int) -> int:
    """
    셀 변의 70% 이상을 덮는 가장 가까운 표선 띠의 중심을 찾는다.

    선의 양쪽 가장자리가 별도 행열이 되지 않게 32픽셀 안에서만 찾는다.
    수직선은 전치한 마스크를 전달하며 선을 확인하지 못하면 기존 경계를 유지한다.

    :param mask: 찾을 경계 방향이 첫 번째 축인 수평 또는 전치 수직선 마스크.
    :param boundary: 셀 내부 윤곽에서 측정한 경계 픽셀.
    :param start: 경계 변의 검사 시작 좌표.
    :param stop: 경계 변의 검사 끝 좌표.
    :return: 확인한 선 띠의 중심 또는 입력 경계.
    """

    lower = max(0, boundary - BORDER_SEARCH_RADIUS)
    upper = min(mask.shape[0], boundary + BORDER_SEARCH_RADIUS + 1)
    part = mask[lower:upper, start:stop]

    if not part.size:
        return boundary

    occupied = (part > 0).mean(axis=1) >= 0.7
    positions = np.flatnonzero(occupied)

    if not positions.size:
        return boundary

    nearest = int(positions[np.argmin(abs(positions + lower - boundary))])
    first = last = nearest

    while first > 0 and occupied[first - 1]:
        first -= 1

    while last + 1 < len(occupied) and occupied[last + 1]:
        last += 1

    return lower + round((first + last) / 2)


def assign_grid_cells(
    boxes: list[tuple[int, int, int, int]],
    boundaries: list[tuple[int, int, int, int]],
) -> tuple[int, int, tuple[GridCell, ...]] | None:
    """
    표선 중심으로 논리 행열을 배정하고 셀 붕괴·겹침이 생기면 해당 후보를 거부한다.

    물리적 셀 crop은 원래 윤곽을 유지한다. 선 중심은 행열/병합 범위에만 사용한다.

    :param boxes: 원래 셀 내부 윤곽의 픽셀 사각형.
    :param boundaries: 각 셀의 논리 경계 좌표. boxes와 같은 순서.
    :return: 행 수·열 수·셀 목록. 잘못된 범위 또는 겹침이면 None.
    """

    xs = aligned_cuts([value for box in boundaries for value in (box[0], box[2])])
    ys = aligned_cuts([value for box in boundaries for value in (box[1], box[3])])

    if len(xs) < 3 or len(ys) < 3:
        return None

    cells: list[GridCell] = []
    paired = sorted(zip(boxes, boundaries, strict=True), key=lambda pair: (pair[0][1], pair[0][0]))

    for (left, top, right, bottom), (x0, y0, x1, y1) in paired:
        column = min(range(len(xs)), key=lambda i: abs(xs[i] - x0))
        end_column = min(range(len(xs)), key=lambda i: abs(xs[i] - x1))
        row = min(range(len(ys)), key=lambda i: abs(ys[i] - y0))
        end_row = min(range(len(ys)), key=lambda i: abs(ys[i] - y1))
        if end_column <= column or end_row <= row:
            return None

        for previous in cells:
            rows_overlap = row < previous.row + previous.row_span and previous.row < end_row
            columns_overlap = (
                column < previous.column + previous.column_span and previous.column < end_column
            )
            if rows_overlap and columns_overlap:
                return None

        cells.append(
            GridCell(
                box=(left + 4, top + 4, right - 4, bottom - 4),
                row=row,
                column=column,
                row_span=end_row - row,
                column_span=end_column - column,
            )
        )

    return len(ys) - 1, len(xs) - 1, tuple(cells)


def detect_ruled_grids(image: Image) -> list[RuledGrid]:
    """
    긴 표선의 연결 성분에서 네 변이 닫힌 셀을 검출하고 불완전한 격자는 제외한다.

    셀 면적 합이 표 영역의 65% 미만이거나 2행/2열이 되지 않으면 구조를 만들지 않는다.

    :param image: 픽셀 상한을 검증한 RGB 페이지 이미지.
    :return: 행열/병합 셀 범위를 포함하는 닫힌 표 목록.
    """

    with ImageOps.grayscale(image) as gray:
        ink = np.asarray(gray) < 230

    binary = ink.astype(np.uint8) * 255
    # 스캔에서 약간 기울거나 한 픽셀 끊긴 선이 opening 전에 사라지지 않게 보강한다.
    binary = cv2.dilate(binary, np.ones((3, 3), dtype=np.uint8))
    horizontal = cv2.morphologyEx(
        binary,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, image.width // 40), 1)),
    )
    vertical = cv2.morphologyEx(
        binary,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(30, image.height // 100))),
    )
    mask = cv2.dilate(horizontal | vertical, np.ones((3, 3), dtype=np.uint8))
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)

    if hierarchy is None:
        return []

    grouped: dict[int, list[tuple[int, int, int, int]]] = {}
    for index, contour in enumerate(contours):
        parent = int(hierarchy[0][index][3])
        if parent < 0:
            continue

        x, y, width, height = cv2.boundingRect(contour)
        if width < 16 or height < 16 or width * height < 256:
            continue

        top = horizontal[max(0, y - 4) : y + 4, x : x + width]
        bottom = horizontal[y + height - 4 : y + height + 4, x : x + width]
        left = vertical[y : y + height, max(0, x - 4) : x + 4]
        right = vertical[y : y + height, x + width - 4 : x + width + 4]
        if any(part.size == 0 for part in (top, bottom, left, right)):
            continue

        coverage = (
            (top.max(axis=0) > 0).mean(),
            (bottom.max(axis=0) > 0).mean(),
            (left.max(axis=1) > 0).mean(),
            (right.max(axis=1) > 0).mean(),
        )
        if min(coverage) < 0.7:
            continue

        grouped.setdefault(parent, []).append((x, y, x + width, y + height))

    grids: list[RuledGrid] = []
    for candidates in grouped.values():
        if not MIN_GRID_CELL_COUNT <= len(candidates) <= MAX_GRID_CELL_CANDIDATES:
            continue

        boxes = remove_nested_cell_boxes(candidates)
        if len(boxes) < MIN_GRID_CELL_COUNT:
            continue

        xs = aligned_cuts([value for box in boxes for value in (box[0], box[2])])
        ys = aligned_cuts([value for box in boxes for value in (box[1], box[3])])
        if len(xs) < 3 or len(ys) < 3:
            continue

        box = (min(xs), min(ys), max(xs), max(ys))
        area = (box[2] - box[0]) * (box[3] - box[1])
        if sum((right - left) * (bottom - top) for left, top, right, bottom in boxes) < area * 0.65:
            continue

        boundaries = [
            (
                border_line_center(vertical.T, left, top + 4, bottom - 4),
                border_line_center(horizontal, top, left + 4, right - 4),
                border_line_center(vertical.T, right, top + 4, bottom - 4),
                border_line_center(horizontal, bottom, left + 4, right - 4),
            )
            for left, top, right, bottom in boxes
        ]
        assignment = assign_grid_cells(boxes, boundaries)
        assignment_source: Literal["border_centers", "contour_edges"] = "border_centers"
        if assignment is None:
            # 원래 윤곽도 겹침을 거부한다. 두 배정이 모두 실패하면 TableFormer 경로에 남긴다.
            assignment = assign_grid_cells(boxes, boxes)
            assignment_source = "contour_edges"

        if assignment is not None:
            rows, columns, cells = assignment
            grids.append(
                RuledGrid(
                    box,
                    rows,
                    columns,
                    cells,
                    nested_candidates_removed=len(candidates) - len(boxes),
                    assignment=assignment_source,
                )
            )

    return grids
