"""
원래 OCR 관찰과 선택된 줄의 위치를 Docling 본문·셀 참조에 연결한다.
"""

from collections import Counter
from pathlib import Path

from docling.datamodel.base_models import Page
from docling_core.types.doc.base import BoundingBox
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.page import TextCell
from pydantic import TypeAdapter

from domain.common.line_matching import (
    MAX_RAW_WINDOW_LINES as MAX_RAW_WINDOW_LINES,
)
from domain.common.line_matching import (
    MIN_LOCATION_OVERLAP as MIN_LOCATION_OVERLAP,
)
from domain.common.line_matching import (
    LineRegion as LineRegion,
)
from domain.common.line_matching import (
    line_region as line_region,
)
from domain.common.line_matching import (
    regions_overlap as regions_overlap,
)
from domain.common.line_matching import (
    related_raw_lines as related_raw_lines,
)
from domain.common.line_matching import (
    unique_raw_window as unique_raw_window,
)
from domain.common.recognition import (
    RecognitionLine,
    RecognitionPage,
    RecognitionResult,
    UnlocatedText,
)
from worker.cell_recognition import CellRecognition
from worker.ocr import PDFOCR

LINE_LINKING_POLICY = "unique_raw_window_v2"
MAX_LOCATION_COMPARISONS = 2_000_000


def link_unlocated_lines(
    targets: dict[str, tuple[str, int, BoundingBox]],
    raw: list[RecognitionLine],
    selected: list[RecognitionLine],
    unlocated: list[UnlocatedText],
) -> tuple[list[RecognitionLine], list[UnlocatedText]]:
    """
    위치 없는 문구에 유일한 원래 줄 구간을 연결하고 기존/신규 항목의 영역 중첩을 거절한다.

    모든 신규 후보를 먼저 대조해 같은 위치를 요구하는 항목 중 하나를 임의로 고르지 않는다.
    작은 영역의 80% 이상이 포함/중첩되거나 예상 비교 수가 상한을 넘으면 연결하지 않는다.
    기존 선택 줄·원래 관찰·최종 문구와 입력 목록은 수정하지 않는다.

    :param targets: 실제 항목 참조별 최종 문구·페이지·항목 영역.
    :param raw: 원래 OCR/내장 줄.
    :param selected: 이미 연결된 선택 줄.
    :param unlocated: 현재 위치 없는 항목과 원인.
    :return: 기존 줄을 보존하고 새 연결을 추가한 목록과 남은 위치 없는 항목.
    """

    proposals: dict[str, list[RecognitionLine]] = {}
    proposed_count = 0

    for item in unlocated:
        if item.reason != "raw_text_differs" or item.item_ref not in targets:
            continue

        text, page_no, box = targets[item.item_ref]
        match = unique_raw_window(related_raw_lines(raw, page_no, box), text)
        if match is None:
            continue

        lines, joiner = match
        proposed_count += len(lines)
        if proposed_count * (len(selected) + proposed_count) > MAX_LOCATION_COMPARISONS:
            return list(selected), list(unlocated)

        proposals[item.item_ref] = [
            line.model_copy(
                update={
                    "id": f"selected:{item.item_ref}:{index}",
                    "item_ref": item.item_ref,
                    "text_joiner": joiner,
                    "related_raw_ids": [line.id],
                    "selection_reason": "exact_raw_match",
                }
            )
            for index, line in enumerate(lines)
        ]

    proposed_regions = [line_region(line) for lines in proposals.values() for line in lines]
    occupied = [line_region(line) for line in selected]
    claims = Counter(proposed_regions)
    result = list(selected)
    remaining = []

    for item in unlocated:
        lines = proposals.get(item.item_ref, [])
        regions = [line_region(line) for line in lines]
        if not regions or any(
            claims[region] != 1
            or any(regions_overlap(region, existing) for existing in occupied)
            or sum(regions_overlap(region, other) for other in proposed_regions) != 1
            for region in regions
        ):
            remaining.append(item)
        else:
            result.extend(lines)

    return result, remaining


def box_polygon(box: BoundingBox) -> list[tuple[float, float]]:
    """
    좌상단 사각형의 네 꼭짓점을 순서대로 반환한다.

    :param box: 좌상단 원점의 사각형.
    :return: 시계 방향 네 점.
    """

    return [(box.l, box.t), (box.r, box.t), (box.r, box.b), (box.l, box.b)]


