"""
문서 텍스트 직렬화가 본문은 Markdown으로, 표는 병합·머리글을 보존한 HTML로 쓰는지 검사한다.
"""

from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel

from worker.document_text import serialize_document_text


def merged_table_document() -> DoclingDocument:
    """
    제목 한 개와 첫 행 머리글이 두 열에 걸친 2x2 표를 가진 합성 문서를 만든다.

    :return: 공개 합성 문서.
    """

    document = DoclingDocument(name="merged table")
    document.add_text(label=DocItemLabel.TEXT, text="표 앞 문단")
    cells = [
        TableCell(
            text="구분",
            row_span=1,
            col_span=2,
            start_row_offset_idx=0,
            end_row_offset_idx=1,
            start_col_offset_idx=0,
            end_col_offset_idx=2,
            column_header=True,
        ),
        TableCell(
            text="가",
            start_row_offset_idx=1,
            end_row_offset_idx=2,
            start_col_offset_idx=0,
            end_col_offset_idx=1,
        ),
        TableCell(
            text="나",
            start_row_offset_idx=1,
            end_row_offset_idx=2,
            start_col_offset_idx=1,
            end_col_offset_idx=2,
        ),
    ]
    document.add_table(data=TableData(num_rows=2, num_cols=2, table_cells=cells))

    return document


def test_tables_keep_spans_and_headers_while_text_stays_markdown() -> None:
    """
    병합 머리글은 한 번만 colspan으로 쓰고 일반 셀은 td로 쓰며 본문 문단은 그대로 둔다.

    :return: 없음.
    """

    text = serialize_document_text(merged_table_document())

    assert "표 앞 문단" in text
    assert 'colspan="2"' in text
    assert text.count("구분") == 1
    assert "<th" in text
    assert "<td>가</td>" in text
    assert "|" not in text


def test_serialization_is_repeatable_and_does_not_mutate_document() -> None:
    """
    같은 문서는 같은 문자열을 만들고 원래 구조 JSON을 바꾸지 않는다.

    :return: 없음.
    """

    document = merged_table_document()
    before = document.model_dump_json()

    assert serialize_document_text(document) == serialize_document_text(document)
    assert document.model_dump_json() == before
