"""
HWP 5.0(한글 문서의 바이너리 형식)을 공통 한글 문서 모델로 읽는다.

한글과컴퓨터가 공개한 "한글 문서 파일 형식 5.0"의 레코드 구조를 따른다. 파일은 OLE 복합 문서이며,
본문은 구역마다 압축한 레코드의 나열이다. 레코드는 수준 번호로 부모와 자식을 나타낸다.

암호가 있는 문서와 배포용 문서(본문이 따로 암호화돼 있다)는 거부한다.
매크로 스크립트는 실행하지 않고, 파일 밖에 연결된 그림은 열지 않는다.
메모와 숨은 설명은 본문이 아니므로 읽지 않는다.
"""

import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO

import olefile
from docling_core.types.doc.labels import DocItemLabel

from domain.common.ooxml import InvalidDocument
from worker.hangul_document import (
    Cell,
    Numberer,
    NumberLevel,
    Paragraph,
    Picture,
    Table,
    TextBox,
)

FILE_SIGNATURE = b"HWP Document File"
# 압축을 푼 본문·문서 정보·그림을 모두 더한 상한.
MAX_EXPANDED_BYTES = 64 * 1024 * 1024

COMPRESSED_FLAG = 0x1
ENCRYPTED_FLAGS = 0x2 | 0x10
DISTRIBUTION_FLAG = 0x4

BIN_DATA = 18
NUMBERING = 23
PARA_SHAPE = 25
PARA_HEADER = 66
PARA_TEXT = 67
CONTROL_HEADER = 71
LIST_HEADER = 72
TABLE = 77
PICTURE = 85
OLE_OBJECT = 84
EQUATION = 88
CHART_DATA = 95
VIDEO_DATA = 98

# 본문 글자 중 제어 문자. 확장 제어는 8글자를 차지하고 CONTROL_HEADER 레코드가 하나씩 이어진다.
EXTENDED_CONTROLS = frozenset({1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23})
INLINE_CONTROLS = frozenset({4, 5, 6, 7, 8, 9, 19, 20})
CONTROL_LENGTH = 8
SINGLE_CONTROLS = {10: "\n", 24: "-", 30: " ", 31: " "}
TAB = 9

TEXT_BOX_LABELS = {
    b"fn  ": DocItemLabel.FOOTNOTE,
    b"en  ": DocItemLabel.FOOTNOTE,
    b"head": DocItemLabel.PAGE_HEADER,
    b"foot": DocItemLabel.PAGE_FOOTER,
}
OUTLINE_HEADING = 1
NUMBER_HEADING = 2
NUMBER_STYLES = {
    0: "DIGIT",
    1: "CIRCLED_DIGIT",
    2: "ROMAN_CAPITAL",
    3: "ROMAN_SMALL",
    4: "LATIN_CAPITAL",
    5: "LATIN_SMALL",
    6: "CIRCLED_LATIN_CAPITAL",
    7: "CIRCLED_LATIN_SMALL",
    8: "HANGUL_SYLLABLE",
    9: "CIRCLED_HANGUL_SYLLABLE",
    10: "HANGUL_JAMO",
    11: "CIRCLED_HANGUL_JAMO",
}
# 번호 모양 레코드에 항상 있는 수준 수. 그 뒤의 확장 수준(8~10)은 읽지 않는다.
NUMBERING_LEVELS = 7


@dataclass
class Record:
    """
    레코드 하나와 그 아래 수준의 레코드다.
    """

    tag: int
    data: bytes
    children: list["Record"] = field(default_factory=list)

    def find(self, tag: int) -> "Record | None":
        """
        바로 아래에서 태그가 같은 첫 레코드를 찾는다.

        :param tag: 레코드 태그.
        :return: 레코드. 없으면 None.
        """

        return next((child for child in self.children if child.tag == tag), None)