def visible_polygon(
    points: list[tuple[float, float]], width: float, height: float
) -> list[tuple[float, float]] | None:
    """
    원본 페이지의 표시 범위로 점을 제한하고 완전히 페이지 밖인 영역은 제외한다.

    :param points: 원본 포인트 좌표의 네 점.
    :param width: 페이지 너비.
    :param height: 페이지 높이.
    :return: 표시 가능한 네 점. 너비나 높이가 0이면 None.
    """

    polygon = [(min(width, max(0.0, x)), min(height, max(0.0, y))) for x, y in points]
    if len({x for x, _ in polygon}) < 2 or len({y for _, y in polygon}) < 2:
        return None

    return polygon


def native_cell_lines(
    cells: list[TextCell], page: Page, cell_index: int, table_id: int
) -> list[dict[str, object]]:
    """
    내장 텍스트의 실제 줄 좌표를 보존하며 OCR 점수를 만들지 않는다.

    :param cells: 셀 안에 포함된 기존 PDF 텍스트.
    :param page: 크기와 번호가 있는 페이지.
    :param cell_index: 현재 표의 셀 순번.
    :param table_id: 현재 페이지의 표 예측 ID.
    :return: JSON으로 보존할 내장 텍스트 줄 목록.
    :raises ValueError: 페이지 크기가 없는 경우.
    """

    if page.size is None:
        raise ValueError("RECOGNITION_PAGE_SIZE_REQUIRED")

    result = []
    for index, cell in enumerate(cells):
        if not cell.text.strip():
            continue

        bounds = cell.rect.to_bounding_box().to_top_left_origin(page_height=page.size.height)
        polygon = visible_polygon(box_polygon(bounds), page.size.width, page.size.height)
        if polygon is not None:
            result.append(
                RecognitionLine(
                    id=f"cell:{page.page_no}:{table_id}:{cell_index}:{index}",
                    page_no=page.page_no,
                    text=cell.text,
                    polygon=polygon,
                    source="native_text",
                    geometry_source="native_text",
                    selection_reason="native_text",
                    text_joiner=" ",
                ).model_dump(mode="json")
            )

    return result


def cell_result_lines(
    result: CellRecognition,
    box: BoundingBox,
    size: tuple[int, int],
    page_no: int,
    cell_index: int,
    table_id: int,
) -> list[dict[str, object]]:
    """
    셀 내부 잉크 투영 영역을 원본 좌표로 옮기고 선택 전후 문구를 보존한다.

    :param result: 기존 알고리즘의 셀 본문과 줄별 결과.
    :param box: 실제 셀 crop의 좌상단 포인트 영역.
    :param size: 실제 crop 이미지의 픽셀 너비·높이.
    :param page_no: 원본 페이지 번호.
    :param cell_index: 현재 표 셀 순번.
    :param table_id: 현재 페이지 표 예측 ID.
    :return: 검출 모델 좌표와 구분한 잉크 투영 줄 목록.
    """

    scale_x = (box.r - box.l) / size[0]
    scale_y = (box.b - box.t) / size[1]
    records = []

    for index, line in enumerate(result.lines):
        left, top, right, bottom = line.bounds
        polygon = [
            (box.l + x * scale_x, box.t + y * scale_y)
            for x, y in ((left, top), (right, top), (right, bottom), (left, bottom))
        ]
        records.append(
            RecognitionLine(
                id=f"cell:{page_no}:{table_id}:{cell_index}:{index}",
                page_no=page_no,
                text=line.text,
                confidence=line.confidence,
                polygon=polygon,
                source="cell_ocr",
                geometry_source="ink_projection",
                selection_reason="compact_consensus" if line.compact_selected else "cell_input",
                original_text=line.original_text,
                original_confidence=line.original_confidence,
            ).model_dump(mode="json")
        )

    return records


def raw_recognition_lines(
    document: DoclingDocument, evidence: Path, raw_pages: dict[int, list[TextCell]]
) -> list[RecognitionLine]:
    """
    새 OCR 다각형 근거와 기존 내장 텍스트를 합치고 없는 정밀 좌표를 만들지 않는다.

    :param document: 원본 페이지 크기를 보존한 문서.
    :param evidence: 작업별 모델 관찰 파일 경로.
    :param raw_pages: 기존 페이지 텍스트 근거.
    :return: 출처가 구별된 원래 관찰 줄 목록.
    """

    result: list[RecognitionLine] = []
    for page_no, cells in sorted(raw_pages.items()):
        path = evidence / f"raw-lines-{page_no}.json"
        exact = (
            TypeAdapter(list[RecognitionLine]).validate_json(path.read_bytes())
            if path.is_file()
            else []
        )
        result.extend(exact)
        size = document.pages[page_no].size
        for index, cell in enumerate(cells):
            if not cell.text.strip() or (cell.from_ocr and path.is_file()):
                continue

            bounds = cell.rect.to_bounding_box().to_top_left_origin(page_height=size.height)
            polygon = visible_polygon(box_polygon(bounds), size.width, size.height)
            if polygon is None:
                continue

            result.append(
                RecognitionLine(
                    id=f"raw:{page_no}:legacy:{index}",
                    page_no=page_no,
                    text=cell.text,
                    confidence=cell.confidence if cell.from_ocr else None,
                    polygon=polygon,
                    source="page_ocr" if cell.from_ocr else "native_text",
                    geometry_source="legacy_bbox" if cell.from_ocr else "native_text",
                    selection_reason="page_result" if cell.from_ocr else "native_text",
                )
            )

    return result


