"""
실제 두 줄 PDF 목록의 문자 좌표·구분자·마커 대체 표기와 항목 전체 거절을 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.text import ListItem

from domain.common.recognition import RecognitionResult, UnlocatedText
from tests.unit.test_native_list_geometry import list_pdf, list_result
from worker.native_list_geometry import link_native_list_bodies


def wrapped_result(bullet: bool = False) -> tuple[DoclingDocument, RecognitionResult]:
    """
    본문 공백은 유지하고 서로 다른 실제 줄 관찰을 가진 목록을 만든다.

    :param bullet: 문서 마커는 중간점, 원래 관찰은 원형 글머리표로 기록할지 여부.
    :return: 두 줄의 원래 관찰과 한 목록 본문을 보존한 입력.
    """

    document, result = list_result()
    item = document.texts[0]
    assert isinstance(item, ListItem)
    item.prov[0].bbox = BoundingBox(l=35, t=35, r=180, b=80, coord_origin=CoordOrigin.TOPLEFT)

    if bullet:
        item.marker = "·"
        item.orig = "· PAYMENT DUE"
        item.enumerated = False

    first = result.raw_lines[0].model_copy(
        update={
            "text": "• PAYMENT" if bullet else "1. PAYMENT",
            "polygon": [(35.0, 35.0), (180.0, 35.0), (180.0, 53.0), (35.0, 53.0)],
        }
    )
    second = first.model_copy(
        update={
            "id": "raw:1:1",
            "text": "DUE",
            "polygon": [(35.0, 54.0), (180.0, 54.0), (180.0, 68.0), (35.0, 68.0)],
        }
    )
    result.raw_lines = [first, second]

    return document, result


@pytest.mark.parametrize("bullet", [False, True])
def test_actual_two_line_body_keeps_text_and_separate_coordinates(bullet: bool) -> None:
    """
    두 줄을 각 실제 문자 범위로 연결하고 기존 본문·마커·공백·원래 관찰을 유지한다.

    :param bullet: 중간점/원형 글머리표 차이를 실제 PDF로 검증할지 여부.
    :return: 없음.
    """

    document, old = wrapped_result(bullet)
    snapshot = document.model_dump(), old.model_dump()
    result, links = link_native_list_bodies(
        list_pdf(multiline=True, line_step=14, bullet=bullet), document, old
    )
    result.validate_document(document)
    assert result.unlocated == [] and len(links) == 2
    lines = result.selected_lines
    assert [line.text for line in lines] == ["PAYMENT", "DUE"]
    assert [line.text_joiner for line in lines] == [" ", " "]
    assert " ".join(line.text for line in lines) == document.texts[0].text
    assert [line.related_raw_ids for line in lines] == [["raw:1:0"], ["raw:1:1"]]
    assert [link.line_index for link in links] == [0, 1]
    assert links[0].character_start == (2 if bullet else 3)
    assert [line.confidence for line in lines] == [None, None]
    assert lines[0].polygon[2][1] < lines[1].polygon[0][1]
    assert (document.model_dump(), old.model_dump()) == snapshot


@pytest.mark.parametrize(
    "condition",
    [
        "ocr",
        "reverse",
        "wrong_space",
        "missing_pdf_line",
        "occupied_second",
        "duplicate_raw",
        "wrong_marker",
        "numbered_alias",
    ],
)
def test_one_uncertain_line_rejects_the_whole_item(condition: str) -> None:
    """
    한 줄의 출처/문자/공백/위치/충돌이 실패해도 나머지 줄만 연결하지 않는다.

    :param condition: 두 줄 항목 전체를 유지해야 할 조건.
    :return: 없음.
    """

    document, old = wrapped_result(bullet=True)
    item = document.texts[0]
    assert isinstance(item, ListItem)

    if condition == "ocr":
        old.raw_lines[1] = old.raw_lines[1].model_copy(
            update={"source": "page_ocr", "geometry_source": "ocr_detector", "confidence": 0.99}
        )
    elif condition == "reverse":
        old.raw_lines.reverse()
    elif condition == "wrong_space":
        item.text = "PAYMENT  DUE"
        item.orig = "· PAYMENT  DUE"
    elif condition == "occupied_second":
        old.selected_lines.append(old.raw_lines[1].model_copy(update={"id": "occupied:second"}))
    elif condition == "duplicate_raw":
        old.raw_lines.extend(
            [line.model_copy(update={"id": "duplicate:" + line.id}) for line in old.raw_lines]
        )
    elif condition == "wrong_marker":
        item.marker = "▪"
        item.orig = "▪ PAYMENT DUE"
    elif condition == "numbered_alias":
        item.enumerated = True

    result, links = link_native_list_bodies(
        list_pdf(multiline=condition != "missing_pdf_line", line_step=14, bullet=True),
        document,
        old,
    )
    assert result == old and links == []


def test_single_line_bullet_alias_is_limited_to_marker() -> None:
    """
    한 줄 중간점/원형 마커도 본문을 바꾸지 않고 실제 문자 범위로 연결한다.

    :return: 없음.
    """

    document, old = list_result()
    item = document.texts[0]
    assert isinstance(item, ListItem)
    item.marker, item.orig, item.enumerated = "·", "· PAYMENT DUE", False
    old.raw_lines[0].text = "• PAYMENT DUE"
    result, links = link_native_list_bodies(list_pdf(bullet=True), document, old)
    result.validate_document(document)
    assert len(links) == 1 and result.selected_lines[0].text == item.text
    assert links[0].character_start == 2
    assert "line_index" not in links[0].model_dump(exclude_defaults=True)


def test_two_items_cannot_claim_the_same_wrapped_region() -> None:
    """
    두 항목의 어느 한 줄이라도 겹치면 두 항목 모두 일부 연결 없이 유지한다.

    :return: 없음.
    """

    document, old = wrapped_result()
    first = document.texts[0]
    duplicate = document.add_list_item(
        text=first.text,
        orig=first.orig,
        marker="1.",
        enumerated=True,
        prov=first.prov[0],
        parent=document.groups[0],
    )
    old.unlocated.append(UnlocatedText(item_ref=duplicate.self_ref, reason="raw_text_differs"))
    result, links = link_native_list_bodies(list_pdf(multiline=True, line_step=14), document, old)
    assert result == old and links == []


@pytest.mark.parametrize("limit", ["MAX_LIST_LINES", "MAX_LIST_SEARCHES"])
def test_wrapped_line_and_search_budgets(limit: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    두 줄에 필요한 줄/검색 상한이 부족하면 PDF를 열지 않고 원래 결과를 유지한다.

    :param limit: 1로 낮출 실제 줄/검색 상한.
    :param monkeypatch: 현재 검사에만 상한을 적용한다.
    :return: 없음.
    """

    monkeypatch.setattr(f"worker.native_list_geometry.{limit}", 1)
    document, old = wrapped_result()
    result, links = link_native_list_bodies(b"not opened", document, old)
    assert result == old and links == []


