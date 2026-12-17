"""
HWP와 HWPX 파서가 함께 쓰는 문서 모델과, 그 모델을 Docling 문서로 바꾸는 규칙이다.

두 형식은 저장 방식만 다르고 문단·표·그림·각주의 구조가 같다. 각 파서는 파일을 Paragraph 목록으로
읽고, 여기서 한 번만 Docling 항목으로 바꾼다.

- 개요 수준이 있는 짧은 문단은 제목이 된다.
- 칸이 하나인 표는 글상자처럼 쓰인 것이므로 안의 내용을 본문으로 푼다.
- 표 안의 표는 바깥 칸의 글자로 넣는다(행은 줄바꿈, 칸은 " | ").
- 표 안의 그림은 그 표 바로 뒤에 둔다.
- 자동 번호는 파일에 글자로 저장되지 않으므로 번호 모양과 순서로 계산해 문단 앞에 붙인다.

쪽 번호는 파일에 없고 화면 배치로 정해지므로 만들지 않는다.
"""

import base64
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO

from docling_core.types.doc.base import Size
from docling_core.types.doc.common.reference import ImageRef
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel
from PIL import Image
from pydantic import AnyUrl

from domain.common.images import MAX_IMAGE_PIXELS
from domain.common.ooxml import InvalidDocument

MAX_TABLE_CELLS = 200_000
# 본문 전체에 개요 수준을 적용한 문서가 있어, 이보다 긴 문단은 제목으로 보지 않는다.
MAX_HEADING_LENGTH = 100
MAX_NUMBER_LEVELS = 10

HANGUL_SYLLABLES = "가나다라마바사아자차카타파하"
HANGUL_JAMO = "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ"
ROMAN_DIGITS = (
    (100, "C"),
    (90, "XC"),
    (50, "L"),
    (40, "XL"),
    (10, "X"),
    (9, "IX"),
    (5, "V"),
    (4, "IV"),
    (1, "I"),
)


@dataclass
class Picture:
    """
    본문에 놓인 그림이다. 파일 안에 이미지가 없거나 읽을 수 없으면 content가 None이다.
    """

    content: bytes | None


@dataclass
class Cell:
    """
    표 칸 하나의 위치·병합 크기·내용이다.
    """

    row: int
    column: int
    row_span: int
    column_span: int
    is_header: bool
    paragraphs: list["Paragraph"]


@dataclass
class Table:
    """
    표와 그 설명 글(캡션)이다.
    """

    cells: list[Cell]
    caption: list["Paragraph"] = field(default_factory=list)


@dataclass
class TextBox:
    """
    본문 흐름과 따로 놓인 문단 묶음이다.

    label은 글상자(TEXT)·각주와 미주(FOOTNOTE)·머리말(PAGE_HEADER)·꼬리말(PAGE_FOOTER)을 구분한다.
    """

    label: DocItemLabel
    paragraphs: list["Paragraph"]


Block = Picture | Table | TextBox


@dataclass
class Paragraph:
    """
    문단 하나의 글자와, 그 문단에 붙은 표·그림·글상자다.

    글자보다 앞에 있던 것은 before, 글자 중간이나 뒤에 있던 것은 after에 둔다. 문장은 나누지 않는다.
    heading_level은 개요 문단의 수준(1부터)이며 개요가 아니면 None이다.
    """

    text: str = ""
    heading_level: int | None = None
    before: list[Block] = field(default_factory=list)
    after: list[Block] = field(default_factory=list)

    def add(self, block: Block) -> None:
        """
        지금까지 읽은 글자가 있는지에 따라 문단 앞이나 뒤에 개체를 붙인다.

        :param block: 표·그림·글상자.
        :return: 없음.
        """

        if self.text.strip():
            self.after.append(block)
        else:
            self.before.append(block)


@dataclass(frozen=True)
class NumberLevel:
    """
    자동 번호 한 수준의 모양이다.

    template은 "^1." 같은 글자이며 ^숫자 자리에 그 수준의 번호를 넣는다. style은 HWPX의 numFormat
    이름(DIGIT, HANGUL_SYLLABLE 등)이다.
    """

    style: str
    template: str
    start: int = 1


