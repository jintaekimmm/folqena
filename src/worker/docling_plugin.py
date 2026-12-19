"""
Docling의 공개 OCR 플러그인 계약으로 기존 CPU 전용 한국어 추론을 연결한다.
"""

import json
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar

from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.datamodel.base_models import Page
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import OcrMode, OcrOptions
from docling.models.base_ocr_model import BaseOcrModel
from docling.utils.orientation import ocr_box_to_bounding_rectangle
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.page import TextCell
from pydantic import Field

from domain.common.recognition import RecognitionLine
from worker.ocr import PDFOCR
from worker.parse_pdf import ocr_pixel_budget, page_render_scale
from worker.progress import ParserProgress, report_progress


class FolqenaOcrOptions(OcrOptions):
    """
    한국어 고정 모델·페이지 영역 정책과 작업별 비공개 OCR 근거 경로를 정의한다.
    """

    kind: ClassVar[str] = "folqena_rapidocr"
    canonicalize_lang: ClassVar[bool] = False
    lang: list[str] = Field(default_factory=lambda: ["korean"])
    mode: OcrMode = OcrMode.PDF_AWARE_LAYOUT_REGIONS
    scale: float = 300 / 72
    evidence_directory: Path


class FolqenaOcrModel(BaseOcrModel):
    """
    Docling 레이아웃 뒤 실행하며 셀 구조 확정 전에는 OCR 박스를 임의 병합하지 않는다.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        artifacts_path: Path | None,
        options: FolqenaOcrOptions,
        accelerator_options: AcceleratorOptions,
    ) -> None:
        """
        Docling 공통 옵션과 기존 오프라인 OCR 실행기를 준비한다.

        :param enabled: Docling이 OCR 단계를 실행할지 여부.
        :param artifacts_path: Docling 구조 모델 경로. OCR 모델은 기존 별도 설정을 사용한다.
        :param options: 언어·영역·작업 근거 디렉터리 설정.
        :param accelerator_options: Docling의 CPU 실행 설정.
        :return: 없음.
        """

        super().__init__(
            enabled=enabled,
            artifacts_path=artifacts_path,
            options=options,
            accelerator_options=accelerator_options,
        )
        self.evidence_directory = options.evidence_directory
        self.ocr = PDFOCR()
        self.total_pixels = 0

        if enabled:
            self.ocr.verify_models()
            options.evidence_directory.mkdir(parents=True, exist_ok=True)

    @classmethod
    def get_options_type(cls) -> type[OcrOptions]:
        """
        Docling factory가 사용할 프로젝트 OCR 옵션 타입을 반환한다.

        :return: 공개 OCR factory 등록용 옵션 클래스.
        """

        return FolqenaOcrOptions

    def __call__(self, conv_res: ConversionResult, page_batch: Iterable[Page]) -> Iterable[Page]:
        """
        레이아웃 영역을 OCR하고 원본 좌표의 TextCell과 비공개 근거 파일을 생성한다.

        :param conv_res: Docling이 관리하는 현재 변환 결과.
        :param page_batch: 레이아웃 분석을 마친 페이지 반복자.
        :return: OCR 셀이 결합된 페이지 반복자. 이미지 crop은 이 메서드에서 닫는다.
        :raises ValueError: 페이지/문서 렌더 상한 또는 이미지 생성 계약을 위반한 경우.
        """

        for page in page_batch:
            if not self.enabled:
                yield page
                continue

            if page.size is None:
                raise ValueError("DOCLING_PAGE_SIZE_REQUIRED")

            # 300dpi 픽셀 상한을 넘는 대형 페이지만 낮은 배율로 렌더하고 검토 근거를 남긴다.
            scale = min(self.options.scale, page_render_scale(page.size.width, page.size.height))
            if scale < self.options.scale:
                (self.evidence_directory / f"reduced-resolution-{page.page_no}.json").write_text(
                    json.dumps({"page_no": page.page_no, "dpi": round(scale * 72)})
                )

            report_progress(ParserProgress(event="PAGE_STARTED", page_no=page.page_no))
            cells: list[TextCell] = []
            observations: list[RecognitionLine] = []
            for rect in self.get_ocr_rects(page):
                if rect.area() <= 0:
                    continue

                self.total_pixels += round(rect.area() * scale**2)
                if self.total_pixels > ocr_pixel_budget(conv_res.input.page_count):
                    raise ValueError("PDF_OCR_RESOURCE_LIMIT")

                image = page.get_image(scale=scale, cropbox=rect)
                if image is None:
                    raise ValueError("DOCLING_PAGE_IMAGE_REQUIRED")

                try:
                    self.ocr.regions += 1
                    lines = self.ocr.recognize_tiled(image)
                    region = rect.to_top_left_origin(page_height=page.size.height)
                    for line in lines:
                        if line.text.strip():
                            observations.append(
                                RecognitionLine(
                                    id=f"raw:{page.page_no}:{len(observations)}",
                                    page_no=page.page_no,
                                    text=line.text,
                                    confidence=line.confidence,
                                    polygon=[
                                        (
                                            region.l + x * (region.r - region.l) / image.width,
                                            region.t + y * (region.b - region.t) / image.height,
                                        )
                                        for x, y in line.polygon
                                    ],
                                    source="page_ocr",
                                    geometry_source="recognition_crop"
                                    if line.original_text is not None
                                    else "ocr_detector",
                                    selection_reason="page_result",
                                    original_text=line.original_text,
                                    original_confidence=line.original_confidence,
                                )
                            )

                        left = min(x for x, _ in line.polygon)
                        right = max(x for x, _ in line.polygon)
                        top = min(y for _, y in line.polygon)
                        bottom = max(y for _, y in line.polygon)
                        cells.append(
                            TextCell(
                                index=len(cells),
                                text=line.text,
                                orig=line.text,
                                confidence=line.confidence,
                                from_ocr=True,
                                rect=ocr_box_to_bounding_rectangle(
                                    BoundingBox(
                                        l=left,
                                        t=top,
                                        r=right,
                                        b=bottom,
                                        coord_origin=CoordOrigin.TOPLEFT,
                                    ),
                                    original_offset=rect,
                                    scale=scale,
                                    orientation=0,
                                    im_size=image.size,
                                ),
                            )
                        )
                finally:
                    image.close()

            self.post_process_cells(cells, page, conv_res)
            evidence = self.evidence_directory / f"page-{page.page_no}.json"
            from pydantic import TypeAdapter

            evidence.write_bytes(TypeAdapter(list[TextCell]).dump_json(page.cells))
            (self.evidence_directory / f"raw-lines-{page.page_no}.json").write_bytes(
                TypeAdapter(list[RecognitionLine]).dump_json(observations)
            )
            (self.evidence_directory / "runtime.json").write_text(
                json.dumps(self.ocr.metadata(), ensure_ascii=False)
            )
            report_progress(
                ParserProgress(event="PAGE_FINISHED", page_no=page.page_no, lines=len(cells))
            )
            yield page


def ocr_engines() -> dict[str, list[type[BaseOcrModel]]]:
    """
    설치 패키지의 docling entry point에서 공개 OCR 플러그인을 반환한다.

    :return: Docling이 로드할 OCR 모델 클래스 목록.
    """

    return {"ocr_engines": [FolqenaOcrModel]}


def table_structure_engines() -> dict[str, list[type]]:
    """
    닫힌 표선 셀과 TableFormer를 결합하는 공개 표 단계 플러그인을 반환한다.

    :return: Docling 표 factory 등록 클래스 목록.
    """

    from worker.ruled_table_model import RuledTableModel

    return {"table_structure_engines": [RuledTableModel]}
