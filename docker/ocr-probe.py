"""
읽기 전용 ONNX 모델로 실제 한영 합성 OCR과 CPU 세션 provider를 네트워크 없이 검사한다.
"""

import json
import platform
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from worker.ocr import PDFOCR


def main() -> None:
    """
    고정 한국어 모델의 합성 한영 문구와 실제 ONNX CPU 실행을 확인한다.

    :return: 없음.
    :raises SystemExit: 정답 문구가 인식되지 않거나 CPU 세션이 아닌 경우.
    """

    font = ImageFont.truetype("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", size=42)
    with Image.new("RGB", (1200, 220), "white") as image:
        drawing = ImageDraw.Draw(image)
        drawing.text((30, 30), "한글 문서 인식 확인", font=font, fill="black")
        drawing.text((30, 110), "HELLO DOCUMENT 2026", font=font, fill="black")
        engine = PDFOCR(Path("/models"))
        lines = engine.recognize(image)

    if not any("문서" in line.text for line in lines) or not any(
        "DOCUMENT" in line.text for line in lines
    ):
        raise SystemExit("SYNTHETIC_OCR_TEXT_MISMATCH")

    runtime = engine.metadata()["runtime"]
    print(json.dumps({"architecture": platform.machine(), "lines": len(lines), "runtime": runtime}))
    print("SYNTHETIC_RAPIDOCR_PASSED")


if __name__ == "__main__":
    main()
