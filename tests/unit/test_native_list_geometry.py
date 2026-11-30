"""
실제 합성 PDF의 문자 좌표로 목록 본문만 연결하고 모호함·OCR·중첩을 거절하는지 검사한다.
"""

from contextlib import closing

import pypdfium2 as pdfium
import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.text import ListItem
from docling_core.types.doc.labels import GroupLabel

from domain.common.recognition import (
    RecognitionLine,
    RecognitionPage,
    RecognitionResult,
    UnlocatedText,
)
from tests.fixtures.pdf import serialize_pdf
from worker.native_list_geometry import find_body_characters, link_native_list_bodies


def list_pdf(
    repeated: bool = False,
    rotated: bool = False,
    shifted: bool = False,
    multiline: bool = False,
    line_step: int = 60,
    second_x: int = 40,
    bullet: bool = False,
) -> bytes:
    """
    별도 모델/폰트 없이 마커와 본문이 같은 줄인 공개 영어 PDF를 만든다.

    :param repeated: 다른 세로 위치에 같은 목록을 한 번 더 그릴지 여부.
    :param rotated: 페이지를 90도 회전할지 여부.
    :param shifted: 페이지 원점을 10포인트 옮길지 여부.
    :param multiline: 본문을 서로 다른 두 줄에 그릴지 여부.
    :param line_step: 두 본문 줄의 실제 세로 간격.
    :param second_x: 둘째 줄의 가로 시작점.
    :param bullet: 실제 PDF 글머리표를 U+2022로 그릴지 여부.
    :return: 정상 xref와 Helvetica 문자 좌표가 있는 PDF bytes.
    """

    stream = b"BT /F1 12 Tf 40 150 Td (1. PAYMENT DUE) Tj ET\n"
    if multiline:
        stream = (
            b"BT /F1 12 Tf 40 150 Td (1. PAYMENT) Tj ET\n"
            + f"BT /F1 12 Tf {second_x} {150 - line_step} Td (DUE) Tj ET\n".encode()
        )

    if repeated:
        stream += b"BT /F1 12 Tf 40 90 Td (1. PAYMENT DUE) Tj ET\n"

    if bullet:
        stream = stream.replace(b"(1. ", b"(\\225 ")

    rotation = b" /Rotate 90" if rotated else b""
    media_box = b"[10 0 410 200]" if shifted else b"[0 0 400 200]"

    return serialize_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Count 1 /Kids [4 0 R] >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox "
            + media_box
            + b" /Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R"
            + rotation
            + b" >>",
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream",
        ]
    )


def list_result() -> tuple[DoclingDocument, RecognitionResult]:
    """
    원래 전체 줄과 마커 분리 본문을 별개로 보존한 미연결 목록을 만든다.

    :return: 수정하지 않을 구조 문서와 위치 없음 결과.
    """

    document = DoclingDocument(name="public list")
    document.add_page(page_no=1, size=Size(width=400, height=200))
    bounds = BoundingBox(l=35, t=35, r=180, b=60, coord_origin=CoordOrigin.TOPLEFT)
    group = document.add_group(label=GroupLabel.LIST)
    item = document.add_list_item(
        text="PAYMENT DUE",
        orig="1. PAYMENT DUE",
        marker="1.",
        enumerated=True,
        prov=ProvenanceItem(page_no=1, bbox=bounds, charspan=(0, 11)),
        parent=group,
    )
    raw = RecognitionLine(
        id="raw:1:0",
        page_no=1,
        text="1. PAYMENT DUE",
        polygon=[(35.0, 35.0), (180.0, 35.0), (180.0, 60.0), (35.0, 60.0)],
        source="native_text",
        geometry_source="native_text",
        selection_reason="native_text",
    )

    return document, RecognitionResult(
        pages=[RecognitionPage(page_no=1, width=400.0, height=200.0)],
        raw_lines=[raw],
        selected_lines=[],
        unlocated=[UnlocatedText(item_ref=item.self_ref, reason="raw_text_differs")],
    )


def test_actual_characters_exclude_marker_and_preserve_inputs() -> None:
    """
    본문 문자 범위만 실제 좌표로 연결하며 원문·마커·점수 없음과 입력 불변을 확인한다.

    :return: 없음.
    """

    document, old = list_result()
    snapshot = document.model_dump(), old.model_dump()
    result, links = link_native_list_bodies(list_pdf(), document, old)
    result.validate_document(document)
    assert len(links) == 1 and result.unlocated == []
    assert links[0].character_start == 3 and links[0].character_count == 11
    line = result.selected_lines[0]
    assert line.text == "PAYMENT DUE" and line.confidence is None
    assert line.source == line.geometry_source == line.selection_reason == "native_text"
    assert line.related_raw_ids == ["raw:1:0"]
    assert line.polygon[0][0] > 50 and line.polygon[0][0] < 60
    assert line.polygon == links[0].polygon
    assert (document.model_dump(), old.model_dump()) == snapshot
    assert result.raw_lines == old.raw_lines