@pytest.mark.parametrize("geometry", ["column", "large_gap", "reverse_vertical"])
def test_different_column_or_visual_order_stays_unlocated(geometry: str) -> None:
    """
    문자 순서가 같아도 다른 단·큰 줄 간격·역전된 실제 위치는 전체 연결을 거절한다.

    :param geometry: 실제 PDF와 원래 관찰에 함께 적용할 줄 배치.
    :return: 없음.
    """

    document, old = wrapped_result()
    second_x, step = 40, 14
    second_box = [(35.0, 54.0), (180.0, 54.0), (180.0, 68.0), (35.0, 68.0)]

    if geometry == "column":
        second_x = 250
        second_box = [(245.0, 54.0), (390.0, 54.0), (390.0, 68.0), (245.0, 68.0)]
    elif geometry == "large_gap":
        step = 60
        second_box = [(35.0, 95.0), (180.0, 95.0), (180.0, 120.0), (35.0, 120.0)]
    else:
        step = -14
        second_box = [(35.0, 20.0), (180.0, 20.0), (180.0, 40.0), (35.0, 40.0)]

    document.texts[0].prov[0].bbox = BoundingBox(
        l=15, t=15, r=395, b=125, coord_origin=CoordOrigin.TOPLEFT
    )
    old.raw_lines[1].polygon = second_box
    result, links = link_native_list_bodies(
        list_pdf(multiline=True, line_step=step, second_x=second_x), document, old
    )
    assert result == old and links == []


@pytest.mark.parametrize("budget", ["normal", "search", "comparison"])
def test_new_candidates_never_displace_existing_single_line(
    budget: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    겹친 여러 줄 후보나 전체 검색/비교 상한 때문에 기존 한 줄 연결을 잃지 않는다.

    :param budget: 정상·검색 예산 초과·비교 예산 초과 조건.
    :param monkeypatch: 현재 검사 동안만 작업 상한을 낮춘다.
    :return: 없음.
    """

    document, old = wrapped_result()
    legacy = document.add_list_item(
        text="PAYMENT",
        orig="1. PAYMENT",
        marker="1.",
        enumerated=True,
        prov=document.texts[0].prov[0],
        parent=document.groups[0],
    )
    old.unlocated.append(UnlocatedText(item_ref=legacy.self_ref, reason="raw_text_differs"))

    if budget == "search":
        monkeypatch.setattr("worker.native_list_geometry.MAX_LIST_SEARCHES", 2)
    elif budget == "comparison":
        monkeypatch.setattr("worker.native_list_geometry.MAX_LOCATION_COMPARISONS", 1)

    result, links = link_native_list_bodies(list_pdf(multiline=True, line_step=14), document, old)
    result.validate_document(document)
    assert len(links) == 1 and links[0].item_ref == legacy.self_ref
    assert [line.text for line in result.selected_lines] == ["PAYMENT"]
    assert result.unlocated == old.unlocated[:1]
