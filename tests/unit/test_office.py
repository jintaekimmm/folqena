"""
PPTX·XLSX 업로드 검증과 worker 변환 규칙을 검사한다: 구조·매크로·외부 연결, 슬라이드·시트 출처,
0과 빈 값 구분, 캐시 값 없는 수식의 검토 사유, 읽기 결과·chunk 생성까지.

합성 파일만 메모리·pytest 임시 디렉터리에서 만들고 DB·Garage·OpenSearch에 접속하지 않는다.
"""

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from domain.common.ooxml import DOCX, PPTX, XLSX, InvalidDocument, validate_ooxml
from domain.models import Document
from tests.fixtures.office import make_pptx, make_xlsx
from worker.documents import ParsedResultGate
from worker.indexing import build_index_documents
from worker.parse_document import parse
from worker.parse_office import parse_office

DOCUMENT = Document(
    id=UUID("6f1c2a9e-0b7d-4e3a-8c55-2d9f1e4b7a11"),
    project_id=UUID("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"),
)
INDEXED_AT = datetime(2026, 11, 26, tzinfo=UTC)
EXTERNAL_LINK_RELS = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="rId1" TargetMode="External" Target="file:///other.xlsx" '
    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLinkPath"/>'
    b"</Relationships>"
)


def with_extra_part(content: bytes, name: str, data: bytes) -> bytes:
    """
    OOXML ZIP에 항목 하나를 더한 사본을 만든다.

    :param content: 원본 ZIP bytes.
    :param name: 더할 항목 이름.
    :param data: 항목 내용.
    :return: 항목을 더한 ZIP bytes.
    """

    output = BytesIO()
    with ZipFile(BytesIO(content)) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for entry in source.infolist():
            target.writestr(entry, source.read(entry))

        target.writestr(name, data)

    return output.getvalue()


def test_pptx_and_xlsx_pass_validation_and_report_unread_parts() -> None:
    """
    정상 PPTX·XLSX는 통과하고, XLSX 외부 통합 문서 연결은 거부하지 않고 개수로 돌려주는지 확인한다.

    :return: 없음.
    """

    assert validate_ooxml(make_pptx(), PPTX).external_links == 0
    link_part = "xl/externalLinks/_rels/externalLink1.xml.rels"
    linked = with_extra_part(make_xlsx(), link_part, EXTERNAL_LINK_RELS)

    assert validate_ooxml(linked, XLSX).external_links == 1


def test_macros_wrong_type_are_rejected_and_docx_external_targets_are_counted() -> None:
    """
    매크로 항목·다른 형식으로 위장한 파일은 거부하고,
    DOCX의 외부 대상은 PPTX·XLSX처럼 세는지 확인한다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="XLSX_FEATURE_NOT_SUPPORTED"):
        validate_ooxml(with_extra_part(make_xlsx(), "xl/vbaProject.bin", b"0"), XLSX)

    with pytest.raises(InvalidDocument, match="INVALID_PPTX_STRUCTURE"):
        validate_ooxml(make_xlsx(), PPTX)

    with pytest.raises(InvalidDocument, match="UNSUPPORTED_FILE_TYPE"):
        validate_ooxml(b"%PDF-1.7", XLSX)

    docx = with_extra_part(make_docx_like(), "word/_rels/x.rels", EXTERNAL_LINK_RELS)
    assert validate_ooxml(docx, DOCX).external_links == 1

    with pytest.raises(InvalidDocument, match="DOCX_FEATURE_NOT_SUPPORTED"):
        validate_ooxml(with_extra_part(make_docx_like(), "word/vbaProject.bin", b"0"), DOCX)


def make_docx_like() -> bytes:
    """
    DOCX 필수 부분만 있는 최소 ZIP을 만든다(외부 대상·매크로 검사용).

    :return: DOCX 형식 식별자가 있는 ZIP bytes.
    """

    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Override PartName="/word/document.xml" ContentType="application/'
            b'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr("_rels/.rels", b"<Relationships/>")
        archive.writestr("word/document.xml", b"<document/>")

    return output.getvalue()


def write_input(tmp_path: Path, name: str, content: bytes) -> Path:
    """
    파서 입력 파일을 임시 디렉터리에 쓴다.

    :param tmp_path: pytest 임시 디렉터리.
    :param name: 파일 이름(확장자로 형식을 고른다).
    :param content: 파일 내용.
    :return: 쓴 파일 경로.
    """

    path = tmp_path / name
    path.write_bytes(content)

    return path


def test_pptx_text_and_table_keep_slide_numbers(tmp_path: Path) -> None:
    """
    슬라이드 글자·표가 슬라이드 번호를 출처 페이지로 갖고, 이미지가 없으면 품질이 통과인지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    result = parse_office(write_input(tmp_path, "deck.pptx", make_pptx()), make_pptx())

    pages_by_text = {item.text: item.prov[0].page_no for item in result.document.texts if item.prov}
    assert pages_by_text["분기 계획 / Quarterly plan"] == 1
    assert pages_by_text["예산 요약"] == 2
    assert [table.prov[0].page_no for table in result.document.tables] == [2]
    assert result.summary == {"format": "pptx", "slides": 2}
    assert result.quality["status"] == "passed"

    # 관리 화면의 PPTX 최대 슬라이드 수보다 많으면 고정 코드로 실패한다.
    with pytest.raises(ValueError, match="PPTX_SLIDE_LIMIT"):
        parse_office(write_input(tmp_path, "deck.pptx", make_pptx()), make_pptx(), max_slides=1)


