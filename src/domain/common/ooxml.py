"""
Office Open XML(DOCX·PPTX·XLSX)과 HWPX 파일의 ZIP·XML 구조와 압축 해제 자원을
업로드·파싱 전에 검증한다.

압축을 디스크에 풀지 않고, 각 XML·관계 파일은 defusedxml로 읽어 XML entity 공격을 막는다.
공통으로 거부하는 것: OOXML 서명이 아님, 암호화 항목, 절대·상위 경로·역슬래시 경로, 이름 중복,
항목 수·항목 크기·전체 크기·압축률 상한 초과, 매크로(vba 이름이 든 항목), 필수 부분·주 콘텐츠 형식
누락.

형식별 차이는 OoxmlProfile에 둔다.
- DOCX: 기존 규칙 그대로 이미지(word/media/)·.bin 항목·모든 외부 대상(TargetMode="External")을
거부한다.
- PPTX·XLSX: 이미지와 외부 하이퍼링크는 허용한다(파서는 이미지를 읽지 않고 링크를 열지 않는다).
  하이퍼링크가 아닌 외부 대상(XLSX 외부 통합 문서 연결 등)은 거부하지 않고 개수만 돌려줘 품질
  정보로 남긴다.
  포함된 OLE 개체(embeddings/)는 읽지 않으므로 개수를 돌려준다.
- HWPX: 이미지를 허용한다. 형식은 [Content_Types].xml 대신 mimetype 파일로 확인한다.
"""

from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile, ZipInfo

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

ZIP_SIGNATURE = b"PK\x03\x04"
HYPERLINK_RELATIONSHIP = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
)
MEGABYTE = 1024 * 1024


class InvalidDocument(ValueError):
    """
    원문 없이 고정 오류 코드로 업로드/파싱 실패 원인을 구분한다.
    """


@dataclass(frozen=True)
class OoxmlProfile:
    """
    형식별 필수 부분·주 콘텐츠 형식·자원 상한·허용 기능과 오류 코드 접두어다.
    """

    code: str
    required_parts: frozenset[str]
    main_content_type: bytes
    max_entries: int
    max_entry_bytes: int
    max_total_bytes: int
    max_compression_ratio: int
    allows_media: bool
    allows_binary_parts: bool
    allows_external_hyperlinks: bool
    media_prefixes: tuple[str, ...]
    embedding_prefixes: tuple[str, ...]
    # 주 콘텐츠 형식이 적힌 항목.
    content_type_part: str = "[Content_Types].xml"


@dataclass(frozen=True)
class OoxmlFeatures:
    """
    검증을 통과한 파일에서 파서가 읽지 않는 부분의 개수다(품질 정보로 남긴다).
    """

    media_parts: int
    embedded_objects: int
    external_links: int


DOCX = OoxmlProfile(
    code="DOCX",
    required_parts=frozenset({"[Content_Types].xml", "word/document.xml", "_rels/.rels"}),
    main_content_type=(
        b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    ),
    # 업무 문서는 로고·그림·하이퍼링크가 흔하다. 파서는 이미지·포함 개체를 읽지 않고
    # 외부 대상을 받아 오지 않으므로, PPTX·XLSX처럼 허용하고 개수를 검토 사유로 남긴다.
    # 매크로는 여전히 거부한다.
    max_entries=1024,
    max_entry_bytes=16 * MEGABYTE,
    max_total_bytes=64 * MEGABYTE,
    max_compression_ratio=300,
    allows_media=True,
    allows_binary_parts=True,
    allows_external_hyperlinks=True,
    media_prefixes=("word/media/",),
    embedding_prefixes=("word/embeddings/",),
)
PPTX = OoxmlProfile(
    code="PPTX",
    required_parts=frozenset({"[Content_Types].xml", "ppt/presentation.xml", "_rels/.rels"}),
    main_content_type=(
        b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
    ),
    max_entries=2048,
    max_entry_bytes=8 * MEGABYTE,
    max_total_bytes=64 * MEGABYTE,
    max_compression_ratio=300,
    allows_media=True,
    allows_binary_parts=True,
    allows_external_hyperlinks=True,
    media_prefixes=("ppt/media/",),
    embedding_prefixes=("ppt/embeddings/",),
)
XLSX = OoxmlProfile(
    code="XLSX",
    required_parts=frozenset({"[Content_Types].xml", "xl/workbook.xml", "_rels/.rels"}),
    main_content_type=b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    max_entries=1024,
    max_entry_bytes=32 * MEGABYTE,
    max_total_bytes=64 * MEGABYTE,
    max_compression_ratio=300,
    allows_media=True,
    allows_binary_parts=True,
    allows_external_hyperlinks=True,
    media_prefixes=("xl/media/",),
    embedding_prefixes=("xl/embeddings/",),
)
HWPX = OoxmlProfile(
    code="HWPX",
    required_parts=frozenset({"mimetype", "Contents/header.xml", "Contents/content.hpf"}),
    main_content_type=b"application/hwp+zip",
    max_entries=2048,
    max_entry_bytes=32 * MEGABYTE,
    max_total_bytes=64 * MEGABYTE,
    max_compression_ratio=300,
    allows_media=True,
    allows_binary_parts=True,
    allows_external_hyperlinks=True,
    media_prefixes=("BinData/",),
    embedding_prefixes=(),
    content_type_part="mimetype",
)
# 압축률 상한 300배: BMP·EMF 그림과 반복 많은 시트 XML은 정상 파일도 100~250배로 압축된다
# (실제 한국어 DOCX에서 170·254배 확인). 압축 폭탄은 항목·전체 해제 크기 절대 상한이 먼저 막는다.
PROFILES = {".docx": DOCX, ".pptx": PPTX, ".xlsx": XLSX, ".hwpx": HWPX}


