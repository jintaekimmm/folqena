"""
마커가 분리된 PDF 목록 본문을 실제 문자 범위로 찾아 원문과 기존 줄을 보존하며 연결한다.
"""

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from typing import Literal

import pypdfium2 as pdfium
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.text import ListItem
from pydantic import BaseModel, ConfigDict, Field

from domain.common.recognition import RecognitionLine, RecognitionResult
from worker.recognition_result import (
    MAX_LOCATION_COMPARISONS,
    line_region,
    regions_overlap,
    related_raw_lines,
    unique_raw_window,
)

NATIVE_LIST_POLICY = "exact_pdf_list_lines_v2"
MAX_LIST_SEARCHES = 128
MAX_TEXT_MATCHES = 64
MAX_LIST_TEXT_LENGTH = 2000
NATIVE_BOX_TOLERANCE_PT = 1.0
MAX_LIST_LINES = 16
MAX_LINE_GAP_HEIGHT_RATIO = 2.0
BULLET_MARKERS = frozenset({"\u00b7", "\u2022"})


class NativeListLink(BaseModel):
    """
    목록 본문의 원래 관찰 ID와 PDFium 문자 범위·실제 선택 다각형을 보존한다.
    """

    model_config = ConfigDict(extra="forbid")
    item_ref: str
    page_no: int
    raw_id: str
    character_start: int
    character_count: int
    polygon: list[tuple[float, float]]
    line_index: int = Field(default=0, ge=0, lt=MAX_LIST_LINES)


@dataclass(frozen=True)
class NativeListTarget:
    """
    목록 본문을 정확히 조립하는 원래 관찰·줄 문구·구분자를 함께 보존한다.
    """

    item: ListItem
    raw_lines: list[RecognitionLine]
    body_lines: list[str]
    joiner: Literal[" ", "\n", ""]
    legacy: bool = False


def native_list_target(item: ListItem, related: list[RecognitionLine]) -> NativeListTarget | None:
    """
    한 줄 또는 유일한 연속 native 관찰이 원래 목록/본문과 정확히 같은지 확인한다.

    :param item: 마커/원문/본문을 보존한 목록 항목.
    :param related: 같은 페이지/영역의 원래 순서 관찰. OCR을 건너뛰지 않는다.
    :return: 문자/공백/순서를 보존한 줄 목표. 모호함/상한/불일치면 None.
    """

    exact = [line for line in related if line.source == "native_text" and line.text == item.orig]
    if len(exact) == 1:
        return NativeListTarget(item, exact, [item.text], "\n", legacy=True)

    if exact:
        return None

    prefix = item.orig[: -len(item.text)]
    match = unique_raw_window(related, item.orig)

    if (
        match is None
        and not item.enumerated
        and item.marker is not None
        and item.marker in BULLET_MARKERS
        and prefix.startswith(item.marker)
    ):
        alternate = next(marker for marker in BULLET_MARKERS if marker != item.marker)
        prefix = alternate + prefix[len(item.marker) :]
        match = unique_raw_window(related, prefix + item.text)

    if match is None:
        return None

    lines, joiner = match
    if not 1 <= len(lines) <= MAX_LIST_LINES or any(line.source != "native_text" for line in lines):
        return None

    if not lines[0].text.startswith(prefix):
        return None

    bodies = [lines[0].text[len(prefix) :], *[line.text for line in lines[1:]]]
    if any(not body.strip() for body in bodies) or joiner.join(bodies) != item.text:
        return None

    if joiner == "\n":
        return NativeListTarget(item, lines, bodies, "\n")

    if joiner == " ":
        return NativeListTarget(item, lines, bodies, " ")

    return NativeListTarget(item, lines, bodies, "")


def aligned_body_lines(lines: list[RecognitionLine]) -> bool:
    """
    실제 줄 영역이 한 단에서 위아래로 나열되고 서로 겹치지 않는지 확인한다.

    :param lines: 원래 관찰 순서대로 문자 좌표를 검증한 본문 줄.
    :return: 인접 왼쪽/수직 간격이 최대 높이 2배 이내이며 위아래로 분리됐으면 True.
    """

    regions = [line_region(line) for line in lines]
    for first, second in zip(regions, regions[1:], strict=False):
        height = max(first.bottom - first.top, second.bottom - second.top)
        if (
            second.top < first.bottom
            or second.top - first.bottom > height * MAX_LINE_GAP_HEIGHT_RATIO
            or abs(second.left - first.left) > height * MAX_LINE_GAP_HEIGHT_RATIO
        ):
            return False

    return True


