"""
Docling 표 단계에서 닫힌 표선 격자는 셀별로 읽고 나머지는 TableFormer에 전달한다.
"""

import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import ClassVar

import numpy as np
from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.datamodel.base_models import Cluster, Page, Table, TableStructurePrediction
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import BaseTableStructureOptions, TableStructureOptions
from docling.models.base_table_model import BaseTableStructureModel
from docling.models.stages.table_structure.table_structure_model import TableStructureModel
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.items.table.table_data import Orientation, TableCell
from docling_core.types.doc.labels import DocItemLabel
from PIL import Image as PILImage
from PIL import ImageOps
from PIL.Image import Image
from pydantic import TypeAdapter

from domain.common.recognition import RecognitionLine
from worker.cell_recognition import CellLine, CellRecognition, CropCandidate
from worker.cell_spacing import select_cell_spacing
from worker.ocr import PDFOCR
from worker.progress import ParserProgress, report_progress
from worker.ruled_grid import (
    RuledGrid,
    detect_ruled_grids,
    original_box,
    straighten,
    table_skew,
)
from worker.table_rows import repair_overlapping_rows
from worker.table_selection import CellEvidence, match_partial_table

SCALE = 300 / 72
# 문서 하나의 표 칸 OCR 호출 상한의 최솟값. 실제 상한은 cell_call_budget이 쪽수로 정한다.
MAX_CELL_CALLS = 2048
MAX_PAGE_CELL_CALLS = 500
MAX_COMPACT_CALLS = 128


def cell_call_budget(pages: int) -> int:
    """
    문서 하나에서 표 칸을 다시 인식할 수 있는 횟수를 쪽수로 정한다.

    :param pages: PDF 쪽수.
    :return: 문서당 표 칸 OCR 호출 상한.
    """

    return max(MAX_CELL_CALLS, pages * MAX_PAGE_CELL_CALLS)


class RuledTableOptions(TableStructureOptions):
    """
    TableFormer와 닫힌 표선 셀 재인식을 함께 사용하는 후보 설정이다.
    """

    kind: ClassVar[str] = "folqena_ruled_table"
    evidence_directory: Path


def line_bands(image: Image) -> list[tuple[int, int]]:
    """
    셀 crop의 수평 잉크 투영으로 여러 텍스트 줄을 분리한다.

    :param image: 표선을 제외한 셀 안쪽 RGB 이미지.
    :return: 위에서 아래 순서의 줄 시작/끝 픽셀.
    """

    with ImageOps.grayscale(image) as gray:
        ink = np.asarray(gray) < 180

    occupied = ink.sum(axis=1) >= max(2, image.width * 0.003)
    groups: list[list[int]] = []

    for position in np.flatnonzero(occupied).tolist():
        if not groups or position - groups[-1][-1] > 4:
            groups.append([position])
        else:
            groups[-1].append(position)

    return [(group[0], group[-1] + 1) for group in groups if group[-1] - group[0] >= 5]


def box_coverage(inner: BoundingBox, outer: BoundingBox) -> float:
    """
    좌상단 원점의 사각형에서 안쪽 사각형이 바깥 사각형에 포함되는 비율을 계산한다.

    :param inner: 포함 여부를 검사할 사각형.
    :param outer: 비교 영역.
    :return: 교집합을 안쪽 면적으로 나눈 값.
    """

    area = max(1.0, (inner.r - inner.l) * (inner.b - inner.t))
    intersection = max(0.0, min(inner.r, outer.r) - max(inner.l, outer.l)) * max(
        0.0, min(inner.b, outer.b) - max(inner.t, outer.t)
    )

    return intersection / area


def cell_text_boxes(image: Image) -> list[tuple[int, int, int, int]]:
    """
    셀 안의 각 줄에서 글자 픽셀을 포함하는 사각형과 3픽셀 여백을 찾는다.

    글자 사이 공백과 구두점을 유지하고 바깥 빈 여백만 인식 입력에서 제외한다.
    이 사각형은 OCR 입력이며 표의 물리 셀 좌표와 행열 범위를 바꾸지 않는다.

    :param image: 표선을 제외한 셀 안쪽 RGB 이미지.
    :return: 위에서 아래 순서의 셀 내부 픽셀 사각형 목록.
    """

    with ImageOps.grayscale(image) as gray:
        ink = np.asarray(gray) < 230

    boxes = []
    for top, bottom in line_bands(image):
        upper = max(0, top - 3)
        lower = min(image.height, bottom + 3)
        columns = np.flatnonzero(ink[upper:lower].any(axis=0))
        if columns.size:
            left = max(0, int(columns[0]) - 3)
            right = min(image.width, int(columns[-1]) + 4)
            boxes.append((left, upper, right, lower))

    return boxes


