"""
작은 글자/셀 사이 여백 때문에 재복원되던 문구와 다른 문자·위치·상한의 보존을 검사한다.
"""

import pytest

# 복원 경로가 표선 검출(cv2)을 쓴다. 전체 검사는 structure-checks 이미지에서 실행한다.
pytest.importorskip("cv2", reason="structure-checks image required")

from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.labels import DocItemLabel

from domain.common.recognition import RecognitionLine
from tests.unit.test_restoration_order import observation
from worker.restoration_selection import represented_by_lines
from worker.structure_result import restore_unassigned_cells


def fragment(text: str, left: float, top: float = 63) -> RecognitionLine:
    """
    넓은 관찰 안에서 면적은 작은 실제 줄 형식의 합성 조각을 만든다.

    :param text: 공개 합성 문구.
    :param left: 조각의 왼쪽 좌표.
    :param top: 조각의 위 좌표.
    :return: 원본 좌표·참조를 가진 합성 선택 줄. 모델 추론은 아니다.
    """

    return RecognitionLine(
        id=f"selected:{left}:{top}",
        page_no=1,
        item_ref=f"#/texts/{int(left)}",
        text=text,
        polygon=[(left, top), (left + 8, top), (left + 8, top + 4), (left, top + 4)],
        source="cell_ocr",
        confidence=0.9,
        geometry_source="ink_projection",
        selection_reason="cell_input",
    )


def test_restore_keeps_exact_small_lines_once_and_preserves_observation() -> None:
    """
    면적 합이 작아도 모든 글자가 같은 위치에 있으면 새 본문 없이 관찰과 실제 ID를 남긴다.

    :return: 없음.
    """

    document = DoclingDocument(name="public fragment coverage")
    document.add_page(page_no=1, size=Size(width=612, height=792))
    lines = [fragment("A", 60), fragment("B", 90), fragment("C", 120)]

    for line in lines:
        item = document.add_text(
            label=DocItemLabel.TEXT,
            text=line.text,
            prov=ProvenanceItem(
                page_no=1,
                bbox=BoundingBox(
                    l=line.polygon[0][0],
                    t=63,
                    r=line.polygon[1][0],
                    b=67,
                    coord_origin=CoordOrigin.TOPLEFT,
                ),
                charspan=(0, 1),
            ),
        )
        line.item_ref = item.self_ref

    raw = observation("A B C", 99, 60)
    before_document, before_raw = document.model_dump(), raw.model_dump()
    result = restore_unassigned_cells(document, {1: [raw]}, lines)
    assert result.items == []
    assert len(result.duplicates) == 1
    duplicate = result.duplicates[0]
    assert duplicate.page_no == 1 and duplicate.raw_index == 0
    assert duplicate.selected_line_ids == [line.id for line in lines]
    assert duplicate.text_joiner == " "
    assert document.model_dump() == before_document and raw.model_dump() == before_raw
    assert not result.comparison_limit_reached


@pytest.mark.parametrize(
    "case", ["character", "space", "missing", "extra", "row", "overlap", "outside", "long", "many"]
)
def test_uncertain_line_match_keeps_original_restoration(case: str) -> None:
    """
    문자/공백·누락·추가·다른 행/영역·중첩·상한이 다르면 자동 중복 생략을 거부한다.

    :param case: 공개 합성 실패 조건.
    :return: 없음.
    """

    text, lines = "A B", [fragment("A", 60), fragment("B", 90)]
    if case == "character":
        lines[1].text = "C"
    elif case == "space":
        text = "A  B"
    elif case == "missing":
        lines = lines[:1]
    elif case == "extra":
        lines.append(fragment("C", 120))
    elif case == "row":
        lines[1] = fragment("B", 90, 68)
    elif case == "overlap":
        lines[1] = fragment("B", 62)
    elif case == "outside":
        lines[1] = fragment("B", 220)
    elif case == "long":
        text = "A" * 2001
        lines = [fragment(text, 60)]
    elif case == "many":
        lines = [fragment("A", 60 + index / 100) for index in range(129)]

    box = BoundingBox(l=50, t=60, r=200, b=70, coord_origin=CoordOrigin.TOPLEFT)
    assert represented_by_lines(text, box, lines) is None


def test_comparison_limit_restores_instead_of_dropping_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    새 비교 예산 초과는 원래 복원으로 돌아가고 상한을 기록한다.

    :param monkeypatch: 테스트 동안 비교 예산만 줄이는 격리 도구.
    :return: 없음.
    """

    monkeypatch.setattr("worker.structure_result.MAX_RESTORATION_COMPARISONS", 0)
    document = DoclingDocument(name="public comparison limit")
    document.add_page(page_no=1, size=Size(width=612, height=792))
    result = restore_unassigned_cells(document, {1: [observation("A", 0, 60)]}, [fragment("A", 60)])
    assert [item.text for item in result.items] == ["A"]
    assert result.duplicates == [] and result.comparison_limit_reached


def test_fragment_order_is_geometric_and_input_order_is_preserved() -> None:
    """
    원래 선택 목록을 수정하지 않고 같은 줄의 실제 왼쪽 위치로 문자를 대조한다.

    :return: 없음.
    """

    lines = [fragment("B", 90), fragment("A", 60)]
    box = BoundingBox(l=50, t=60, r=200, b=70, coord_origin=CoordOrigin.TOPLEFT)
    result = represented_by_lines("A B", box, lines)
    assert result is not None and [line.text for line in result[0]] == ["A", "B"]
    assert [line.text for line in lines] == ["B", "A"]


def test_page_sized_observation_does_not_hide_same_text_elsewhere() -> None:
    """
    같은 문구가 있어도 관찰 영역이 여러 줄 높이를 감싸면 위치 근거로 확정하지 않는다.

    :return: 없음.
    """

    box = BoundingBox(l=0, t=0, r=612, b=792, coord_origin=CoordOrigin.TOPLEFT)
    assert represented_by_lines("A", box, [fragment("A", 60)]) is None
