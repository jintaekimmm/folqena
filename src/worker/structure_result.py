"""
Docling 구조 문서와 실제 OCR 근거를 연결하고 배정되지 않은 원문을 검토 대상으로 보존한다.
"""

import hashlib
from dataclasses import asdict
from pathlib import Path

from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.page import TextCell

from domain.common.recognition import RecognitionLine
from worker.document_json import document_fields
from worker.restoration_selection import (
    MAX_RESTORATION_COMPARISONS,
    RestorationDuplicate,
    RestorationResult,
    represented_by_lines,
)

STRUCTURE_POLICY = "docling_table_rows_v1"
RESTORATION_POLICY = "page_then_observation_exact_lines_v2"


def build_structure_payload(
    document: DoclingDocument, content: bytes, evidence: Path
) -> dict[str, object]:
    """
    구조 문서와 셀별 실제 OCR 점수·변경 전 근거를 현재 결과 계약에 결합한다.

    새 구조 경로는 전체 페이지 정확도 수용 전까지 검토 필요로 게시한다.

    :param document: 구조 변환을 완료한 문서.
    :param content: 원본 checksum 계산에 사용할 bytes.
    :param evidence: 현재 작업에서 생성한 비공개 OCR 근거 디렉터리.
    :return: 원래/선택 줄의 실제 좌표가 포함된 버전 3 구조화 결과.
    """

    import json

    from docling_core.types.doc.base import BoundingBox
    from docling_core.types.doc.page import TextCell
    from pydantic import TypeAdapter

    from domain.common.ocr import RAPID_VERSION

    scores: dict[tuple[int, tuple[float, ...]], dict[str, object]] = {}
    grid_diagnostics: list[dict[str, object]] = []
    runtime_path = evidence / "runtime.json"
    runtime: dict[str, object] = (
        json.loads(runtime_path.read_bytes()) if runtime_path.exists() else {}
    )
    latest_table_runtime: dict[str, object] | None = None
    latest_table_pixels = -1

    for path in sorted(evidence.glob("table-*.json")):
        record = json.loads(path.read_text())
        if "grid" in record:
            grid_diagnostics.append(
                {
                    "page_no": record["page_no"],
                    "table_id": record["table_id"],
                    **record["grid"],
                }
            )

        # 표 기록의 runtime은 표 모델 OCR 누적값을 기록 시점에 찍어 둔 것이다.
        # 표 처리 순서는 실행마다 바뀔 수 있으므로 파일 이름순 마지막이 아니라
        # 누적 픽셀 수가 가장 큰(가장 나중) 값을 쓴다.
        table_runtime = record["runtime"]
        table_pixels = table_runtime["processed_pixels"]
        has_providers = bool(table_runtime.get("runtime", {}).get("providers"))
        if has_providers and table_pixels > latest_table_pixels:
            latest_table_runtime = table_runtime
            latest_table_pixels = table_pixels

        for cell in record["cells"]:
            box = BoundingBox.model_validate(cell["bbox"])
            key = tuple(round(v, 3) for v in (box.l, box.t, box.r, box.b))
            scores[(record["page_no"], key)] = cell

    if latest_table_runtime is not None:
        runtime = latest_table_runtime

    raw_pages: dict[int, list[TextCell]] = {}
    for path in evidence.glob("page-*.json"):
        page_no = int(path.stem.split("-")[-1])
        raw_pages[page_no] = TypeAdapter(list[TextCell]).validate_json(path.read_bytes())

    raw_pages = dict(sorted(raw_pages.items()))
    headers = {v["ref"]: v for v in json.loads((evidence / "headers.json").read_text())}
    from worker.recognition_result import LINE_LINKING_POLICY, build_recognition_result

    existing_recognition = build_recognition_result(document, evidence, raw_pages, scores, headers)
    restoration = restore_unassigned_cells(document, raw_pages, existing_recognition.selected_lines)
    restored = restoration.items
    items: list[dict[str, object]] = []
    cell_text_choices: list[dict[str, object]] = []
    issues: list[dict[str, object]] = []
    row_repairs: list[dict[str, object]] = []

    for path in sorted(evidence.glob("row-repairs-*.json")):
        row_repairs.extend(json.loads(path.read_text()))

    for repair in row_repairs:
        issues.append(
            {
                "code": "TABLE_STRUCTURE_UNRESOLVED",
                "page_no": repair["page_no"],
                "bbox": repair["bbox"],
            }
        )

    for path in sorted(evidence.glob("reduced-resolution-*.json")):
        reduced = json.loads(path.read_text())
        issues.append(
            {
                "code": "PDF_OCR_REDUCED_RESOLUTION",
                "page_no": reduced["page_no"],
                "dpi": reduced["dpi"],
            }
        )

    table_selections: list[dict[str, object]] = []
    for path in sorted(evidence.glob("selections-*.json")):
        records = json.loads(path.read_text())
        table_selections.extend(records)
        for record in records:
            if record["runtime"].get("runtime", {}).get("providers"):
                runtime = record["runtime"]

    for selection in table_selections:
        issues.append(
            {
                "code": "TABLE_STRUCTURE_UNRESOLVED",
                "page_no": selection["page_no"],
                "bbox": selection["selected_bbox"],
            }
        )

    for restored_item in restored:
        issues.append(
            {
                "code": "OCR_STRUCTURE_UNASSIGNED",
                "page_no": restored_item.prov[0].page_no,
                "bbox": restored_item.prov[0].bbox.model_dump(mode="json"),
            }
        )

    for table in document.tables:
        if len(table.prov) != 1:
            continue

        page_no = table.prov[0].page_no
        height = document.pages[page_no].size.height
        for index, cell in enumerate(table.data.table_cells):
            if cell.bbox is None:
                continue

            box = cell.bbox.to_top_left_origin(page_height=height)
            key = tuple(round(v, 3) for v in (box.l, box.t, box.r, box.b))
            record = scores.get((page_no, key))
            if record is None:
                continue

            if record.get("crop_candidate") is not None:
                cell_text_choices.append(
                    {
                        "ref": f"{table.self_ref}/data/table_cells/{index}",
                        "page_no": page_no,
                        "crop_candidate": record["crop_candidate"],
                    }
                )

            item = {
                "ref": f"{table.self_ref}/data/table_cells/{index}",
                "confidence": record["confidence"],
                "ink_detected": record.get("ink_detected", False),
                "source": record.get("source", "cell_ocr"),
            }
            if record.get("original_text") is not None:
                item["original_text"] = record["original_text"]
                if record.get("original_confidence") is not None:
                    item["original_confidence"] = record["original_confidence"]

                issues.append(
                    {
                        "code": "OCR_RECOGNITION_CHANGED",
                        "page_no": page_no,
                        "bbox": box.model_dump(mode="json"),
                    }
                )

            items.append(item)

    from worker.ruled_table_model import MAX_COMPACT_CALLS, box_coverage, cell_call_budget

    for text in document.texts:
        source_scores = []
        for prov in text.prov:
            height = document.pages[prov.page_no].size.height
            box = prov.bbox.to_top_left_origin(page_height=height)
            original_text = headers.get(text.self_ref, {}).get("original_text", text.text)
            compact_text = "".join(original_text.split())
            for raw in raw_pages.get(prov.page_no, []):
                raw_box = raw.rect.to_bounding_box().to_top_left_origin(page_height=height)
                if (
                    raw.from_ocr
                    and raw.text.strip()
                    and "".join(raw.text.split()) in compact_text
                    and box_coverage(raw_box, box) >= 0.8
                ):
                    source_scores.append(raw.confidence)

        if text.self_ref not in headers:
            if source_scores:
                items.append({"ref": text.self_ref, "confidence": min(source_scores)})

            continue

        if text.self_ref in headers:
            record = headers[text.self_ref]
            items.append(
                {
                    "ref": text.self_ref,
                    "confidence": record["confidence"],
                    "original_text": record["original_text"],
                }
            )
            if source_scores:
                items[-1]["original_confidence"] = min(source_scores)

            prov = text.prov[0]
            issues.append(
                {
                    "code": "OCR_RECOGNITION_CHANGED",
                    "page_no": prov.page_no,
                    "bbox": prov.bbox.model_dump(mode="json"),
                }
            )

    from worker.structure_quality import build_structure_quality

    runtime.update(
        {
            "items": items,
            "used": any(c.from_ocr for cells in raw_pages.values() for c in cells),
            "engine": "rapidocr",
            "version": RAPID_VERSION,
        }
    )
    from worker.cell_spacing import CELL_TEXT_POLICY

    recognition = build_recognition_result(document, evidence, raw_pages, scores, headers)
    from worker.native_list_geometry import NATIVE_LIST_POLICY, link_native_list_bodies

    recognition, native_links = link_native_list_bodies(content, document, recognition)
    from worker.spacing_recognition import improve_word_spacing

    spacing = improve_word_spacing(content, document, recognition, evidence)

    for choice in spacing.choices:
        line = choice.previous_line
        issues.append(
            {"code": "OCR_WORD_SPACING_CHANGED", "ref": line.item_ref, "page_no": line.page_no}
        )

    for failure in spacing.failures:
        issues.append({"code": "OCR_WORD_SPACING_INCOMPLETE", "page_no": failure.page_no})

    for page_no in spacing.limited_pages:
        issues.append({"code": "OCR_WORD_SPACING_INCOMPLETE", "page_no": page_no})

    from worker.table_numbers import NUMBER_SPACING_POLICY, remove_table_number_spaces
    from worker.table_stacked_rows import STACKED_ROW_POLICY, split_stacked_rows

    recognition, number_refs = remove_table_number_spaces(document, recognition)
    recognition, stacked_rows = split_stacked_rows(document, recognition, items)
    quality = build_structure_quality(
        document,
        items,
        issues,
        {number: sum(c.from_ocr for c in cells) for number, cells in raw_pages.items()},
    )
    recognition.validate_document(document)
    from domain.common.reading import build_reading_result

    return {
        "schema_version": 3,
        "reading": build_reading_result(document, recognition).model_dump(mode="json"),
        "recognition": recognition.model_dump(mode="json"),
        "checksum": hashlib.sha256(content).hexdigest(),
        "parser": {"name": "docling-structure", "version": "2.150.1"},
        "document": document_fields(document),
        "ocr": runtime,
        "structure": {
            "policy": STRUCTURE_POLICY,
            "line_linking_policy": LINE_LINKING_POLICY,
            "cell_text_policy": CELL_TEXT_POLICY,
            "word_spacing": spacing.model_dump(mode="json"),
            "cell_text_choices": cell_text_choices,
            "native_list_policy": NATIVE_LIST_POLICY,
            "native_list_links": [
                link.model_dump(mode="json", exclude_defaults=True) for link in native_links
            ],
            "grid_diagnostics": grid_diagnostics,
            "row_repairs": row_repairs,
            "table_number_spacing": {
                "policy": NUMBER_SPACING_POLICY,
                "changed_refs": number_refs,
            },
            "stacked_rows": {
                "policy": STACKED_ROW_POLICY,
                "splits": [asdict(split) for split in stacked_rows],
            },
            "table_selections": table_selections,
            "limits": {
                "cell_recognition_calls": cell_call_budget(len(document.pages)),
                "compact_recognition_calls": MAX_COMPACT_CALLS,
            },
            "unassigned_texts_restored": len(restored),
            "restoration_policy": RESTORATION_POLICY,
            "restored_refs": [item.self_ref for item in restored],
            "restoration_duplicates": [
                item.model_dump(mode="json") for item in restoration.duplicates
            ],
            "restoration_selection_limited": restoration.comparison_limit_reached,
            "raw_ocr_pages": {
                str(k): [c.model_dump(mode="json") for c in v] for k, v in raw_pages.items()
            },
        },
        "quality": quality,
    }


