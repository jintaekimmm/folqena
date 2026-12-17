"""
같은 내용의 합성 HWP와 HWPX를 만든다. 실제 문서의 글자는 쓰지 않는다.

내용: 머리말, 번호가 붙는 개요 제목, 번호 문단, 각주가 달린 문단, 가로로 합친 머리글 칸이 있는 표,
칸 하나짜리 표, PNG 그림, 메모(본문이 아님).
"""

import struct
import zlib
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from tests.fixtures.ole_file import make_ole_file

HWPX_NAMESPACES = (
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" '
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
    'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core"'
)


def make_png() -> bytes:
    """
    40×40 흰색 PNG를 만든다.

    :return: PNG bytes.
    """

    output = BytesIO()
    Image.new("RGB", (40, 40), "white").save(output, "PNG")

    return output.getvalue()


def hwpx_text(text: str, shape: int = 0) -> str:
    """
    글자만 있는 HWPX 문단을 만든다.

    :param text: 글자.
    :param shape: 문단 모양 ID(0 본문, 1 개요 1수준, 2 번호 1수준).
    :return: hp:p XML.
    """

    return f'<hp:p paraPrIDRef="{shape}"><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>'


def hwpx_cell(row: int, column: int, text: str, span: int = 1, header: int = 0) -> str:
    """
    HWPX 표 칸을 만든다.

    :param row: 행 번호.
    :param column: 열 번호.
    :param text: 글자.
    :param span: 합친 열 수.
    :param header: 머리글 칸이면 1.
    :return: hp:tc XML.
    """

    return (
        f'<hp:tc header="{header}"><hp:subList>{hwpx_text(text)}</hp:subList>'
        f'<hp:cellAddr colAddr="{column}" rowAddr="{row}"/>'
        f'<hp:cellSpan colSpan="{span}" rowSpan="1"/></hp:tc>'
    )


def make_hwpx(extra: dict[str, bytes] | None = None, body: str = "") -> bytes:
    """
    모듈 설명에 적은 내용의 HWPX를 만든다.

    :param extra: 더하거나 바꿀 ZIP 항목.
    :param body: 본문 끝에 더할 문단 XML.
    :return: HWPX bytes.
    """

    header = (
        f'<hh:head {HWPX_NAMESPACES}><hh:numbering id="1">'
        '<hh:paraHead level="1" start="1" numFormat="DIGIT">제^1장</hh:paraHead></hh:numbering>'
        '<hh:numbering id="2"><hh:paraHead level="1" start="1" numFormat="HANGUL_SYLLABLE">^1.'
        '</hh:paraHead></hh:numbering><hh:paraPr id="0"><hh:heading type="NONE" idRef="0" '
        'level="0"/></hh:paraPr><hh:paraPr id="1"><hh:heading type="OUTLINE" idRef="0" level="0"/>'
        '</hh:paraPr><hh:paraPr id="2"><hh:heading type="NUMBER" idRef="2" level="0"/></hh:paraPr>'
        "</hh:head>"
    )
    table = (
        f"<hp:tbl><hp:tr>{hwpx_cell(0, 0, '구분', 2, 1)}</hp:tr><hp:tr>{hwpx_cell(1, 0, '숙박')}"
        f"{hwpx_cell(1, 1, '80000')}</hp:tr></hp:tbl>"
    )
    box = f"<hp:tbl><hp:tr>{hwpx_cell(0, 0, '알림 상자')}</hp:tr></hp:tbl>"
    footnote = (
        '<hp:ctrl><hp:footNote><hp:subList><hp:p paraPrIDRef="0"><hp:run><hp:ctrl><hp:autoNum '
        'num="1"><hp:autoNumFormat suffixChar=")"/></hp:autoNum></hp:ctrl><hp:t> 공휴일 제외'
        "</hp:t></hp:run></hp:p></hp:subList></hp:footNote></hp:ctrl>"
    )
    section = (
        f'<hs:sec {HWPX_NAMESPACES}><hp:p paraPrIDRef="0"><hp:run><hp:secPr outlineShapeIDRef="1"/>'
        f"<hp:ctrl><hp:header><hp:subList>{hwpx_text('대외비')}</hp:subList></hp:header></hp:ctrl>"
        f"</hp:run></hp:p>{hwpx_text('여비', 1)}{hwpx_text('숙박비', 2)}{hwpx_text('교통비', 2)}"
        f'<hp:p paraPrIDRef="0"><hp:run><hp:t>신청은 3일 전</hp:t>{footnote}<hp:t>까지 한다.</hp:t>'
        '<hp:ctrl><hp:fieldBegin type="MEMO"><hp:subList>'
        f"{hwpx_text('메모 내용')}</hp:subList></hp:fieldBegin></hp:ctrl></hp:run></hp:p>"
        f'<hp:p paraPrIDRef="0"><hp:run>{table}<hp:t/></hp:run></hp:p>'
        f'<hp:p paraPrIDRef="0"><hp:run>{box}</hp:run></hp:p>'
        '<hp:p paraPrIDRef="0"><hp:run><hp:pic><hc:img binaryItemIDRef="image1"/></hp:pic>'
        f"</hp:run></hp:p>{body}</hs:sec>"
    )
    parts = {
        "mimetype": b"application/hwp+zip",
        "Contents/header.xml": header.encode(),
        "Contents/content.hpf": (
            b'<opf:package xmlns:opf="http://www.idpf.org/2007/opf/"><opf:manifest>'
            b'<opf:item id="image1" href="BinData/image1.png"/></opf:manifest></opf:package>'
        ),
        "Contents/section0.xml": section.encode(),
        "BinData/image1.png": make_png(),
        **(extra or {}),
    }

    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)

    return output.getvalue()


