"""
고정 Docling 레이아웃·표 모델과 프로젝트 OCR 플러그인으로 PDF 구조를 복원한다.

CPU 후보 경로에서만 사용하며 모델 다운로드와 기존 결과 덮어쓰기를 수행하지 않는다.
"""

import hashlib
import importlib.metadata
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.pipeline_options import (
    PdfPipelineOptions,
    TableFormerMode,
)
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc.document import DoclingDocument

from domain.common.ooxml import InvalidDocument
from domain.common.system_settings import PARSE_TIMEOUT_SECONDS, PDF_MAX_PAGES
from worker.docling_plugin import FolqenaOcrOptions
from worker.parse_limits import PARSER_CPU_THREADS
from worker.parse_pdf import (
    MAX_PAGE_OBJECTS,
    MAX_TEXT_CHARACTERS,
    page_render_scale,
)
from worker.progress import ParserProgress, report_progress

# 문서 하나의 결과에 담는 표 칸 상한의 최솟값과, 쪽수가 많을 때 쪽마다 더 허용하는 칸 수.
MAX_TABLE_CELLS = 5000
MAX_PAGE_TABLE_CELLS = 500

STRUCTURE_MODEL_FILES = {
    "docling-project--docling-layout-heron/config.json": (
        "fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d"
    ),
    "docling-project--docling-layout-heron/model.safetensors": (
        "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c"
    ),
    "docling-project--docling-layout-heron/preprocessor_config.json": (
        "cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1"
    ),
    (
        "docling-project--docling-models/model_artifacts/tableformer/accurate/"
        "tableformer_accurate.safetensors"
    ): ("2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9"),
    "docling-project--docling-models/model_artifacts/tableformer/accurate/tm_config.json": (
        "984e122ceb8ccf84d84c9d2882f6f2302a44b4f1e577babd6289892c36f3cffd"
    ),
}


def verify_structure_models(root: Path) -> None:
    """
    고정 버전과 필수 구조 모델의 SHA256을 검사하고 누락·변경을 거부한다.

    :param root: 읽기 전용으로 마운트한 구조 모델 디렉터리.
    :return: 없음.
    :raises InvalidDocument: 버전·파일·체크섬이 일치하지 않는 경우.
    """

    if importlib.metadata.version("docling-slim") != "2.150.1":
        raise InvalidDocument("STRUCTURE_VERSION_MISMATCH")

    for name, expected in STRUCTURE_MODEL_FILES.items():
        path = root / name
        if not path.is_file():
            raise InvalidDocument("STRUCTURE_MODELS_REQUIRED")

        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()

        if actual != expected:
            raise InvalidDocument("STRUCTURE_MODEL_CHECKSUM_MISMATCH")


def validate_structure_pdf(content: bytes, max_pages: int = PDF_MAX_PAGES.default) -> int:
    """
    모델 로드 전에 페이지·객체·문자·폼 깊이·회전·최소 OCR 해상도(100dpi) 상한을 검사한다.

    :param content: API/worker가 파일 크기와 checksum을 확인한 PDF bytes.
    :param max_pages: 분석할 수 있는 최대 쪽수(관리 화면의 문서 분석 설정).
    :return: 검사를 통과한 PDF 쪽수.
    :raises InvalidDocument: 페이지·객체·문자·폼 깊이·회전·픽셀 상한을 위반하는 경우.
    """

    with pdfium.PdfDocument(content) as document:
        if not 0 < len(document) <= max_pages:
            raise InvalidDocument("PDF_PAGE_LIMIT")

        characters = 0
        for index in range(len(document)):
            with closing(document[index]) as page:
                for count, obj in enumerate(page.get_objects(max_depth=8), start=1):
                    if count > MAX_PAGE_OBJECTS:
                        raise InvalidDocument("PDF_OBJECT_LIMIT")

                    if obj.type == pdfium.raw.FPDF_PAGEOBJ_FORM and obj.level >= 7:
                        raise InvalidDocument("PDF_FORM_DEPTH_LIMIT")

                with closing(page.get_textpage()) as text_page:
                    characters += text_page.count_chars()
                    if characters > MAX_TEXT_CHARACTERS:
                        raise InvalidDocument("PDF_TEXT_LIMIT")

                width, height = page.get_size()
                if page.get_rotation() != 0:
                    raise InvalidDocument("PDF_OCR_ROTATION_NOT_SUPPORTED")

                # 대형 페이지는 픽셀 상한에 맞춰 해상도를 낮추고, 100dpi 미만이 필요하면 거부한다.
                page_render_scale(width, height)

        return len(document)


