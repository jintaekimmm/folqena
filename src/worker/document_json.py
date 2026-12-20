"""
분석 결과에 저장할 문서 JSON을 만든다. 다시 계산되거나 기본값인 표 항목은 빼서 결과 크기를 줄인다.
"""

from typing import Any

from docling_core.types.doc.document import DoclingDocument

# 결과에 적지 않는 표 칸의 기본값(docling_core TableCell). 읽을 때 같은 값으로 채워진다.
CELL_DEFAULTS: dict[str, Any] = {
    "bbox": None,
    "row_span": 1,
    "col_span": 1,
    "column_header": False,
    "row_header": False,
    "row_section": False,
    "fillable": False,
}


def document_fields(document: DoclingDocument) -> dict[str, Any]:
    """
    결과에 저장할 문서 JSON을 만든다.

    표의 grid는 칸 목록(table_cells)으로 다시 계산되는 값이다. 함께 저장하면 표가 큰 문서의 결과가
    두 배가 되므로 뺀다. 칸에서 DoclingDocument가 다시 채우는 기본값도 뺀다. 그래야 결과 크기 상한
    안에 더 긴 표를 담는다. 글자와 시작·끝 번호는 항상 남긴다.

    :param document: 변환을 마친 문서.
    :return: JSON으로 쓸 수 있는 값.
    """

    fields = document.export_to_dict()
    for table in fields["tables"]:
        data = table["data"]
        data.pop("grid", None)
        data["table_cells"] = [without_cell_defaults(cell) for cell in data["table_cells"]]

    return fields


def without_cell_defaults(cell: dict[str, Any]) -> dict[str, Any]:
    """
    표 칸에서 값이 기본값과 같은 항목을 뺀다.

    :param cell: 저장할 표 칸 하나.
    :return: 병합·머리글 등 기본값과 다른 항목과 글자·위치만 남긴 칸.
    """

    return {
        name: value
        for name, value in cell.items()
        if name not in CELL_DEFAULTS or value != CELL_DEFAULTS[name]
    }