def selected_item_lines(
    ref: str,
    text: str,
    page_no: int,
    box: BoundingBox,
    raw: list[RecognitionLine],
    recorded: list[RecognitionLine] | None,
) -> list[RecognitionLine]:
    """
    문구와 정확히 일치하는 줄 근거만 항목에 연결하고 불일치는 위치 없음으로 남긴다.

    :param ref: 실제 Docling 본문 또는 표 셀 참조.
    :param text: 선택된 최종 문구.
    :param page_no: 원본 페이지 번호.
    :param box: 실제 항목 영역. 줄 좌표를 대신 만드는 데 사용하지 않는다.
    :param raw: 원래 관찰 목록.
    :param recorded: 셀/제목 재인식 때 보존한 실제 줄. 없으면 None.
    :return: 선택된 본문과 연결 가능한 실제 줄 목록. 불일치면 빈 목록.
    """

    related = related_raw_lines(raw, page_no, box)
    candidates = recorded if recorded is not None else related

    if not candidates:
        return []

    for joiner in ("\n", " ", ""):
        if joiner.join(line.text for line in candidates) == text:
            selected = []
            for index, line in enumerate(candidates):
                references = [value.id for value in related]
                if recorded is None:
                    references = [line.id]
                elif line.source == "page_ocr" and len(line.related_raw_ids) == 1:
                    if any(
                        value.id == line.related_raw_ids[0] and value.text == line.text
                        for value in related
                    ):
                        references = list(line.related_raw_ids)

                selected.append(
                    line.model_copy(
                        update={
                            "id": f"selected:{ref}:{index}",
                            "item_ref": ref,
                            "text_joiner": joiner,
                            "related_raw_ids": references,
                        }
                    )
                )

            return selected

    return []


