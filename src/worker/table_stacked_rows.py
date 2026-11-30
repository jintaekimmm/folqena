"""
표 구조 모델이 여러 실제 행을 한 행으로 묶은 경우를 선택 줄 좌표로 확인해 행을 나눈다.

행 구분선이 없는 표에서 TableFormer가 행 여러 개를 한 행으로 예측하면, 각 칸에 실제 줄이 여러 개
쌓인다(예: 숫자 열 전체가 한 칸). 한 행의 문구 있는 칸이 모두 같은 줄 수 K(2 이상)를 갖고,
같은 순번 줄의 세로 중심이 칸끼리 맞고, 적어도 두 칸의 모든 줄이 숫자 값일 때만
그 행을 K개로 나눈다.
긴 문구가 줄바꿈된 칸(숫자 칸 없음)은 나누지 않는다. 글자는 바꾸지 않는다.

기존 셀 참조(`table_cells/<번호>`)를 바꾸지 않도록 원래 셀은 첫 줄을 맡고,
나머지 줄은 표 끝에 새 셀로 추가한다. 새 셀 위치는 선택 줄 다각형에서 만든다.
"""

from dataclasses import dataclass

from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table import TableItem
from docling_core.types.doc.items.table.table_data import TableCell

from domain.common.recognition import RecognitionLine, RecognitionResult

STACKED_ROW_POLICY = "aligned_numeric_stacked_rows_v1"
MIN_TEXT_CELLS = 2
# 숫자 칸 하나만 요구하면 옆 칸의 줄바꿈된 긴 문구 행을 잘못 나눈 사례가 있어 두 칸을 요구한다.
MIN_NUMERIC_CELLS = 2
MIN_STACKED_LINES = 2
MAX_STACKED_LINES = 60
# 같은 순번 줄의 세로 중심 차이가 줄 높이(칸 중 최소)의 이 배수 이하여야 같은 실제 행으로 본다.
ROW_CENTER_TOLERANCE = 0.5
NUMERIC_SYMBOLS = ",.-%△▲()+ "


@dataclass(frozen=True)
class StackedRowSplit:
    """
    나눈 행 하나의 원문 없는 근거다.
    """

    page_no: int
    table_ref: str
    row: int
    lines: int
    text_cells: int


def numeric_line(text: str) -> bool:
    """
    숫자와 숫자 구분 기호(쉼표·소수점·부호·백분율·괄호·증감 기호)로만 된 줄인지 확인한다.

    :param text: 한 줄 문구.
    :return: 숫자가 하나 이상 있고 다른 글자가 없으면 True.
    """

    digits = [character for character in text if character not in NUMERIC_SYMBOLS]
    return bool(digits) and all(character.isdigit() for character in digits)


def line_center_height(line: RecognitionLine) -> tuple[float, float]:
    """
    선택 줄 다각형의 세로 중심과 높이를 구한다.

    :param line: 페이지 좌상단 좌표의 선택 줄.
    :return: (세로 중심, 높이).
    """

    ys = [y for _, y in line.polygon]
    return (min(ys) + max(ys)) / 2, max(ys) - min(ys)


def line_box(line: RecognitionLine) -> BoundingBox:
    """
    선택 줄 다각형을 감싸는 좌상단 기준 상자를 만든다.

    :param line: 선택 줄.
    :return: 셀 위치로 쓸 상자.
    """

    xs = [x for x, _ in line.polygon]
    ys = [y for _, y in line.polygon]

    return BoundingBox(l=min(xs), t=min(ys), r=max(xs), b=max(ys), coord_origin=CoordOrigin.TOPLEFT)


def stacked_line_count(
    cells: list[tuple[int, TableCell]], lines: dict[int, list[RecognitionLine]]
) -> int:
    """
    한 행의 문구 있는 칸들이 나눌 조건을 만족하면 줄 수 K를, 아니면 0을 반환한다.

    :param cells: (셀 번호, 셀) 목록. 모두 문구가 있고 한 행만 차지한다.
    :param lines: 셀 번호별 선택 줄(문구 순서).
    :return: 나눌 줄 수 K 또는 0.
    """

    if len(cells) < MIN_TEXT_CELLS:
        return 0

    counts = set()
    for index, cell in cells:
        cell_lines = lines.get(index, [])
        if not cell_lines or any(line.text_joiner != "\n" for line in cell_lines):
            return 0

        if "\n".join(line.text for line in cell_lines) != cell.text:
            return 0

        counts.add(len(cell_lines))

    if len(counts) != 1:
        return 0

    count = counts.pop()
    if not MIN_STACKED_LINES <= count <= MAX_STACKED_LINES:
        return 0

    numeric_cells = sum(all(numeric_line(line.text) for line in lines[index]) for index, _ in cells)
    if numeric_cells < MIN_NUMERIC_CELLS:
        return 0

    for index, _ in cells:
        centers = [line_center_height(line)[0] for line in lines[index]]
        if any(lower <= upper for upper, lower in zip(centers, centers[1:], strict=False)):
            return 0

    for position in range(count):
        measures = [line_center_height(lines[index][position]) for index, _ in cells]
        centers = [center for center, _ in measures]
        height = min(height for _, height in measures)
        if height <= 0 or max(centers) - min(centers) > ROW_CENTER_TOLERANCE * height:
            return 0

    return count


