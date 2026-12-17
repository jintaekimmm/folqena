"""
파서 자식 프로세스에서 TXT·Markdown·CSV·HTML을 Docling 문서로 변환한다.

인코딩은 BOM이 있는 UTF-8·UTF-16, BOM 없는 UTF-8, CP949(EUC-KR 포함) 순서로 확인한다. 어느 것으로도
읽히지 않으면 글자를 추측하거나 버리지 않고 거부한다.

- TXT: 비어 있지 않은 줄마다 본문 항목 하나로 둔다.
- Markdown·HTML: Docling으로 변환한다. 스크립트는 실행하지 않고, 이미지·스타일 같은 외부 자원과 로컬
  파일은 읽지 않는다. 읽지 않은 그림은 개수를 검토 사유로 남긴다.
- CSV: 첫 행을 머리글로 하는 표 하나로 둔다. 값은 글자 그대로이며 수식 모양도 계산하지 않는다.

쪽 번호가 없는 형식이므로 페이지 출처를 만들지 않는다.
"""

import codecs
import csv
from collections import Counter
from io import BytesIO, StringIO
from pathlib import Path

from docling.datamodel.backend_options import HTMLBackendOptions, MarkdownBackendOptions
from docling.datamodel.base_models import ConversionStatus, DocumentStream, InputFormat
from docling.document_converter import DocumentConverter, HTMLFormatOption, MarkdownFormatOption
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel

from domain.common.ooxml import InvalidDocument
from worker.converted_document import ConvertedDocument, parser_info, quality_of

TEXT_FORMATS = {
    ".txt": "TXT",
    ".md": "MARKDOWN",
    ".markdown": "MARKDOWN",
    ".csv": "CSV",
    ".html": "HTML",
    ".htm": "HTML",
}
TEXT_PARSER_VERSION = "1"
UTF16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
MAX_CSV_COLUMNS = 1000
MAX_CSV_CELLS = 200_000
CSV_DELIMITERS = (",", "\t", ";", "|")
# 구분자를 고를 때 읽는 앞부분의 행 수.
CSV_SAMPLE_ROWS = 50


def decode_text(content: bytes) -> str:
    """
    글자 파일의 인코딩을 확인해 문자열로 바꾼다.

    :param content: 원본 bytes.
    :return: BOM을 뺀 전체 글자.
    :raises InvalidDocument: 지원하는 인코딩으로 읽히지 않으면 TEXT_ENCODING_NOT_SUPPORTED,
        글자 파일이 아니면(NUL 문자) UNSUPPORTED_FILE_TYPE.
    """

    encodings = ("utf-16",) if content.startswith(UTF16_MARKS) else ("utf-8-sig", "cp949")
    for encoding in encodings:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue

        if "\x00" in text:
            raise InvalidDocument("UNSUPPORTED_FILE_TYPE")

        return text

    raise InvalidDocument("TEXT_ENCODING_NOT_SUPPORTED")


def read_plain_text(text: str) -> DoclingDocument:
    """
    비어 있지 않은 줄마다 본문 항목 하나를 만든다.

    :param text: 파일 전체 글자.
    :return: 원래 줄 순서의 문서.
    """

    document = DoclingDocument(name="Text document")
    for line in text.splitlines():
        if line.strip():
            document.add_text(label=DocItemLabel.TEXT, text=line.strip())

    return document


def choose_delimiter(text: str) -> str:
    """
    앞부분을 후보 구분자로 나눠 보고, 같은 열 수(2 이상)로 나뉘는 행이 가장 많은 구분자를 고른다.

    행 수가 같으면 열이 더 많은 구분자, 그것도 같으면 CSV_DELIMITERS에서 앞선 것을 고른다.

    :param text: 파일 전체 글자.
    :return: 구분자. 어느 것으로도 나뉘지 않으면 쉼표(한 열짜리 파일).
    :raises csv.Error: 값 하나가 csv 모듈의 길이 상한을 넘는 경우.
    """

    best = (0, 0)
    chosen = CSV_DELIMITERS[0]
    for delimiter in CSV_DELIMITERS:
        reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter)
        widths = [len(row) for row, _ in zip(reader, range(CSV_SAMPLE_ROWS), strict=False) if row]
        split_widths = Counter(width for width in widths if width > 1)
        if not split_widths:
            continue

        width, rows = max(split_widths.items(), key=lambda item: (item[1], item[0]))
        if (rows, width) > best:
            best = (rows, width)
            chosen = delimiter

    return chosen