def build_recognition_result(
    document: DoclingDocument,
    evidence: Path,
    raw_pages: dict[int, list[TextCell]],
    records: dict[tuple[int, tuple[float, ...]], dict[str, object]],
    headers: dict[str, dict[str, object]],
) -> RecognitionResult:
    """
    실제 줄 근거를 셀/본문에 연결하고 근거가 없는 문구를 별도 목록으로 남긴다.

    :param document: 원래 내용과 셀/문단 구조를 보존한 문서.
    :param evidence: 비공개 OCR 근거 디렉터리.
    :param raw_pages: 구조 조립 이전 텍스트 근거.
    :param records: 페이지와 셀 bbox로 찾는 재인식 기록.
    :param headers: 제목의 실제 재인식 근거.
    :return: 버전과 원본 좌표를 검증한 인식 결과.
    """

    raw = raw_recognition_lines(document, evidence, raw_pages)
    selected: list[RecognitionLine] = []
    unlocated: list[UnlocatedText] = []
    targets: list[tuple[str, str, int, BoundingBox, dict[str, object] | None]] = []

    for table in document.tables:
        if len(table.prov) != 1:
            for index, cell in enumerate(table.data.table_cells):
                if cell.text.strip():
                    unlocated.append(
                        UnlocatedText(
                            item_ref=f"{table.self_ref}/data/table_cells/{index}",
                            reason="no_line_geometry",
                        )
                    )

            continue

        page_no = table.prov[0].page_no
        height = document.pages[page_no].size.height
        for index, cell in enumerate(table.data.table_cells):
            ref = f"{table.self_ref}/data/table_cells/{index}"
            if not cell.text.strip():
                continue

            if cell.bbox is None:
                unlocated.append(UnlocatedText(item_ref=ref, reason="no_line_geometry"))
                continue

            box = cell.bbox.to_top_left_origin(page_height=height)
            key = tuple(round(v, 3) for v in (box.l, box.t, box.r, box.b))
            targets.append((ref, cell.text, page_no, box, records.get((page_no, key))))

    for item in document.texts:
        if not item.text.strip():
            continue

        if len(item.prov) != 1:
            unlocated.append(UnlocatedText(item_ref=item.self_ref, reason="no_line_geometry"))
            continue

        prov = item.prov[0]
        box = prov.bbox.to_top_left_origin(page_height=document.pages[prov.page_no].size.height)
        targets.append((item.self_ref, item.text, prov.page_no, box, headers.get(item.self_ref)))

    for ref, text, page_no, box, record in targets:
        lines = (
            TypeAdapter(list[RecognitionLine]).validate_python(record["lines"])
            if record and "lines" in record
            else None
        )
        found = selected_item_lines(ref, text, page_no, box, raw, lines)
        if found:
            selected.extend(found)
        else:
            unlocated.append(
                UnlocatedText(
                    item_ref=ref, reason="raw_text_differs" if lines is None else "no_line_geometry"
                )
            )

    selected, unlocated = link_unlocated_lines(
        {ref: (text, page_no, box) for ref, text, page_no, box, _ in targets},
        raw,
        selected,
        unlocated,
    )
    by_ref: dict[str, list[RecognitionLine]] = {}

    for line in selected:
        if line.item_ref is not None:
            by_ref.setdefault(line.item_ref, []).append(line)

    tables = {table.self_ref: table for table in document.tables}
    order: list[str] = []

    for node, _ in document.iterate_items():
        if node.self_ref in tables:
            table = tables[node.self_ref]
            order.extend(
                f"{table.self_ref}/data/table_cells/{i}" for i in range(len(table.data.table_cells))
            )
        else:
            order.append(node.self_ref)

    order.extend(by_ref)
    seen: set[str] = set()
    ordered: list[RecognitionLine] = []

    for ref in order:
        if ref not in seen:
            ordered.extend(by_ref.get(ref, []))
            seen.add(ref)

    return RecognitionResult(
        pages=[
            RecognitionPage(page_no=n, width=p.size.width, height=p.size.height)
            for n, p in document.pages.items()
        ],
        raw_lines=raw,
        selected_lines=ordered,
        unlocated=unlocated,
    )


def image_recognition_result(document: DoclingDocument, ocr: PDFOCR) -> RecognitionResult:
    """
    PNG/JPEG의 실제 OCR 다각형을 원본 픽셀 단위로 보존한다.

    :param document: OCR 문구와 원본 이미지 크기를 가진 문서.
    :param ocr: 실제 추론의 점수·원래 문구와 원본 좌표.
    :return: 원래 관찰과 선택 줄을 구분한 이미지 인식 결과.
    """

    scores = {item["ref"]: item for item in ocr.items}
    raw: list[RecognitionLine] = []
    selected: list[RecognitionLine] = []
    unlocated: list[UnlocatedText] = []

    for item in document.texts:
        record = scores.get(item.self_ref)
        if record is None or len(item.prov) != 1 or item.self_ref not in ocr.line_geometry:
            if item.text.strip():
                unlocated.append(UnlocatedText(item_ref=item.self_ref, reason="no_line_geometry"))

            continue

        page_no = item.prov[0].page_no
        size = document.pages[page_no].size
        polygon = visible_polygon(ocr.line_geometry[item.self_ref], size.width, size.height)
        if polygon is None:
            unlocated.append(UnlocatedText(item_ref=item.self_ref, reason="no_line_geometry"))
            continue

        original = RecognitionLine(
            id=f"raw:{item.self_ref}",
            page_no=page_no,
            text=record.get("original_text", item.text),
            polygon=polygon,
            confidence=record.get("original_confidence", record["confidence"]),
            source="page_ocr",
            geometry_source="recognition_crop" if "original_text" in record else "ocr_detector",
            selection_reason="page_result",
        )
        raw.append(original)
        selected.append(
            RecognitionLine(
                id=f"selected:{item.self_ref}",
                page_no=page_no,
                item_ref=item.self_ref,
                text=item.text,
                confidence=record["confidence"],
                polygon=polygon,
                source="page_ocr",
                geometry_source="recognition_crop" if "original_text" in record else "ocr_detector",
                selection_reason="page_result",
                related_raw_ids=[original.id],
                original_text=record.get("original_text"),
                original_confidence=record.get("original_confidence"),
            )
        )

    result = RecognitionResult(
        pages=[
            RecognitionPage(page_no=n, width=p.size.width, height=p.size.height, unit="px")
            for n, p in document.pages.items()
        ],
        raw_lines=raw,
        selected_lines=selected,
        unlocated=unlocated,
    )
    result.validate_document(document)

    return result
