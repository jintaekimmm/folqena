"""
분석 자식 프로세스의 자원 상한이 OCR 장치에 따라 맞게 걸리는지 확인한다.
"""

import resource

import pytest

from worker import parse_document


@pytest.mark.parametrize(
    ("device", "parser", "expected_gib"),
    [("cpu", "pdfium", 4), ("cpu", "docling", 8), ("cuda", "pdfium", None)],
)
def test_address_space_limit_follows_ocr_device(
    monkeypatch: pytest.MonkeyPatch, device: str, parser: str, expected_gib: int | None
) -> None:
    """
    CPU에서는 주소 공간 상한을 걸고 CUDA에서는 걸지 않는다.

    :param monkeypatch: 환경 변수와 setrlimit을 바꾸는 pytest 도구.
    :param device: OCR 실행 장치.
    :param parser: PDF 분석기.
    :param expected_gib: 기대하는 주소 공간 상한(GiB). 걸지 않으면 None.
    :return: 없음.
    """

    limits: dict[int, tuple[int, int]] = {}
    monkeypatch.setenv("OCR_DEVICE", device)
    monkeypatch.setenv("PDF_PARSER", parser)
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr(resource, "setrlimit", lambda kind, value: limits.__setitem__(kind, value))

    parse_document.set_resource_limits()

    expected = None if expected_gib is None else (expected_gib * 1024**3,) * 2
    assert limits.get(resource.RLIMIT_AS) == expected
    assert resource.RLIMIT_FSIZE in limits
    assert resource.RLIMIT_NOFILE in limits
