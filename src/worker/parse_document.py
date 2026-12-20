"""
격리된 자식 프로세스에서 PDF·이미지·Office·한글·글자 파일을 Docling 스키마로 변환한다.
구조화 JSON은 출력 크기 제한 안에서만 저장한다.

OCR_ENABLED=true일 때만 준비한 로컬 모델로 이미지 OCR을 수행한다.
stdout의 검증된 진행 이벤트만 부모 worker가 기록하며 stderr 원문은 버린다.
실패하면 오류 코드(.error 파일)와 함께 예외 종류·호출 경로를 PARSER_FAILED 진행 이벤트로 알린다.
worker는 --standby <작업 폴더>로 띄워 모듈을 미리 불러 두게 하고(구조 분석 설치는 그 폴더를 근거
경로로 쓰는 변환기와 모델까지 준비한다), 처리할 경로는 stdin 한 줄(JSON)로 넘긴다.
네이티브 라이브러리가 비정상 종료하면 faulthandler가 Python 호출 위치를 .fault 파일에 남긴다.
"""

import faulthandler
import hashlib
import importlib
import importlib.metadata
import json
import os
import re
import resource
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from docling_core.types.doc.document import DoclingDocument
from pydantic import ValidationError

from domain.common.logging import exception_fields
from domain.common.reading import build_reading_result
from domain.common.recognition import RecognitionResult
from worker.converted_document import ConvertedDocument, quality_of
from worker.legacy_office import (
    CONVERSIONS,
    MAX_CONVERTED_BYTES,
    MAX_OPEN_FILES,
    convert_legacy_office,
    converter_version,
)
from worker.ocr import PDFOCR
from worker.office_images import (
    OfficeImageText,
    add_chart_tables,
    add_picture_text,
    image_text_issues,
    summary_payload,
)
from worker.parse_hangul import HANGUL_SUFFIXES, parse_hangul
from worker.parse_image import parse_image
from worker.parse_limits import DEFAULT_PARSE_LIMITS, ParseLimits, read_parse_limits
from worker.parse_office import parse_office
from worker.parse_pdf import parse_pdf
from worker.parse_text import TEXT_FORMATS, parse_text
from worker.parser_process import ParserRequest
from worker.progress import ParserProgress, report_progress

if TYPE_CHECKING:
    from worker.structure import PreparedStructure

MAX_RESULT_BYTES = 8 * 1024 * 1024
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")
# 대기 모드에서 문서를 받기 전에 미리 불러 둘 모듈. 처리 중 함수 안에서 늦게 불러
# 문서마다 시간이 걸리던 모듈이다. OCR을 켠 설치(OCR_ENABLED=true)만 OCR 모듈을,
# 구조 분석 설치(PDF_PARSER=docling)만 구조 모듈을 부른다(다른 이미지에는 없는 패키지가 있다).
OCR_PRELOAD_MODULES = (
    "onnxruntime",
    "rapidocr",
    "rapidocr.cal_rec_boxes",
    "worker.ocr_reconcile",
    "worker.recognition_result",
)
STRUCTURE_PRELOAD_MODULES = (
    "transformers",
    "transformers.image_processing_utils",
    "docling.models.stages.layout.layout_model",
    "docling_ibm_models.tableformer.data_management.tf_predictor",
    "worker.structure",
    "worker.structure_result",
    "worker.ruled_table_model",
    "worker.docling_plugin",
    "worker.tableformer_cache",
    "worker.spacing_recognition",
    "worker.structure_quality",
)
# 대기 모드에서 stdin으로 받는 작업 한 줄(경로 세 개의 JSON)의 최대 길이.
MAX_REQUEST_BYTES = 4096


def document_fields(document: DoclingDocument) -> dict[str, Any]:
    """
    결과에 저장할 문서 JSON을 만든다.

    표의 grid는 칸 목록(table_cells)으로 다시 계산되는 값이다. 함께 저장하면 표가 큰 문서의 결과가
    두 배가 되므로 뺀다.

    :param document: 변환을 마친 문서.
    :return: JSON으로 쓸 수 있는 값.
    """

    fields = document.export_to_dict()
    for table in fields["tables"]:
        table["data"].pop("grid", None)

    return fields


