"""
RapidOCR3.10.0의 한국어 ONNX 모델을 명시적으로 준비하고 고정 체크섬과 라이선스를 저장한다.

모델을 바꾸면 폴더 이름도 바꾼다. 이전 버전으로 되돌릴 때 그 버전의 모델이 그대로 있어야 하기 때문이다.
추론·API 시작 중에는 다운로드하지 않는다.
"""

import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

from domain.common.ocr import MODEL_RELEASE, MODEL_SHA256

LICENSE_SHA256 = "3e0af25fdd06aa9586ae97adb00ea927ebe5a3805ac77d2d3a81ce5f55693333"
ROOT = Path(__file__).resolve().parents[1] / ".runtime/ocr-models-v6"


def fetch_checked(url: str, target: Path, expected: str) -> None:
    """
    기존 파일 또는 다운로드 파일의 크기·SHA256을 검증한 뒤 신규 파일만 저장한다.

    :param url: 고정 release의 공개 파일 URL.
    :param target: 새로 저장하거나 기존 일치를 확인할 경로.
    :param expected: 공식 모델 목록의 SHA256.
    :return: 없음.
    :raises ValueError: 크기·체크섬이 다르면 기존 파일을 보존하고 실패한다.
    """

    if target.exists():
        content = target.read_bytes()
    else:
        with urlopen(url, timeout=120) as response:
            content = response.read(128 * 1024 * 1024 + 1)

    if len(content) > 128 * 1024 * 1024 or hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("RAPIDOCR_MODEL_CHECKSUM_MISMATCH")

    if not target.exists():
        target.write_bytes(content)


def main() -> None:
    """
    고정 release의 감지/한국어 인식 모델을 준비하고 기존 manifest 일치를 확인한다.

    :return: 없음.
    :raises ValueError: 기존 모델·manifest·라이선스가 다른 경우.
    """

    root = ROOT
    root.mkdir(parents=True, exist_ok=True)
    fetch_checked(
        f"https://raw.githubusercontent.com/RapidAI/RapidOCR/{MODEL_RELEASE}/LICENSE",
        root / "LICENSE",
        LICENSE_SHA256,
    )
    definitions = {
        "detection": ("PP-OCRv6/det/PP-OCRv6_det_small.onnx", MODEL_SHA256["detection"]),
        "recognition": ("PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile.onnx", MODEL_SHA256["recognition"]),
    }
    manifest = {}

    for name, (filename, checksum) in definitions.items():
        directory = root / name
        directory.mkdir(exist_ok=True)
        url = f"https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/{MODEL_RELEASE}/onnx/{filename}"
        fetch_checked(url, directory / "model.onnx", checksum)
        manifest[name] = {
            "repository": "RapidAI/RapidOCR",
            "revision": MODEL_RELEASE,
            "url": url,
            "sha256": {"model.onnx": checksum},
            "language": "korean" if name == "recognition" else "multi",
        }

    target = root / "manifest.json"
    if target.exists() and json.loads(target.read_text()) != manifest:
        raise ValueError("EXISTING_OCR_MANIFEST_PRESERVED")

    target.write_text(json.dumps(manifest, indent=2))
    print(
        "RapidOCR Korean ONNX models prepared; pinned checksums verified; existing files preserved."
    )


if __name__ == "__main__":
    main()
