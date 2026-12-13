"""
대기 파서 자식의 구조 분석 준비(prepare_standby_structure)가 설치 종류·작업 폴더·준비 실패에 따라
변환기를 준비하거나 None을 돌려주는지 검사한다. 실제 모델은 쓰지 않는다.

준비 실패 경로는 빈 모델 폴더로 모델 검사 실패를 일으킨다(구조 분석 의존성이 있는 이미지에서만).
"""

from pathlib import Path

import pytest

from worker.parse_document import prepare_standby_structure


def test_missing_work_directory_exits(tmp_path: Path) -> None:
    """
    작업 폴더가 없으면 종료 코드 1로 끝난다.

    :param tmp_path: 검사용 임시 디렉터리(그 안의 없는 경로를 쓴다).
    :return: 없음.
    """

    with pytest.raises(SystemExit) as exited:
        prepare_standby_structure(tmp_path / "missing")

    assert exited.value.code == 1


@pytest.mark.parametrize(
    ("parser", "ocr"),
    [("pdfium", "true"), ("docling", "false"), ("pdfium", "false")],
)
def test_non_structure_install_prepares_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parser: str, ocr: str
) -> None:
    """
    구조 분석 설치(PDF_PARSER=docling, OCR_ENABLED=true)가 아니면 아무것도 준비하지 않는다.

    :param tmp_path: 작업 폴더로 쓸 임시 디렉터리.
    :param monkeypatch: 환경 변수를 바꾸는 pytest 도구.
    :param parser: PDF_PARSER 값.
    :param ocr: OCR_ENABLED 값.
    :return: 없음.
    """

    monkeypatch.setenv("PDF_PARSER", parser)
    monkeypatch.setenv("OCR_ENABLED", ocr)

    assert prepare_standby_structure(tmp_path) is None


def test_failed_preparation_is_left_to_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    모델 검사에 실패하면 None을 돌려줘 parse가 문서를 받은 뒤 같은 오류를 보고하게 한다.

    :param tmp_path: 작업 폴더와 빈 모델 폴더로 쓸 임시 디렉터리.
    :param monkeypatch: 환경 변수를 바꾸는 pytest 도구.
    :return: 없음.
    """

    pytest.importorskip("worker.structure", reason="structure-checks image required")
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setenv("PDF_PARSER", "docling")
    monkeypatch.setenv("OCR_ENABLED", "true")
    monkeypatch.setenv("STRUCTURE_MODELS_PATH", str(models))

    assert prepare_standby_structure(tmp_path) is None
