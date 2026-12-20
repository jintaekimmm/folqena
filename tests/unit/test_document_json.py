"""
저장하는 문서 JSON에서 기본값인 표 항목을 빼도 다시 읽으면 같은 문서인지 확인한다.
"""

from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData

from worker.document_json import document_fields


def test_defaults_are_left_out_and_restored() -> None:
    """
    기본값과 grid는 저장하지 않고, 병합·머리글 칸의 값은 남으며, 다시 읽으면 같은 문서인지 본다.

    :return: 없음.
    """

    merged = TableCell(
        text="합계",
        row_span=2,
        column_header=True,
        start_row_offset_idx=0,
        end_row_offset_idx=2,
        start_col_offset_idx=0,
        end_col_offset_idx=1,
    )
    plain = TableCell(
        text="0",
        start_row_offset_idx=0,
        end_row_offset_idx=1,
        start_col_offset_idx=1,
        end_col_offset_idx=2,
    )
    document = DoclingDocument(name="table")
    document.add_table(TableData(num_rows=2, num_cols=2, table_cells=[merged, plain]))

    fields = document_fields(document)

    data = fields["tables"][0]["data"]
    assert "grid" not in data
    assert data["table_cells"][0]["row_span"] == 2
    assert data["table_cells"][0]["column_header"] is True
    assert data["table_cells"][1] == {
        "text": "0",
        "start_row_offset_idx": 0,
        "end_row_offset_idx": 1,
        "start_col_offset_idx": 1,
        "end_col_offset_idx": 2,
    }
    assert DoclingDocument.model_validate(fields) == document
