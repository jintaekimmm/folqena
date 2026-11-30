"""
표 셀 숫자 쉼표 공백 제거와 쌓인 행 나누기가 문서·선택 줄 참조를 함께 갱신하는지 합성 표로 검사한다.
"""

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData

from domain.common.recognition import RecognitionLine, RecognitionPage, RecognitionResult
from worker.table_numbers import join_spaced_thousands, remove_table_number_spaces
from worker.table_stacked_rows import numeric_line, split_stacked_rows

ROW_TOP = 100.0
LINE_GAP = 20.0
LINE_HEIGHT = 12.0


def cell(text: str, row: int, column: int, row_span: int = 1) -> TableCell:
    """
    좌상단 기준 위치를 가진 합성 표 셀을 만든다.

    :param text: 셀 문구.
    :param row: 시작 행.
    :param column: 열.
    :param row_span: 걸친 행 수.
    :return: 표 셀.
    """

    return TableCell(
        text=text,
        bbox=BoundingBox(
            l=50 + 100 * column,
            t=ROW_TOP + 60 * row,
            r=140 + 100 * column,
            b=ROW_TOP + 60 * (row + row_span),
            coord_origin=CoordOrigin.TOPLEFT,
        ),
        start_row_offset_idx=row,
        end_row_offset_idx=row + row_span,
        start_col_offset_idx=column,
        end_col_offset_idx=column + 1,
        row_span=row_span,
    )


def build(
    columns: list[list[str]], offsets: list[float] | None = None
) -> tuple[DoclingDocument, RecognitionResult]:
    """
    첫 행에 열마다 여러 줄이 쌓인 셀, 둘째 행에 한 줄 셀을 둔 표와 선택 줄을 만든다.

    :param columns: 열별 첫 행 셀의 줄 문구 목록.
    :param offsets: 열별 세로 위치 차이(px). None이면 모두 0.
    :return: 합성 문서와 문서에 정확히 맞는 선택 줄 결과.
    """

    document = DoclingDocument(name="synthetic stacked table")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    cells = [cell("\n".join(lines), 0, index) for index, lines in enumerate(columns)]
    cells += [cell(f"합계{index}", 1, index) for index in range(len(columns))]
    box = BoundingBox(l=40, t=90, r=560, b=300, coord_origin=CoordOrigin.TOPLEFT)
    table = document.add_table(
        data=TableData(num_rows=2, num_cols=len(columns), table_cells=cells),
        prov=ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0)),
    )
    selected = []

    for index, table_cell in enumerate(cells):
        assert table_cell.bbox is not None
        lines = table_cell.text.split("\n")
        shift = offsets[index] if offsets is not None and index < len(columns) else 0.0
        for position, text in enumerate(lines):
            top = table_cell.bbox.t + 5 + LINE_GAP * position + shift
            left = table_cell.bbox.l + 5
            selected.append(
                RecognitionLine(
                    id=f"selected:{index}:{position}",
                    page_no=1,
                    text=text,
                    polygon=[
                        (left, top),
                        (left + 60, top),
                        (left + 60, top + LINE_HEIGHT),
                        (left, top + LINE_HEIGHT),
                    ],
                    confidence=0.95,
                    source="cell_ocr",
                    geometry_source="ink_projection",
                    selection_reason="cell_input",
                    item_ref=f"{table.self_ref}/data/table_cells/{index}",
                )
            )

    recognition = RecognitionResult(
        pages=[RecognitionPage(page_no=1, width=600, height=800)],
        raw_lines=[],
        selected_lines=selected,
    )
    recognition.validate_document(document)

    return document, recognition


def grid_texts(document: DoclingDocument) -> list[list[str]]:
    """
    표 격자의 행별 문구를 반환한다.

    :param document: 표가 하나인 문서.
    :return: 행별 셀 문구.
    """

    return [[grid_cell.text for grid_cell in row] for row in document.tables[0].data.grid]