def convert_document(input_path: Path, content: bytes, limits: ParseLimits) -> ConvertedDocument:
    """
    PDF·이미지가 아닌 원본을 확장자에 맞는 변환기로 변환한다.

    :param input_path: 원본 경로.
    :param content: 원본 bytes.
    :param limits: PPTX 슬라이드 상한.
    :return: 변환 결과.
    :raises ValueError: 형식 검증·변환에 실패한 경우.
    """

    if input_path.suffix.lower() in TEXT_FORMATS:
        return parse_text(input_path, content)

    if input_path.suffix.lower() in HANGUL_SUFFIXES:
        return parse_hangul(input_path, content)

    if input_path.suffix.lower() not in CONVERSIONS:
        return parse_office(input_path, content, limits.pptx_max_slides)

    modern_path = convert_legacy_office(input_path)
    result = parse_office(modern_path, modern_path.read_bytes(), limits.pptx_max_slides)
    result.parser["converter"] = f"libreoffice {converter_version()}"

    return result


def parse(
    input_path: Path,
    output_path: Path,
    limits: ParseLimits = DEFAULT_PARSE_LIMITS,
    structure: "PreparedStructure | None" = None,
) -> None:
    """
    원본을 다시 검증하고 텍스트/표가 있는 결과와 품질 진단을 JSON으로 기록한다.

    :param input_path: worker가 만든 전용 임시 디렉터리의 원본 경로.
    :param output_path: 같은 임시 디렉터리에 쓸 구조화 결과 경로.
    :param limits: 관리 화면의 문서 분석 설정에서 온 쪽수·슬라이드·그림 상한과 분석 제한 시간.
    :param structure: 대기 중에 모델을 불러 둔 구조 분석 변환기. None이면 PDF를 받은 뒤
        결과 경로 옆 structure-evidence를 근거 경로로 새로 만든다.
    :return: 없음.
    :raises ValueError: 부분 성공·빈 결과·출력 상한 초과인 경우.
    """

    started = time.monotonic()
    report_progress(ParserProgress(event="PARSER_STARTED"))
    content = input_path.read_bytes()
    suffix = input_path.suffix.lower()
    ocr = None

    # OCR이 켜져 있으면 PDF·이미지뿐 아니라 Office 문서 안의 그림도 OCR로 읽는다.
    if os.environ.get("OCR_ENABLED") == "true":
        ocr = PDFOCR()

    converted: ConvertedDocument | None = None

    if suffix == ".pdf":
        if not content.startswith(b"%PDF-"):
            raise ValueError("PDF_INVALID_STRUCTURE")

        pdf_parser = os.environ.get("PDF_PARSER", "pdfium")
        if pdf_parser == "docling":
            if ocr is None:
                raise ValueError("STRUCTURE_OCR_REQUIRED")

            from worker.structure import convert_structure_pdf, prepare_structure
            from worker.structure_result import build_structure_payload

            if structure is None:
                structure = prepare_structure(
                    structure_models_path(), output_path.parent / "structure-evidence"
                )

            document = convert_structure_pdf(input_path, structure, limits.pdf_max_pages)
            payload = build_structure_payload(document, content, structure.evidence)
            encoded = json.dumps(payload, ensure_ascii=False).encode()
            if len(encoded) > MAX_RESULT_BYTES:
                raise ValueError("PARSED_RESULT_SIZE_LIMIT")

            output_path.write_bytes(encoded)
            report_progress(
                ParserProgress(event="PARSER_FINISHED", total_pages=len(document.pages))
            )
            return

        if pdf_parser != "pdfium":
            raise ValueError("PDF_PARSER_INVALID")

        document = parse_pdf(content, ocr, limits.pdf_max_pages)
        parser = {"name": "pypdfium2", "version": importlib.metadata.version("pypdfium2")}
    elif suffix in IMAGE_SUFFIXES:
        document = parse_image(content, ocr)
        parser = {"name": "rapidocr", "version": importlib.metadata.version("rapidocr")}
    else:
        converted = convert_document(input_path, content, limits)
        document = converted.document
        parser = converted.parser

    image_text: OfficeImageText | None = None
    chart_tables: list[str] = []

    if converted is not None:
        # 기본 차트의 데이터를 표로 넣는다(원본 값이라 OCR 설정과 상관없다).
        chart_tables = add_chart_tables(document)

    if converted is not None and ocr is not None:
        # 문서 안 그림의 글자를 읽어 그림 바로 뒤에 넣는다. 그림을 읽었으므로 "이미지 읽지 않음"
        # 사유는 그림 OCR 사유(읽은 그림·낮은 신뢰도·읽지 못한 그림 수)로 바꾼다.
        image_text = add_picture_text(document, ocr, limits.office_max_images)
        image_text.chart_tables = chart_tables

    # 그림을 다 읽었다. 이미지까지 저장하면 결과가 크기 상한을 넘기 쉽고, 원본 파일에 그대로 있다.
    for picture in document.pictures:
        picture.image = None

    if not document.texts and not document.tables:
        raise ValueError("OCR_NO_TEXT" if ocr is not None and ocr.regions else "EMPTY_DOCUMENT")

    payload = {
        "schema_version": 2,
        "checksum": hashlib.sha256(content).hexdigest(),
        "parser": parser,
        "quality": {"status": "passed", "issues": [], "low_confidence_lines": 0, "pages": []},
        "document": document_fields(document),
    }
    if converted is not None:
        # 변환한 문서의 품질은 읽지 않은 부분·수식 캐시 누락·그림 OCR 검토 사유로 정한다.
        issues = list(converted.quality["issues"])
        if image_text is not None:
            not_read = f"{converted.code}_IMAGES_NOT_READ"
            issues = [issue for issue in issues if issue["code"] != not_read]
            issues.extend(image_text_issues(image_text, converted.code))
            payload["office_image_ocr"] = summary_payload(image_text)

        payload["quality"] = quality_of(issues)
        if chart_tables and image_text is None:
            payload["office_image_ocr"] = {
                "pictures": [],
                "skipped": 0,
                "chart_tables": chart_tables,
            }

        if converted.summary is not None:
            payload["office"] = converted.summary

    if ocr is not None and converted is None:
        payload["ocr"] = ocr.metadata()
        payload["quality"] = ocr.quality()
        if suffix in IMAGE_SUFFIXES:
            from worker.recognition_result import image_recognition_result

            payload["schema_version"] = 3
            payload["recognition"] = image_recognition_result(document, ocr).model_dump(mode="json")

    recognition = (
        RecognitionResult.model_validate(payload["recognition"])
        if "recognition" in payload
        else None
    )
    payload["reading"] = build_reading_result(document, recognition).model_dump(mode="json")
    encoded = json.dumps(payload, ensure_ascii=False).encode()

    if len(encoded) > MAX_RESULT_BYTES:
        raise ValueError("PARSED_RESULT_SIZE_LIMIT")

    output_path.write_bytes(encoded)
    report_progress(
        ParserProgress(
            event="PARSER_FINISHED",
            total_pages=len(document.pages),
            characters=sum(len(item.text) for item in document.texts),
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
        )
    )


