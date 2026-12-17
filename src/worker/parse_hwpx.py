"""
HWPX(한글 문서의 ZIP·XML 형식, KS X 6101)를 공통 한글 문서 모델로 읽는다.

ZIP 상한·경로·XML entity 검사는 다른 Office 형식과 같은 validate_ooxml이 한다. 파일에 든 스크립트는
실행하지 않고, 파일 밖에 연결된 그림은 열지 않는다. 메모와 숨은 설명은 본문이 아니므로 읽지 않는다.
한글 프로그램 버전에 따라 이름 공간 주소가 달라서 요소는 이름 공간을 뺀 이름으로 비교한다.
"""

import re
from io import BytesIO
from xml.etree.ElementTree import Element
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from docling_core.types.doc.labels import DocItemLabel

from domain.common.ooxml import HWPX, InvalidDocument, validate_ooxml
from worker.hangul_document import (
    MAX_NUMBER_LEVELS,
    Cell,
    Numberer,
    NumberLevel,
    Paragraph,
    Picture,
    Table,
    TextBox,
)

SECTION_NAME = re.compile(r"Contents/section(\d+)\.xml")
TEXT_BOX_LABELS = {
    "footNote": DocItemLabel.FOOTNOTE,
    "endNote": DocItemLabel.FOOTNOTE,
    "header": DocItemLabel.PAGE_HEADER,
    "footer": DocItemLabel.PAGE_FOOTER,
}
SPACES = {"tab": " ", "lineBreak": "\n", "fwSpace": " ", "nbSpace": " ", "hyphen": "-"}


def local_name(element: Element) -> str:
    """
    이름 공간을 뺀 요소 이름을 구한다.

    :param element: XML 요소.
    :return: 요소 이름.
    """

    return str(element.tag).rpartition("}")[2]


def children(element: Element, name: str) -> list[Element]:
    """
    바로 아래 요소 중 이름이 같은 것을 찾는다.

    :param element: 부모 요소.
    :param name: 이름 공간을 뺀 이름.
    :return: 문서 순서의 요소 목록.
    """

    return [child for child in element if local_name(child) == name]


def integer(element: Element | None, name: str, default: int) -> int:
    """
    요소의 정수 속성을 읽는다.

    :param element: 요소. None이면 기본값을 쓴다.
    :param name: 속성 이름.
    :param default: 속성이 없을 때의 값.
    :return: 속성 값.
    :raises ValueError: 정수가 아니거나 음수이면 INVALID_HWPX_STRUCTURE.
    """

    text = element.get(name) if element is not None else None
    if text is None:
        return default

    if not text.isdecimal():
        raise InvalidDocument("INVALID_HWPX_STRUCTURE")

    return int(text)


def text_of(element: Element) -> str:
    """
    글자 요소(hp:t)의 글자를 읽는다. 탭·줄바꿈 같은 특수 문자는 공백이나 줄바꿈으로 바꾼다.

    변경 내용 추적에서 지운 글자(deleteBegin과 deleteEnd 사이)는 뺀다.

    :param element: hp:t 요소.
    :return: 글자.
    """

    parts = [element.text or ""]
    is_deleted = False
    for child in element:
        name = local_name(child)
        if name in ("deleteBegin", "deleteEnd"):
            is_deleted = name == "deleteBegin"
        elif not is_deleted:
            parts.append(SPACES.get(name, ""))

        if not is_deleted:
            parts.append(child.tail or "")

    return "".join(parts)


