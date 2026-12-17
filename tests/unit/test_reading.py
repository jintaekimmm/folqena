"""
줄·문단 조립이 다른 단·셀·제목·페이지를 합치지 않고 본문과 참조를 보존하는지 검사한다.
"""

import json

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.text import TextItem
from docling_core.types.doc.labels import DocItemLabel

from domain.common.reading import ReadingResult, adjacent_paragraph_lines, build_reading_result
from tests.fixtures.recognition import recognition_fixture
from worker.documents import ParsedResultGate
from worker.result_view import add_view_fields


def add_line(
    document: DoclingDocument, text: str, left: float, top: float, page: int = 1
) -> TextItem:
    """
    독립된 정답 위치에 고정 높이의 공개 합성 본문 줄을 추가한다.

    :param document: 합성 문서.
    :param text: 공개 합성 문구.
    :param left: 왼쪽 포인트 좌표.
    :param top: 위쪽 포인트 좌표.
    :param page: 실제 페이지 번호.
    :return: 새 본문 항목.
    """

    item = document.add_text(
        label=DocItemLabel.TEXT,
        text=text,
        prov=ProvenanceItem(
            page_no=page,
            charspan=(0, len(text)),
            bbox=BoundingBox(
                l=left, t=top, r=left + 150, b=top + 10, coord_origin=CoordOrigin.TOPLEFT
            ),
        ),
    )
    assert isinstance(item, TextItem)

    return item


def test_adjacent_body_lines_merge_but_columns_and_page_boundaries_remain() -> None:
    """
    두 인접 줄만 문단으로 묶고 다른 단과 다음 페이지 문구는 분리하는지 검사한다.

    :return: 없음.
    """

    document = DoclingDocument(name="public paragraphs")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    document.add_page(page_no=2, size=Size(width=600, height=800))
    first = add_line(document, "FIRST LINE", 20, 20)
    second = add_line(document, "SECOND LINE", 20, 34)
    column = add_line(document, "RIGHT COLUMN", 320, 34)
    next_page = add_line(document, "NEXT PAGE", 320, 48, page=2)
    original = document.model_dump_json()
    result = build_reading_result(document)
    assert [block.text for block in result.blocks] == [
        "FIRST LINE SECOND LINE",
        "RIGHT COLUMN",
        "NEXT PAGE",
    ]
    assert result.blocks[0].source_refs == [first.self_ref, second.self_ref]
    assert result.blocks[1].source_refs == [column.self_ref]
    assert result.blocks[2].source_refs == [next_page.self_ref]
    assert result.blocks[0].assembly == "adjacent_text"
    assert document.model_dump_json() == original


@pytest.mark.parametrize("boundary", ["same_row", "indent", "large_gap", "parent", "title"])
def test_paragraph_boundaries_are_not_bridged(boundary: str) -> None:
    """
    같은 높이·들여쓰기·큰 공백·다른 부모·제목 경계를 임의로 합치지 않는다.

    :param boundary: 독립적으로 확인할 조립 경계.
    :return: 없음.
    """

    document = DoclingDocument(name="public boundary")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    first = add_line(document, "FIRST", 20, 20)
    second = add_line(document, "SECOND", 20, 34)

    if boundary == "same_row":
        second.prov[0].bbox.t, second.prov[0].bbox.b = 20, 30
    elif boundary == "indent":
        second.prov[0].bbox.l = 35
    elif boundary == "large_gap":
        second.prov[0].bbox.t, second.prov[0].bbox.b = 60, 70
    elif boundary == "parent":
        second.parent = document.add_group(name="separate").get_ref()
    else:
        heading = document.add_heading(text="HEADING", level=2)
        assert build_reading_result(document).blocks[-1].heading_level == 2
        assert not adjacent_paragraph_lines(second, heading, document)
        return

    assert not adjacent_paragraph_lines(first, second, document)


def test_table_cells_and_unlocated_text_are_preserved_once() -> None:
    """
    줄 위치 없는 본문과 여러 줄/빈 셀을 보존하고 셀을 본문 문단에 섞지 않는다.

    :return: 없음.
    """

    document, recognition = recognition_fixture()
    result = build_reading_result(document, recognition)
    assert [block.kind for block in result.blocks] == ["text", "table"]
    assert result.blocks[0].text == "UNLOCATED TEXT"
    assert result.blocks[1].line_ids == [line.id for line in recognition.selected_lines]
    assert result.blocks[1].source_refs == [document.tables[0].self_ref]
    assert len(document.tables[0].data.table_cells) == 2
    result.validate_document(document, recognition)


def test_view_derives_legacy_reading_and_keeps_its_source() -> None:
    """
    읽기 본문이 없는 이전 결과에는 조립해 더하고, 다시 처리해도 그 출처와 문서 본문을 유지한다.

    :return: 없음.
    """

    document, recognition = recognition_fixture()
    payload = {
        "schema_version": 3,
        "quality": {"status": "needs_review"},
        "document": document.export_to_dict(),
        "recognition": recognition.model_dump(mode="json"),
    }
    source = json.dumps(payload).encode()
    derived = json.loads(add_view_fields(source))
    assert "reading" not in json.loads(source)
    assert derived["reading_source"] == "derived"
    assert derived["document"] == payload["document"]
    repeated = json.loads(add_view_fields(json.dumps(derived).encode()))
    assert repeated == derived
    del derived["reading_source"]
    stored = json.loads(add_view_fields(json.dumps(derived).encode()))
    assert stored["reading_source"] == "stored"
    assert ParsedResultGate.model_validate(stored).reading is not None
    stored["reading"]["blocks"][0]["text"] = "FABRICATED"

    with pytest.raises(ValueError, match="READING_DOCUMENT_DIFFERS"):
        add_view_fields(json.dumps(stored).encode())

    with pytest.raises(ValueError, match="READING_DOCUMENT_DIFFERS"):
        ReadingResult.model_validate(stored["reading"]).validate_document(document, recognition)