def record(tag: int, level: int, data: bytes) -> bytes:
    """
    HWP 레코드 하나를 만든다.

    :param tag: 태그.
    :param level: 수준.
    :param data: 내용(4095 bytes 미만).
    :return: 머리 정보를 붙인 레코드.
    """

    return struct.pack("<I", tag | level << 10 | len(data) << 20) + data


def control_character(code: int) -> str:
    """
    본문에서 개체가 놓인 자리를 나타내는 8글자 제어 문자를 만든다.

    :param code: 제어 문자 번호.
    :return: 같은 번호로 감싼 8글자.
    """

    return chr(code) + "\x00" * 6 + chr(code)


def hwp_paragraph(level: int, text: str, shape: int = 0, controls: bytes = b"") -> bytes:
    """
    HWP 문단 레코드를 만든다.

    :param level: 문단 레코드의 수준.
    :param text: 제어 문자를 포함한 글자.
    :param shape: 문단 모양 번호(0 본문, 1 개요 1수준, 2 번호 1수준).
    :param controls: 글자 뒤에 이어질 개체 레코드.
    :return: 문단과 그 아래 레코드.
    """

    header = struct.pack("<IIH", len(text), 0, shape) + bytes(12)
    return (
        record(66, level, header)
        + record(67, level + 1, (text + "\r").encode("utf-16-le"))
        + controls
    )


def hwp_cell(row: int, column: int, text: str, span: int = 1, header: int = 0) -> bytes:
    """
    HWP 표 칸 레코드를 만든다.

    :param row: 행 번호.
    :param column: 열 번호.
    :param text: 글자.
    :param span: 합친 열 수.
    :param header: 머리글 칸이면 1.
    :return: 칸과 그 안의 문단 레코드.
    """

    data = struct.pack("<II4H", 1, header << 18, column, row, span, 1) + bytes(20)
    return record(72, 2, data) + hwp_paragraph(2, text)


def hwp_table(rows: int, columns: int, cells: bytes) -> bytes:
    """
    HWP 표 개체 레코드를 만든다.

    :param rows: 행 수.
    :param columns: 열 수.
    :param cells: 칸 레코드.
    :return: 표 개체 레코드.
    """

    return (
        record(71, 1, b" lbt" + bytes(40))
        + record(77, 2, struct.pack("<I2H", 0, rows, columns) + bytes(12))
        + cells
    )