def find_body_characters(
    textpage: pdfium.PdfTextPage,
    text: str,
    box: BoundingBox,
    height: float,
) -> tuple[int, int, list[tuple[float, float]]] | None:
    """
    본문과 정확히 같은 유일한 한 줄 문자 범위의 실제 PDF 사각형을 찾는다.

    검색은 대소문자와 공백을 바꾸지 않는다. PDF 검색기가 공백을 완화한 결과도 원문으로
    다시 대조한다. 줄바꿈·여러 글꼴 영역·같은 위치의 반복·검색 상한은 연결하지 않는다.

    :param textpage: 호출자가 페이지와 함께 닫을 PDF 텍스트 페이지.
    :param text: 목록 마커가 분리된 기존 본문.
    :param box: 같은 원래 줄의 좌상단 영역.
    :param height: 원본 페이지 높이.
    :return: 문자 시작/개수와 원래 좌표 다각형. 증명할 수 없으면 None.
    """

    found = []
    with closing(textpage.search(text, match_case=True)) as search:
        for index in range(MAX_TEXT_MATCHES + 1):
            match = search.get_next()
            if match is None:
                break

            if index == MAX_TEXT_MATCHES:
                return None

            start, count = match
            if textpage.get_text_range(start, count) != text:
                continue

            if textpage.count_rects(start, count) != 1:
                continue

            left, bottom, right, top = textpage.get_rect(0)
            upper, lower = height - top, height - bottom
            horizontal_inside = (
                box.l - NATIVE_BOX_TOLERANCE_PT <= left < right <= box.r + NATIVE_BOX_TOLERANCE_PT
            )
            vertical_inside = (
                box.t - NATIVE_BOX_TOLERANCE_PT <= upper
                and lower <= box.b + NATIVE_BOX_TOLERANCE_PT
                and upper < lower
            )
            if not horizontal_inside or not vertical_inside:
                continue

            polygon = [(left, upper), (right, upper), (right, lower), (left, lower)]
            found.append((start, count, polygon))

    return found[0] if len(found) == 1 else None


def find_target_lines(
    target: NativeListTarget, textpage: pdfium.PdfTextPage, size: Size
) -> list[tuple[RecognitionLine, NativeListLink]]:
    """
    모든 본문 줄의 실제 문자 범위를 검증하고 어느 줄이라도 실패하면 항목 전체를 거절한다.

    :param target: 원래 본문/관찰/구분자가 정확히 일치한 목록 목표.
    :param textpage: 호출자가 닫을 원본 PDF 텍스트 페이지.
    :param size: 검증한 원본 페이지 크기.
    :return: 줄별 선택 결과/문자 범위. 누락·다른 단·역순·영역 초과면 빈 목록.
    """

    result = []
    page_no = target.item.prov[0].page_no

    for index, (raw, text) in enumerate(zip(target.raw_lines, target.body_lines, strict=True)):
        xs, ys = zip(*raw.polygon, strict=True)
        box = BoundingBox(
            l=min(xs), t=min(ys), r=max(xs), b=max(ys), coord_origin=CoordOrigin.TOPLEFT
        )
        found = find_body_characters(textpage, text, box, size.height)
        if found is None:
            return []

        start, count, polygon = found
        if any(not (0 <= x <= size.width and 0 <= y <= size.height) for x, y in polygon):
            return []

        line = RecognitionLine(
            id=f"selected:{target.item.self_ref}:{index}",
            page_no=page_no,
            text=text,
            polygon=polygon,
            source="native_text",
            geometry_source="native_text",
            selection_reason="native_text",
            item_ref=target.item.self_ref,
            related_raw_ids=[raw.id],
            text_joiner=target.joiner,
        )
        link = NativeListLink(
            item_ref=target.item.self_ref,
            page_no=page_no,
            raw_id=raw.id,
            character_start=start,
            character_count=count,
            polygon=polygon,
            line_index=index,
        )
        result.append((line, link))

    return result if aligned_body_lines([line for line, _ in result]) else []


