"""
파서 자식 프로세스에서 PPTX·XLSX를 Docling 문서로 변환하고, 파서가 읽지 않거나 믿기 어려운 부분을
품질 검토 사유로 남긴다.

PPTX는 슬라이드마다 페이지(page_no = 슬라이드 번호)이고, XLSX는 시트마다 페이지(page_no = 시트
순서)다.
XLSX 표의 출처는 Docling이 셀 단위 좌표(0부터 센 열·행)로 남긴다.

XLSX 처리 원칙:
- 매크로·수식을 실행하지 않고 외부 연결을 갱신하지 않는다. 값은 파일에 저장된 계산 결과(캐시 값)를
  Docling이 표시 형식에 맞춰 읽는다. 빈 셀은 빈 글자, 0은 "0"으로 남아 서로 구분된다.
- openpyxl로 수식 원문과 캐시 값을 따로 한 번 더 읽어, 캐시 값이 없는 수식 셀(파일을 계산 없이
저장한
  경우 빈칸으로 보임)을 셀 주소와 함께 검토 사유로 남기고 그 셀이 든 표에 연결한다.
- 시트 수·값 있는 셀 수 상한을 넘으면 변환하지 않는다.

PPTX·XLSX 공통으로 이미지·포함 개체는 읽지 않으므로, 있으면 개수를 검토 사유로 남긴다.
검토 사유가 하나라도 있으면 품질 상태는 needs_review다.
"""

import importlib.metadata
from dataclasses import dataclass
from io import BytesIO
from itertools import zip_longest
from pathlib import Path
from typing import Any

from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.document_converter import DocumentConverter
from docling_core.types.doc.document import DoclingDocument
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.formula import ArrayFormula
from pptx import Presentation

from domain.common.ooxml import PPTX, XLSX, InvalidDocument, OoxmlFeatures, validate_ooxml
from domain.common.system_settings import PPTX_MAX_SLIDES

MAX_XLSX_SHEETS = 64
MAX_XLSX_CELLS = 200_000
# 셀 주소를 검토 사유에 남기는 최대 개수(시트마다). 나머지는 개수만 센다.
MAX_LISTED_CELLS = 20


@dataclass
class SheetFormulas:
    """
    시트 하나의 값 있는 셀 수, 수식 셀 수, 캐시 값이 없는 수식 셀의 0부터 센 (열, 행) 좌표다.
    """

    name: str
    page_no: int
    value_cells: int
    formula_cells: int
    missing_cached: list[tuple[int, int]]


@dataclass
class OfficeResult:
    """
    변환한 Docling 문서와 결과 JSON에 넣을 파서 정보·품질·형식별 요약이다.
    """

    document: DoclingDocument
    parser: dict[str, str]
    quality: dict[str, Any]
    summary: dict[str, Any]


def is_formula(value: object) -> bool:
    """
    openpyxl이 수식 읽기 모드에서 돌려준 값이 수식인지 확인한다.

    :param value: 셀 값.
    :return: "="로 시작하는 문자열이거나 배열 수식이면 True.
    """

    if isinstance(value, ArrayFormula):
        return True

    return isinstance(value, str) and value.startswith("=")


def inspect_workbook(content: bytes) -> list[SheetFormulas]:
    """
    수식 원문과 캐시 값을 각각 읽기 전용으로 열어 시트별 수식·캐시 누락을 센다.

    외부 연결은 불러오지 않는다(keep_links=False). 시트 크기 정보가 틀린 파일도 끝까지 읽도록
    크기 정보를 다시 계산한다.

    :param content: 검증을 마친 XLSX 원본.
    :return: 시트 순서(1부터)대로의 요약.
    :raises ValueError: 시트 수 상한(XLSX_SHEET_LIMIT)·값 있는 셀 수 상한(XLSX_CELL_LIMIT)을 넘은
        경우.
    """

    formulas = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    cached = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)

    try:
        if len(formulas.sheetnames) > MAX_XLSX_SHEETS:
            raise ValueError("XLSX_SHEET_LIMIT")

        sheets: list[SheetFormulas] = []
        total_cells = 0
        for page_no, name in enumerate(formulas.sheetnames, start=1):
            summary = SheetFormulas(name, page_no, 0, 0, [])
            formula_sheet = formulas[name]
            cached_sheet = cached[name]
            if not hasattr(formula_sheet, "iter_rows"):
                sheets.append(summary)
                continue

            formula_sheet.reset_dimensions()
            cached_sheet.reset_dimensions()
            formula_rows = formula_sheet.iter_rows(min_row=1, min_col=1, values_only=True)
            cached_rows = cached_sheet.iter_rows(min_row=1, min_col=1, values_only=True)
            # 캐시 값 행이 더 짧으면 없는 칸은 빈 값으로 본다(zip_longest).
            paired_rows = zip_longest(formula_rows, cached_rows, fillvalue=())
            for row_index, (formula_row, cached_row) in enumerate(paired_rows):
                for column_index, value in enumerate(formula_row):
                    if value is None:
                        continue

                    summary.value_cells += 1
                    if not is_formula(value):
                        continue

                    summary.formula_cells += 1
                    has_cached = column_index < len(cached_row)
                    if not has_cached or cached_row[column_index] is None:
                        summary.missing_cached.append((column_index, row_index))

            total_cells += summary.value_cells
            if total_cells > MAX_XLSX_CELLS:
                raise ValueError("XLSX_CELL_LIMIT")

            sheets.append(summary)

        return sheets
    finally:
        formulas.close()
        cached.close()


