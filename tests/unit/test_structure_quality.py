"""
검토 사유가 원본 좌표·본문 참조·페이지별 집계와 일관되게 연결되는지 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel

from worker.structure_quality import (
    build_structure_quality,
    has_overlapping_cell_ranges,
    has_unbalanced_brackets,
)


def test_merged_cell_ranges_allow_adjacency_and_detect_overlap() -> None:
    """
    병합 셀 옆의 셀은 허용하고 병합 범위 안에 들어온 다른 셀은 겹침으로 검출한다.

    :return: 없음.
    """

    merged = TableCell(
        text="병합",
        row_span=2,
        start_row_offset_idx=0,
        end_row_offset_idx=2,
        start_col_offset_idx=0,
        end_col_offset_idx=1,
    )
    adjacent = TableCell(
        text="옆 셀",
        start_row_offset_idx=1,
        end_row_offset_idx=2,
        start_col_offset_idx=1,
        end_col_offset_idx=2,
    )
    overlapping = adjacent.model_copy(update={"start_col_offset_idx": 0})
    assert not has_overlapping_cell_ranges([merged, adjacent])
    assert has_overlapping_cell_ranges([merged, overlapping])


def test_review_reasons_link_to_text_without_auto_approval() -> None:
    """
    낮은 점수·괄호 오류·미배정 사유를 같은 항목에 연결하고 중복 사유를 한 번만 센다.

    :return: 없음.
    """

    document = DoclingDocument(name="synthetic review")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    box = BoundingBox(l=20, t=780, r=200, b=730, coord_origin=CoordOrigin.BOTTOMLEFT)
    item = document.add_text(
        label=DocItemLabel.TEXT,
        text="항목 [ 설명 )",
        prov=ProvenanceItem(page_no=1, bbox=box, charspan=(0, 9)),
    )
    issue = {"code": "OCR_STRUCTURE_UNASSIGNED", "page_no": 1, "bbox": box.model_dump(mode="json")}
    quality = build_structure_quality(
        document,
        [{"ref": item.self_ref, "confidence": 0.78}],
        [dict(issue), dict(issue)],
        {1: 1},
    )
    assert quality["status"] == "needs_review"
    assert quality["summary"] == {
        "content_issues": 3,
        "affected_items": 1,
        "by_code": {
            "OCR_STRUCTURE_UNASSIGNED": 1,
            "OCR_LOW_CONFIDENCE": 1,
            "OCR_PUNCTUATION_UNBALANCED": 1,
        },
    }
    issues = quality["issues"]
    assert isinstance(issues, list)
    assert all(
        value.get("ref") == item.self_ref and value["category"] == "content" for value in issues
    )
    assert quality["pages"] == [{"page_no": 1, "content_issues": 3, "ocr_lines": 1}]
    assert item.text == "항목 [ 설명 )"


@pytest.mark.parametrize("duplicate_region", [False, True])
def test_structure_review_links_only_one_matching_table(duplicate_region: bool) -> None:
    """
    표 전체 경고는 셀 대신 해당 표에 연결하고 같은 영역의 표가 둘이면 추측하지 않는다.

    :param duplicate_region: 같은 실제 영역의 표를 하나 더 생성할지 여부.
    :return: 없음.
    """

    document = DoclingDocument(name="synthetic table review")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    bounds = BoundingBox(l=10, t=10, r=500, b=700, coord_origin=CoordOrigin.TOPLEFT)

    for _ in range(2 if duplicate_region else 1):
        document.add_table(
            data=TableData(
                num_rows=1,
                num_cols=1,
                table_cells=[
                    TableCell(
                        text="합성",
                        bbox=bounds,
                        start_row_offset_idx=0,
                        end_row_offset_idx=1,
                        start_col_offset_idx=0,
                        end_col_offset_idx=1,
                    )
                ],
            ),
            prov=ProvenanceItem(page_no=1, charspan=(0, 0), bbox=bounds),
        )

    original = document.model_dump()
    issue = {
        "code": "TABLE_STRUCTURE_UNRESOLVED",
        "page_no": 1,
        "bbox": bounds.to_bottom_left_origin(page_height=800).model_dump(mode="json"),
    }

    quality = build_structure_quality(document, [], [issue], {})

    issues = quality["issues"]
    assert isinstance(issues, list) and len(issues) == 1
    assert issues[0].get("ref") == (None if duplicate_region else document.tables[0].self_ref)
    assert quality["status"] == "needs_review"
    assert document.model_dump() == original


def test_empty_cell_ink_is_reviewed_without_claiming_ocr_text() -> None:
    """
    실제 공란은 검토 사유 없이 통과시키고, 잉크가 남은 빈 결과만 검토 필요로 판정한다.

    :return: 없음.
    """

    document = DoclingDocument(name="synthetic empty result")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    item = document.add_text(
        label=DocItemLabel.TEXT,
        text="",
        prov=ProvenanceItem(
            page_no=1,
            bbox=BoundingBox(l=10, t=10, r=200, b=60, coord_origin=CoordOrigin.TOPLEFT),
            charspan=(0, 0),
        ),
    )
    blank = build_structure_quality(
        document, [{"ref": item.self_ref, "ink_detected": False}], [], {}
    )
    assert blank["issues"] == []
    assert blank["status"] == "passed"
    quality = build_structure_quality(
        document, [{"ref": item.self_ref, "ink_detected": True}], [], {}
    )
    assert quality["status"] == "needs_review"
    assert quality["low_confidence_lines"] == 0
    assert item.text == ""


def test_clean_structure_result_passes_without_review() -> None:
    """
    검토 사유가 하나도 없는 구조 결과(내장 텍스트 PDF 등)는 검토 필요가 아니라 passed다.

    :return: 없음.
    """

    document = DoclingDocument(name="synthetic clean text")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    document.add_page(page_no=2, size=Size(width=600, height=800))
    item = document.add_text(
        label=DocItemLabel.TEXT,
        text="제1조 (목적)",
        prov=ProvenanceItem(
            page_no=1,
            bbox=BoundingBox(l=20, t=20, r=200, b=40, coord_origin=CoordOrigin.TOPLEFT),
            charspan=(0, 8),
        ),
    )

    quality = build_structure_quality(document, [{"ref": item.self_ref, "confidence": 1.0}], [], {})

    assert quality["status"] == "passed"
    assert quality["issues"] == []
    assert quality["summary"] == {"content_issues": 0, "affected_items": 0, "by_code": {}}
    assert quality["pages"] == [
        {"page_no": 1, "content_issues": 0, "ocr_lines": 0},
        {"page_no": 2, "content_issues": 0, "ocr_lines": 0},
    ]


def test_bracket_check_preserves_balanced_and_nested_punctuation() -> None:
    """
    서로 맞는 괄호는 허용하고 잘못된 종류·순서·닫힘 누락만 검토 대상으로 찾는다.

    :return: 없음.
    """

    assert not has_unbalanced_brackets("항목 (명칭 [추가])")
    assert not has_unbalanced_brackets("일반 문장")
    assert has_unbalanced_brackets("[명칭)")
    assert has_unbalanced_brackets("항목 (명칭")
    assert has_unbalanced_brackets("명칭)")


def test_table_without_cell_coordinates_is_explicitly_reviewed() -> None:
    """
    변환이 성공해도 표가 좌표 없는 빈 셀로 붕괴하면 표 참조에 복원 실패 사유를 연결한다.

    :return: 없음.
    """

    document = DoclingDocument(name="synthetic collapsed table")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    table = document.add_table(
        data=TableData(
            num_rows=1,
            num_cols=1,
            table_cells=[
                TableCell(
                    text="",
                    start_row_offset_idx=0,
                    end_row_offset_idx=1,
                    start_col_offset_idx=0,
                    end_col_offset_idx=1,
                )
            ],
        ),
        prov=ProvenanceItem(
            page_no=1,
            charspan=(0, 0),
            bbox=BoundingBox(l=10, t=10, r=500, b=700, coord_origin=CoordOrigin.TOPLEFT),
        ),
    )
    quality = build_structure_quality(document, [], [], {})
    issues = quality["issues"]
    assert isinstance(issues, list)
    assert len(issues) == 1
    assert issues[0]["code"] == "TABLE_STRUCTURE_UNRESOLVED"
    assert issues[0]["ref"] == table.self_ref
    assert quality["status"] == "needs_review"