def test_xlsx_keeps_zero_empty_and_flags_formula_without_cached_value(tmp_path: Path) -> None:
    """
    시트가 순서대로 페이지가 되고, 0은 "0"·빈 값은 빈 글자로 구분되며, 캐시 값 없는 수식은
    셀 주소와 표 참조가 있는 검토 사유가 되어 품질이 검토 필요인지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    content = make_xlsx()
    result = parse_office(write_input(tmp_path, "budget.xlsx", content), content)

    budget = next(table for table in result.document.tables if table.prov[0].page_no == 1)
    cells = {
        (cell.start_row_offset_idx, cell.start_col_offset_idx): cell.text
        for cell in budget.data.table_cells
    }
    assert cells[(2, 1)] == "0"
    assert cells.get((3, 1), "") == ""
    assert [table.prov[0].page_no for table in result.document.tables] == [1, 2]

    issue = next(
        item
        for item in result.quality["issues"]
        if item["code"] == "XLSX_FORMULA_CACHED_VALUE_MISSING"
    )
    assert issue["cells"] == ["B5"] and issue["sheet"] == "예산" and issue["page_no"] == 1
    assert issue["ref"] == budget.self_ref and issue["category"] == "content"
    assert result.quality["status"] == "needs_review"
    assert result.summary is not None
    assert result.summary["sheets"][0] == {
        "name": "예산",
        "page_no": 1,
        "value_cells": 9,
        "formula_cells": 1,
        "formula_cached_missing": 1,
    }


def test_office_results_produce_reading_and_chunks(tmp_path: Path) -> None:
    """
    파서 진입점이 PPTX·XLSX 결과 JSON(읽기 순서·품질·형식 요약 포함)을 만들고
    worker 판정을 통과하며,
    그 결과로 슬라이드·시트 페이지가 있는 chunk를 만들 수 있는지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    for name, content in (("deck.pptx", make_pptx()), ("budget.xlsx", make_xlsx())):
        output = tmp_path / f"{name}.json"
        parse(write_input(tmp_path, name, content), output)
        payload = json.loads(output.read_text())

        assert payload["office"]["format"] == name.rsplit(".", 1)[1]
        assert payload["reading"]["blocks"]
        gate = ParsedResultGate.model_validate_json(output.read_bytes())
        assert gate.office is not None and gate.office.format == payload["office"]["format"]
        documents = build_index_documents(
            output.read_bytes(), DOCUMENT, "projects/p/documents/d/results/r.json", len, INDEXED_AT
        )
        pages = {page for _, fields in documents for page in fields["page_nos"]}
        assert pages == {1, 2}
