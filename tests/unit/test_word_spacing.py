"""
독립 인식 합의가 문자/기존 공백/좌표를 바꾸지 않고 호출 상한·실패를 보존하는지 검사한다.
"""

import subprocess
from pathlib import Path

import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.labels import DocItemLabel

from domain.common.recognition import RecognitionLine, RecognitionPage, RecognitionResult
from tests.fixtures.pdf import make_pdf
from worker.spacing_recognition import improve_word_spacing
from worker.word_spacing import additional_word_spaces


@pytest.mark.parametrize(
    ("original", "candidate", "expected"),
    [
        ("한국어문서", "한국어 문서", "한국어 문서"),
        ("한국어 문서", "한국어 문서", None),
        ("한국어 문서", "한국 어문서", None),
        ("한국어  문서", "한국어 문서 확인", None),
        ("한국어문서", "한국어 문셔", None),
        ("한국어 문서", "한국어문서", None),
        ("PDF2026한국어", "PDF 2026 한국어", "PDF 2026 한국어"),
        ("※ 가나다라", "※가나 다라", "※ 가나 다라"),
        ("가나 다라마", "가나다라 마", None),
        ("PDF한국어", "pdf 한국어", None),
        ("한국어문서", "한국어\n문서", None),
        ("한국어문서", " 한국어 문서", None),
        ("", " ", None),
        ("가" * 2001, "가" * 2001, None),
    ],
)
def test_independent_candidate_only_adds_word_spaces(
    original: str, candidate: str, expected: str | None
) -> None:
    """
    추가 경계만 받으며 문자 대체·공백 삭제/이동·제어문자·상한 초과는 거절한다.

    :param original: 공개 합성 현재 줄.
    :param candidate: 공개 합성 독립 모델 응답.
    :param expected: 허용한 문구 또는 거절을 뜻하는None.
    :return: 없음.
    """
    assert additional_word_spaces(original, candidate) == expected


def spacing_document() -> tuple[DoclingDocument, RecognitionResult]:
    """
    실제 PDF 렌더 경계와 비교할 두 페이지의 합성 줄/출처를 생성한다.

    :return: OCR모델을 호출하지 않은 합성 문서/줄 계약.
    """
    document = DoclingDocument(name="public word boundary")
    raw = []
    selected = []
    pages = []

    for page in (1, 2):
        document.add_page(page_no=page, size=Size(width=612, height=792))
        pages.append(RecognitionPage(page_no=page, width=612.0, height=792.0))
        text = "한국어문서인식확인"
        box = BoundingBox(l=50, t=30, r=300, b=55, coord_origin=CoordOrigin.TOPLEFT)
        item = document.add_text(
            label=DocItemLabel.TEXT,
            text=text,
            prov=ProvenanceItem(page_no=page, bbox=box, charspan=(0, len(text))),
        )
        line = RecognitionLine(
            id=f"raw:{page}",
            page_no=page,
            text=text,
            polygon=[(50.0, 30.0), (300.0, 30.0), (300.0, 55.0), (50.0, 55.0)],
            confidence=0.93,
            source="page_ocr",
            geometry_source="ocr_detector",
            selection_reason="page_result",
        )
        raw.append(line)
        selected.append(
            line.model_copy(
                update={
                    "id": f"selected:{item.self_ref}:0",
                    "item_ref": item.self_ref,
                    "related_raw_ids": [line.id],
                }
            )
        )

    result = RecognitionResult(pages=pages, raw_lines=raw, selected_lines=selected)
    result.validate_document(document)

    return document, result


def mock_verification() -> None:
    """
    단위 검사에서만 실제 모델 설치 검증을 생략한다. 품질 평가는 실제 Docker 모델을 사용한다.

    :return: 없음.
    """


@pytest.mark.parametrize("failure", ["none", "timeout", "empty", "different", "count"])
def test_spacing_keeps_real_geometry_and_records_failure(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    실제 PDF 렌더와 합성 독립 응답으로 원래 관찰·좌표·기존점수/전문구 이력과 실패를 확인한다.

    :param monkeypatch: 모델 호출/버전만 격리하는 테스트 도구.
    :param failure: 합의·시간초과·빈인식·다른 글자·출력 개수 불일치 응답 조건.
    :param tmp_path: 부모가 소유하는 합성 작업 디렉터리.
    :param capsys: 진행 출력에 문구가 포함되지 않는지 확인할 캡처 도구.
    :return: 없음.
    """
    document, recognition = spacing_document()
    previous = recognition.model_copy(deep=True)
    monkeypatch.setattr("worker.spacing_recognition.verify_spacing_models", mock_verification)
    monkeypatch.setattr("worker.spacing_recognition.MAX_DOCUMENT_CALLS", 1)

    def predict(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """
        이미지 목록 파일과 실제 PNG가 준비됐는지 확인하고 품질 검사와 구분되는 합성 응답을 반환한다.

        :param args: 셸 없이 전달된 실행 파일/이미지 목록/언어 인자.
        :param kwargs: 시간/출력 캡처/인코딩 정책.
        :return: 이미지마다 페이지 구분자(\\f)를 붙인 합성 독립 인식 응답.
        :raises subprocess.TimeoutExpired: 시간초과 조건.
        """
        listing = Path(args[1])
        assert Path(args[0]).name == "tesseract" and listing.is_relative_to(tmp_path)
        images = [Path(line) for line in listing.read_text(encoding="utf-8").splitlines()]
        assert images
        for image in images:
            assert image.is_relative_to(tmp_path)
            assert image.read_bytes().startswith(b"\x89PNG")

        assert kwargs["timeout"] == 3 * len(images)

        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 3)

        text = {
            "none": "한국어 문서 인식 확인\n",
            "empty": "",
            "different": "한국어 문셔 인식 확인",
            "count": "한국어 문서 인식 확인\n\f한국어\n",
        }[failure]

        return subprocess.CompletedProcess(args, 0, "".join(text + "\f" for _ in images), "")

    monkeypatch.setattr("worker.spacing_recognition.subprocess.run", predict)
    report = improve_word_spacing(make_pdf(pages=2), document, recognition, tmp_path)
    assert list(tmp_path.iterdir()) == []
    progress = capsys.readouterr().out
    assert "WORD_SPACING_STARTED" in progress and "WORD_SPACING_FINISHED" in progress
    assert "한국어" not in progress
    assert report.calls == 1 and report.limited and report.limited_pages == [2]
    assert recognition.raw_lines == previous.raw_lines

    for before, after in zip(previous.selected_lines, recognition.selected_lines, strict=True):
        assert before.polygon == after.polygon and before.confidence == after.confidence

    if failure == "none":
        assert len(report.choices) == 1 and not report.failures
        assert report.choices[0].previous_line == previous.selected_lines[0]
        assert document.texts[0].text == "한국어 문서 인식 확인"
        assert document.texts[0].orig == "한국어문서인식확인"
    else:
        assert not report.choices
        assert recognition == previous
        assert len(report.failures) == (failure in ("timeout", "empty", "count"))

    recognition.validate_document(document)