def main() -> None:
    """
    Linux 자원 상한을 설정하고 정해진 경로(원본·결과·limits.json)의 문서 하나만 변환한다.

    경로는 명령 인자 세 개로 받거나, --standby <작업 폴더>이면 모듈(구조 분석 설치는 모델까지)을
    미리 준비한 뒤 stdin 한 줄로 받는다.

    실패하면 오류 코드를 .error 파일에 쓰고, 예외 종류·호출 경로를 PARSER_FAILED 이벤트로 알린다.
    걸리는 시간은 부모 worker의 분석 제한 시간(관리 화면의 시스템 설정, 기본 300초)이 제한한다.
    CPU 시간 제한은 두지 않는다(OCR이 여러 스레드를 쓰면 벽시계보다 빨리 쌓여 정상 문서도 끊긴다).

    :return: 없음.
    :raises SystemExit: 변환 실패 또는 잘못된 인자·작업 줄이면 종료 코드 1.
    """

    structure: PreparedStructure | None = None
    if len(sys.argv) == 3 and sys.argv[1] == "--standby":
        set_resource_limits()
        preload_modules()
        structure = prepare_standby_structure(Path(sys.argv[2]))
        request = read_request()
        input_path, output_path, limits_path = (
            request.input_path,
            request.output_path,
            request.limits_path,
        )
    elif len(sys.argv) == 4:
        input_path, output_path, limits_path = (
            Path(sys.argv[1]),
            Path(sys.argv[2]),
            Path(sys.argv[3]),
        )
        set_resource_limits()
    else:
        raise SystemExit(1)

    fault_file = output_path.with_suffix(".fault").open("w", encoding="utf-8")
    faulthandler.enable(file=fault_file, all_threads=False)

    try:
        parse(input_path, output_path, read_parse_limits(limits_path), structure)
    except ValueError as error:
        known = {
            "PDF_PARSER_INVALID",
            "STRUCTURE_OCR_REQUIRED",
            "STRUCTURE_CELL_OCR_LIMIT",
            "STRUCTURE_PAGE_REQUIRED",
            "STRUCTURE_VERSION_MISMATCH",
            "STRUCTURE_MODELS_REQUIRED",
            "STRUCTURE_MODEL_CHECKSUM_MISMATCH",
            "DOCUMENT_STRUCTURE_INCOMPLETE",
            "DOCUMENT_STRUCTURE_CELL_LIMIT",
            "EMPTY_DOCUMENT",
            "DOCUMENT_CONVERSION_FAILED",
            "INVALID_DOCX_STRUCTURE",
            "INVALID_DOCX_PATH",
            "DOCX_ARCHIVE_LIMIT",
            "DOCX_FEATURE_NOT_SUPPORTED",
            "OFFICE_PARTIAL_RESULT",
            "OFFICE_CONVERTER_UNAVAILABLE",
            "OFFICE_CONVERSION_TIMEOUT",
            "OFFICE_CONVERSION_FAILED",
            "PPTX_SLIDE_LIMIT",
            "XLSX_SHEET_LIMIT",
            "XLSX_CELL_LIMIT",
            "TEXT_ENCODING_NOT_SUPPORTED",
            "HWP_ENCRYPTED",
            "HWP_DISTRIBUTION_NOT_SUPPORTED",
            "HWP_SIZE_LIMIT",
            "HWP_CELL_LIMIT",
            "INVALID_HWP_STRUCTURE",
            "HWPX_ENCRYPTED",
            "INVALID_HWPX_STRUCTURE",
            "INVALID_HWPX_PATH",
            "HWPX_ARCHIVE_LIMIT",
            "HWPX_FEATURE_NOT_SUPPORTED",
            "CSV_CELL_LIMIT",
            "CSV_INVALID_STRUCTURE",
            "UNSUPPORTED_FILE_TYPE",
            "INVALID_PPTX_STRUCTURE",
            "INVALID_PPTX_PATH",
            "PPTX_ARCHIVE_LIMIT",
            "PPTX_FEATURE_NOT_SUPPORTED",
            "INVALID_XLSX_STRUCTURE",
            "INVALID_XLSX_PATH",
            "XLSX_ARCHIVE_LIMIT",
            "XLSX_FEATURE_NOT_SUPPORTED",
            "PARSED_RESULT_SIZE_LIMIT",
            "PDF_PAGE_LIMIT",
            "PDF_OBJECT_LIMIT",
            "PDF_TEXT_LIMIT",
            "PDF_OCR_REQUIRED",
            "PDF_TEXT_GEOMETRY_MISSING",
            "PDF_FEATURE_NOT_SUPPORTED",
            "PDF_ENCRYPTED",
            "PDF_INVALID_STRUCTURE",
        }
        known.update(
            {
                "PDF_OCR_RESOURCE_LIMIT",
                "PDF_FORM_DEPTH_LIMIT",
                "IMAGE_OCR_REQUIRED",
                "IMAGE_SIZE_LIMIT",
                "IMAGE_MULTIFRAME_NOT_SUPPORTED",
                "INVALID_IMAGE",
                "PDF_OCR_ROTATION_NOT_SUPPORTED",
                "PDF_INVALID_IMAGE_REGION",
                "OCR_PROVIDER_UNAVAILABLE",
                "OCR_PROVIDER_FALLBACK",
                "OCR_BUSY",
                "OCR_RUNTIME_VERSION_MISMATCH",
                "OCR_INFERENCE_FAILED",
                "OCR_MODEL_REVISION_MISMATCH",
                "OCR_MODEL_DICTIONARY_MISMATCH",
                "OCR_MODEL_CHECKSUM_MISMATCH",
                "OCR_MODELS_NOT_PROVISIONED",
                "OCR_INVALID_RESULT",
                "OCR_CONFIG_INVALID",
                "OCR_INPUT_PIXEL_LIMIT",
                "OCR_LOW_CONFIDENCE",
                "OCR_NO_TEXT",
            }
        )
        code = str(error) if str(error) in known else "DOCUMENT_PARSE_FAILED"
        report_failure(output_path, code, error)
        raise SystemExit(1) from None
    except MemoryError as error:
        report_failure(output_path, "PARSE_MEMORY_LIMIT", error)
        raise SystemExit(1) from None
    except Exception as error:
        # 정해 둔 코드가 없는 라이브러리 예외(KeyError·RuntimeError 등)도 종류와 위치를 남긴다.
        report_failure(output_path, "DOCUMENT_PARSE_FAILED", error)
        raise SystemExit(1) from None


