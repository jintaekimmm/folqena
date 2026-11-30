"""
명시적인 Docker 모델 검사에서만 한국어 ONNX 가중치·행 전용 인식·provider 거부를 실제 실행한다.
"""

import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from domain.common.ocr import RapidEngine
from domain.common.ooxml import InvalidDocument
from worker.ocr import to_bgr_image

pytestmark = pytest.mark.skipif(
    os.environ.get("TEST_RAPIDOCR_MODELS") != "1", reason="explicit model test in Docker only"
)


def test_actual_korean_models_and_recognition_only() -> None:
    """
    실제 한국어/영어 행을 읽고 같은 세션에서 감지 없는 행 인식을 확인한다.

    :return: 없음.
    """

    engine = RapidEngine(Path("/models"), device="cpu")
    font = ImageFont.truetype("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", size=42)

    with Image.new("RGB", (1200, 220), "white") as image:
        drawing = ImageDraw.Draw(image)
        drawing.text((30, 30), "한글 문서 인식 확인", font=font, fill="black")
        drawing.text((30, 110), "HELLO DOCUMENT 2026", font=font, fill="black")
        output = engine.recognize(to_bgr_image(image))
        assert any("문서" in line.text for line in output.lines)
        assert any("DOCUMENT" in line.text for line in output.lines)
        assert output.providers["detection"] == ["CPUExecutionProvider"]
        assert output.providers["recognition"] == ["CPUExecutionProvider"]
        with image.crop((0, 10, 1100, 95)) as crop:
            row = engine.recognize(to_bgr_image(crop), recognition_only=True)
            assert len(row.lines) == 1 and "문서" in row.lines[0].text


def test_unavailable_cuda_does_not_silently_use_cpu() -> None:
    """
    CUDA wheel이 없는 Linux CPU 컨테이너에서 CUDA 요청을 성공한 CPU 실행으로 바꾸지 않는다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="OCR_PROVIDER_UNAVAILABLE"):
        RapidEngine(Path("/models"), device="cuda")