def cell_address(column: int, row: int) -> str:
    """
    0부터 센 열·행을 A1 형식 주소로 바꾼다.

    :param column: 0부터 센 열.
    :param row: 0부터 센 행.
    :return: 예: (0, 0) → "A1".
    """

    return f"{get_column_letter(column + 1)}{row + 1}"


def table_ref_at(document: DoclingDocument, page_no: int, column: int, row: int) -> str | None:
    """
    시트의 셀 좌표를 덮는 Docling 표의 참조를 찾는다.

    :param document: 변환한 문서.
    :param page_no: 시트 순서(1부터).
    :param column: 0부터 센 열.
    :param row: 0부터 센 행.
    :return: 표 참조(예: "#/tables/2"), 없으면 None.
    """

    for table in document.tables:
        for prov in table.prov:
            box = prov.bbox
            inside = box.l <= column < box.r and box.t <= row < box.b
            if prov.page_no == page_no and inside:
                return table.self_ref

    return None


def formula_issues(document: DoclingDocument, sheets: list[SheetFormulas]) -> list[dict[str, Any]]:
    """
    캐시 값이 없는 수식 셀을 표별 검토 사유로 만든다.

    같은 표의 셀은 한 사유로 묶고 주소는 MAX_LISTED_CELLS개까지만 남긴다. 표 밖 셀은 시트 단위
    사유다.

    :param document: 변환한 문서.
    :param sheets: 시트별 수식 요약.
    :return: id·category·ref·code·page_no·sheet·cells·count가 있는 사유 목록.
    """

    issues: list[dict[str, Any]] = []
    for sheet in sheets:
        grouped: dict[str | None, list[tuple[int, int]]] = {}
        for column, row in sheet.missing_cached:
            grouped.setdefault(table_ref_at(document, sheet.page_no, column, row), []).append(
                (column, row)
            )

        for ref, cells in grouped.items():
            issues.append(
                {
                    "id": f"xlsx-formula-{len(issues) + 1}",
                    "category": "content",
                    "ref": ref,
                    "code": "XLSX_FORMULA_CACHED_VALUE_MISSING",
                    "page_no": sheet.page_no,
                    "sheet": sheet.name,
                    "cells": [
                        cell_address(column, row) for column, row in cells[:MAX_LISTED_CELLS]
                    ],
                    "count": len(cells),
                }
            )

    return issues


def feature_issues(features: OoxmlFeatures, code: str) -> list[dict[str, Any]]:
    """
    파서가 읽지 않는 이미지·포함 개체·외부 연결을 문서 단위 검토 사유로 만든다.

    :param features: 검증에서 센 개수.
    :param code: 형식 코드(DOCX·PPTX·XLSX).
    :return: 개수가 있는 항목만 담은 사유 목록.
    """

    counts = {
        f"{code}_IMAGES_NOT_READ": features.media_parts,
        f"{code}_EMBEDDED_OBJECTS_NOT_READ": features.embedded_objects,
        f"{code}_EXTERNAL_LINKS_NOT_REFRESHED": features.external_links,
    }
    return [
        {"id": issue_code.lower(), "category": "document", "code": issue_code, "count": count}
        for issue_code, count in counts.items()
        if count
    ]


def convert_with_docling(input_path: Path, input_format: InputFormat) -> DoclingDocument:
    """
    지정한 형식만 허용한 Docling 변환기로 파일을 변환한다.

    :param input_path: 원본 경로(확장자로 형식을 고른다).
    :param input_format: 허용할 형식 하나.
    :return: 변환한 문서.
    :raises ValueError: 변환이 완전히 성공하지 않은 경우(OFFICE_PARTIAL_RESULT), 파이프라인이 실패한
        경우(DOCUMENT_CONVERSION_FAILED).
    """

    try:
        result = DocumentConverter(allowed_formats=[input_format]).convert(input_path)
    except RuntimeError:
        # Docling 파이프라인이 파일을 읽지 못한 경우다. 스택 트레이스 대신 고정 오류 코드로 남긴다.
        raise ValueError("DOCUMENT_CONVERSION_FAILED") from None

    if result.status != ConversionStatus.SUCCESS:
        raise ValueError("OFFICE_PARTIAL_RESULT")

    return result.document


