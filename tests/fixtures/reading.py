"""
본문 두 줄·다른 단·제목·여러 줄 셀·빈 셀·그림의 공개 구조 정답을 만든다.
"""

from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel

from domain.common.reading import ReadingResult, build_reading_result
from domain.common.recognition import RecognitionLine, RecognitionPage, RecognitionResult


def provenance(left: float, top: float, right: float, bottom: float) -> ProvenanceItem:
    """
    실제 합성 페이지 안의 좌상단 사각형을 만든다.

    :param left: 왼쪽 좌표.
    :param top: 위쪽 좌표.
    :param right: 오른쪽 좌표.
    :param bottom: 아래쪽 좌표.
    :return: 첫 페이지의 합성 출처.
    """
    return ProvenanceItem(
        page_no=1,
        charspan=(0, 0),
        bbox=BoundingBox(l=left, t=top, r=right, b=bottom, coord_origin=CoordOrigin.TOPLEFT),
    )


def reading_fixture() -> tuple[DoclingDocument, RecognitionResult, ReadingResult]:
    """
    독립된 셀/단 경계와 본문 두 줄의 문단 연결을 가진 공개 문서를 구성한다.

    :return: 구조·선택 줄·같은 참조에서 조립한 본문.
    """
    document = DoclingDocument(name="public reading fixture")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    heading = document.add_heading(text="PUBLIC HEADING", level=2, prov=provenance(20, 20, 200, 40))
    first = document.add_text(
        label=DocItemLabel.TEXT, text="FIRST LINE", prov=provenance(20, 80, 170, 90)
    )
    second = document.add_text(
        label=DocItemLabel.TEXT, text="SECOND LINE", prov=provenance(20, 94, 170, 104)
    )
    column = document.add_text(
        label=DocItemLabel.TEXT, text="RIGHT COLUMN", prov=provenance(320, 94, 470, 104)
    )
    table = document.add_table(
        data=TableData(
            num_rows=1,
            num_cols=2,
            table_cells=[
                TableCell(
                    text="FIELD\nVALUE",
                    bbox=provenance(20, 200, 300, 300).bbox,
                    start_row_offset_idx=0,
                    end_row_offset_idx=1,
                    start_col_offset_idx=0,
                    end_col_offset_idx=1,
                ),
                TableCell(
                    text="",
                    bbox=provenance(300, 200, 580, 300).bbox,
                    start_row_offset_idx=0,
                    end_row_offset_idx=1,
                    start_col_offset_idx=1,
                    end_col_offset_idx=2,
                ),
            ],
        ),
        prov=provenance(20, 200, 580, 300),
    )
    document.add_picture(prov=provenance(320, 400, 550, 550))
    caption = document.add_text(
        label=DocItemLabel.CAPTION, text="PUBLIC CAPTION", prov=provenance(320, 560, 550, 575)
    )
    sources = [
        (item.self_ref, item.text, item.prov[0])
        for item in (heading, first, second, column, caption)
    ]
    sources += [
        (f"{table.self_ref}/data/table_cells/0", "FIELD", provenance(40, 220, 130, 230)),
        (f"{table.self_ref}/data/table_cells/0", "VALUE", provenance(40, 250, 130, 260)),
    ]
    raw = []
    selected = []

    for index, (ref, text, prov) in enumerate(sources):
        box = prov.bbox
        line = RecognitionLine(
            id=f"raw:{index}",
            page_no=1,
            text=text,
            source="native_text",
            geometry_source="native_text",
            selection_reason="native_text",
            polygon=[
                (float(box.l), float(box.t)),
                (float(box.r), float(box.t)),
                (float(box.r), float(box.b)),
                (float(box.l), float(box.b)),
            ],
        )
        raw.append(line)
        selected.append(
            line.model_copy(
                update={"id": f"selected:{index}", "item_ref": ref, "related_raw_ids": [line.id]}
            )
        )

    recognition = RecognitionResult(
        pages=[RecognitionPage(page_no=1, width=600.0, height=800.0)],
        raw_lines=raw,
        selected_lines=selected,
    )
    recognition.validate_document(document)

    return document, recognition, build_reading_result(document, recognition)
