"""
문서의 수평·수직 표선으로 닫힌 셀을 찾아 행열과 병합 범위를 계산한다.

네 변이 확인되는 표만 반환하며 표선 없는 표는 모델 기반 구조 인식에 남긴다.
"""

import math
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np
import numpy.typing as npt
from PIL import ImageOps
from PIL.Image import Image, Resampling

BORDER_SEARCH_RADIUS = 32
MAX_GRID_CELL_CANDIDATES = 2000
MIN_GRID_CELL_COUNT = 4
# 300dpi에서 이보다 짧은 세로 성분은 글자 획일 수 있어 가로선에 닿는지 확인한다(약 29pt 글자까지).
MAX_LETTER_STROKE_HEIGHT = 120
# 세로 성분이 이어진 잉크의 끝에서 가로선을 찾는 범위(표선 두께).
LINE_CONTACT_PIXELS = 8
# 세로 성분 바로 옆에 잉크가 붙은 행이 이만큼 있으면 ㅏ·ㅓ 같은 글자의 획으로 본다.
MIN_ATTACHED_ROWS = 2
# 표선의 양 끝 높이가 이만큼 넘게 다르면 한 줄의 칸들이 다른 행이 된다(aligned_cuts 허용 범위).
MAX_LINE_DRIFT = 6
# 바로 세우는 최대 기울기. 이보다 크면 긴 선을 찾는 단계부터 맞지 않아 기존 경로에 남긴다.
MAX_SKEW_DEGREES = 3.0
# 기울기를 잴 가로선의 최소 개수와, 같은 기울기로 보는 차이.
MIN_SKEW_LINES = 3
# 가로선이 격자 옆으로 이만큼(300dpi에서 약 5mm) 더 이어지면 바깥 세로선이 없는 열이 있다고 본다.
OPEN_COLUMN_WIDTH = 60
# 격자 바깥 세로선의 두께와 이중선을 건너뛰는 폭.
OUTER_LINE_GAP = 12
# 바깥 열이 있다고 볼 최소 가로선 수. 한 줄은 제목 밑줄 같은 다른 선일 수 있다.
MIN_OPEN_LINES = 2
SKEW_TOLERANCE_DEGREES = 0.15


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