def read_records(content: bytes) -> list[Record]:
    """
    레코드 나열을 수준 번호에 따라 나무로 만든다.

    :param content: 압축을 푼 스트림.
    :return: 가장 위 수준의 레코드.
    :raises struct.error: 머리 정보가 잘린 경우.
    :raises InvalidDocument: 내용이 잘린 경우 INVALID_HWP_STRUCTURE.
    """

    root = Record(0, b"")
    # parents[n]은 수준 n 레코드의 부모다.
    parents = [root]
    position = 0
    while position < len(content):
        (header,) = struct.unpack_from("<I", content, position)
        position += 4
        tag = header & 0x3FF
        level = (header >> 10) & 0x3FF
        size = header >> 20
        if size == 0xFFF:
            (size,) = struct.unpack_from("<I", content, position)
            position += 4

        if position + size > len(content):
            raise InvalidDocument("INVALID_HWP_STRUCTURE")

        record = Record(tag, content[position : position + size])
        position += size
        # 중간 수준이 빠진 파일은 있는 것 중 가장 깊은 레코드에 붙인다.
        level = min(level, len(parents) - 1)
        parents[level].children.append(record)
        parents[level + 1 :] = [record]

    return root.children


def read_numbering(data: bytes) -> list[NumberLevel]:
    """
    번호 모양 레코드의 1~7수준을 읽는다.

    :param data: NUMBERING 레코드 내용.
    :return: 수준별 번호 모양.
    :raises struct.error: 내용이 잘린 경우.
    """

    shapes = []
    position = 0
    for _ in range(NUMBERING_LEVELS):
        (attributes,) = struct.unpack_from("<I", data, position)
        (length,) = struct.unpack_from("<H", data, position + 12)
        position += 14
        template = data[position : position + length * 2].decode("utf-16-le", "replace")
        position += length * 2
        shapes.append((NUMBER_STYLES.get((attributes >> 5) & 0xF, "DIGIT"), template))

    # 전체 시작 번호 다음에 수준별 시작 번호가 온다. 오래된 파일에는 수준별 값이 없다.
    position += 2
    starts = [1] * NUMBERING_LEVELS
    if position + 4 * NUMBERING_LEVELS <= len(data):
        starts = list(struct.unpack_from(f"<{NUMBERING_LEVELS}I", data, position))

    return [
        NumberLevel(style, template, start)
        for (style, template), start in zip(shapes, starts, strict=True)
    ]


