"""
Mac의 GPU 실행 거부와 CPU 응답의 단일 provider 계약을 모델 없이 검사한다.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from domain.common.ocr import MODEL_SHA256, OCRResponse, RapidEngine
from domain.common.ooxml import InvalidDocument


def test_macos_rejects_gpu_device_before_loading_models() -> None:
    """
    Mac에서 CPU가 아닌 장치를 선택하면 모델 로드 전에 고정 오류로 거부하는지 확인한다.

    :return: 없음.
    """

    with (
        patch("domain.common.ocr.platform.system", return_value="Darwin"),
        pytest.raises(InvalidDocument, match="MACOS_OCR_REQUIRES_CPU"),
    ):
        RapidEngine(Path("/unused"), device="cuda")


def test_cpu_response_rejects_additional_coreml_provider() -> None:
    """
    CPU가 첫 provider여도 macOS onnxruntime이 등록할 수 있는 Core ML provider가 함께 있으면
    거부하는지 확인한다.

    :return: 없음.
    """

    with pytest.raises(ValidationError, match="OCR_CPU_PROVIDER_REQUIRED"):
        OCRResponse(
            lines=[],
            device="cpu",
            providers={"detection": ["CPUExecutionProvider", "CoreMLExecutionProvider"]},
            model_sha256=MODEL_SHA256,
            spacing_policy="symbol_gap_v2",
            rapidocr="3.10.0",
            onnxruntime="1.32.0",
        )
