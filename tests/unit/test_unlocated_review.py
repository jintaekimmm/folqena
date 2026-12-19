"""
미연결 근거 분류·실제 줄 참조·작업 상한·입력 불변과 응답 전용 보고서를 검사한다.
"""

import json

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.labels import DocItemLabel

from domain.common.recognition import (
    RecognitionLine,
    RecognitionPage,
    RecognitionResult,
    UnlocatedText,
)
from domain.common.system_settings import PDF_MAX_PAGES
from worker.result_view import add_view_fields
from worker.unlocated_review import UnlocatedReview, build_unlocated_review


def review_fixture(kind: str = "unresolved") -> tuple[DoclingDocument, RecognitionResult]:
    """
    원문/좌표를 수정하면 안 되는 합성 항목과 근거 충돌 상태를 만든다.

    :param kind: 원래 관찰/현재 선택/미연결 상태의 합성 조건.
    :return: 인식 참조 검증이 가능한 문서와 결과. 모델 추론은 하지 않는다.
    """

    document = DoclingDocument(name="public review")
    document.add_page(page_no=1, size=Size(width=400, height=200))
    bounds = BoundingBox(l=20, t=20, r=200, b=70, coord_origin=CoordOrigin.TOPLEFT)
    provenance = ProvenanceItem(page_no=1, bbox=bounds, charspan=(0, 6))
    item = document.add_text(
        label=DocItemLabel.TEXT, text="TARGET", prov=None if kind == "geometry" else provenance
    )
    raw = RecognitionLine(
        id="raw:1:0",
        page_no=1,
        text="OTHER" if kind == "mismatch" else "TARGET",
        polygon=[(40.0, 30.0), (140.0, 30.0), (140.0, 40.0), (40.0, 40.0)],
        confidence=0.91,
        source="page_ocr",
        geometry_source="ocr_detector",
        selection_reason="page_result",
    )
    result = RecognitionResult(
        pages=[RecognitionPage(page_no=1, width=400.0, height=200.0)],
        raw_lines=[] if kind == "no_raw" else [raw],
        selected_lines=[],
        unlocated=[
            UnlocatedText(
                item_ref=item.self_ref,
                reason="no_line_geometry" if kind == "recorded_failure" else "raw_text_differs",
            )
        ],
    )

    if kind == "ambiguous":
        result.raw_lines.append(
            raw.model_copy(
                update={
                    "id": "raw:1:1",
                    "polygon": [(40.0, 50.0), (140.0, 50.0), (140.0, 60.0), (40.0, 60.0)],
                }
            )
        )

    if kind in ("selected", "pending"):
        other = document.add_text(
            label=DocItemLabel.TEXT,
            text="TARGET" if kind == "pending" else "EXISTING",
            prov=provenance,
        )
        if kind == "pending":
            result.unlocated.append(
                UnlocatedText(item_ref=other.self_ref, reason="raw_text_differs")
            )
        else:
            result.selected_lines.append(
                raw.model_copy(
                    update={
                        "id": "selected:other:0",
                        "text": other.text,
                        "item_ref": other.self_ref,
                        "source": "cell_ocr",
                        "related_raw_ids": [raw.id],
                    }
                )
            )

    result.validate_document(document)

    return document, result


@pytest.mark.parametrize(
    ("kind", "cause"),
    [
        ("unresolved", "unresolved"),
        ("mismatch", "raw_text_mismatch"),
        ("no_raw", "no_raw_observation"),
        ("ambiguous", "ambiguous_raw_match"),
        ("geometry", "geometry_unavailable"),
        ("recorded_failure", "geometry_unavailable"),
        ("selected", "overlap_selected"),
        ("pending", "overlap_unlocated"),
    ],
)
def test_review_uses_current_evidence_and_preserves_inputs(kind: str, cause: str) -> None:
    """
    실패/문구/위치를 고치지 않고 원래 관찰과 선택/미연결 항목을 구분한다.

    :param kind: 합성 근거 조건.
    :param cause: 기대하는 현재 대조 분류.
    :return: 없음.
    """

    document, recognition = review_fixture(kind)
    before = document.model_dump(), recognition.model_dump()
    report = build_unlocated_review(document, recognition)
    assert all(item.cause == cause for item in report.items)
    assert sum(report.by_cause.values()) == report.total_items
    assert (document.model_dump(), recognition.model_dump()) == before
    raw = {line.id: line for line in recognition.raw_lines}
    selected = {line.id: line for line in recognition.selected_lines}

    for item in report.items:
        assert all(raw[key].page_no == item.page_no for key in item.raw_ids)
        assert all(selected[key].page_no == item.page_no for key in item.selected_ids)
        if cause == "overlap_selected":
            assert item.selected_ids == ["selected:other:0"] and item.selected_count == 1

        if cause == "overlap_unlocated":
            assert item.other_item_refs and item.item_ref not in item.other_item_refs


