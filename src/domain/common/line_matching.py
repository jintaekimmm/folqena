"""
API 검토와 worker 연결에서 같은 실제 줄 구간·영역 포함 정책을 사용한다.
"""

from dataclasses import dataclass
from typing import Literal

from docling_core.types.doc.base import BoundingBox

from domain.common.recognition import RecognitionLine

MAX_RAW_WINDOW_LINES = 128
MIN_LOCATION_OVERLAP = 0.8


@dataclass(frozen=True)
class LineRegion:
    """
    줄 다각형을 바꾸지 않고 중복 비교에만 사용할 페이지와 외접 영역을 보존한다.
    """

    page_no: int
    left: float
    top: float
    right: float
    bottom: float


def line_region(line: RecognitionLine) -> LineRegion:
    """
    실제 다각형의 외접 영역을 중복 검사에만 사용한다.

    :param line: 원래/선택 줄. 출력 다각형은 수정하지 않는다.
    :return: 같은 페이지의 축 정렬 비교 영역.
    """

    xs = [point[0] for point in line.polygon]
    ys = [point[1] for point in line.polygon]

    return LineRegion(line.page_no, min(xs), min(ys), max(xs), max(ys))


def regions_overlap(first: LineRegion, second: LineRegion) -> bool:
    """
    같은 페이지에서 작은 영역의 80% 이상이 겹치는 줄을 중복 후보로 판정한다.

    큰 줄이 작은 낱글자 박스를 감싸는 경우도 포함한다. 모호한 회전 영역은 보수적으로 남긴다.

    :param first: 첫 줄의 비교 영역.
    :param second: 다른 줄의 비교 영역.
    :return: 실제 영역이 대부분 겹치거나 포함될 때 True.
    """

    if first.page_no != second.page_no:
        return False

    area = min(
        (first.right - first.left) * (first.bottom - first.top),
        (second.right - second.left) * (second.bottom - second.top),
    )
    intersection = max(0.0, min(first.right, second.right) - max(first.left, second.left)) * max(
        0.0, min(first.bottom, second.bottom) - max(first.top, second.top)
    )

    return area > 0 and intersection / area >= MIN_LOCATION_OVERLAP


def find_raw_window(
    lines: list[RecognitionLine], text: str
) -> tuple[Literal["unique", "no_match", "ambiguous", "limit"], list[RecognitionLine], str]:
    """
    정확한 연속 구간의 유일함·불일치·복수 일치·상한을 구분한다.

    문자·공백·순서를 수정하지 않으며 상한을 넘거나 여러 위치가 일치하면 연결하지 않는다.

    :param lines: 같은 페이지/영역에 포함된 원래 순서의 줄.
    :param text: 변경하지 않을 최종 문구.
    :return: 판정과 실제 줄/구분자. 유일하지 않으면 줄 목록을 비워 임의 후보를 고르지 않는다.
    """

    if len(lines) > MAX_RAW_WINDOW_LINES:
        return "limit", [], ""

    if not lines:
        return "no_match", [], ""

    matched: tuple[int, int, str] | None = None
    for start in range(len(lines)):
        for joiner in ("\n", " ", ""):
            candidate = ""
            for end in range(start, len(lines)):
                candidate += (joiner if end > start else "") + lines[end].text
                if candidate == text:
                    if matched is not None and matched[:2] != (start, end + 1):
                        return "ambiguous", [], ""

                    if matched is None:
                        matched = (start, end + 1, joiner)

                if not text.startswith(candidate):
                    break

    if matched is None:
        return "no_match", [], ""

    start, end, joiner = matched

    return "unique", lines[start:end], joiner


def unique_raw_window(
    lines: list[RecognitionLine], text: str
) -> tuple[list[RecognitionLine], str] | None:
    """
    유일한 정확한 연속 관찰 구간만 기존 worker 반환 형식으로 제공한다.

    :param lines: 같은 페이지/영역의 원래 순서 관찰.
    :param text: 변경하지 않을 최종 문구.
    :return: 실제 줄과 구분자. 불일치·모호함·상한이면 None.
    """

    status, matched, joiner = find_raw_window(lines, text)
    return (matched, joiner) if status == "unique" else None


def related_raw_lines(
    raw: list[RecognitionLine], page_no: int, box: BoundingBox
) -> list[RecognitionLine]:
    """
    원래 줄의 80% 이상이 현재 항목에 포함되는 비교 후보를 원래 순서로 반환한다.

    :param raw: 원래 모델 관찰과 내장 텍스트.
    :param page_no: 현재 페이지 번호.
    :param box: 비교할 본문 또는 셀의 좌상단 영역.
    :return: 위치가 겹치는 원래 줄. 선택 문구를 대체하는 용도가 아니다.
    """

    result = []
    for line in raw:
        if line.page_no != page_no:
            continue

        xs = [x for x, _ in line.polygon]
        ys = [y for _, y in line.polygon]
        area = (max(xs) - min(xs)) * (max(ys) - min(ys))
        overlap = max(0.0, min(max(xs), box.r) - max(min(xs), box.l)) * max(
            0.0, min(max(ys), box.b) - max(min(ys), box.t)
        )
        if area > 0 and overlap / area >= 0.8:
            result.append(line)

    return result