def quality_of(issues: list[dict[str, Any]]) -> dict[str, Any]:
    """
    검토 사유로 품질 정보를 만든다.

    :param issues: 검토 사유.
    :return: 사유가 있으면 needs_review, 없으면 passed인 품질 정보.
    """

    return {
        "status": "needs_review" if issues else "passed",
        "issues": issues,
        "low_confidence_lines": 0,
        "pages": [],
    }


def parser_info() -> dict[str, str]:
    """
    결과에 기록할 파서 이름·버전을 만든다.

    :return: docling-slim 이름·버전.
    """

    return {"name": "docling-slim", "version": importlib.metadata.version("docling-slim")}


def parse_pptx(
    input_path: Path, content: bytes, max_slides: int = PPTX_MAX_SLIDES.default
) -> OfficeResult:
    """
    PPTX를 검증·변환하고 슬라이드 수·읽지 않은 부분을 기록한다.

    :param input_path: 원본 경로.
    :param content: 원본 bytes.
    :param max_slides: 분석할 수 있는 최대 슬라이드 수(관리 화면의 문서 분석 설정).
    :return: 변환 결과.
    :raises InvalidDocument: 구조·상한·금지 기능 검사에 실패한 경우.
    :raises ValueError: 슬라이드 수 상한(PPTX_SLIDE_LIMIT)·부분 변환(OFFICE_PARTIAL_RESULT).
    """

    features = validate_ooxml(content, PPTX)
    slide_count = len(Presentation(BytesIO(content)).slides)

    if slide_count > max_slides:
        raise ValueError("PPTX_SLIDE_LIMIT")

    document = convert_with_docling(input_path, InputFormat.PPTX)
    issues = feature_issues(features, PPTX.code)

    return OfficeResult(
        document=document,
        parser=parser_info(),
        quality=quality_of(issues),
        summary={"format": "pptx", "slides": slide_count},
    )


def parse_xlsx(input_path: Path, content: bytes) -> OfficeResult:
    """
    XLSX를 검증·변환하고 시트별 수식·캐시 누락과 읽지 않은 부분을 기록한다.

    :param input_path: 원본 경로.
    :param content: 원본 bytes.
    :return: 변환 결과. summary.sheets에 시트 이름·순서·값 있는 셀 수·수식 셀 수·캐시 누락 수가
        있다.
    :raises InvalidDocument: 구조·상한·금지 기능 검사에 실패한 경우.
    :raises ValueError: 시트·셀 상한(XLSX_SHEET_LIMIT·XLSX_CELL_LIMIT)·부분
        변환(OFFICE_PARTIAL_RESULT).
    """

    features = validate_ooxml(content, XLSX)
    sheets = inspect_workbook(content)
    document = convert_with_docling(input_path, InputFormat.XLSX)
    issues = feature_issues(features, XLSX.code) + formula_issues(document, sheets)
    summary = {
        "format": "xlsx",
        "sheets": [
            {
                "name": sheet.name,
                "page_no": sheet.page_no,
                "value_cells": sheet.value_cells,
                "formula_cells": sheet.formula_cells,
                "formula_cached_missing": len(sheet.missing_cached),
            }
            for sheet in sheets
        ],
    }

    return OfficeResult(
        document=document, parser=parser_info(), quality=quality_of(issues), summary=summary
    )


def parse_office(
    input_path: Path, content: bytes, max_slides: int = PPTX_MAX_SLIDES.default
) -> OfficeResult:
    """
    확장자에 따라 PPTX 또는 XLSX 변환을 고른다.

    :param input_path: 원본 경로(.pptx 또는 .xlsx).
    :param content: 원본 bytes.
    :param max_slides: PPTX 최대 슬라이드 수.
    :return: 변환 결과.
    :raises InvalidDocument: 지원하지 않는 확장자(UNSUPPORTED_FILE_TYPE)이거나 검증에 실패한 경우.
    :raises ValueError: 형식별 상한·부분 변환.
    """

    extension = input_path.suffix.lower()
    if extension == ".pptx":
        return parse_pptx(input_path, content, max_slides)

    if extension == ".xlsx":
        return parse_xlsx(input_path, content)

    raise InvalidDocument("UNSUPPORTED_FILE_TYPE")