class Numberer:
    """
    번호 문단을 문서 순서대로 세어 문단 앞에 붙일 번호 글자를 만든다.
    """

    def __init__(self, definitions: dict[str, list[NumberLevel]]) -> None:
        """
        번호 모양 목록을 받는다.

        :param definitions: 번호 모양 ID별 수준 목록(1수준부터).
        """

        self.definitions = definitions
        self.counts: dict[str, list[int]] = {}

    def next(self, definition_id: str, level: int) -> str:
        """
        다음 번호 글자를 만든다. 아래 수준의 번호는 처음부터 다시 센다.

        위 수준의 문단 없이 시작했으면 위 수준은 시작 번호까지 센 것으로 본다.

        :param definition_id: 번호 모양 ID.
        :param level: 0부터 시작하는 수준.
        :return: "1.", "가)" 같은 글자. 번호 모양이 없으면 빈 글자.
        """

        levels = self.definitions.get(definition_id, [])
        if not 0 <= level < len(levels):
            return ""

        counts = self.counts.setdefault(definition_id, [item.start - 1 for item in levels])
        for upper in range(level):
            counts[upper] = max(counts[upper], levels[upper].start)

        counts[level] += 1
        for lower in range(level + 1, len(levels)):
            counts[lower] = levels[lower].start - 1

        numbers = [
            format_number(count, item.style) for count, item in zip(counts, levels, strict=True)
        ]
        text = levels[level].template
        for index in reversed(range(len(levels))):
            text = text.replace(f"^{index + 1}", numbers[index])

        return text.replace("^N", ".".join(numbers[: level + 1])).strip()


def format_number(number: int, style: str) -> str:
    """
    번호를 한글 문서의 번호 모양으로 쓴다. 글자로 나타낼 수 없는 수나 모르는 모양은 숫자로 쓴다.

    :param number: 1부터 시작하는 번호.
    :param style: HWPX numFormat 이름.
    :return: 번호 글자.
    """

    if style == "CIRCLED_DIGIT" and 1 <= number <= 20:
        return chr(ord("①") + number - 1)

    letters = {
        "HANGUL_SYLLABLE": HANGUL_SYLLABLES,
        "HANGUL_JAMO": HANGUL_JAMO,
        "LATIN_CAPITAL": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "LATIN_SMALL": "abcdefghijklmnopqrstuvwxyz",
        "CIRCLED_HANGUL_SYLLABLE": "㉮㉯㉰㉱㉲㉳㉴㉵㉶㉷㉸㉹㉺㉻",
        "CIRCLED_HANGUL_JAMO": "㉠㉡㉢㉣㉤㉥㉦㉧㉨㉩㉪㉫㉬㉭",
        "CIRCLED_LATIN_CAPITAL": "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏ",
        "CIRCLED_LATIN_SMALL": "ⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ",
    }.get(style, "")
    if 1 <= number <= len(letters):
        return letters[number - 1]

    if style in ("ROMAN_CAPITAL", "ROMAN_SMALL") and 1 <= number < 400:
        roman = ""
        for value, digits in ROMAN_DIGITS:
            while number >= value:
                roman += digits
                number -= value

        return roman if style == "ROMAN_CAPITAL" else roman.lower()

    return str(number)


def single_cell(table: Table) -> Cell | None:
    """
    칸이 하나뿐인 표의 그 칸을 찾는다.

    :param table: 표.
    :return: 유일한 칸. 칸이 여럿이면 None.
    """

    return table.cells[0] if len(table.cells) == 1 else None


def plain_text(paragraphs: list[Paragraph]) -> str:
    """
    문단들과 그 안의 표·글상자를 읽는 순서의 글자로 합친다. 그림은 빼고 빈 줄은 만들지 않는다.

    :param paragraphs: 칸이나 글상자의 문단.
    :return: 줄바꿈으로 이은 글자.
    """

    lines: list[str] = []
    for paragraph in paragraphs:
        lines.extend(block_text(block) for block in paragraph.before)
        lines.append(paragraph.text.strip())
        lines.extend(block_text(block) for block in paragraph.after)

    return "\n".join(line for line in lines if line)


def block_text(block: Block) -> str:
    """
    문단에 붙은 개체의 글자를 만든다.

    :param block: 표·그림·글상자.
    :return: 표는 행마다 한 줄, 그림은 빈 글자.
    """

    if isinstance(block, Picture):
        return ""

    if isinstance(block, TextBox):
        return plain_text(block.paragraphs)

    rows: dict[int, list[str]] = {}
    for cell in block.cells:
        text = plain_text(cell.paragraphs)
        if text:
            rows.setdefault(cell.row, []).append(text)

    lines = [plain_text(block.caption), *(" | ".join(rows[row]) for row in sorted(rows))]
    return "\n".join(line for line in lines if line)


def nested_pictures(paragraphs: list[Paragraph]) -> Iterator[Picture]:
    """
    문단들과 그 안의 표·글상자에 있는 그림을 읽는 순서로 찾는다.

    :param paragraphs: 칸이나 글상자의 문단.
    :return: 그림을 하나씩 내는 반복자. 정리할 자원은 없다.
    """

    for paragraph in paragraphs:
        for block in (*paragraph.before, *paragraph.after):
            if isinstance(block, Picture):
                yield block
            elif isinstance(block, TextBox):
                yield from nested_pictures(block.paragraphs)
            else:
                for cell in block.cells:
                    yield from nested_pictures(cell.paragraphs)