def link_native_list_bodies(
    content: bytes,
    document: DoclingDocument,
    recognition: RecognitionResult,
) -> tuple[RecognitionResult, list[NativeListLink]]:
    """
    원래 마커/본문이 검증된 내장 목록만 PDF 문자 좌표로 연결하고 중첩 후보를 거절한다.

    OCR 관찰·본문·기존 선택 줄을 수정하지 않는다. 회전/원점 이동 페이지와 다른 글자·
    모호한 관찰·다른 단·기존 또는 신규 줄과의 포함/중첩은 항목 전체를 위치 없음으로 남긴다.

    :param content: 현재 작업의 원본 PDF bytes.
    :param document: 마커와 본문을 분리한 기존 구조 문서.
    :param recognition: 원래 관찰과 기존 선택/위치 없음 결과.
    :return: 증명한 본문 줄만 추가한 결과와 PDF 문자 범위 기록. 입력은 수정하지 않는다.
    """

    missing = {item.item_ref for item in recognition.unlocated if item.reason == "raw_text_differs"}
    targets: dict[int, list[NativeListTarget]] = defaultdict(list)

    for item in document.texts:
        if (
            not isinstance(item, ListItem)
            or item.self_ref not in missing
            or len(item.prov) != 1
            or not item.marker
            or not 1 <= len(item.text) <= MAX_LIST_TEXT_LENGTH
            or not item.orig.endswith(item.text)
            or item.orig[: -len(item.text)].strip() != item.marker
        ):
            continue

        provenance = item.prov[0]
        box = provenance.bbox.to_top_left_origin(
            page_height=document.pages[provenance.page_no].size.height
        )
        target = native_list_target(
            item, related_raw_lines(recognition.raw_lines, provenance.page_no, box)
        )
        if target is not None:
            targets[provenance.page_no].append(target)

    searches = sum(len(target.raw_lines) for items in targets.values() for target in items)
    if searches > MAX_LIST_SEARCHES:
        targets = {
            page: [target for target in items if target.legacy] for page, items in targets.items()
        }
        searches = sum(len(target.raw_lines) for items in targets.values() for target in items)

    if not searches or searches > MAX_LIST_SEARCHES:
        return recognition, []

    legacy_groups: list[list[tuple[RecognitionLine, NativeListLink]]] = []
    additional_groups: list[list[tuple[RecognitionLine, NativeListLink]]] = []

    with pdfium.PdfDocument(content) as pdf:
        for page_no, items in sorted(targets.items()):
            with closing(pdf[page_no - 1]) as page:
                size = document.pages[page_no].size
                if (
                    page.get_rotation() != 0
                    or page.get_bbox() != (0.0, 0.0, page.get_width(), page.get_height())
                    or abs(page.get_width() - size.width) > 0.01
                    or abs(page.get_height() - size.height) > 0.01
                ):
                    continue

                with closing(page.get_textpage()) as textpage:
                    for target in items:
                        lines = find_target_lines(target, textpage, size)
                        if lines:
                            if target.legacy:
                                legacy_groups.append(lines)
                            else:
                                additional_groups.append(lines)

    legacy_count = sum(len(lines) for lines in legacy_groups)
    if legacy_count * (len(recognition.selected_lines) + legacy_count) > MAX_LOCATION_COMPARISONS:
        return recognition, []

    count = legacy_count + sum(len(lines) for lines in additional_groups)
    if count * (len(recognition.selected_lines) + count) > MAX_LOCATION_COMPARISONS:
        additional_groups = []

    selected = list(recognition.selected_lines)
    links: list[NativeListLink] = []

    # 기존 한 줄 연결을 먼저 보존하고 새 후보가 기존 줄을 밀어내지 않게 한다.
    for groups in (legacy_groups, additional_groups):
        occupied = [line_region(line) for line in selected]
        regions = [line_region(line) for lines in groups for line, _ in lines]
        for lines in groups:
            blocked = any(
                any(regions_overlap(line_region(line), existing) for existing in occupied)
                or sum(regions_overlap(line_region(line), other) for other in regions) != 1
                for line, _ in lines
            )
            if blocked:
                continue

            selected.extend(line for line, _ in lines)
            links.extend(link for _, link in lines)

    linked = {link.item_ref for link in links}
    result = recognition.model_copy(
        update={
            "selected_lines": selected,
            "unlocated": [item for item in recognition.unlocated if item.item_ref not in linked],
        }
    )

    return result, links