def set_resource_limits() -> None:
    """
    결과 파일 크기·열린 파일 수·(Linux) 주소 공간 상한을 이 프로세스에 건다.

    파일 크기와 열린 파일 수의 최댓값(hard limit)은 LibreOffice가 올려 쓸 수 있게 더 크게 둔다.
    CUDA는 시작할 때 실제 사용량보다 훨씬 큰 주소 공간을 잡아 상한이 있으면 추론이 실패한다. 그래서
    OCR_DEVICE=cuda이면 주소 공간 상한을 걸지 않고 worker 컨테이너의 메모리 한도만 쓴다.

    :return: 없음.
    """

    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_RESULT_BYTES, MAX_CONVERTED_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, MAX_OPEN_FILES))

    if sys.platform == "linux" and os.environ.get("OCR_DEVICE", "cpu") != "cuda":
        address_space = 8 * 1024**3 if os.environ.get("PDF_PARSER") == "docling" else 4 * 1024**3
        resource.setrlimit(resource.RLIMIT_AS, (address_space, address_space))


def preload_modules() -> None:
    """
    설치 종류(OCR_ENABLED·PDF_PARSER)에 맞는 분석 모듈을 문서를 받기 전에 불러 둔다.

    모델은 불러오지 않는다(문서마다 새로 만든다). import가 실패하면 그대로 예외로 끝난다.

    :return: 없음.
    """

    names: list[str] = []
    if os.environ.get("OCR_ENABLED") == "true":
        names.extend(OCR_PRELOAD_MODULES)

    if os.environ.get("PDF_PARSER") == "docling":
        names.extend(STRUCTURE_PRELOAD_MODULES)

    for name in names:
        importlib.import_module(name)