def make_hwp(flags: int = 1, section: bytes | None = None) -> bytes:
    """
    모듈 설명에 적은 내용의 HWP 5.0 파일을 만든다.

    :param flags: 파일 속성(1 압축, 2 암호, 4 배포용).
    :param section: 본문 레코드. None이면 기본 내용을 쓴다.
    :return: HWP bytes.
    """

    def numbering(style: int, template: str) -> bytes:
        """
        1수준만 번호 글자가 있는 번호 모양 레코드를 만든다.

        :param style: 번호 종류.
        :param template: 1수준 번호 글자.
        :return: NUMBERING 레코드.
        """

        data = b""
        for text in (template, *[""] * 6):
            data += struct.pack("<IHHI", style << 5, 0, 0, 0)
            data += struct.pack("<H", len(text)) + text.encode("utf-16-le")

        return record(23, 1, data + struct.pack("<H7I", 0, *[1] * 7))

    def shape(kind: int, numbering_id: int) -> bytes:
        """
        1수준 문단 모양 레코드를 만든다.

        :param kind: 0 본문, 1 개요, 2 번호.
        :param numbering_id: 번호 모양 번호.
        :return: PARA_SHAPE 레코드.
        """

        data = struct.pack("<I", kind << 23) + bytes(26) + struct.pack("<H", numbering_id)
        return record(25, 1, data + bytes(22))

    doc_info = (
        record(18, 1, struct.pack("<3H", 1, 1, 3) + "png".encode("utf-16-le"))
        + numbering(0, "제^1장")
        + numbering(8, "^1.")
        + shape(0, 0)
        + shape(1, 0)
        + shape(2, 2)
    )
    if section is None:
        footnote = (
            record(71, 1, b"  nf" + bytes(16))
            + record(72, 2, bytes(8))
            + hwp_paragraph(
                2,
                control_character(18) + " 공휴일 제외",
                controls=record(71, 3, b"onta" + struct.pack("<I4H", 0, 1, 0, 0, ord(")"))),
            )
        )
        memo = record(71, 1, b"em%%" + bytes(8)) + record(72, 2, bytes(8))
        table = hwp_table(
            2,
            2,
            hwp_cell(0, 0, "구분", 2, 1) + hwp_cell(1, 0, "숙박") + hwp_cell(1, 1, "80000"),
        )
        picture = (
            record(71, 1, b" osg" + bytes(40))
            + record(76, 2, b"cip$" + bytes(40))
            + record(85, 3, bytes(71) + struct.pack("<H", 1) + bytes(5))
        )
        section_definition = record(71, 1, b"dces" + bytes(14) + struct.pack("<H", 1) + bytes(6))
        page_header = (
            record(71, 1, b"daeh" + bytes(8)) + record(72, 2, bytes(8)) + hwp_paragraph(2, "대외비")
        )
        section = (
            hwp_paragraph(
                0,
                control_character(2) + control_character(16),
                controls=section_definition + page_header,
            )
            + hwp_paragraph(0, "여비", 1)
            + hwp_paragraph(0, "숙박비", 2)
            + hwp_paragraph(0, "교통비", 2)
            + hwp_paragraph(
                0,
                f"신청은 3일 전{control_character(17)}까지 한다.{control_character(3)}",
                controls=footnote + memo + hwp_paragraph(2, "메모 내용"),
            )
            + hwp_paragraph(0, control_character(11), controls=table)
            + hwp_paragraph(
                0, control_character(11), controls=hwp_table(1, 1, hwp_cell(0, 0, "알림 상자"))
            )
            + hwp_paragraph(0, control_character(11), controls=picture)
        )

    def deflate(content: bytes) -> bytes:
        """
        파일 속성이 압축이면 zlib 머리 정보 없이 압축한다.

        :param content: 원래 내용.
        :return: 저장할 내용.
        """

        if not flags & 1:
            return content

        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        return compressor.compress(content) + compressor.flush()

    return make_ole_file(
        {
            "FileHeader": b"HWP Document File".ljust(32, b"\x00")
            + struct.pack("<II", 0x05010100, flags),
            "DocInfo": deflate(doc_info),
            "BodyText/Section0": deflate(section),
            "BinData/BIN0001.png": deflate(make_png()),
        }
    )
