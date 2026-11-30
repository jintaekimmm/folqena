"""
정확한 원래 줄의 유일한 연속 구간만 연결하고 모호한 위치와 다른 문구는 남기는지 검사한다.
"""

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
from worker.recognition_result import MAX_RAW_WINDOW_LINES, link_unlocated_lines, unique_raw_window


def line(text: str, index: int, page: int = 1) -> RecognitionLine:
    """
    위치와 점수가 서로 다른 합성 원래 OCR 관찰을 생성한다.

    :param text: 원래 문구.
    :param index: 줄 식별자와 세로 위치.
    :param page: 실제 페이지 번호.
    :return: 수정 전 문구와 좌표가 있는 원래 줄.
    """

    top = float(20 + index * 20)
    return RecognitionLine(
        id=f"raw:{page}:{index}",
        page_no=page,
        text=text,
        polygon=[(10.0, top), (100.0, top), (100.0, top + 10), (10.0, top + 10)],
        confidence=0.91,
        source="page_ocr",
        geometry_source="ocr_detector",
        selection_reason="page_result",
    )


def bounds() -> BoundingBox:
    """
    합성 줄을 모두 포함하는 항목 영역을 생성한다.

    :return: 좌상단 원점의 항목 영역.
    """

    return BoundingBox(l=0, t=0, r=400, b=400, coord_origin=CoordOrigin.TOPLEFT)


@pytest.mark.parametrize("joiner", ["\n", " ", ""])
def test_unique_window_preserves_text_polygon_score_and_raw_reference(joiner: str) -> None:
    """
    앞뒤의 다른 관찰은 제외하고 실제 두 줄만 원문/다각형/점수 그대로 연결한다.

    :param joiner: 최종 본문의 실제 줄 구분자.
    :return: 없음.
    """

    raw = [line("PREFIX", 0), line("FIRST", 1), line("SECOND", 2), line("SUFFIX", 3)]
    original = [value.model_dump() for value in raw]
    text = joiner.join(["FIRST", "SECOND"])
    document = DoclingDocument(name="synthetic exact window")
    document.add_page(page_no=1, size=Size(width=400, height=400))
    item = document.add_text(
        label=DocItemLabel.TEXT,
        text=text,
        prov=ProvenanceItem(page_no=1, charspan=(0, len(text)), bbox=bounds()),
    )
    missing = [UnlocatedText(item_ref=item.self_ref, reason="raw_text_differs")]

    selected, remaining = link_unlocated_lines(
        {item.self_ref: (text, 1, bounds())}, raw, [], missing
    )

    assert remaining == [] and len(selected) == 2
    assert [value.text for value in selected] == ["FIRST", "SECOND"]

    for new, old in zip(selected, raw[1:3], strict=True):
        assert new.polygon == old.polygon
        assert new.confidence == old.confidence
        assert new.related_raw_ids == [old.id]
        assert new.text_joiner == joiner
        assert new.selection_reason == "exact_raw_match"

    result = RecognitionResult(
        pages=[RecognitionPage(page_no=1, width=400.0, height=400.0)],
        raw_lines=raw,
        selected_lines=selected,
    )
    result.validate_document(document)
    assert [value.model_dump() for value in raw] == original
    assert len(missing) == 1


@pytest.mark.parametrize(
    "texts,target",
    [
        (["SAME", "SAME"], "SAME"),
        (["FIRST", "NOISE", "SECOND"], "FIRST SECOND"),
        (["PREFIX TARGET"], "TARGET"),
        (["target"], "TARGET"),
        (["TA RGET"], "TARGET"),
    ],
)
def test_ambiguous_or_changed_text_is_not_linked(texts: list[str], target: str) -> None:
    """
    반복 위치·불연속 관찰·부분 문자열·대소문자/공백 차이를 추측으로 연결하지 않는다.

    :param texts: 실제 원래 관찰 문구.
    :param target: 최종 문구.
    :return: 없음.
    """

    raw = [line(text, index) for index, text in enumerate(texts)]
    assert unique_raw_window(raw, target) is None


@pytest.mark.parametrize("failure", ["foreign_page", "outside", "recorded_missing", "occupied"])
def test_unproven_or_already_displayed_location_stays_unlocated(failure: str) -> None:
    """
    다른 페이지·항목 밖·재인식 근거 누락·이미 쓰인 다각형은 새 연결에 사용하지 않는다.

    :param failure: 연결을 거절할 조건.
    :return: 없음.
    """

    raw = [line("TARGET", 0, 2 if failure == "foreign_page" else 1)]
    region = (
        bounds()
        if failure != "outside"
        else BoundingBox(l=200, t=200, r=300, b=300, coord_origin=CoordOrigin.TOPLEFT)
    )
    missing = [
        UnlocatedText(
            item_ref="#/texts/0",
            reason="no_line_geometry" if failure == "recorded_missing" else "raw_text_differs",
        )
    ]
    old = (
        [
            raw[0].model_copy(
                update={"id": "selected:other", "item_ref": "#/texts/1", "text": "CORRECTED"}
            )
        ]
        if failure == "occupied"
        else []
    )
    selected, remaining = link_unlocated_lines(
        {"#/texts/0": ("TARGET", 1, region)}, raw, old, missing
    )
    assert selected == old
    assert remaining == missing