@dataclass(frozen=True)
class PreparedStructure:
    """
    모델을 불러 둔 구조 분석 변환기와 그 변환기가 OCR·표 근거를 쓰는 경로다.

    변환기 하나로 문서 하나만 변환한다(파서 자식이 문서마다 새로 뜬다).
    """

    converter: DocumentConverter
    evidence: Path


def prepare_structure(models: Path, evidence: Path) -> PreparedStructure:
    """
    구조 모델을 검사하고 레이아웃·OCR·표 모델을 불러 둔 변환기를 만든다.

    대기 중인 파서 자식이 문서를 받기 전에 부르면 문서마다 걸리던 모델 준비 시간이 줄어든다.
    Docling 문서 시간 제한은 분석 제한 시간 설정의 최댓값(3600초)으로 둔다. 실제 제한은 부모
    worker가 쪽수를 반영해 자식을 끝내는 것으로 지킨다(부모의 시간 측정이 자식보다 먼저 시작한다).

    :param models: 명시적으로 준비한 고정 구조 모델 경로.
    :param evidence: 이 변환기가 OCR·표 근거를 쓸 비공개 경로. 호출자가 삭제한다.
    :return: 모델을 불러 둔 변환기와 근거 경로.
    :raises InvalidDocument: 모델 버전·파일·체크섬 검사에 실패한 경우.
    """

    from worker.layout_regions import ParagraphPdfPipeline
    from worker.ruled_table_model import RuledTableOptions
    from worker.tableformer_cache import install_projection_cache

    verify_structure_models(models)
    options = PdfPipelineOptions(
        artifacts_path=models,
        accelerator_options=AcceleratorOptions(
            device=AcceleratorDevice.CPU, num_threads=PARSER_CPU_THREADS
        ),
        allow_external_plugins=True,
        do_ocr=True,
        do_table_structure=True,
        generate_page_images=False,
        document_timeout=PARSE_TIMEOUT_SECONDS.maximum,
        ocr_options=FolqenaOcrOptions(evidence_directory=evidence, replace_broken_text_layer=True),
        table_structure_options=RuledTableOptions(
            mode=TableFormerMode.ACCURATE, evidence_directory=evidence
        ),
    )
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_cls=ParagraphPdfPipeline, pipeline_options=options
            )
        },
    )
    converter.initialize_pipeline(InputFormat.PDF)
    # 표 구조 모델(TableFormer)의 반복 projection을 재사용한다. 결과는 같고 표 단계 시간만 줄어든다.
    install_projection_cache()

    return PreparedStructure(converter=converter, evidence=evidence)


def table_cell_budget(pages: int) -> int:
    """
    문서 하나의 결과에 담을 수 있는 표 칸 수를 쪽수로 정한다.

    :param pages: PDF 쪽수.
    :return: 문서당 표 칸 상한.
    """

    return max(MAX_TABLE_CELLS, pages * MAX_PAGE_TABLE_CELLS)


def convert_structure_pdf(
    source: Path,
    structure: PreparedStructure,
    max_pages: int = PDF_MAX_PAGES.default,
) -> DoclingDocument:
    """
    레이아웃→OCR→표 구조→문서 조립을 CPU에서 실행하고 부분 성공을 거부한다.

    쪽수를 검사한 뒤 PDF_PAGES_COUNTED 진행 이벤트로 부모 worker에 알린다(부모는 그 쪽수로
    제한 시간과 lease를 늘린다).

    :param source: 작업별 임시 디렉터리의 원본 PDF.
    :param structure: prepare_structure로 만든 변환기와 근거 경로. 문서 하나에만 쓴다.
    :param max_pages: 분석할 수 있는 최대 쪽수.
    :return: 제목·표/행열/셀·읽기 순서를 포함하는 Docling 문서.
    :raises InvalidDocument: 자원 검사·완전 변환·셀 개수 계약에 실패한 경우.
    """

    pages = validate_structure_pdf(source.read_bytes(), max_pages)
    report_progress(ParserProgress(event="PDF_PAGES_COUNTED", total_pages=pages))
    report_progress(ParserProgress(event="STRUCTURE_STARTED"))
    result = structure.converter.convert(source, raises_on_error=False)

    if result.status != ConversionStatus.SUCCESS:
        # Docling은 쪽마다 난 예외를 문구로만 돌려준다. 상한에 걸린 경우는 실제 코드를 알린다.
        for code in ("PDF_OCR_RESOURCE_LIMIT", "STRUCTURE_CELL_OCR_LIMIT"):
            if any(code in error.error_message for error in result.errors):
                raise InvalidDocument(code)

        raise InvalidDocument("DOCUMENT_STRUCTURE_INCOMPLETE")

    if sum(len(table.data.table_cells) for table in result.document.tables) > table_cell_budget(
        pages
    ):
        raise InvalidDocument("DOCUMENT_STRUCTURE_CELL_LIMIT")

    refine_structured_headers(result.document, source, structure.evidence)

    return result.document


