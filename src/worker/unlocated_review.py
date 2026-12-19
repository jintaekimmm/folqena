"""
미연결 문구의 원래 관찰과 현재 선택 영역 충돌을 제한된 비용으로 대조한다.
"""

from collections import Counter, defaultdict
from typing import Literal

from docling_core.types.doc.base import BoundingBox
from docling_core.types.doc.document import DoclingDocument
from pydantic import BaseModel, ConfigDict, Field

from domain.common.line_matching import (
    find_raw_window,
    line_region,
    regions_overlap,
    related_raw_lines,
)
from domain.common.recognition import RecognitionLine, RecognitionResult
from domain.common.system_settings import PDF_MAX_PAGES

MAX_REVIEW_ITEMS = 128
MAX_PAGE_LINES = 4096
MAX_REVIEW_TEXT_LENGTH = 2000
MAX_EVIDENCE_IDS = 64
MAX_REVIEW_COMPARISONS = 2_000_000
ReviewCause = Literal[
    "geometry_unavailable",
    "no_raw_observation",
    "raw_text_mismatch",
    "ambiguous_raw_match",
    "overlap_selected",
    "overlap_unlocated",
    "comparison_limit",
    "unresolved",
]


class UnlocatedReview(BaseModel):
    """
    원문 복사 없이 현재 대조 결과와 실제 근거 줄 참조를 제공한다.
    """

    model_config = ConfigDict(extra="forbid")
    item_ref: str = Field(min_length=1, max_length=200)
    page_no: int | None = Field(default=None, ge=1, le=PDF_MAX_PAGES.maximum, strict=True)
    cause: ReviewCause
    raw_ids: list[str] = Field(default_factory=list, max_length=MAX_EVIDENCE_IDS)
    candidate_raw_ids: list[str] = Field(default_factory=list, max_length=MAX_EVIDENCE_IDS)
    selected_ids: list[str] = Field(default_factory=list, max_length=MAX_EVIDENCE_IDS)
    other_item_refs: list[str] = Field(default_factory=list, max_length=MAX_EVIDENCE_IDS)
    raw_count: int = Field(default=0, ge=0, strict=True)
    selected_count: int = Field(default=0, ge=0, strict=True)
    truncated: bool = False


class UnlocatedReviewReport(BaseModel):
    """
    응답 전용 대조 정책·전체/생략 수·제한된 근거 항목을 기록한다.
    """

    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    policy: Literal["unlocated_evidence_v1"] = "unlocated_evidence_v1"
    total_items: int = Field(ge=0, strict=True)
    omitted_items: int = Field(ge=0, strict=True)
    items: list[UnlocatedReview] = Field(max_length=MAX_REVIEW_ITEMS)
    by_cause: dict[str, int]


def target_bounds(
    document: DoclingDocument, item_ref: str
) -> tuple[str, int | None, BoundingBox | None]:
    """
    유효한 문서 항목/셀의 본문과 단일 페이지 영역을 대조용으로 읽는다.

    :param document: 인식 참조 검증을 완료한 문서.
    :param item_ref: 실제 본문 또는 표 셀 참조.
    :return: 기존 문구·페이지·영역. 페이지/영역이 유일하지 않으면 None.
    """

    if "/data/table_cells/" in item_ref:
        owner, index = item_ref.split("/data/table_cells/")
        table = next(table for table in document.tables if table.self_ref == owner)
        cell = table.data.table_cells[int(index)]
        text, provenance, box = cell.text, table.prov, cell.bbox
    else:
        item = next(item for item in document.texts if item.self_ref == item_ref)
        text, provenance = item.text, item.prov
        box = provenance[0].bbox if len(provenance) == 1 else None

    if len(provenance) != 1 or box is None:
        return text, None, None

    page = provenance[0].page_no

    return text, page, box.to_top_left_origin(page_height=document.pages[page].size.height)


