"""
구조 모델 준비 실패와 큰 PDF의 모델 로드 전 거부를 검사한다.
"""

from pathlib import Path

import pytest

from domain.common.ooxml import InvalidDocument
from tests.fixtures.pdf import make_pdf
from worker.structure import validate_structure_pdf, verify_structure_models


def test_missing_structure_assets_are_refused(tmp_path: Path) -> None:
    """
    모델이 없는 경로를 다운로드하거나 성공으로 바꾸지 않고 명시적으로 거부한다.

    :param tmp_path: 비어 있는 격리 테스트 디렉터리.
    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="STRUCTURE_MODELS_REQUIRED"):
        verify_structure_models(tmp_path)


def test_structure_preflight_accepts_synthetic_pdf() -> None:
    """
    모델을 로드하지 않는 사전 검사에서 상한 안의 합성 PDF를 허용한다.

    :return: 없음.
    """

    validate_structure_pdf(make_pdf())