def refine_structured_headers(document: DoclingDocument, source: Path, evidence: Path) -> None:
    """
    구조 분석이 제목으로 분류한 한 줄 영역만 재인식하고 변경 전 문구를 보존한다.

    정상 내장 텍스트 페이지는 다시 읽지 않는다. 추가 호출은 문서당 16회다.

    :param document: 레이아웃/표 복원을 마친 문서. 제목 text만 검증 뒤 갱신한다.
    :param source: 좌표와 글자 픽셀을 확인할 원본 PDF.
    :param evidence: 변경 전/후 문구와 실제 모델 점수를 보존할 비공개 디렉터리.
    :return: 없음.
    """

    import json

    from docling_core.types.doc.labels import DocItemLabel
    from PIL import ImageOps

    from domain.common.recognition import RecognitionLine
    from worker.ocr import PDFOCR
    from worker.parse_pdf import native_text_is_usable
    from worker.ruled_table_model import cell_text_boxes, line_bands

    ocr = PDFOCR()
    records = []
    calls = 0

    with pdfium.PdfDocument(source) as pdf:
        for item in document.texts:
            if item.label not in (DocItemLabel.TITLE, DocItemLabel.SECTION_HEADER):
                continue

            if len(item.prov) != 1 or calls + 2 > 16:
                continue

            prov = item.prov[0]
            with closing(pdf[prov.page_no - 1]) as page:
                with closing(page.get_textpage()) as textpage:
                    native = textpage.get_text_bounded()
                    if native.strip() and native_text_is_usable(native):
                        continue

                width, height = page.get_size()
                box = prov.bbox.to_top_left_origin(page_height=height)
                if box.r - box.l < (box.b - box.t) * 3:
                    continue

                scale = page_render_scale(width, height)
                with closing(page.render(scale=scale)) as bitmap:
                    with bitmap.to_pil().convert("RGB") as image:
                        cropbox = (
                            max(0, round((box.l - 3) * scale)),
                            max(0, round((box.t - 3) * scale)),
                            min(image.width, round((box.r + 3) * scale)),
                            min(image.height, round((box.b + 3) * scale)),
                        )
                        with image.crop(cropbox) as crop:
                            if len(line_bands(crop)) != 1:
                                continue

                            bounds = cell_text_boxes(crop)[0]
                            region_polygon = [
                                (
                                    (cropbox[0] + x) * width / image.width,
                                    (cropbox[1] + y) * height / image.height,
                                )
                                for x, y in (
                                    (bounds[0], bounds[1]),
                                    (bounds[2], bounds[1]),
                                    (bounds[2], bounds[3]),
                                    (bounds[0], bounds[3]),
                                )
                            ]
                            with ImageOps.expand(crop, border=8, fill="white") as padded:
                                calls += 1
                                first = ocr.recognize_crop(padded)
                                with ImageOps.autocontrast(padded) as adjusted:
                                    calls += 1
                                    second = ocr.recognize_crop(adjusted)

            if (
                first is None
                or second is None
                or first.text != second.text
                or min(first.confidence, second.confidence) < 0.95
            ):
                continue

            records.append(
                {
                    "ref": item.self_ref,
                    "original_text": item.text,
                    "text": first.text,
                    "confidence": min(first.confidence, second.confidence),
                    "lines": [
                        RecognitionLine(
                            id=f"header:{item.self_ref}",
                            page_no=prov.page_no,
                            text=first.text,
                            confidence=min(first.confidence, second.confidence),
                            polygon=region_polygon,
                            source="header_ocr",
                            geometry_source="ink_projection",
                            selection_reason="header_consensus",
                            original_text=item.text,
                        ).model_dump(mode="json")
                    ],
                }
            )
            item.text = first.text

    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "headers.json").write_text(json.dumps(records, ensure_ascii=False))