def add_picture(document: DoclingDocument, picture: Picture) -> None:
    """
    그림을 넣는다. 이미지는 그림 OCR이 읽을 수 있게 원본 bytes 그대로 붙인다.

    이미지가 없거나 형식을 모르거나 너무 크면 그림 자리만 남긴다. 이런 그림은 읽지 않은
    그림으로 센다.

    :param document: 그림을 넣을 문서.
    :param picture: 그림.
    :return: 없음.
    """

    image = None
    if picture.content is not None:
        try:
            with Image.open(BytesIO(picture.content)) as opened:
                width, height = opened.size
        except (OSError, ValueError, Image.DecompressionBombError):
            width, height = 0, 0

        if 0 < width * height <= 4 * MAX_IMAGE_PIXELS:
            encoded = base64.b64encode(picture.content).decode()
            image = ImageRef(
                mimetype="application/octet-stream",
                dpi=72,
                size=Size(width=width, height=height),
                uri=AnyUrl(f"data:application/octet-stream;base64,{encoded}"),
            )

    document.add_picture(image=image)


def add_table(document: DoclingDocument, table: Table) -> None:
    """
    표와 캡션을 넣는다. 원본이 머리글 칸을 표시하지 않았으면 첫 행을 머리글로 본다.

    :param document: 표를 넣을 문서.
    :param table: 표.
    :return: 없음.
    :raises InvalidDocument: 행 수 × 열 수가 상한을 넘으면 HWP_CELL_LIMIT.
    """

    only_cell = single_cell(table)
    if only_cell is not None:
        add_paragraphs(document, table.caption, DocItemLabel.CAPTION)
        add_paragraphs(document, only_cell.paragraphs)
        return

    rows = max((cell.row + cell.row_span for cell in table.cells), default=0)
    columns = max((cell.column + cell.column_span for cell in table.cells), default=0)
    if rows * columns > MAX_TABLE_CELLS:
        raise InvalidDocument("HWP_CELL_LIMIT")

    add_paragraphs(document, table.caption, DocItemLabel.CAPTION)
    if any(plain_text(cell.paragraphs) for cell in table.cells):
        has_header = any(cell.is_header for cell in table.cells)
        cells = [
            TableCell(
                text=plain_text(cell.paragraphs),
                row_span=cell.row_span,
                col_span=cell.column_span,
                start_row_offset_idx=cell.row,
                end_row_offset_idx=cell.row + cell.row_span,
                start_col_offset_idx=cell.column,
                end_col_offset_idx=cell.column + cell.column_span,
                column_header=cell.is_header if has_header else cell.row == 0,
            )
            for cell in table.cells
        ]
        document.add_table(data=TableData(num_rows=rows, num_cols=columns, table_cells=cells))

    for cell in table.cells:
        for picture in nested_pictures(cell.paragraphs):
            add_picture(document, picture)


def add_block(document: DoclingDocument, block: Block) -> None:
    """
    문단에 붙은 개체를 종류에 맞는 Docling 항목으로 넣는다.

    :param document: 개체를 넣을 문서.
    :param block: 표·그림·글상자.
    :return: 없음.
    :raises InvalidDocument: 표가 칸 수 상한을 넘은 경우.
    """

    if isinstance(block, Picture):
        add_picture(document, block)
    elif isinstance(block, Table):
        add_table(document, block)
    else:
        add_paragraphs(document, block.paragraphs, block.label)


def add_paragraphs(
    document: DoclingDocument,
    paragraphs: list[Paragraph],
    label: DocItemLabel = DocItemLabel.TEXT,
) -> None:
    """
    문단들을 순서대로 넣는다.

    :param document: 문단을 넣을 문서.
    :param paragraphs: 문단 목록.
    :param label: 글자 항목의 종류. TEXT일 때만 개요 문단이 제목이 된다.
    :return: 없음.
    :raises InvalidDocument: 표가 칸 수 상한을 넘은 경우.
    """

    for paragraph in paragraphs:
        for block in paragraph.before:
            add_block(document, block)

        text = paragraph.text.strip()
        is_heading = (
            label == DocItemLabel.TEXT
            and paragraph.heading_level is not None
            and len(text) <= MAX_HEADING_LENGTH
        )
        if text and is_heading:
            document.add_heading(text=text, level=paragraph.heading_level or 1)
        elif text:
            document.add_text(label=label, text=text)

        for block in paragraph.after:
            add_block(document, block)


def build_document(paragraphs: list[Paragraph]) -> DoclingDocument:
    """
    한글 문서의 문단 목록을 Docling 문서로 바꾼다.

    :param paragraphs: 본문 순서의 문단.
    :return: 새 Docling 문서.
    :raises InvalidDocument: 표가 칸 수 상한을 넘은 경우.
    """

    document = DoclingDocument(name="Hangul document")
    add_paragraphs(document, paragraphs)

    return document
