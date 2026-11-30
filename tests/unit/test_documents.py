"""
DOCX 실제 형식·압축/XML 공격 거부와 모델 다운로드 없는 Docling 텍스트/표 변환을 검사한다.
"""

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from domain.common.ooxml import InvalidDocument, validate_docx
from tests.fixtures.documents import make_docx
from worker.parse_document import parse


def test_docx_parser_preserves_text_and_table_zero(tmp_path: Path) -> None:
    """
    외부 모델 없이 한영 문단·표와 숫자 0을 실제 Docling 구조화 JSON에 보존하는지 확인한다.

    :param tmp_path: pytest 전용 임시 디렉터리.
    :return: 없음.
    """

    source = tmp_path / "synthetic.docx"
    target = tmp_path / "result.json"
    source.write_bytes(make_docx())
    parse(source, target)
    payload = json.loads(target.read_text())
    assert payload["parser"]["name"] == "docling-slim"
    assert "합성 문단" in json.dumps(payload["document"], ensure_ascii=False)
    cells = payload["document"]["tables"][0]["data"]["table_cells"]
    assert any(cell["text"] == "0" for cell in cells)
    assert payload["document"]["tables"][0]["self_ref"]


def replace_part(name: str, replacement: bytes, extra: dict[str, bytes] | None = None) -> bytes:
    """
    합성 DOCX의 부분 하나를 바꾸고 필요하면 부분을 더한 새 DOCX를 만든다.

    :param name: 바꿀 ZIP 항목 이름.
    :param replacement: 새 내용.
    :param extra: 더할 항목 이름과 내용.
    :return: 새 DOCX bytes.
    """

    output = BytesIO()
    with ZipFile(BytesIO(make_docx())) as original, ZipFile(output, "w", ZIP_DEFLATED) as altered:
        for entry in original.infolist():
            content = replacement if entry.filename == name else original.read(entry)
            altered.writestr(entry.filename, content)

        for extra_name, extra_content in (extra or {}).items():
            altered.writestr(extra_name, extra_content)

    return output.getvalue()


def test_docx_rejects_xml_entities() -> None:
    """
    OOXML 내부 entity 정의를 파싱 전에 거부한다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument):
        validate_docx(
            replace_part("word/document.xml", b'<!DOCTYPE a [<!ENTITY b "expanded">]><a>&b;</a>')
        )


def test_docx_counts_images_and_external_targets_and_rejects_macros() -> None:
    """
    이미지·하이퍼링크 아닌 외부 대상은 거부하지 않고 개수로 돌려주며(하이퍼링크는 세지 않는다),
    매크로 부분은 거부하는지 확인한다.

    :return: 없음.
    """

    relationships = (
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="r1" TargetMode="External" Target="https://example.invalid/a"'
        b' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"/>'
        b'<Relationship Id="r2" TargetMode="External" Target="https://example.invalid/b.png"'
        b' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"/>'
        b"</Relationships>"
    )
    content = replace_part(
        "word/_rels/document.xml.rels", relationships, {"word/media/image1.png": b"\\x89PNG"}
    )

    features = validate_docx(content)

    assert features.media_parts == 1
    assert features.external_links == 1

    with pytest.raises(InvalidDocument, match="DOCX_FEATURE_NOT_SUPPORTED"):
        validate_docx(
            replace_part("word/document.xml", b"<doc/>", {"word/vbaProject.bin": b"macro"})
        )


def test_docx_rejects_zip_bombs_and_disguised_files() -> None:
    """
    높은 압축률 ZIP과 DOCX가 아닌 파일을 거부하고 디스크에 압축을 풀지 않는다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="UNSUPPORTED_FILE_TYPE"):
        validate_docx(b"not a document")

    output = BytesIO()

    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"a" * 1_000_000)
        archive.writestr("word/document.xml", "<doc/>")
        archive.writestr("_rels/.rels", "<relationships/>")

    with pytest.raises(InvalidDocument, match="DOCX_ARCHIVE_LIMIT"):
        validate_docx(output.getvalue())
