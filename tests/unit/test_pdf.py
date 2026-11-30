"""
합성 PDF의 한영 텍스트·페이지 출처와 OCR 필요/손상/페이지 제한을 검사한다.
"""

import json
from pathlib import Path

import pytest

from domain.common.ooxml import InvalidDocument
from tests.fixtures.pdf import make_form_pdf, make_pdf
from worker.parse_document import parse
from worker.parse_limits import DEFAULT_PARSE_LIMITS
from worker.parse_pdf import parse_pdf


def test_pdf_preserves_korean_english_and_page_sources(tmp_path: Path) -> None:
    """
    실제 PDFium 추출 결과에서 한글·영어·0과 페이지별 본문/출처를 확인한다.

    :param tmp_path: pytest가 정리하는 임시 디렉터리.
    :return: 없음.
    """

    source = tmp_path / "sample.pdf"
    output = tmp_path / "result.json"
    source.write_bytes(make_pdf())
    parse(source, output)
    payload = json.loads(output.read_bytes())
    assert payload["parser"] == {"name": "pypdfium2", "version": "5.15.2"}
    texts = payload["document"]["texts"]
    assert len(texts) == 2

    for number, item in enumerate(texts, start=1):
        assert f"PDF page {number} value 0" in item["text"]
        assert "한글 문서" in item["text"]
        assert item["prov"][0]["page_no"] == number
        assert item["prov"][0]["bbox"]["l"] >= 0


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"%PDF-1.7\ncorrupt", "PDF_INVALID_STRUCTURE"),
        (make_pdf(empty_last=True), "PDF_OCR_REQUIRED"),
        (make_pdf(image=True), "PDF_OCR_REQUIRED"),
        (make_pdf(pages=51), "PDF_PAGE_LIMIT"),
    ],
)
def test_pdf_refuses_incomplete_and_oversized_results(content: bytes, code: str) -> None:
    """
    OCR 필요·손상·페이지 초과 파일을 일부 성공 결과로 바꾸지 않는지 확인한다.

    :param content: 합성 실패 사례.
    :param code: 기대하는 고정 오류 코드.
    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match=code):
        parse_pdf(content)


def test_form_text_is_preserved_without_forcing_ocr() -> None:
    """
    정상 Form XObject가 있다는 이유로 기존 텍스트 전체를 거부하지 않는다.

    :return: 없음.
    """

    document = parse_pdf(make_form_pdf())
    assert "FORM EVIDENCE" in document.texts[0].text


def test_unreadable_text_layer_requires_raster_verification() -> None:
    """
    읽을 수 없는 코드 포인트를 정상 본문으로 간주하지 않고 숫자/한글은 보존한다.

    :return: 없음.
    """

    from worker.parse_pdf import native_text_is_usable

    assert native_text_is_usable("한글 123\nExample")
    assert not native_text_is_usable("\ufffd" * 20)
    assert not native_text_is_usable("\ue000" * 20)


def test_page_limit_follows_document_settings(tmp_path: Path) -> None:
    """
    관리 화면의 PDF 최대 쪽수가 parse_pdf와 파서 자식 진입(parse + limits)에
    그대로 쓰이는지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    content = make_pdf(pages=2)

    assert len(parse_pdf(content, max_pages=2).pages) == 2
    with pytest.raises(InvalidDocument, match="PDF_PAGE_LIMIT"):
        parse_pdf(content, max_pages=1)

    source = tmp_path / "original.pdf"
    source.write_bytes(content)
    limits = DEFAULT_PARSE_LIMITS.model_copy(update={"pdf_max_pages": 1})
    with pytest.raises(InvalidDocument, match="PDF_PAGE_LIMIT"):
        parse(source, tmp_path / "result.json", limits)