@pytest.mark.parametrize("reverse", [False, True])
def test_two_new_targets_cannot_claim_one_location(reverse: bool) -> None:
    """
    새 항목 둘이 같은 실제 위치를 요구하면 입력 순서에 관계없이 둘 다 검토 대상으로 남긴다.

    :param reverse: 후보 목록을 역순으로 검사할지 여부.
    :return: 없음.
    """

    targets = {ref: ("TARGET", 1, bounds()) for ref in ("#/texts/0", "#/texts/1")}
    missing = [UnlocatedText(item_ref=ref, reason="raw_text_differs") for ref in targets]

    if reverse:
        missing.reverse()

    selected, remaining = link_unlocated_lines(targets, [line("TARGET", 0)], [], missing)
    assert selected == []
    assert remaining == missing


def test_window_limit_does_not_choose_from_truncated_candidates() -> None:
    """
    관찰 상한을 넘으면 앞쪽만 잘라 유일하다고 판단하지 않는다.

    :return: 없음.
    """

    raw = [
        line("TARGET" if index == 0 else "OTHER", index)
        for index in range(MAX_RAW_WINDOW_LINES + 1)
    ]
    assert unique_raw_window(raw, "TARGET") is None


@pytest.mark.parametrize("inside", [False, True])
def test_existing_character_or_whole_line_region_blocks_nested_box(inside: bool) -> None:
    """
    큰 줄 안에 기존 낱글자가 있거나 기존 줄 안에 새 작은 줄이 있으면 중첩 박스를 추가하지 않는다.

    :param inside: 기존 박스가 새 줄의 안쪽인지 여부.
    :return: 없음.
    """

    raw = [line("TARGET", 0)]
    polygon = (
        [(20.0, 21.0), (30.0, 21.0), (30.0, 29.0), (20.0, 29.0)]
        if inside
        else [(0.0, 15.0), (200.0, 15.0), (200.0, 35.0), (0.0, 35.0)]
    )
    old = [line("EXISTING", 1).model_copy(update={"id": "selected:existing", "polygon": polygon})]
    missing = [UnlocatedText(item_ref="#/texts/0", reason="raw_text_differs")]
    selected, remaining = link_unlocated_lines(
        {"#/texts/0": ("TARGET", 1, bounds())}, raw, old, missing
    )
    assert selected == old
    assert remaining == missing


@pytest.mark.parametrize("reverse", [False, True])
def test_new_nested_regions_leave_both_targets_unlocated(reverse: bool) -> None:
    """
    새 큰 줄과 작은 줄의 다각형이 달라도 포함 관계이면 둘 다 남기고 먼저 배정하지 않는다.

    :param reverse: 후보 순서를 뒤집어도 동일하게 거절하는지 검사할지 여부.
    :return: 없음.
    """

    small = line("A", 1).model_copy(
        update={"polygon": [(20.0, 21.0), (40.0, 21.0), (40.0, 29.0), (20.0, 29.0)]}
    )
    raw = [line("AB", 0), small]
    region = BoundingBox(l=20, t=21, r=40, b=29, coord_origin=CoordOrigin.TOPLEFT)
    targets = {"#/texts/0": ("AB", 1, bounds()), "#/texts/1": ("A", 1, region)}
    missing = [UnlocatedText(item_ref=ref, reason="raw_text_differs") for ref in targets]

    if reverse:
        missing.reverse()

    selected, remaining = link_unlocated_lines(targets, raw, [], missing)
    assert selected == []
    assert remaining == missing


def test_comparison_limit_preserves_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    중복 비교 예산을 넘으면 기존 선택과 위치 없는 항목을 그대로 반환한다.

    :param monkeypatch: 작은 검사 예산을 적용할 도구.
    :return: 없음.
    """

    monkeypatch.setattr("worker.recognition_result.MAX_LOCATION_COMPARISONS", 1)
    missing = [UnlocatedText(item_ref="#/texts/0", reason="raw_text_differs")]
    old = [line("OTHER", 4).model_copy(update={"id": "selected:existing"})]
    selected, remaining = link_unlocated_lines(
        {"#/texts/0": ("TARGET", 1, bounds())}, [line("TARGET", 0)], old, missing
    )
    assert selected == old
    assert remaining == missing