def build_unlocated_review(
    document: DoclingDocument, recognition: RecognitionResult
) -> UnlocatedReviewReport:
    """
    현재 근거로 미연결 원인을 구분하며 기존 선택 줄·문구·기록된 실패 상태를 수정하지 않는다.

    항목/페이지 줄/총대조 상한을 먼저 확인하고 근거 ID는 종류별 64개만 응답한다.
    producer 실패 원인의 확정이나 새 글자 좌표 생성은 하지 않는다.

    :param document: 현재 응답의 검증된 구조 문서.
    :param recognition: 같은 문서의 검증된 원래/선택 줄과 미연결 항목.
    :return: 원문 없는 응답 전용 현재 근거 대조 보고서.
    """

    if not recognition.unlocated:
        return UnlocatedReviewReport(total_items=0, omitted_items=0, items=[], by_cause={})

    raw_pages: dict[int, list[RecognitionLine]] = defaultdict(list)
    selected_pages: dict[int, list[RecognitionLine]] = defaultdict(list)

    for line in recognition.raw_lines:
        raw_pages[line.page_no].append(line)

    for line in recognition.selected_lines:
        selected_pages[line.page_no].append(line)

    reviews: list[UnlocatedReview] = []
    matches: dict[str, list[RecognitionLine]] = {}
    comparisons = 0

    for missing in recognition.unlocated[:MAX_REVIEW_ITEMS]:
        text, page, box = target_bounds(document, missing.item_ref)
        review = UnlocatedReview(item_ref=missing.item_ref, page_no=page, cause="unresolved")
        reviews.append(review)
        if missing.reason == "no_line_geometry" or page is None or box is None:
            review.cause = "geometry_unavailable"
            continue

        raw = raw_pages[page]
        if len(raw) > MAX_PAGE_LINES or len(selected_pages[page]) > MAX_PAGE_LINES:
            review.cause = "comparison_limit"
            continue

        comparisons += len(raw)
        if comparisons > MAX_REVIEW_COMPARISONS:
            review.cause = "comparison_limit"
            continue

        related = related_raw_lines(raw, page, box)
        review.raw_count = len(related)
        review.raw_ids = [line.id for line in related[:MAX_EVIDENCE_IDS]]
        review.truncated = len(related) > MAX_EVIDENCE_IDS
        if not related:
            review.cause = "no_raw_observation"
            continue

        comparisons += 3 * len(related) ** 2
        if len(text) > MAX_REVIEW_TEXT_LENGTH or comparisons > MAX_REVIEW_COMPARISONS:
            review.cause = "comparison_limit"
            continue

        status, window, _ = find_raw_window(related, text)
        if status == "limit":
            review.cause = "comparison_limit"
        elif status == "no_match":
            review.cause = "raw_text_mismatch"
        elif status == "ambiguous":
            review.cause = "ambiguous_raw_match"
        else:
            matches[missing.item_ref] = window
            review.candidate_raw_ids = [line.id for line in window[:MAX_EVIDENCE_IDS]]

    for review in reviews:
        matched_lines = matches.get(review.item_ref)
        if matched_lines is None or review.page_no is None:
            continue

        selected = selected_pages[review.page_no]
        others = [
            (ref, line)
            for ref, lines in matches.items()
            if ref != review.item_ref
            for line in lines
            if line.page_no == review.page_no
        ]
        comparisons += len(matched_lines) * (len(selected) + len(others))
        if comparisons > MAX_REVIEW_COMPARISONS:
            review.cause = "comparison_limit"
            continue

        regions = [line_region(line) for line in matched_lines]
        conflicts = [
            line.id
            for line in selected
            if any(regions_overlap(region, line_region(line)) for region in regions)
        ]
        competing = list(
            dict.fromkeys(
                ref
                for ref, line in others
                if any(regions_overlap(region, line_region(line)) for region in regions)
            )
        )
        review.selected_count = len(conflicts)
        review.selected_ids = conflicts[:MAX_EVIDENCE_IDS]
        review.other_item_refs = competing[:MAX_EVIDENCE_IDS]
        review.truncated |= len(conflicts) > MAX_EVIDENCE_IDS or len(competing) > MAX_EVIDENCE_IDS
        if conflicts:
            review.cause = "overlap_selected"
        elif competing:
            review.cause = "overlap_unlocated"

    return UnlocatedReviewReport(
        total_items=len(recognition.unlocated),
        omitted_items=max(0, len(recognition.unlocated) - len(reviews)),
        items=reviews,
        by_cause=dict(Counter(review.cause for review in reviews)),
    )