class HwpReader:
    """
    문서 하나의 문단 모양·번호 모양·그림 목록을 가지고 본문 레코드를 문단 목록으로 바꾼다.
    """

    def __init__(self, file: "olefile.OleFileIO") -> None:
        """
        파일 종류와 암호 여부를 확인하고 문서 정보를 읽는다.

        :param file: 연 OLE 파일. 호출자가 닫는다.
        :raises InvalidDocument: 한글 문서가 아니거나 암호·배포용 문서인 경우.
        """

        self.file = file
        self.remaining = MAX_EXPANDED_BYTES
        self.embedded_objects = 0
        self.outline_id = ""

        header = file.openstream("FileHeader").read()
        if not header.startswith(FILE_SIGNATURE):
            raise InvalidDocument("UNSUPPORTED_FILE_TYPE")

        (flags,) = struct.unpack_from("<I", header, 36)
        if flags & ENCRYPTED_FLAGS:
            raise InvalidDocument("HWP_ENCRYPTED")

        if flags & DISTRIBUTION_FLAG:
            raise InvalidDocument("HWP_DISTRIBUTION_NOT_SUPPORTED")

        self.is_compressed = bool(flags & COMPRESSED_FLAG)
        # 번호는 1부터 시작하므로 목록 순서 + 1이 ID다. 문단 모양만 0부터 센다.
        self.para_shapes: list[tuple[int, str, int]] = []
        self.images: list[tuple[str, bool] | None] = []
        numberings: dict[str, list[NumberLevel]] = {}
        for record in self.iterate(read_records(self.read_stream("DocInfo", self.is_compressed))):
            if record.tag == PARA_SHAPE:
                (attributes,) = struct.unpack_from("<I", record.data)
                (numbering_id,) = struct.unpack_from("<H", record.data, 30)
                self.para_shapes.append(
                    ((attributes >> 23) & 0x3, str(numbering_id), (attributes >> 25) & 0x7)
                )
            elif record.tag == NUMBERING:
                numberings[str(len(numberings) + 1)] = read_numbering(record.data)
            elif record.tag == BIN_DATA:
                self.images.append(self.image_stream(record.data))

        self.numberer = Numberer(numberings)

    def iterate(self, records: list[Record]) -> Iterator[Record]:
        """
        레코드와 그 아래 레코드를 파일 순서로 낸다.

        :param records: 시작 레코드.
        :return: 레코드를 하나씩 내는 반복자. 정리할 자원은 없다.
        """

        for record in records:
            yield record
            yield from self.iterate(record.children)

    def read_stream(self, name: str, is_compressed: bool) -> bytes:
        """
        OLE 스트림을 읽고 압축을 푼다. 문서 전체에서 푼 크기를 더해 상한을 지킨다.

        :param name: 스트림 이름.
        :param is_compressed: 압축된 스트림인지 여부.
        :return: 내용.
        :raises InvalidDocument: 상한을 넘으면 HWP_SIZE_LIMIT.
        :raises zlib.error: 압축이 손상된 경우.
        """

        content: bytes = self.file.openstream(name).read()
        if is_compressed:
            content = zlib.decompressobj(-zlib.MAX_WBITS).decompress(content, self.remaining + 1)

        self.remaining -= len(content)
        if self.remaining < 0:
            raise InvalidDocument("HWP_SIZE_LIMIT")

        return content

    def image_stream(self, data: bytes) -> tuple[str, bool] | None:
        """
        그림 목록 레코드에서 이미지 스트림 이름과 압축 여부를 구한다.

        :param data: BIN_DATA 레코드 내용.
        :return: (스트림 이름, 압축 여부). 파일 밖에 연결된 그림이면 None.
        :raises struct.error: 내용이 잘린 경우.
        """

        (attributes,) = struct.unpack_from("<H", data)
        kind = attributes & 0xF
        if kind != 1:
            return None

        stream_id, length = struct.unpack_from("<HH", data, 2)
        extension = data[6 : 6 + length * 2].decode("utf-16-le", "replace")
        compression = (attributes >> 4) & 0x3
        is_compressed = self.is_compressed if compression == 0 else compression == 1

        return f"BinData/BIN{stream_id:04X}.{extension}", is_compressed

    def read_sections(self) -> list[Paragraph]:
        """
        구역 스트림을 번호 순서로 읽는다.

        :return: 문서 전체 문단.
        :raises InvalidDocument: 구역이 하나도 없으면 INVALID_HWP_STRUCTURE.
        """

        paragraphs: list[Paragraph] = []
        section = 0
        while self.file.exists(f"BodyText/Section{section}"):
            content = self.read_stream(f"BodyText/Section{section}", self.is_compressed)
            paragraphs.extend(self.read_paragraphs(read_records(content)))
            section += 1

        if section == 0:
            raise InvalidDocument("INVALID_HWP_STRUCTURE")

        return paragraphs

    def read_paragraphs(self, records: list[Record]) -> list[Paragraph]:
        """
        레코드 목록에서 문단만 골라 읽는다.

        :param records: 같은 수준의 레코드.
        :return: 문단 목록.
        """

        return [self.read_paragraph(record) for record in records if record.tag == PARA_HEADER]

    def read_paragraph(self, record: Record) -> Paragraph:
        """
        문단 하나의 글자와 개체를 읽고, 번호 문단이면 앞에 번호를 붙인다.

        :param record: PARA_HEADER 레코드.
        :return: 문단.
        :raises struct.error: 내용이 잘린 경우.
        """

        controls = [child for child in record.children if child.tag == CONTROL_HEADER]
        for control in controls:
            if control.data[:4][::-1] == b"secd" and len(control.data) >= 20:
                self.outline_id = str(struct.unpack_from("<H", control.data, 18)[0])

        (shape_id,) = struct.unpack_from("<H", record.data, 8)
        kind, numbering_id, level = (
            self.para_shapes[shape_id] if shape_id < len(self.para_shapes) else (0, "", 0)
        )
        paragraph = Paragraph(heading_level=level + 1 if kind == OUTLINE_HEADING else None)

        text_record = record.find(PARA_TEXT)
        codes = memoryview(b"")
        if text_record is not None:
            codes = memoryview(text_record.data[: len(text_record.data) // 2 * 2])

        characters = struct.unpack(f"<{len(codes) // 2}H", codes)
        number = ""
        if kind in (OUTLINE_HEADING, NUMBER_HEADING) and any(code > 32 for code in characters):
            number = self.numberer.next(
                self.outline_id if kind == OUTLINE_HEADING else numbering_id, level
            )

        self.read_characters(characters, controls, paragraph)
        if number and paragraph.text.strip():
            paragraph.text = f"{number} {paragraph.text.lstrip()}"

        return paragraph

    def read_characters(
        self, characters: tuple[int, ...], controls: list[Record], paragraph: Paragraph
    ) -> None:
        """
        본문 글자를 읽으면서 제어 문자 자리에 표·그림·각주를 붙인다.

        :param characters: UTF-16 코드 단위.
        :param controls: 확장 제어 문자와 같은 순서의 CONTROL_HEADER 레코드.
        :param paragraph: 내용을 더할 문단.
        :return: 없음.
        """

        pending = iter(controls)
        buffer: list[int] = []
        position = 0

        def flush() -> None:
            """
            모은 글자를 문단에 더한다. 두 코드 단위로 된 글자가 나뉘지 않게 한꺼번에 변환한다.

            :return: 없음.
            """

            paragraph.text += struct.pack(f"<{len(buffer)}H", *buffer).decode(
                "utf-16-le", "replace"
            )
            buffer.clear()

        while position < len(characters):
            code = characters[position]
            if code >= 32:
                buffer.append(code)
                position += 1
                continue

            if code in EXTENDED_CONTROLS:
                flush()
                control = next(pending, None)
                if control is not None:
                    self.read_control(control, paragraph)
            elif code == TAB:
                buffer.append(ord(" "))
            elif code in SINGLE_CONTROLS:
                buffer.append(ord(SINGLE_CONTROLS[code]))

            is_long = code in EXTENDED_CONTROLS or code in INLINE_CONTROLS
            position += CONTROL_LENGTH if is_long else 1

        flush()
        # 글자 레코드 없이 개체만 있는 문단도 있다.
        for control in pending:
            self.read_control(control, paragraph)

    def read_control(self, control: Record, paragraph: Paragraph) -> None:
        """
        제어 문자 하나가 가리키는 내용을 문단에 더한다.

        :param control: CONTROL_HEADER 레코드.
        :param paragraph: 내용을 더할 문단.
        :return: 없음.
        :raises struct.error: 내용이 잘린 경우.
        """

        kind = control.data[:4][::-1]
        if kind == b"tbl ":
            paragraph.add(self.read_table(control))
        elif kind in TEXT_BOX_LABELS:
            paragraph.add(TextBox(TEXT_BOX_LABELS[kind], self.read_paragraphs(control.children)))
        elif kind == b"atno":
            (number,) = struct.unpack_from("<H", control.data, 8)
            suffix = control.data[14:16].decode("utf-16-le", "replace").strip("\x00")
            paragraph.text += f"{number}{suffix}"
        elif kind == b"eqed":
            equation = control.find(EQUATION)
            if equation is not None:
                (length,) = struct.unpack_from("<H", equation.data, 4)
                script = equation.data[6 : 6 + length * 2]
                paragraph.text += script.decode("utf-16-le", "replace")
        elif kind in (b"tcps", b"tdut"):
            # 글자겹침과 덧말. 둘 다 본말이 먼저 온다.
            (length,) = struct.unpack_from("<H", control.data, 4)
            paragraph.text += control.data[6 : 6 + length * 2].decode("utf-16-le", "replace")
        elif kind == b"gso ":
            self.read_shape(control, paragraph)

    def read_shape(self, record: Record, paragraph: Paragraph) -> None:
        """
        그리기 개체의 글상자·캡션·그림을 문단에 더한다. 묶은 개체는 안쪽까지 찾아 들어간다.

        :param record: 그리기 개체의 CONTROL_HEADER 또는 그 아래 레코드.
        :param paragraph: 내용을 더할 문단.
        :return: 없음.
        """

        paragraphs = self.read_paragraphs(record.children)
        if paragraphs:
            label = DocItemLabel.CAPTION if record.tag == CONTROL_HEADER else DocItemLabel.TEXT
            paragraph.add(TextBox(label, paragraphs))

        for child in record.children:
            if child.tag == PICTURE:
                paragraph.add(self.read_picture(child))
            elif child.tag in (OLE_OBJECT, CHART_DATA, VIDEO_DATA):
                self.embedded_objects += 1
            elif child.tag not in (PARA_HEADER, LIST_HEADER):
                self.read_shape(child, paragraph)

    def read_picture(self, record: Record) -> Picture:
        """
        그림이 가리키는 파일 안의 이미지를 읽는다.

        :param record: PICTURE 레코드.
        :return: 그림. 파일 안에 이미지가 없으면 내용이 없다.
        :raises struct.error: 내용이 잘린 경우.
        """

        (image_id,) = struct.unpack_from("<H", record.data, 71)
        image = self.images[image_id - 1] if 1 <= image_id <= len(self.images) else None
        if image is None or not self.file.exists(image[0]):
            return Picture(None)

        return Picture(self.read_stream(*image))

    def read_table(self, control: Record) -> Table:
        """
        표의 캡션과 칸을 읽는다.

        TABLE 레코드 앞의 문단은 캡션이고, 뒤에는 칸마다 LIST_HEADER와 문단이 온다.

        :param control: 표의 CONTROL_HEADER 레코드.
        :return: 표.
        :raises struct.error: 내용이 잘린 경우.
        """

        table = Table([])
        has_started = False
        for record in control.children:
            if record.tag == TABLE:
                has_started = True
            elif record.tag == LIST_HEADER and has_started:
                (attributes,) = struct.unpack_from("<I", record.data, 4)
                column, row, column_span, row_span = struct.unpack_from("<4H", record.data, 8)
                table.cells.append(
                    Cell(
                        row=row,
                        column=column,
                        row_span=max(1, row_span),
                        column_span=max(1, column_span),
                        is_header=bool(attributes & (1 << 18)),
                        paragraphs=[],
                    )
                )
            elif record.tag == PARA_HEADER:
                target = table.cells[-1].paragraphs if table.cells else table.caption
                target.append(self.read_paragraph(record))

        return table


def read_hwp(content: bytes) -> tuple[list[Paragraph], int]:
    """
    HWP 5.0 파일을 검사하고 본문을 읽는다.

    :param content: 원본 bytes.
    :return: 문단 목록과, 읽지 않은 포함 개체(차트·OLE·동영상) 수.
    :raises InvalidDocument: 한글 문서가 아니면 UNSUPPORTED_FILE_TYPE, 암호가 있으면 HWP_ENCRYPTED,
        배포용이면 HWP_DISTRIBUTION_NOT_SUPPORTED, 푼 크기가 상한을 넘으면 HWP_SIZE_LIMIT,
        손상되면 INVALID_HWP_STRUCTURE.
    """

    if not olefile.isOleFile(data=content):
        raise InvalidDocument("UNSUPPORTED_FILE_TYPE")

    try:
        with olefile.OleFileIO(BytesIO(content)) as file:
            if not file.exists("FileHeader"):
                raise InvalidDocument("UNSUPPORTED_FILE_TYPE")

            reader = HwpReader(file)
            return reader.read_sections(), reader.embedded_objects
    except (OSError, struct.error, zlib.error, RecursionError):
        # OLE 구조·레코드·압축이 잘렸거나, 정상 문서에서 나올 수 없는 깊이로 중첩된 경우다.
        raise InvalidDocument("INVALID_HWP_STRUCTURE") from None
