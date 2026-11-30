"""
실제 문서 없이 두 줄 셀·빈 셀·줄 위치가 없는 문구의 공통 계약을 만든다.
"""

from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel

from domain.common.recognition import (
    RecognitionLine,
    RecognitionPage,
    RecognitionResult,
    UnlocatedText,
)


def recognition_fixture() -> tuple[DoclingDocument, RecognitionResult]:
    """
    두 텍스트 줄과 빈 셀이 있는 표를 실제 좌표와 참조로 구성한다.

    :return: 합성 Docling 문서와 선택 줄/위치 없음 계약.
    """

    document = DoclingDocument(name="public recognition fixture")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    missing = document.add_text(label=DocItemLabel.TEXT, text="UNLOCATED TEXT")
    box = BoundingBox(l=20, t=20, r=500, b=300, coord_origin=CoordOrigin.TOPLEFT)
    table = document.add_table(
        data=TableData(
            num_rows=1,
            num_cols=2,
            table_cells=[
                TableCell(
                    text="FIRST\nSECOND",
                    bbox=box,
                    start_row_offset_idx=0,
                    end_row_offset_idx=1,
                    start_col_offset_idx=0,
                    end_col_offset_idx=1,
                ),
                TableCell(
                    text="",
                    bbox=box.model_copy(update={"l": 500, "r": 580}),
                    start_row_offset_idx=0,
                    end_row_offset_idx=1,
                    start_col_offset_idx=1,
                    end_col_offset_idx=2,
                ),
            ],
        ),
        prov=ProvenanceItem(page_no=1, bbox=box, charspan=(0, 0)),
    )
    raw = [
        RecognitionLine(
            id=f"raw:1:{i}",
            page_no=1,
            text=text,
            polygon=[(40.0, y), (140.0, y), (140.0, y + 20), (40.0, y + 20)],
            confidence=0.97,
            source="page_ocr",
            geometry_source="ocr_detector",
            selection_reason="page_result",
        )
        for i, (text, y) in enumerate((("FIRST", 40.0), ("SECOND", 100.0)))
    ]
    selected = [
        line.model_copy(
            update={
                "id": f"selected:{i}",
                "item_ref": f"{table.self_ref}/data/table_cells/0",
                "source": "cell_ocr",
                "geometry_source": "ink_projection",
                "selection_reason": "cell_input",
                "related_raw_ids": [line.id],
            }
        )
        for i, line in enumerate(raw)
    ]

    return document, RecognitionResult(
        pages=[RecognitionPage(page_no=1, width=600.0, height=800.0)],
        raw_lines=raw,
        selected_lines=selected,
        unlocated=[UnlocatedText(item_ref=missing.self_ref, reason="no_line_geometry")],
    )