def check_entry_limits(entry: ZipInfo, expanded: int, profile: OoxmlProfile) -> None:
    """
    ZIP 항목 하나의 경로·암호화·크기·압축률을 확인한다.

    :param entry: 검사할 ZIP 항목.
    :param expanded: 이 항목까지 더한 압축 해제 크기 합계.
    :param profile: 형식별 상한.
    :return: 없음.
    :raises InvalidDocument: 경로가 위험하면 INVALID_{형식}_PATH, 상한을 넘으면
        {형식}_ARCHIVE_LIMIT.
    """

    path = PurePosixPath(entry.filename)
    if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
        raise InvalidDocument(f"INVALID_{profile.code}_PATH")

    too_large = (
        entry.flag_bits & 1
        or expanded > profile.max_total_bytes
        or entry.file_size > profile.max_entry_bytes
        or entry.file_size > max(entry.compress_size, 1) * profile.max_compression_ratio
    )
    if too_large:
        raise InvalidDocument(f"{profile.code}_ARCHIVE_LIMIT")


def check_entry_feature(name: str, profile: OoxmlProfile) -> None:
    """
    매크로와, 형식이 허용하지 않는 이미지·바이너리 항목을 거부한다.

    :param name: ZIP 항목 이름.
    :param profile: 형식별 허용 기능.
    :return: 없음.
    :raises InvalidDocument: 금지 기능이 있으면 {형식}_FEATURE_NOT_SUPPORTED.
    """

    is_macro = "vba" in name.lower()
    is_disallowed_media = not profile.allows_media and name.startswith(profile.media_prefixes)
    is_disallowed_binary = not profile.allows_binary_parts and name.endswith(".bin")

    if is_macro or is_disallowed_media or is_disallowed_binary:
        raise InvalidDocument(f"{profile.code}_FEATURE_NOT_SUPPORTED")


def count_external_targets(xml: bytes, profile: OoxmlProfile) -> int:
    """
    관계·XML 파일 하나에서 하이퍼링크가 아닌 외부 대상 수를 센다.

    :param xml: XML 원문.
    :param profile: 외부 하이퍼링크 허용 여부.
    :return: 하이퍼링크가 아닌 외부 대상 수(허용 형식만, 하이퍼링크 허용 형식에서 하이퍼링크는
        제외).
    :raises InvalidDocument: 외부 대상을 허용하지 않는 형식에 외부 대상이 있으면
        {형식}_EXTERNAL_REFERENCE_NOT_SUPPORTED.
    """

    external = 0
    for node in fromstring(xml).iter():
        if node.attrib.get("TargetMode") != "External":
            continue

        if not profile.allows_external_hyperlinks:
            raise InvalidDocument(f"{profile.code}_EXTERNAL_REFERENCE_NOT_SUPPORTED")

        if node.attrib.get("Type") != HYPERLINK_RELATIONSHIP:
            external += 1

    return external


def validate_ooxml(content: bytes, profile: OoxmlProfile) -> OoxmlFeatures:
    """
    실제 OOXML 식별자·필수 부분·ZIP 상한·금지 기능을 검사한다.

    :param content: 크기 상한을 이미 검사한 원본 파일 bytes.
    :param profile: 검사할 형식(DOCX·PPTX·XLSX).
    :return: 파서가 읽지 않는 이미지·포함 개체·외부 연결의 개수.
    :raises InvalidDocument: 형식이 아니면 UNSUPPORTED_FILE_TYPE, 손상되면 INVALID_{형식}_STRUCTURE,
        그 밖에 경로·상한·금지 기능·외부 대상 코드.
    """

    if not content.startswith(ZIP_SIGNATURE):
        raise InvalidDocument("UNSUPPORTED_FILE_TYPE")

    media_parts = 0
    embedded_objects = 0
    external_links = 0

    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if len(entries) > profile.max_entries or len(names) != len(entries):
                raise InvalidDocument(f"{profile.code}_ARCHIVE_LIMIT")

            if not profile.required_parts.issubset(names):
                raise InvalidDocument(f"INVALID_{profile.code}_STRUCTURE")

            expanded = 0
            for entry in entries:
                expanded += entry.file_size
                check_entry_limits(entry, expanded, profile)
                check_entry_feature(entry.filename, profile)
                if entry.filename.startswith(profile.media_prefixes):
                    media_parts += 1

                if entry.filename.startswith(profile.embedding_prefixes):
                    embedded_objects += 1

                if entry.filename.endswith((".xml", ".rels")):
                    external_links += count_external_targets(archive.read(entry), profile)

            if profile.main_content_type not in archive.read(profile.content_type_part):
                raise InvalidDocument("UNSUPPORTED_FILE_TYPE")
    except (
        BadZipFile,
        DefusedXmlException,
        ParseError,
        KeyError,
        RuntimeError,
        NotImplementedError,
    ) as error:
        raise InvalidDocument(f"INVALID_{profile.code}_STRUCTURE") from error

    return OoxmlFeatures(media_parts, embedded_objects, external_links)


def validate_docx(content: bytes) -> OoxmlFeatures:
    """
    DOCX를 검사한다. 매크로는 거부하고, 이미지·포함 개체·외부 연결은 개수만 센다.

    :param content: 크기 상한을 이미 검사한 원본 파일 bytes.
    :return: 파서가 읽지 않는 이미지·포함 개체·외부 연결의 개수.
    :raises InvalidDocument: validate_ooxml과 같다(형식 코드 DOCX).
    """

    return validate_ooxml(content, DOCX)