def test_aligned_numeric_rows_are_split_with_references() -> None:
    """
    숫자 칸이 있고 줄 높이가 맞는 쌓인 행을 줄마다 나누고 선택 줄을 새 셀로 옮긴다.

    :return: 없음.
    """

    document, recognition = build(
        [["서울", "부산", "대구"], ["1,200", "830", "75"], ["3.5", "2.1", "0.4"]]
    )
    items: list[dict[str, object]] = [
        {"ref": "#/tables/0/data/table_cells/1", "confidence": 0.9, "source": "cell_ocr"}
    ]

    updated, splits = split_stacked_rows(document, recognition, items)

    assert grid_texts(document) == [
        ["서울", "1,200", "3.5"],
        ["부산", "830", "2.1"],
        ["대구", "75", "0.4"],
        ["합계0", "합계1", "합계2"],
    ]
    assert [(split.row, split.lines, split.text_cells) for split in splits] == [(0, 3, 3)]
    updated.validate_document(document)
    new_refs = {item["ref"] for item in items}
    assert "#/tables/0/data/table_cells/8" in new_refs
    moved = [line for line in updated.selected_lines if line.text == "830"][0]
    assert moved.item_ref == "#/tables/0/data/table_cells/8"
    new_cell = document.tables[0].data.table_cells[8]
    assert new_cell.bbox is not None
    assert new_cell.bbox.t == pytest.approx(ROW_TOP + 5 + LINE_GAP)


def test_wrapped_text_with_one_numeric_cell_is_not_split() -> None:
    """
    숫자 칸이 하나뿐이고 옆 칸이 줄바꿈된 긴 문구인 행은 나누지 않는다.

    :return: 없음.
    """

    document, recognition = build([["항만", "(오탁방지막 설치)"], ["0.5%", "0.3%"]])

    updated, splits = split_stacked_rows(document, recognition, [])

    assert splits == []
    assert updated is recognition
    assert document.tables[0].data.num_rows == 2


def test_misaligned_lines_are_not_split() -> None:
    """
    같은 순번 줄의 세로 위치가 칸마다 줄 높이의 절반 넘게 어긋나면 나누지 않는다.

    :return: 없음.
    """

    document, recognition = build([["1,200", "830"], ["3.5", "2.1"]], offsets=[0.0, 10.0])

    _, splits = split_stacked_rows(document, recognition, [])

    assert splits == []


def test_different_line_counts_are_not_split() -> None:
    """
    칸마다 줄 수가 다르면 실제 행 대응을 알 수 없어 나누지 않는다.

    :return: 없음.
    """

    document, recognition = build([["1,200", "830", "75"], ["3.5", "2.1"]])

    _, splits = split_stacked_rows(document, recognition, [])

    assert splits == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1,234", True), ("(12.5)", True), ("△3.2%", True), ("-", False), ("12명", False)],
)
def test_numeric_line(text: str, expected: bool) -> None:
    """
    숫자 값 줄 판정이 숫자와 구분 기호만 허용하는지 확인한다.

    :param text: 줄 문구.
    :param expected: 기대 판정.
    :return: 없음.
    """

    assert numeric_line(text) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2, 403.5", "2,403.5"),
        ("합계 1, 234", "합계 1,234"),
        ("128, 130, 131", None),
        ("1, 2", None),
        ("2,403", None),
    ],
)
def test_join_spaced_thousands(text: str, expected: str | None) -> None:
    """
    쉼표 공백이 한 번뿐인 천 단위 숫자만 붙이고 목록은 그대로 둔다.

    :param text: 줄 문구.
    :param expected: 바뀐 문구 또는 None.
    :return: 없음.
    """

    assert join_spaced_thousands(text) == expected


def test_table_number_spaces_keep_original_text() -> None:
    """
    표 셀 줄의 숫자 공백을 지우면 셀 문구를 다시 만들고 변경 전 문구를 보존한다.

    :return: 없음.
    """

    document, recognition = build([["서울"], ["2, 403.5"]])

    updated, refs = remove_table_number_spaces(document, recognition)

    assert refs == ["#/tables/0/data/table_cells/1"]
    assert document.tables[0].data.table_cells[1].text == "2,403.5"
    line = [line for line in updated.selected_lines if line.text == "2,403.5"][0]
    assert line.original_text == "2, 403.5"
    updated.validate_document(document)
