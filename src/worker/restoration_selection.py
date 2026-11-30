"""
복원 후보와 같은 위치의 기존 선택 줄이 문자·공백을 정확히 재현하는지 검사한다.
"""

from dataclasses import dataclass

from docling_core.types.doc.base import BoundingBox
from docling_core.types.doc.items.text import TextItem
from pydantic import BaseModel

from domain.common.line_matching import line_region
from domain.common.recognition import RecognitionLine

MAX_RESTORATION_LINES = 128
MAX_RESTORATION_TEXT = 2000
MAX_RESTORATION_COMPARISONS = 2_000_000
MAX_OBSERVATION_HEIGHT_RATIO = 4.0


class RestorationDuplicate(BaseModel):
    """
    생략한 원래 관찰의 위치와 실제 기존 선택 줄 ID를 원문 중복 없이 보존한다.
    """

    page_no: int
    raw_index: int
    selected_line_ids: list[str]
    text_joiner: str


@dataclass
class RestorationResult:
    """
    새 복원 항목과 정확한 중복 근거·비교 상한 도달 여부를 구분한다.
    """

    items: list[TextItem]
    duplicates: list[RestorationDuplicate]
    comparison_limit_reached: bool = False


def represented_by_lines(
    text: str, box: BoundingBox, lines: list[RecognitionLine]
) -> tuple[list[RecognitionLine], str] | None:
    """
    원래 관찰 안의 모든 선택 줄이 같은 수평 줄에서 문구를 정확히 재현하는지 확인한다.

    문자와 공백을 정규화하지 않는다. 여러 행·서로 겹친 줄·상한 초과는 거절한다.
    선택 줄은 호출자가 같은 페이지로 제한하며 입력 문구/좌표/목록을 수정하지 않는다.

    :param text: 복원하려는 원래 관찰 문구.
    :param box: 같은 관찰의 좌상단 영역.
    :param lines: 해당 페이지에서 이미 연결된 실제 선택 줄.
    :return: 정확히 대응하는 기존 줄과 구분자. 근거가 부족하면 None.
    """

    from worker.ruled_table_model import box_coverage

    if not text or len(text) > MAX_RESTORATION_TEXT:
        return None

    related = []
    for line in lines:
        region = line_region(line)
        bounds = BoundingBox(
            l=region.left,
            t=region.top,
            r=region.right,
            b=region.bottom,
            coord_origin=box.coord_origin,
        )
        if box_coverage(bounds, box) >= 0.8:
            related.append((line, region))

    if not related or len(related) > MAX_RESTORATION_LINES:
        return None

    largest_height = max(region.bottom - region.top for _, region in related)
    if box.b - box.t > largest_height * MAX_OBSERVATION_HEIGHT_RATIO:
        return None

    related.sort(key=lambda value: value[1].left)
    for (_, previous), (_, current) in zip(related, related[1:], strict=False):
        overlap = min(previous.bottom, current.bottom) - max(previous.top, current.top)
        min_height = min(previous.bottom - previous.top, current.bottom - current.top)
        min_width = min(previous.right - previous.left, current.right - current.left)
        if (
            min_height <= 0
            or overlap < min_height * 0.8
            or previous.right - current.left > min_width * 0.2
        ):
            return None

    matched = [line for line, _ in related]
    for joiner in (" ", "", "\n"):
        if joiner.join(line.text for line in matched) == text:
            return matched, joiner

    return None
