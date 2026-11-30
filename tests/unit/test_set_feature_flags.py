"""
docker/set-feature-flags.py가 허용 목록의 기능 스위치만 받고, 마지막 줄의 값만 바꾸며,
다른 줄은 그대로 두는지 검사한다. 실제 env 파일은 읽거나 쓰지 않는다.
"""

import runpy
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_tool() -> dict[str, Any]:
    """
    도구 스크립트를 모듈처럼 읽는다(main은 실행하지 않는다).

    :return: 스크립트의 전역 이름 사전.
    """

    return runpy.run_path(str(ROOT / "docker/set-feature-flags.py"))


def test_only_allowed_flags_and_values_are_accepted() -> None:
    """
    허용 목록 밖의 키·값과 형식이 틀린 인자를 거부하는지 확인한다.

    :return: 없음.
    """

    tool = load_tool()

    assert tool["parse_assignments"](["OCR_ENABLED=true", "PDF_PARSER=docling"]) == {
        "OCR_ENABLED": "true",
        "PDF_PARSER": "docling",
    }
    rejected = ("DB_PASSWORD=secret", "OCR_ENABLED=yes", "PDF_PARSER=other", "SEARCH_ENABLED")

    for argument in rejected:
        with pytest.raises(ValueError, match="INVALID_FEATURE_FLAG"):
            tool["parse_assignments"]([argument])


def test_last_assignment_is_updated_and_missing_flags_are_appended() -> None:
    """
    같은 키가 여러 줄이면 마지막 줄만 바꾸고, 없는 키는 끝에 더하며,
    같은 값은 바뀐 것으로 세지 않는지 확인한다.

    :return: 없음.
    """

    tool = load_tool()
    lines = [
        "# 주석",
        "OCR_ENABLED=false",
        "DB_PASSWORD=keep",
        "OCR_ENABLED=false",
        "PDF_PARSER=docling",
    ]

    updated, changed = tool["apply_assignments"](
        lines, {"OCR_ENABLED": "true", "PDF_PARSER": "docling", "SEARCH_ENABLED": "true"}
    )

    assert updated == [
        "# 주석",
        "OCR_ENABLED=false",
        "DB_PASSWORD=keep",
        "OCR_ENABLED=true",
        "PDF_PARSER=docling",
        "SEARCH_ENABLED=true",
    ]
    assert changed == ["OCR_ENABLED", "SEARCH_ENABLED"]