def split_table(
    table: TableItem,
    lines: dict[int, list[RecognitionLine]],
    moved: dict[str, tuple[str, RecognitionLine]],
) -> list[tuple[int, int, int]]:
    """
    한 표에서 조건을 만족하는 행을 아래쪽부터 나누고 표 셀·줄 이동 계획을 갱신한다.

    :param table: 수정할 표.
    :param lines: 셀 번호별 선택 줄.
    :param moved: 새 셀로 옮길 선택 줄 id → (새 셀 참조, 줄). 이 함수가 채운다.
    :return: 나눈 (원래 행, 줄 수, 문구 칸 수) 목록.
    """

    data = table.data
    cells = list(data.table_cells)
    rows = data.num_rows
    splits = []

    for row in range(rows - 1, -1, -1):
        own = [
            (index, cell)
            for index, cell in enumerate(cells)
            if cell.start_row_offset_idx == row and cell.end_row_offset_idx == row + 1
        ]
        text_cells = [(index, cell) for index, cell in own if cell.text.strip()]
        # 새 셀 위치는 좌상단 기준 선택 줄 좌표로 만들므로 다른 기준의 셀이 있으면 나누지 않는다.
        mixed_origin = any(
            cell.bbox is not None and cell.bbox.coord_origin != CoordOrigin.TOPLEFT
            for _, cell in own
        )
        count = 0 if mixed_origin else stacked_line_count(text_cells, lines)
        if count == 0:
            continue

        own_indices = {index for index, _ in own}
        added: list[TableCell] = []
        for index, cell in enumerate(cells):
            if index in own_indices:
                cell_lines = lines.get(index, [])
                for position in range(1, count):
                    text = cell_lines[position].text if cell_lines else ""
                    box = line_box(cell_lines[position]) if cell_lines else cell.bbox
                    added.append(
                        cell.model_copy(
                            update={
                                "text": text,
                                "bbox": box,
                                "start_row_offset_idx": row + position,
                                "end_row_offset_idx": row + position + 1,
                                "row_span": 1,
                            }
                        )
                    )
                    if cell_lines:
                        new_ref = f"{table.self_ref}/data/table_cells/{len(cells) + len(added) - 1}"
                        moved[cell_lines[position].id] = (new_ref, cell_lines[position])

                update: dict[str, object] = {}
                if cell_lines:
                    update = {"text": cell_lines[0].text, "bbox": line_box(cell_lines[0])}

                cells[index] = cell.model_copy(update=update)
            elif cell.start_row_offset_idx <= row < cell.end_row_offset_idx:
                cells[index] = cell.model_copy(
                    update={
                        "end_row_offset_idx": cell.end_row_offset_idx + count - 1,
                        "row_span": cell.row_span + count - 1,
                    }
                )
            elif cell.start_row_offset_idx > row:
                cells[index] = cell.model_copy(
                    update={
                        "start_row_offset_idx": cell.start_row_offset_idx + count - 1,
                        "end_row_offset_idx": cell.end_row_offset_idx + count - 1,
                    }
                )

        for cell_index in own_indices:
            lines.pop(cell_index, None)

        cells.extend(added)
        rows += count - 1
        splits.append((row, count, len(text_cells)))

    data.table_cells = cells
    data.num_rows = rows

    return splits


def split_stacked_rows(
    document: DoclingDocument,
    recognition: RecognitionResult,
    items: list[dict[str, object]],
) -> tuple[RecognitionResult, list[StackedRowSplit]]:
    """
    모든 단일 페이지 표에서 쌓인 행을 나누고 선택 줄 참조와 셀 점수 근거를 함께 옮긴다.

    문서 표는 제자리에서 바꾼다. 셀 점수 근거(items)는 새 셀 참조로 줄 점수를 추가한다.

    :param document: 조립 중인 구조 문서.
    :param recognition: 문서와 정확히 일치하는 선택 줄 결과.
    :param items: 셀·본문별 OCR 점수 근거. 새 셀 항목을 추가한다.
    :return: 새 선택 줄 참조를 반영한 인식 결과와 나눈 행 근거.
    """

    by_ref: dict[str, list[RecognitionLine]] = {}
    for line in recognition.selected_lines:
        if line.item_ref is not None:
            by_ref.setdefault(line.item_ref, []).append(line)

    moved: dict[str, tuple[str, RecognitionLine]] = {}
    evidence = []

    for table in document.tables:
        if len(table.prov) != 1:
            continue

        prefix = f"{table.self_ref}/data/table_cells/"
        lines = {
            int(ref.removeprefix(prefix)): cell_lines
            for ref, cell_lines in by_ref.items()
            if ref.startswith(prefix)
        }
        for row, count, text_cells in split_table(table, lines, moved):
            evidence.append(
                StackedRowSplit(
                    page_no=table.prov[0].page_no,
                    table_ref=table.self_ref,
                    row=row,
                    lines=count,
                    text_cells=text_cells,
                )
            )

    if not moved:
        return recognition, evidence

    sources = {str(item["ref"]): item for item in items if "ref" in item}
    selected = []

    for line in recognition.selected_lines:
        if line.id not in moved:
            selected.append(line)
            continue

        new_ref, _ = moved[line.id]
        selected.append(
            line.model_copy(update={"item_ref": new_ref, "id": f"selected:{new_ref}:0"})
        )
        source = sources.get(str(line.item_ref))
        if source is not None and line.confidence is not None:
            items.append({**source, "ref": new_ref, "confidence": line.confidence})

    updated = RecognitionResult.model_validate(
        recognition.model_dump() | {"selected_lines": [line.model_dump() for line in selected]}
    )

    return updated, evidence