def compact_wide_gaps(image: Image) -> Image:
    """
    180미만 픽셀이 있는 열과 4픽셀 여백을 보존하고 큰 가로 공백을 줄인 후보를 만든다.

    :param image: 셀 안의 한 줄 RGB 이미지.
    :return: 호출자가 닫아야 하는 새 후보 이미지. 원본 이미지는 변경하지 않는다.
    """

    with ImageOps.grayscale(image) as gray:
        occupied = (np.asarray(gray) < 180).any(axis=0)

    positions = np.flatnonzero(occupied).tolist()
    if not positions:
        return image.copy()

    chunks: list[tuple[int, int]] = []
    start = end = positions[0]

    for position in positions[1:]:
        if position - end > image.height * 0.6:
            chunks.append((start, end + 1))
            start = position

        end = position

    chunks.append((start, end + 1))
    chunks = [(max(0, left - 4), min(image.width, right + 4)) for left, right in chunks]
    width = sum(right - left for left, right in chunks) + 4 * (len(chunks) - 1)
    result = PILImage.new("RGB", (width, image.height), "white")
    cursor = 0

    for left, right in chunks:
        with image.crop((left, 0, right, image.height)) as part:
            result.paste(part, (cursor, 0))

        cursor += right - left + 4

    return result


class RuledTableModel(BaseTableStructureModel):
    """
    닫힌 격자는 실제 셀 경계로 처리하고 표선 없는 표에는 기본 모델을 유지한다.
    """

    def __init__(
        self,
        enabled: bool,
        artifacts_path: Path | None,
        options: RuledTableOptions,
        accelerator_options: AcceleratorOptions,
        enable_remote_services: bool = False,
    ) -> None:
        """
        기본 표 모델과 셀 재인식 실행기를 준비한다.

        :param enabled: 표 단계 실행 여부.
        :param artifacts_path: 고정 TableFormer 모델 경로.
        :param options: 셀 매칭·정확도 모드·비공개 근거 경로.
        :param accelerator_options: CPU와 스레드 수.
        :param enable_remote_services: 외부 표 모델 호출은 지원하지 않아 True를 거부한다.
        :return: 없음.
        :raises ValueError: 원격 표 모델 호출을 요청한 경우.
        """

        if enable_remote_services:
            raise ValueError("REMOTE_TABLE_MODEL_DISABLED")

        self.enabled = enabled
        self.options = options
        self.fallback = TableStructureModel(
            enabled=enabled,
            artifacts_path=artifacts_path,
            options=TableStructureOptions(
                mode=options.mode, do_cell_matching=options.do_cell_matching
            ),
            accelerator_options=accelerator_options,
        )
        self.ocr = PDFOCR()
        self.calls = 0
        self.call_budget = MAX_CELL_CALLS
        self.compact_calls = 0

    @classmethod
    def get_options_type(cls) -> type[BaseTableStructureOptions]:
        """
        공개 표 factory의 후보 옵션 타입을 반환한다.

        :return: 표 단계 등록 옵션 클래스.
        """

        return RuledTableOptions

    def read_cell(self, image: Image) -> CellRecognition:
        """
        한 셀의 줄을 개별 인식하고 줄바꿈과 최소 모델 점수를 보존한다.

        셀 전체 폭 대신 각 줄의 실제 글자 범위를 입력하며 글자 사이 공백은 유지한다.

        :param image: 표선을 제외한 실제 셀 crop.
        :return: 셀 본문·최소 점수·변경 전 문구와 줄별 픽셀 위치. 빈 셀 점수는 None.
        :raises ValueError: 작업당 추가 호출 상한을 초과한 경우.
        """

        texts: list[str] = []
        scores: list[float] = []
        originals: list[str] = []
        original_scores: list[float] = []
        regions: list[CellLine] = []

        for bounds in cell_text_boxes(image):
            if self.calls >= self.call_budget:
                raise ValueError("STRUCTURE_CELL_OCR_LIMIT")

            with image.crop(bounds) as crop:
                with ImageOps.expand(crop, border=6, fill="white") as padded:
                    self.calls += 1
                    line = self.ocr.recognize_crop(padded)

                original = line.text if line is not None else ""
                original_score = line.confidence if line is not None else None
                compact_selected = False
                if (
                    line is not None
                    and line.confidence < 0.9
                    and image.width >= image.height
                    and self.compact_calls + 2 <= MAX_COMPACT_CALLS
                    and self.calls + 2 <= self.call_budget
                ):
                    with compact_wide_gaps(crop) as compact:
                        with ImageOps.expand(compact, border=6, fill="white") as padded:
                            self.calls += 1
                            self.compact_calls += 1
                            first = self.ocr.recognize_crop(padded)
                            with ImageOps.autocontrast(padded) as adjusted:
                                self.calls += 1
                                self.compact_calls += 1
                                second = self.ocr.recognize_crop(adjusted)

                    if (
                        first is not None
                        and second is not None
                        and first.text == second.text
                        and min(first.confidence, second.confidence) >= 0.9
                        and min(first.confidence, second.confidence) >= line.confidence + 0.08
                    ):
                        line = first.model_copy(
                            update={"confidence": min(first.confidence, second.confidence)}
                        )
                        compact_selected = True

            if line is not None and line.text.strip():
                texts.append(line.text)
                originals.append(original)
                if original_score is not None:
                    original_scores.append(original_score)

                scores.append(line.confidence)
                regions.append(
                    CellLine(
                        bounds,
                        line.text,
                        line.confidence,
                        original if original != line.text else None,
                        original_score if original != line.text else None,
                        compact_selected,
                    )
                )

        text = "\n".join(texts)
        original = "\n".join(originals)

        return CellRecognition(
            text,
            min(scores) if scores else None,
            original if original != text else None,
            min(original_scores) if original != text and original_scores else None,
            tuple(regions),
        )

    def make_table(
        self, page: Page, image: Image, grid: RuledGrid, cluster: Cluster, skew: float
    ) -> tuple[Table, list[dict[str, object]]]:
        """
        실제 표선의 셀을 인식하고 Docling 행열/병합 범위와 연결한다.

        :param page: 원본 페이지 정보.
        :param image: 격자를 찾은 300dpi 페이지 이미지(기운 쪽이면 바로 세운 것).
        :param grid: 네 변이 검증된 물리적 셀 격자. 좌표는 image 기준이다.
        :param cluster: 구조 복원에 사용할 표 영역.
        :param skew: image를 바로 세운 각도. 칸 위치를 원래 쪽 좌표로 되돌리는 데 쓴다.
        :return: 정식 Docling 표 예측과 셀별 인식 근거 목록.
        """

        table_cells: list[TableCell] = []
        evidence: list[dict[str, object]] = []
        raw_path = self.options.evidence_directory / f"raw-lines-{page.page_no}.json"
        page_lines = (
            TypeAdapter(list[RecognitionLine]).validate_json(raw_path.read_bytes())
            if raw_path.is_file()
            else []
        )

        for index, cell in enumerate(grid.cells):
            left, top, right, bottom = original_box(cell.box, image.size, skew)
            box = BoundingBox(
                l=left / SCALE,
                t=top / SCALE,
                r=right / SCALE,
                b=bottom / SCALE,
                coord_origin=CoordOrigin.TOPLEFT,
            )
            native = (
                [
                    c
                    for c in page.cells
                    if not c.from_ocr
                    and box_coverage(
                        c.rect.to_bounding_box().to_top_left_origin(page_height=page.size.height),
                        box,
                    )
                    >= 0.9
                ]
                if page.size is not None
                else []
            )
            ink_detected = False
            line_records: list[dict[str, object]] = []
            crop_candidate = None
            if native:
                text = " ".join(c.text for c in native)
                confidence = None
                original = None
                original_confidence = None
                from worker.recognition_result import native_cell_lines

                line_records = native_cell_lines(native, page, index, cluster.id)
            else:
                with image.crop(cell.box) as crop:
                    with ImageOps.grayscale(crop) as gray:
                        ink_detected = int((np.asarray(gray) < 230).sum()) >= 12

                    result = self.read_cell(crop)
                    text = result.text
                    confidence = result.confidence
                    original = result.original_text
                    original_confidence = result.original_confidence
                    from worker.recognition_result import cell_result_lines

                    line_records = cell_result_lines(
                        result, box, crop.size, page.page_no, index, cluster.id
                    )

                crop_lines = TypeAdapter(list[RecognitionLine]).validate_python(line_records)
                chosen, matches = select_cell_spacing(box, crop_lines, page_lines)
                if matches:
                    crop_candidate = CropCandidate(
                        text=result.text,
                        confidence=result.confidence,
                        original_text=result.original_text,
                        original_confidence=result.original_confidence,
                        lines=crop_lines,
                        spacing_matches=matches,
                    )
                    text = "\n".join(line.text for line in chosen)
                    confidence = min(
                        line.confidence for line in chosen if line.confidence is not None
                    )
                    original = result.text
                    original_confidence = result.confidence
                    line_records = [line.model_dump(mode="json") for line in chosen]

            table_cells.append(
                TableCell(
                    bbox=box,
                    text=text,
                    row_span=cell.row_span,
                    col_span=cell.column_span,
                    start_row_offset_idx=cell.row,
                    end_row_offset_idx=cell.row + cell.row_span,
                    start_col_offset_idx=cell.column,
                    end_col_offset_idx=cell.column + cell.column_span,
                )
            )
            source = "cell_ocr"
            if native:
                source = "native_text"
            elif line_records and all(line["source"] == "page_ocr" for line in line_records):
                source = "page_ocr"

            record: dict[str, object] = {
                "cell": index,
                "confidence": confidence,
                "original_text": original,
                "original_confidence": original_confidence,
                "text": text,
                "bbox": box.model_dump(mode="json"),
                "ink_detected": ink_detected,
                "source": source,
                "lines": line_records,
            }
            if crop_candidate is not None:
                record["crop_candidate"] = crop_candidate.model_dump(mode="json")

            evidence.append(record)
            if (index + 1) % 10 == 0 or index + 1 == len(grid.cells):
                report_progress(
                    ParserProgress(
                        event="TABLE_PROGRESS",
                        page_no=page.page_no,
                        completed=index + 1,
                        total=len(grid.cells),
                    )
                )

        table = Table(
            id=cluster.id,
            page_no=page.page_no,
            label=DocItemLabel.TABLE,
            cluster=cluster,
            otsl_seq=[],
            num_rows=grid.rows,
            num_cols=grid.columns,
            table_cells=table_cells,
        )

        return table, evidence

    def duplicate_selection(
        self,
        page: Page,
        partial: Table,
        evidence: list[dict[str, object]],
        complete_tables: list[Table],
    ) -> dict[str, object] | None:
        """
        실제 원래 줄로 검증된 전체 표를 선택하고 부분 격자의 구조·인식 근거를 보존한다.

        :param page: 크기와 원래 내장 텍스트가 있는 페이지.
        :param partial: 제외 여부를 검사할 부분 격자.
        :param evidence: 부분 격자의 모든 셀 인식 기록.
        :param complete_tables: 기본 표 모델이 출력한 전체 표 후보만 포함한 목록.
        :return: 전체 표와 모든 원문 근거를 연결한 선택 기록. 판별 불가면 None.
        """

        if page.size is None or not complete_tables:
            return None

        from worker.recognition_result import native_cell_lines

        path = self.options.evidence_directory / f"raw-lines-{page.page_no}.json"
        raw = (
            TypeAdapter(list[RecognitionLine]).validate_json(path.read_bytes())
            if path.is_file()
            else []
        )
        native = [cell for cell in page.cells if not cell.from_ocr]
        raw.extend(
            TypeAdapter(list[RecognitionLine]).validate_python(
                native_cell_lines(native, page, 0, partial.id)
            )
        )
        records = TypeAdapter(list[CellEvidence]).validate_python(evidence)
        selection = None

        for complete in complete_tables:
            if complete.orientation != Orientation.ROT_0:
                continue

            matches = match_partial_table(
                partial.cluster.bbox,
                complete.cluster.bbox,
                records,
                complete.table_cells,
                raw,
                page.size.height,
            )
            if matches is not None:
                if selection is not None:
                    return None

                selection = {
                    "page_no": page.page_no,
                    "selected_table_id": complete.id,
                    "selected_bbox": complete.cluster.bbox.model_dump(mode="json"),
                    "reason": "partial_body_exact_source_v1",
                    "runtime": self.ocr.metadata(),
                    "cell_calls": self.calls,
                    "compact_calls": self.compact_calls,
                    "line_matches": [asdict(match) for match in matches],
                    "alternative": {
                        "table_id": partial.id,
                        "bbox": partial.cluster.bbox.model_dump(mode="json"),
                        "num_rows": partial.num_rows,
                        "num_cols": partial.num_cols,
                        "table_cells": [
                            cell.model_dump(mode="json") for cell in partial.table_cells
                        ],
                        "cell_evidence": evidence,
                    },
                }

        return selection

    def predict_tables(
        self, conv_res: ConversionResult, pages: Sequence[Page]
    ) -> Sequence[TableStructurePrediction]:
        """
        표선 격자를 구조로 복원하고 적용하지 않은 영역은 기본 TableFormer로 분석한다.

        :param conv_res: 현재 변환 결과.
        :param pages: 레이아웃/OCR를 마친 페이지 목록.
        :return: 입력 페이지 순서의 표 구조 예측.
        :raises ValueError: 이미지/레이아웃 계약을 위반하는 경우.
        """

        predictions = []
        self.call_budget = cell_call_budget(conv_res.input.page_count)
        for page in pages:
            image = page.get_image(scale=SCALE)
            layout = page.predictions.layout
            if image is None or layout is None or page.size is None:
                raise ValueError("STRUCTURE_PAGE_REQUIRED")

            report_progress(ParserProgress(event="TABLE_STARTED", page_no=page.page_no))
            skew = table_skew(image)
            grid_image = straighten(image, skew) if skew else image
            grids = detect_ruled_grids(grid_image)
            original = list(layout.clusters)
            custom = []
            for index, grid in enumerate(grids):
                left, top, right, bottom = original_box(grid.box, image.size, skew)
                box = BoundingBox(
                    l=left / SCALE,
                    t=top / SCALE,
                    r=right / SCALE,
                    b=bottom / SCALE,
                    coord_origin=CoordOrigin.TOPLEFT,
                )
                cluster = Cluster(
                    id=max((c.id for c in original), default=0) + index + 1,
                    label=DocItemLabel.TABLE,
                    bbox=box,
                    confidence=0.0,
                    cells=[
                        c
                        for c in page.cells
                        if box_coverage(
                            c.rect.to_bounding_box().to_top_left_origin(
                                page_height=page.size.height
                            ),
                            box,
                        )
                        >= 0.8
                    ],
                )
                custom.append((grid, cluster))

            kept = [
                c
                for c in original
                if not any(
                    box_coverage(
                        c.bbox.to_top_left_origin(page_height=page.size.height), cluster.bbox
                    )
                    >= 0.8
                    for _, cluster in custom
                )
            ]
            kept_ids = {cluster.id for cluster in kept}
            for cluster in kept:
                cluster.children = [child for child in cluster.children if child.id in kept_ids]

            layout.clusters = kept
            prediction = self.fallback.predict_tables(conv_res, [page])[0]
            row_repairs = []
            for table in prediction.table_map.values():
                if table.orientation != Orientation.ROT_0:
                    continue

                cells, repairs = repair_overlapping_rows(table.table_cells, page.size.height)
                if repairs:
                    table.table_cells = cells
                    table.num_rows += len(repairs)
                    row_repairs.append(
                        {
                            "page_no": page.page_no,
                            "table_id": table.id,
                            "bbox": table.cluster.bbox.model_dump(mode="json"),
                            "splits": [asdict(repair) for repair in repairs],
                        }
                    )

            if row_repairs:
                path = self.options.evidence_directory / f"row-repairs-{page.page_no}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(row_repairs))

            complete_tables = list(prediction.table_map.values())
            selections = []
            for grid, cluster in custom:
                table, evidence = self.make_table(page, grid_image, grid, cluster, skew)
                selection = self.duplicate_selection(page, table, evidence, complete_tables)
                if selection is not None:
                    selections.append(selection)
                    continue

                prediction.table_map[cluster.id] = table
                kept.append(cluster)
                path = self.options.evidence_directory / f"table-{page.page_no}-{cluster.id}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    json.dumps(
                        {
                            "page_no": page.page_no,
                            "table_id": cluster.id,
                            "method": "closed_ruled_grid",
                            "grid": {
                                "rows": grid.rows,
                                "columns": grid.columns,
                                "nested_candidates_removed": grid.nested_candidates_removed,
                                "assignment": grid.assignment,
                                "skew_degrees": skew,
                            },
                            "cells": evidence,
                            "runtime": self.ocr.metadata(),
                            "cell_calls": self.calls,
                            "compact_calls": self.compact_calls,
                        },
                        ensure_ascii=False,
                    )
                )

            if selections:
                path = self.options.evidence_directory / f"selections-{page.page_no}.json"
                path.write_text(json.dumps(selections, ensure_ascii=False))

            if skew:
                grid_image.close()

            layout.clusters = kept
            report_progress(
                ParserProgress(
                    event="TABLE_FINISHED",
                    page_no=page.page_no,
                    completed=len(prediction.table_map),
                )
            )
            predictions.append(prediction)

        return predictions