def structure_models_path() -> Path:
    """
    구조 모델 경로를 환경 변수(STRUCTURE_MODELS_PATH)에서 읽는다.

    :return: 읽기 전용으로 마운트한 구조 모델 경로. 없으면 /structure-models.
    """

    return Path(os.environ.get("STRUCTURE_MODELS_PATH", "/structure-models"))


def prepare_standby_structure(work_directory: Path) -> "PreparedStructure | None":
    """
    구조 분석 설치(PDF_PARSER=docling, OCR_ENABLED=true)면 문서를 받기 전에 변환기·모델을 준비한다.

    근거 경로는 부모 worker가 이 자식에게 준 작업 폴더 안의 structure-evidence다.
    준비가 실패하면(모델 체크섬 불일치 등) None을 돌려준다. 그러면 parse가 PDF를 받은 뒤 다시
    준비하면서 같은 오류를 그 문서의 오류 코드로 보고한다(문서 없이 자식이 끝나면 오류가 문서에
    남지 않는다).

    :param work_directory: 부모가 만들고 정리하는 이 자식 전용 폴더.
    :return: 준비한 변환기. 구조 분석 설치가 아니거나 준비가 실패하면 None.
    :raises SystemExit: 작업 폴더가 디렉터리가 아니면 종료 코드 1.
    """

    if not work_directory.is_dir():
        raise SystemExit(1)

    structure_install = (
        os.environ.get("PDF_PARSER") == "docling" and os.environ.get("OCR_ENABLED") == "true"
    )
    if not structure_install:
        return None

    from worker.structure import prepare_structure

    try:
        return prepare_structure(structure_models_path(), work_directory / "structure-evidence")
    except Exception:
        # 오류를 버리지 않는다. parse가 같은 준비를 다시 해 문서 오류 코드로 보고한다.
        return None