@pytest.mark.parametrize(
    "limit", ["MAX_PAGE_LINES", "MAX_REVIEW_COMPARISONS", "MAX_REVIEW_TEXT_LENGTH"]
)
def test_budget_is_reported_without_claiming_no_conflict(
    limit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    대조 상한은 불일치/충돌 없음으로 표시하지 않고 별도 상태로 응답한다.

    :param limit: 0으로 낮출 실제 페이지/총대조 상한.
    :param monkeypatch: 이번 검사에만 상한을 적용한다.
    :return: 없음.
    """

    monkeypatch.setattr(f"worker.unlocated_review.{limit}", 0)
    document, recognition = review_fixture("selected")
    report = build_unlocated_review(document, recognition)
    assert report.items[0].cause == "comparison_limit"


def test_item_and_evidence_limits_are_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    생략 항목 수와 근거 잘림을 기록하며 검사하지 않은 항목의 상태를 만들어내지 않는다.

    :param monkeypatch: 검사 중 항목과 ID 상한을 낮춘다.
    :return: 없음.
    """

    document, recognition = review_fixture("pending")
    monkeypatch.setattr("worker.unlocated_review.MAX_REVIEW_ITEMS", 1)
    report = build_unlocated_review(document, recognition)
    assert report.total_items == 2 and report.omitted_items == 1 and len(report.items) == 1
    document, recognition = review_fixture("ambiguous")
    monkeypatch.setattr("worker.unlocated_review.MAX_EVIDENCE_IDS", 1)
    report = build_unlocated_review(document, recognition)
    assert report.items[0].raw_count == 2 and len(report.items[0].raw_ids) == 1
    assert report.items[0].truncated


def test_view_adds_review_without_changing_parsed_content() -> None:
    """
    문서·인식 결과·품질 상태를 그대로 두고 대조 보고서만 덧붙인다.

    :return: 없음.
    """

    document, recognition = review_fixture("selected")
    payload = {
        "schema_version": 3,
        "document": document.export_to_dict(),
        "recognition": recognition.model_dump(mode="json"),
        "quality": {"status": "needs_review"},
    }
    original = json.dumps(payload).encode()
    result = json.loads(add_view_fields(original))
    assert result["unlocated_review"]["by_cause"] == {"overlap_selected": 1}
    assert result["document"] == payload["document"]
    assert result["recognition"] == payload["recognition"]
    assert result["quality"] == payload["quality"]
    assert json.loads(original) == payload
    assert "text" not in result["unlocated_review"]["items"][0]


def test_raw_window_limit_is_not_a_text_error() -> None:
    """
    연속 구간 상한을 넘는 관찰을 문자 오류로 판정하지 않고 근거 잘림을 표시한다.

    :return: 없음.
    """

    document, recognition = review_fixture()
    first = recognition.raw_lines[0]
    recognition.raw_lines = [
        first.model_copy(update={"id": f"raw:{index}"}) for index in range(129)
    ]
    report = build_unlocated_review(document, recognition)
    assert report.items[0].cause == "comparison_limit"
    assert report.items[0].raw_count == 129 and len(report.items[0].raw_ids) == 64
    assert report.items[0].truncated


def test_selected_evidence_ids_are_limited_without_hiding_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    겹친 선택 줄 수를 보존하면서 실제 응답 ID만 제한한다.

    :param monkeypatch: 종류별 ID 상한을 1로 낮춘다.
    :return: 없음.
    """

    document, recognition = review_fixture("selected")
    other = document.add_text(
        label=DocItemLabel.TEXT, text="SECOND", prov=document.texts[1].prov[0]
    )
    recognition.selected_lines.append(
        recognition.selected_lines[0].model_copy(
            update={"id": "selected:second", "item_ref": other.self_ref, "text": other.text}
        )
    )
    recognition.validate_document(document)
    monkeypatch.setattr("worker.unlocated_review.MAX_EVIDENCE_IDS", 1)
    report = build_unlocated_review(document, recognition)
    assert report.items[0].selected_count == 2 and len(report.items[0].selected_ids) == 1
    assert report.items[0].truncated


def test_no_unlocated_items_returns_empty_report() -> None:
    """
    미연결 항목이 없으면 기존 결과를 그대로 두고 빈 대조 보고서를 반환한다.

    :return: 없음.
    """

    document, recognition = review_fixture()
    recognition.selected_lines = [
        recognition.raw_lines[0].model_copy(
            update={"id": "selected:target", "item_ref": document.texts[0].self_ref}
        )
    ]
    recognition.unlocated = []
    recognition.validate_document(document)
    report = build_unlocated_review(document, recognition)
    assert report.total_items == report.omitted_items == 0
    assert report.items == [] and report.by_cause == {}


def test_review_accepts_the_last_configurable_page() -> None:
    """
    최대 쪽수 설정의 마지막 쪽에 있는 미연결 문구도 검토 항목으로 만들 수 있다.

    :return: 없음.
    """

    review = UnlocatedReview(
        item_ref="#/texts/0", page_no=PDF_MAX_PAGES.maximum, cause="no_raw_observation"
    )
    assert review.page_no == PDF_MAX_PAGES.maximum