def remove_letter_strokes(
    gray: npt.NDArray[np.uint8],
    horizontal: npt.NDArray[np.uint8],
    vertical: npt.NDArray[np.uint8],
) -> npt.NDArray[np.uint8]:
    """
    위아래 가로선까지 이어지지 않거나 옆에 다른 획이 붙은 짧은 세로 성분을 세로선 마스크에서 지운다.

    행이 낮은 표에서는 "서"·"역" 같은 글자의 세로획이 행 높이와 비슷하다. 그대로 두면 뒤의
    선 보강에서 가로선과 이어져 한 칸이 여러 칸으로 나뉜다. 스캔의 번진 자국을 이어진 것으로 보지
    않도록, 가로선의 실제 밝기와 흰색의 중간보다 어두운 픽셀만 잉크로 본다.

    :param gray: 쪽의 회색조 밝기.
    :param horizontal: 긴 가로 성분만 남긴 같은 크기의 마스크.
    :param vertical: 긴 세로 성분만 남긴 같은 크기의 마스크. 바꾸지 않는다.
    :return: 글자 획을 지운 새 세로선 마스크.
    """

    lines = horizontal > 0
    if not lines.any():
        return vertical

    # 가로선 마스크는 선보다 1픽셀 두꺼우므로 어두운 쪽 4분의 1 지점을 선의 밝기로 본다.
    line_level = float(np.percentile(gray[lines], 25))
    # 글자 획과 선 사이는 2픽셀만 벌어질 때도 있어, 한 픽셀 끊긴 선만 이어진 것으로 본다.
    ink = cv2.morphologyEx(
        (gray < (line_level + 255) / 2).astype(np.uint8),
        cv2.MORPH_CLOSE,
        np.ones((2, 1), dtype=np.uint8),
    )
    count, labels, stats, _ = cv2.connectedComponentsWithStats(vertical)
    keep = np.ones(count, dtype=bool)
    keep[0] = False

    for index in range(1, count):
        left, top, width, height = (int(value) for value in stats[index][:4])
        if height > MAX_LETTER_STROKE_HEIGHT:
            continue

        inside = slice(top + LINE_CONTACT_PIXELS, top + height - LINE_CONTACT_PIXELS)
        sides = ink[inside, max(0, left - 2) : left].any(axis=1) | ink[
            inside, left + width : left + width + 2
        ].any(axis=1)
        keep[index] = int(sides.sum()) < MIN_ATTACHED_ROWS and any(
            joins_both_lines(ink[:, column] > 0, lines[:, column], top + height // 2)
            for column in range(left, left + width)
        )

    result: npt.NDArray[np.uint8] = np.where(keep[labels], 255, 0).astype(np.uint8)
    return result


def joins_both_lines(ink: npt.NDArray[np.bool_], lines: npt.NDArray[np.bool_], middle: int) -> bool:
    """
    한 픽셀 열에서 가운데를 지나는 끊기지 않은 잉크가 위아래 가로선까지 닿는지 본다.

    :param ink: 열의 잉크 여부.
    :param lines: 열의 가로선 여부.
    :param middle: 세로 성분의 가운데 행.
    :return: 이어진 잉크의 양 끝이 모두 가로선 위이면 True.
    """

    if not ink[middle]:
        return False

    first = last = middle
    while first > 0 and ink[first - 1]:
        first -= 1

    while last + 1 < len(ink) and ink[last + 1]:
        last += 1

    return bool(
        lines[first : first + LINE_CONTACT_PIXELS].any()
        and lines[max(0, last + 1 - LINE_CONTACT_PIXELS) : last + 1].any()
    )


def line_masks(image: Image) -> tuple[npt.NDArray[np.uint8], npt.NDArray[np.uint8]]:
    """
    쪽 이미지에서 긴 가로 성분과 긴 세로 성분만 남긴다.

    :param image: 픽셀 상한을 검증한 RGB 페이지 이미지.
    :return: (가로선 마스크, 세로선 마스크). 글자의 긴 세로획이 섞여 있을 수 있다.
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

    return horizontal.astype(np.uint8), vertical.astype(np.uint8)


def table_skew(image: Image) -> float:
    """
    긴 가로선들이 같은 방향으로 기울었으면 그 각도를 잰다.

    :param image: 픽셀 상한을 검증한 RGB 페이지 이미지.
    :return: 바로 세우는 데 필요한 반시계 방향 각도. 행을 가르지 않을 만큼 작거나, 선이 적거나,
        선마다 기울기가 다르거나, 상한을 넘으면 0.
    """

    horizontal, _ = line_masks(image)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(horizontal)
    angles = []
    widest = 0

    for index in range(1, count):
        left, top, width, height = (int(value) for value in stats[index][:4])
        if width < image.width // 10:
            continue

        ys, xs = np.nonzero(labels[top : top + height, left : left + width] == index)
        slope = float(np.polyfit(xs, ys, 1)[0])
        angles.append(math.degrees(math.atan(slope)))
        widest = max(widest, width)

    if len(angles) < MIN_SKEW_LINES:
        return 0.0

    angle = float(np.median(angles))
    agreeing = sum(abs(value - angle) <= SKEW_TOLERANCE_DEGREES for value in angles)
    drift = abs(math.tan(math.radians(angle))) * widest
    if agreeing < len(angles) * 0.7 or drift <= MAX_LINE_DRIFT or abs(angle) > MAX_SKEW_DEGREES:
        return 0.0

    return angle


def straighten(image: Image, angle: float) -> Image:
    """
    쪽 크기를 유지하고 이미지를 바로 세운다.

    :param image: 기울어진 쪽 이미지. 닫지 않는다.
    :param angle: table_skew가 잰 각도.
    :return: 빈 모서리를 흰색으로 채운 새 이미지. 호출자가 닫는다.
    """

    return image.rotate(angle, resample=Resampling.BICUBIC, fillcolor="white")


def original_box(
    box: tuple[int, int, int, int], size: tuple[int, int], angle: float
) -> tuple[float, float, float, float]:
    """
    바로 세운 이미지의 사각형이 원래 이미지에서 차지하는 범위를 구한다.

    :param box: 바로 세운 이미지의 왼쪽·위·오른쪽·아래 픽셀.
    :param size: 이미지 너비와 높이.
    :param angle: 바로 세울 때 쓴 각도. 0이면 좌표가 그대로다.
    :return: 원래 이미지에서 네 꼭짓점을 감싸는 사각형. 이미지 밖으로 나가지 않는다.
    """

    if angle == 0:
        return box

    center_x, center_y = size[0] / 2, size[1] / 2
    cosine, sine = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    left, top, right, bottom = box
    corners = [
        (
            center_x + (x - center_x) * cosine - (y - center_y) * sine,
            center_y + (x - center_x) * sine + (y - center_y) * cosine,
        )
        for x, y in ((left, top), (right, top), (right, bottom), (left, bottom))
    ]

    return (
        max(0.0, min(x for x, _ in corners)),
        max(0.0, min(y for _, y in corners)),
        min(float(size[0]), max(x for x, _ in corners)),
        min(float(size[1]), max(y for _, y in corners)),
    )


def has_open_column(
    horizontal: npt.NDArray[np.uint8], box: tuple[int, int, int, int], ys: list[int]
) -> bool:
    """
    바깥 세로선이 없어 격자에 들어가지 못한 왼쪽·오른쪽 열이 있는지 본다.

    통계표처럼 좌우가 열린 표는 닫힌 칸만 모으면 첫 열과 끝 열이 통째로 빠진다.

    :param horizontal: 긴 가로 성분만 남긴 마스크.
    :param box: 닫힌 칸들이 차지하는 범위.
    :param ys: 격자의 행 경계.
    :return: 같은 쪽으로 가로선 둘 이상이 열 하나만큼 더 이어지면 True.
    """

    left, _, right, _ = box
    sides = [
        (left - OUTER_LINE_GAP - OPEN_COLUMN_WIDTH, left - OUTER_LINE_GAP),
        (right + OUTER_LINE_GAP, right + OUTER_LINE_GAP + OPEN_COLUMN_WIDTH),
    ]

    for start, end in sides:
        if start < 0 or end > horizontal.shape[1]:
            continue

        extended = 0
        for y in ys:
            strip = horizontal[max(0, y - LINE_CONTACT_PIXELS) : y + LINE_CONTACT_PIXELS, start:end]
            extended += bool((strip.max(axis=0) > 0).mean() >= 0.9)

        if extended >= MIN_OPEN_LINES:
            return True

    return False


def detect_ruled_grids(image: Image) -> list[RuledGrid]:
    """
    긴 표선의 연결 성분에서 네 변이 닫힌 셀을 검출하고 불완전한 격자는 제외한다.

    셀 면적 합이 표 영역의 65% 미만이거나, 2행/2열이 되지 않거나, 좌우에 바깥 세로선이 없는 열이
    있으면 구조를 만들지 않는다.

    :param image: 픽셀 상한을 검증한 RGB 페이지 이미지.
    :return: 행열/병합 셀 범위를 포함하는 닫힌 표 목록.
    """

    horizontal, vertical = line_masks(image)
    with ImageOps.grayscale(image) as gray:
        vertical = remove_letter_strokes(np.asarray(gray), horizontal, vertical)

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

        if has_open_column(horizontal, box, ys):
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