def read_request() -> ParserRequest:
    """
    stdin에서 작업 한 줄(JSON)을 읽어 검증한다.

    :return: 원본·결과·limits.json 경로.
    :raises SystemExit: 줄이 없거나 길이 상한을 넘거나 형식이 틀리면 종료 코드 1.
    """

    line = sys.stdin.buffer.readline(MAX_REQUEST_BYTES + 1)
    if not line.endswith(b"\n") or len(line) > MAX_REQUEST_BYTES:
        raise SystemExit(1)

    try:
        return ParserRequest.model_validate_json(line)
    except ValidationError:
        raise SystemExit(1) from None


def safe_text(value: object, pattern: str, limit: int) -> str | None:
    """
    진행 이벤트 스키마에 맞게 허용 문자 밖의 글자를 _로 바꾸고 길이를 자른다.

    :param value: 원래 값(None이면 그대로 None).
    :param pattern: 허용 문자 정규식의 부정 문자 집합(예: r"[^A-Za-z0-9_.]").
    :param limit: 최대 길이.
    :return: 정리한 문자열. 비었으면 None.
    """

    if value is None:
        return None

    cleaned = re.sub(pattern, "_", str(value))[:limit]
    return cleaned or None


def report_failure(output_path: Path, code: str, error: BaseException) -> None:
    """
    오류 코드를 .error 파일에 쓰고 예외 종류·위치·호출 경로를 PARSER_FAILED 이벤트로 알린다.

    정해 둔 코드의 예외(ValueError)는 원인 예외(__cause__)가 있으면 그 종류도 함께 알린다.

    :param output_path: 결과 JSON 경로(.error 파일 위치 기준).
    :param code: 고정 오류 코드.
    :param error: 실패를 일으킨 예외.
    :return: 없음.
    """

    output_path.with_suffix(".error").write_text(code)
    fields = exception_fields(error)
    report_progress(
        ParserProgress(
            event="PARSER_FAILED",
            error_code=code,
            exception_type=safe_text(fields.get("exception_type"), r"[^A-Za-z0-9_.]", 200),
            exception_location=safe_text(
                fields.get("exception_location"), r"[^A-Za-z0-9_.:<> -]", 300
            ),
            traceback=safe_text(fields.get("traceback"), r"[^A-Za-z0-9_.:<> -]", 3000),
            cause_type=safe_text(fields.get("cause_type"), r"[^A-Za-z0-9_.]", 200),
            exception_message=safe_text(fields.get("exception_message"), r"[\r\n]", 500),
        )
    )


if __name__ == "__main__":
    main()