@pytest.mark.parametrize(
    "condition",
    [
        "ocr",
        "wrong_marker",
        "different_body",
        "duplicate_raw",
        "recorded_failure",
        "existing_overlap",
        "rotated",
    ],
)
def test_uncertain_or_occupied_body_stays_unlocated(condition: str) -> None:
    """
    다른 출처·문구·마커·복수 관찰·기록된 실패·이미 표시한 영역과 회전은 유지한다.

    :param condition: 연결을 거절해야 하는 실제 입력 조건.
    :return: 없음.
    """

    document, old = list_result()
    item = document.texts[0]
    assert isinstance(item, ListItem)

    if condition == "ocr":
        old.raw_lines[0] = old.raw_lines[0].model_copy(
            update={"source": "page_ocr", "geometry_source": "ocr_detector", "confidence": 0.99}
        )
    elif condition == "wrong_marker":
        item.marker = "2."
    elif condition == "different_body":
        item.text = "PAYMENT NOW"
        item.orig = "1. PAYMENT NOW"
        old.raw_lines[0].text = "1. PAYMENT NOW"
    elif condition == "duplicate_raw":
        old.raw_lines.append(old.raw_lines[0].model_copy(update={"id": "raw:duplicate"}))
    elif condition == "recorded_failure":
        old.unlocated[0].reason = "no_line_geometry"
    elif condition == "existing_overlap":
        old.selected_lines.append(old.raw_lines[0].model_copy(update={"id": "already:selected"}))

    result, links = link_native_list_bodies(list_pdf(rotated=condition == "rotated"), document, old)
    assert links == [] and result == old


def test_two_targets_cannot_share_one_body_region() -> None:
    """
    같은 위치를 요구하는 두 본문 중 하나를 임의로 고르지 않는다.

    :return: 없음.
    """

    document, old = list_result()
    first = document.texts[0]
    second = document.add_list_item(
        text=first.text, orig=first.orig, marker="1.", prov=first.prov[0], parent=document.groups[0]
    )
    old.unlocated.append(UnlocatedText(item_ref=second.self_ref, reason="raw_text_differs"))
    result, links = link_native_list_bodies(list_pdf(), document, old)
    assert result == old and links == []


def test_ambiguous_search_and_wrong_location_are_rejected() -> None:
    """
    넓은 영역의 반복 본문과 실제 본문이 없는 영역을 연결하지 않는다.

    :return: 없음.
    """

    with pdfium.PdfDocument(list_pdf(repeated=True)) as pdf:
        with closing(pdf[0]) as page, closing(page.get_textpage()) as textpage:
            broad = BoundingBox(l=0, t=0, r=400, b=200)
            assert find_body_characters(textpage, "PAYMENT DUE", broad, 200) is None
            wrong = BoundingBox(l=250, t=0, r=400, b=200)
            assert find_body_characters(textpage, "PAYMENT DUE", wrong, 200) is None


def test_search_budget_keeps_old_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    작업당 검색 상한을 넘으면 PDF를 열지 않고 기존 결과를 반환한다.

    :param monkeypatch: 실제 상한을 0으로 낮춰 경계를 확인한다.
    :return: 없음.
    """

    monkeypatch.setattr("worker.native_list_geometry.MAX_LIST_SEARCHES", 0)
    document, old = list_result()
    result, links = link_native_list_bodies(b"not opened", document, old)
    assert result == old and links == []


def test_exact_whitespace_and_case_are_required() -> None:
    """
    PDF 검색기가 완화한 대소문자·공백 후보도 정확한 원문과 다르면 연결하지 않는다.

    :return: 없음.
    """

    with pdfium.PdfDocument(list_pdf()) as pdf:
        with closing(pdf[0]) as page, closing(page.get_textpage()) as textpage:
            box = BoundingBox(l=0, t=0, r=400, b=200)
            assert find_body_characters(textpage, "payment due", box, 200) is None
            assert find_body_characters(textpage, "PAYMENT  DUE", box, 200) is None


@pytest.mark.parametrize("limit", ["MAX_TEXT_MATCHES", "MAX_LOCATION_COMPARISONS"])
def test_matching_and_overlap_budgets(limit: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    검색 일치/영역 비교 상한에서도 기존 상태를 유지한다.

    :param limit: 0으로 낮춰 경계를 검사할 실제 상한 이름.
    :param monkeypatch: 현재 검사 동안만 상한을 변경한다.
    :return: 없음.
    """

    monkeypatch.setattr(f"worker.native_list_geometry.{limit}", 0)
    document, old = list_result()
    result, links = link_native_list_bodies(list_pdf(), document, old)
    assert result == old and links == []


def test_tolerance_never_changes_actual_character_rectangle() -> None:
    """
    포함 검사 1pt 오차를 허용해도 실제 반환 좌표를 자르거나 확대하지 않는다.

    :return: 없음.
    """

    with pdfium.PdfDocument(list_pdf()) as pdf:
        with closing(pdf[0]) as page, closing(page.get_textpage()) as textpage:
            broad = BoundingBox(l=0, t=0, r=400, b=200)
            actual = find_body_characters(textpage, "PAYMENT DUE", broad, 200)
            assert actual is not None
            left, top = actual[2][0]
            right, bottom = actual[2][2]
            close = BoundingBox(l=left + 0.5, t=top + 0.5, r=right - 0.5, b=bottom - 0.5)
            assert find_body_characters(textpage, "PAYMENT DUE", close, 200) == actual
            distant = BoundingBox(l=left + 2, t=top, r=right, b=bottom)
            assert find_body_characters(textpage, "PAYMENT DUE", distant, 200) is None


def test_shifted_page_origin_stays_unlocated() -> None:
    """
    원점 이동 페이지의 좌표를 추측해 일반 페이지 좌표로 연결하지 않는다.

    :return: 없음.
    """

    document, old = list_result()
    result, links = link_native_list_bodies(list_pdf(shifted=True), document, old)
    assert result == old and links == []


def test_multiline_body_does_not_become_one_large_line_box() -> None:
    """
    줄바꿈 본문을 하나의 큰 사각형으로 연결하지 않는다.

    :return: 없음.
    """

    with pdfium.PdfDocument(list_pdf(multiline=True)) as pdf:
        with closing(pdf[0]) as page, closing(page.get_textpage()) as textpage:
            body = textpage.get_text_range()[3:].strip()
            assert "\n" in body
            broad = BoundingBox(l=0, t=0, r=400, b=200)
            assert find_body_characters(textpage, body, broad, 200) is None