def read_csv_rows(text: str) -> list[list[str]]:
    """
    CSV를 행 목록으로 읽는다. 값이 하나도 없는 행은 뺀다.

    :param text: 파일 전체 글자.
    :return: 행마다 앞뒤 공백을 뺀 값. 행마다 열 수가 다를 수 있다.
    :raises InvalidDocument: 열·셀 수 상한을 넘으면 CSV_CELL_LIMIT, CSV로 읽을 수 없으면
        CSV_INVALID_STRUCTURE.
    """

    rows: list[list[str]] = []
    cells = 0
    try:
        delimiter = choose_delimiter(text)
        for row in csv.reader(StringIO(text, newline=""), delimiter=delimiter):
            cells += len(row)
            if len(row) > MAX_CSV_COLUMNS or cells > MAX_CSV_CELLS:
                raise InvalidDocument("CSV_CELL_LIMIT")

            values = [value.strip() for value in row]
            if any(values):
                rows.append(values)
    except csv.Error:
        raise InvalidDocument("CSV_INVALID_STRUCTURE") from None

    return rows


def read_csv(text: str) -> DoclingDocument:
    """
    CSV를 첫 행이 머리글인 표 하나로 만든다. 짧은 행의 빠진 칸은 빈 글자로 채운다.

    :param text: 파일 전체 글자.
    :return: 표 하나가 있는 문서. 값이 없으면 빈 문서.
    :raises InvalidDocument: read_csv_rows와 같다.
    """

    document = DoclingDocument(name="CSV document")
    rows = read_csv_rows(text)
    if not rows:
        return document

    columns = max(len(row) for row in rows)
    if columns * len(rows) > MAX_CSV_CELLS:
        raise InvalidDocument("CSV_CELL_LIMIT")

    cells = [
        TableCell(
            text=row[column] if column < len(row) else "",
            start_row_offset_idx=row_index,
            end_row_offset_idx=row_index + 1,
            start_col_offset_idx=column,
            end_col_offset_idx=column + 1,
            column_header=row_index == 0,
        )
        for row_index, row in enumerate(rows)
        for column in range(columns)
    ]
    document.add_table(data=TableData(num_rows=len(rows), num_cols=columns, table_cells=cells))

    return document


def convert_markup(text: str, input_format: InputFormat) -> DoclingDocument:
    """
    Markdown·HTML을 Docling으로 변환한다. 네트워크와 로컬 파일 읽기는 명시적으로 끈다.

    :param text: 파일 전체 글자.
    :param input_format: InputFormat.MD 또는 InputFormat.HTML.
    :return: 변환한 문서.
    :raises ValueError: 변환에 실패하거나 일부만 변환한 경우(DOCUMENT_CONVERSION_FAILED).
    """

    converter = DocumentConverter(
        allowed_formats=[input_format],
        format_options={
            InputFormat.MD: MarkdownFormatOption(
                backend_options=MarkdownBackendOptions(
                    enable_local_fetch=False, enable_remote_fetch=False
                )
            ),
            InputFormat.HTML: HTMLFormatOption(
                backend_options=HTMLBackendOptions(
                    enable_local_fetch=False, enable_remote_fetch=False
                )
            ),
        },
    )
    # 인코딩은 이미 확인했으므로, HTML의 charset 선언과 상관없이 UTF-8로 읽도록 BOM을 붙인다.
    stream = DocumentStream(
        name=f"document.{input_format.value}", stream=BytesIO(text.encode("utf-8-sig"))
    )

    try:
        result = converter.convert(stream)
    except RuntimeError:
        # Docling이 파일을 읽지 못한 경우다. 스택 트레이스 대신 고정 오류 코드로 남긴다.
        raise ValueError("DOCUMENT_CONVERSION_FAILED") from None

    if result.status != ConversionStatus.SUCCESS:
        raise ValueError("DOCUMENT_CONVERSION_FAILED")

    return result.document


def parse_text(input_path: Path, content: bytes) -> ConvertedDocument:
    """
    확장자에 따라 TXT·Markdown·CSV·HTML 변환을 고른다.

    :param input_path: 원본 경로. 확장자는 TEXT_FORMATS 중 하나다.
    :param content: 원본 bytes.
    :return: 변환 결과.
    :raises InvalidDocument: 인코딩·CSV 구조·상한 검사에 실패한 경우.
    :raises ValueError: Docling 변환에 실패한 경우.
    """

    code = TEXT_FORMATS[input_path.suffix.lower()]
    text = decode_text(content)

    if code in ("TXT", "CSV"):
        document = read_plain_text(text) if code == "TXT" else read_csv(text)
        parser = {"name": "folqena-text", "version": TEXT_PARSER_VERSION}
        return ConvertedDocument(
            code=code, document=document, parser=parser, quality=quality_of([])
        )

    document = convert_markup(text, InputFormat.MD if code == "MARKDOWN" else InputFormat.HTML)
    issues = []
    if document.pictures:
        issue_code = f"{code}_IMAGES_NOT_READ"
        issues.append(
            {
                "id": issue_code.lower(),
                "category": "document",
                "code": issue_code,
                "count": len(document.pictures),
            }
        )

    return ConvertedDocument(
        code=code, document=document, parser=parser_info(), quality=quality_of(issues)
    )