def restore_unassigned_cells(
    document: DoclingDocument,
    raw_pages: dict[int, list[TextCell]],
    selected_lines: list[RecognitionLine] | None = None,
) -> RestorationResult:
    """
    어떤 본문/셀 영역에도 배정되지 않은 원래 문구를 출처와 함께 검토 대상으로 보존한다.

    셀 재인식으로 문구가 바뀐 영역은 옛 오인식 문구로 덮어쓰지 않는다.
    페이지 번호는 정수 오름차순으로 처리하고 페이지 안의 원래 관찰 순서는 유지한다.
    파일시스템과 사전 삽입 순서가 새 항목 참조/읽기 순서를 바꾸지 않게 한다.

    :param document: 실제 구조 분석 결과. 누락 영역을 새 TEXT로 추가한다.
    :param raw_pages: 구조 복원 직전의 페이지별 OCR/내장 텍스트 셀.
    :param selected_lines: 복원 전 실제 본문/셀에 연결된 줄. 없으면 면적 기준만 사용한다.
    :return: 새 본문 항목·복원 생략 근거·선택 줄 비교 상한 도달 여부.
    """

    from docling_core.types.doc.base import BoundingBox
    from docling_core.types.doc.common.reference import ProvenanceItem
    from docling_core.types.doc.labels import DocItemLabel

    from worker.ruled_table_model import box_coverage

    boxes: dict[int, list[BoundingBox]] = {n: [] for n in document.pages}

    for item in document.texts:
        for prov in item.prov:
            boxes[prov.page_no].append(
                prov.bbox.to_top_left_origin(page_height=document.pages[prov.page_no].size.height)
            )

    for table in document.tables:
        if len(table.prov) != 1:
            continue

        n = table.prov[0].page_no
        for cell in table.data.table_cells:
            if cell.bbox is not None:
                boxes[n].append(
                    cell.bbox.to_top_left_origin(page_height=document.pages[n].size.height)
                )

    selected_pages: dict[int, list[RecognitionLine]] = {}
    for line in selected_lines or []:
        selected_pages.setdefault(line.page_no, []).append(line)

    result = RestorationResult(items=[], duplicates=[])
    comparisons = 0

    for n, cells in sorted(raw_pages.items()):
        for raw_index, raw_cell in enumerate(cells):
            if not raw_cell.text.strip():
                continue

            box = raw_cell.rect.to_bounding_box().to_top_left_origin(
                page_height=document.pages[n].size.height
            )
            coverage = sum(box_coverage(box, assigned) for assigned in boxes[n])
            if coverage >= 0.6:
                continue

            lines = selected_pages.get(n, [])
            comparisons += len(lines)
            match = None
            if comparisons <= MAX_RESTORATION_COMPARISONS:
                match = represented_by_lines(raw_cell.text, box, lines)
            else:
                result.comparison_limit_reached = True

            if match is not None:
                represented, joiner = match
                result.duplicates.append(
                    RestorationDuplicate(
                        page_no=n,
                        raw_index=raw_index,
                        selected_line_ids=[line.id for line in represented],
                        text_joiner=joiner,
                    )
                )
                continue

            item = document.add_text(
                label=DocItemLabel.TEXT,
                text=raw_cell.text,
                prov=ProvenanceItem(page_no=n, bbox=box, charspan=(0, len(raw_cell.text))),
            )
            boxes[n].append(box)
            result.items.append(item)

    return result