class HwpxReader:
    """
    문서 하나의 문단 모양·번호 모양·그림 목록을 가지고 본문 XML을 문단 목록으로 바꾼다.
    """

    def __init__(self, archive: ZipFile) -> None:
        """
        머리말 정보(header.xml)와 파일 목록(content.hpf)을 읽는다.

        :param archive: 검증을 마친 HWPX ZIP. 호출자가 닫는다.
        """

        self.archive = archive
        self.embedded_objects = 0
        self.outline_id = ""

        header = fromstring(archive.read("Contents/header.xml"))
        # 문단 모양 ID별 (번호 종류, 번호 모양 ID, 수준).
        self.headings: dict[str, tuple[str, str, int]] = {}
        numberings: dict[str, list[NumberLevel]] = {}
        for element in header.iter():
            name = local_name(element)
            if name == "paraPr":
                for heading in children(element, "heading"):
                    self.headings[element.get("id", "")] = (
                        heading.get("type", "NONE"),
                        heading.get("idRef", ""),
                        integer(heading, "level", 0),
                    )
            elif name == "numbering":
                numberings[element.get("id", "")] = self.read_numbering(element)

        self.numberer = Numberer(numberings)

        package = fromstring(archive.read("Contents/content.hpf"))
        self.images = {
            item.get("id", ""): item.get("href", "")
            for item in package.iter()
            if local_name(item) == "item"
        }

    def read_numbering(self, element: Element) -> list[NumberLevel]:
        """
        번호 모양 하나의 수준 목록을 읽는다.

        :param element: hh:numbering 요소.
        :return: 1수준부터의 모양. 정의하지 않은 수준은 번호 글자가 없다.
        """

        levels = [NumberLevel("DIGIT", "") for _ in range(MAX_NUMBER_LEVELS)]
        for head in children(element, "paraHead"):
            level = integer(head, "level", 0)
            if 1 <= level <= MAX_NUMBER_LEVELS:
                levels[level - 1] = NumberLevel(
                    head.get("numFormat", "DIGIT"), head.text or "", integer(head, "start", 1)
                )

        return levels

    def read_sections(self) -> list[Paragraph]:
        """
        구역 파일을 번호 순서로 읽는다.

        :return: 문서 전체 문단.
        :raises InvalidDocument: 구역이 하나도 없으면 INVALID_HWPX_STRUCTURE.
        """

        sections = []
        for name in self.archive.namelist():
            match = SECTION_NAME.fullmatch(name)
            if match:
                sections.append((int(match[1]), name))

        if not sections:
            raise InvalidDocument("INVALID_HWPX_STRUCTURE")

        paragraphs = []
        for _, name in sorted(sections):
            paragraphs.extend(self.read_paragraphs(fromstring(self.archive.read(name))))

        return paragraphs

    def read_paragraphs(self, parent: Element) -> list[Paragraph]:
        """
        구역이나 문단 묶음(subList) 바로 아래 문단을 읽는다.

        :param parent: hs:sec 또는 hp:subList 요소.
        :return: 문단 목록.
        """

        return [self.read_paragraph(element) for element in children(parent, "p")]

    def read_paragraph(self, element: Element) -> Paragraph:
        """
        문단 하나의 글자와 개체를 읽고, 번호 문단이면 앞에 번호를 붙인다.

        :param element: hp:p 요소.
        :return: 문단.
        """

        runs = children(element, "run")
        for section in (section for run in runs for section in children(run, "secPr")):
            self.outline_id = section.get("outlineShapeIDRef", "")

        kind, numbering_id, level = self.headings.get(
            element.get("paraPrIDRef", ""), ("NONE", "", 0)
        )
        paragraph = Paragraph(heading_level=level + 1 if kind == "OUTLINE" else None)
        has_text = any((text.text or len(text)) for run in runs for text in children(run, "t"))
        number = ""
        if kind in ("OUTLINE", "NUMBER") and has_text:
            number = self.numberer.next(
                self.outline_id if kind == "OUTLINE" else numbering_id, level
            )

        for run in runs:
            for child in run:
                self.read_content(child, paragraph)

        if number and paragraph.text.strip():
            paragraph.text = f"{number} {paragraph.text.lstrip()}"

        return paragraph

    def read_content(self, element: Element, paragraph: Paragraph) -> None:
        """
        문단 안의 요소 하나를 글자나 개체로 문단에 더한다.

        도형·묶음처럼 이 함수가 따로 처리하지 않는 요소는 안쪽 글상자·그림을 찾아 들어간다.

        :param element: hp:run 아래의 요소.
        :param paragraph: 내용을 더할 문단.
        :return: 없음.
        """

        name = local_name(element)
        if name == "t":
            paragraph.text += text_of(element)
        elif name == "tbl":
            paragraph.add(self.read_table(element))
        elif name == "pic":
            self.read_caption(element, paragraph)
            paragraph.add(self.read_picture(element))
        elif name in TEXT_BOX_LABELS:
            paragraph.add(TextBox(TEXT_BOX_LABELS[name], self.read_sublists(element)))
        elif name in ("drawText", "caption"):
            paragraph.add(TextBox(DocItemLabel.TEXT, self.read_sublists(element)))
        elif name == "equation":
            paragraph.text += " ".join(script.text or "" for script in children(element, "script"))
        elif name == "autoNum":
            number_format = next(iter(children(element, "autoNumFormat")), None)
            suffix = number_format.get("suffixChar", "") if number_format is not None else ""
            paragraph.text += element.get("num", "") + suffix
        elif name in ("ole", "chart", "video"):
            self.embedded_objects += 1
        elif name == "textart":
            paragraph.text += element.get("text", "")
        elif name == "compose":
            paragraph.text += element.get("composeText", "")
        elif name == "dutmal":
            paragraph.text += " ".join(
                part.text or "" for part in element if local_name(part) in ("mainText", "subText")
            )
        elif name == "switch":
            # 같은 내용을 두 방식으로 담은 요소다. 모든 프로그램이 읽는 default만 읽는다.
            for fallback in children(element, "default"):
                for child in fallback:
                    self.read_content(child, paragraph)
        elif name not in ("secPr", "fieldBegin", "hiddenComment"):
            for child in element:
                self.read_content(child, paragraph)

    def read_sublists(self, element: Element) -> list[Paragraph]:
        """
        요소 바로 아래 문단 묶음들을 이어 읽는다.

        :param element: 글상자·각주·칸·캡션 요소.
        :return: 문단 목록.
        """

        return [
            paragraph
            for sublist in children(element, "subList")
            for paragraph in self.read_paragraphs(sublist)
        ]

    def read_caption(self, element: Element, paragraph: Paragraph) -> None:
        """
        그림의 캡션을 문단에 더한다.

        :param element: hp:pic 요소.
        :param paragraph: 캡션을 더할 문단.
        :return: 없음.
        """

        for caption in children(element, "caption"):
            paragraph.add(TextBox(DocItemLabel.CAPTION, self.read_sublists(caption)))

    def read_picture(self, element: Element) -> Picture:
        """
        그림이 가리키는 파일 안의 이미지를 읽는다.

        :param element: hp:pic 요소.
        :return: 그림. ZIP에 없는(파일 밖에 연결된) 이미지는 내용이 없다.
        """

        for image in children(element, "img"):
            path = self.images.get(image.get("binaryItemIDRef", ""), "")
            if path in self.archive.namelist():
                return Picture(self.archive.read(path))

        return Picture(None)

    def read_table(self, element: Element) -> Table:
        """
        표의 캡션과 칸을 읽는다.

        :param element: hp:tbl 요소.
        :return: 표.
        """

        caption = [
            paragraph
            for item in children(element, "caption")
            for paragraph in self.read_sublists(item)
        ]
        cells = []
        for row in children(element, "tr"):
            for cell in children(row, "tc"):
                address = next(iter(children(cell, "cellAddr")), None)
                span = next(iter(children(cell, "cellSpan")), None)
                cells.append(
                    Cell(
                        row=integer(address, "rowAddr", 0),
                        column=integer(address, "colAddr", 0),
                        row_span=max(1, integer(span, "rowSpan", 1)),
                        column_span=max(1, integer(span, "colSpan", 1)),
                        is_header=cell.get("header") in ("1", "true"),
                        paragraphs=self.read_sublists(cell),
                    )
                )

        return Table(cells, caption)


def read_hwpx(content: bytes) -> tuple[list[Paragraph], int]:
    """
    HWPX를 검증하고 본문을 읽는다.

    :param content: 원본 bytes.
    :return: 문단 목록과, 읽지 않은 포함 개체(차트·OLE·동영상) 수.
    :raises InvalidDocument: 암호가 있으면 HWPX_ENCRYPTED, 구조가 잘못되면 INVALID_HWPX_STRUCTURE,
        그 밖에 validate_ooxml의 코드.
    """

    validate_ooxml(content, HWPX)

    with ZipFile(BytesIO(content)) as archive:
        if "META-INF/manifest.xml" in archive.namelist():
            manifest = fromstring(archive.read("META-INF/manifest.xml"))
            if any(local_name(element) == "encryption-data" for element in manifest.iter()):
                raise InvalidDocument("HWPX_ENCRYPTED")

        try:
            reader = HwpxReader(archive)
            return reader.read_sections(), reader.embedded_objects
        except (KeyError, RecursionError):
            # 필수 파일이 없거나, 정상 문서에서 나올 수 없는 깊이로 중첩된 경우다.
            raise InvalidDocument("INVALID_HWPX_STRUCTURE") from None
