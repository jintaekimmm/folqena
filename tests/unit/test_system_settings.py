"""
관리 화면의 시스템 설정 모델(문서 분석·사용량 기록·로그인 보안)의 기본값·필수 항목·범위·형식 검증과
worker가 쓰는 lease·파서 상한 계산을 검사한다.
"""

import pytest
from pydantic import ValidationError

from domain.common.system_settings import (
    DEFAULT_SYSTEM_SETTINGS,
    MEGABYTE,
    DocumentSettings,
    SecuritySettings,
    UsageSettings,
)
from worker.documents import DOCUMENT_LEASE_MARGIN_SECONDS, document_lease_seconds
from worker.parse_limits import DEFAULT_PARSE_LIMITS, parse_limits_of, parse_timeout_for_pages


def test_defaults_match_previous_fixed_values() -> None:
    """
    기본값이 이전 고정값(5분·자동 재시도 안 함·5MB·PDF 50쪽·PPTX 300장·그림 64개·보관 무기한·
    5번/15분 잠금·8시간/7일 세션)과 같고, 새 PDF 쪽당 추가 시간 기본값이 30초인지 확인한다.

    :return: 없음.
    """

    documents = DEFAULT_SYSTEM_SETTINGS.documents
    assert documents.model_dump() == {
        "parse_timeout_seconds": 300,
        "parse_timeout_per_page_seconds": 30,
        "auto_retry": False,
        "max_upload_bytes": 5 * MEGABYTE,
        "pdf_max_pages": 50,
        "pptx_max_slides": 300,
        "office_max_images": 64,
    }
    assert DEFAULT_SYSTEM_SETTINGS.usage.retention_days == 0
    assert DEFAULT_SYSTEM_SETTINGS.security.model_dump() == {
        "login_max_failures": 5,
        "login_lock_minutes": 15,
        "session_idle_hours": 8,
        "session_max_days": 7,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"pdf_max_pages": 0},
        {"pdf_max_pages": 301},
        {"max_upload_bytes": 11 * MEGABYTE},
        {"office_max_images": -1},
        {"parse_timeout_seconds": "300"},
        {"parse_timeout_per_page_seconds": -1},
        {"parse_timeout_per_page_seconds": 601},
        {"parse_timeout_per_page_seconds": 30.0},
        {"auto_retry": "false"},
        {"unknown": 1},
    ],
)
def test_document_settings_reject_out_of_range_wrong_type_and_extra(
    change: dict[str, object],
) -> None:
    """
    범위 밖·문자열·정의하지 않은 항목을 거부하는지 확인한다.

    :param change: 기본값에서 바꿔 볼 항목.
    :return: 없음.
    """

    with pytest.raises(ValidationError):
        DocumentSettings.model_validate(
            {**DEFAULT_SYSTEM_SETTINGS.documents.model_dump(), **change}
        )


def test_every_field_is_required() -> None:
    """
    PUT 요청이 항목을 빠뜨리면 기본값으로 채우지 않고 거부하는지 확인한다.

    :return: 없음.
    """

    for model, values in (
        (DocumentSettings, DEFAULT_SYSTEM_SETTINGS.documents.model_dump()),
        (UsageSettings, DEFAULT_SYSTEM_SETTINGS.usage.model_dump()),
        (SecuritySettings, DEFAULT_SYSTEM_SETTINGS.security.model_dump()),
    ):
        for field in values:
            partial = {name: value for name, value in values.items() if name != field}
            with pytest.raises(ValidationError):
                model.model_validate(partial)


def test_worker_lease_and_parser_limits_follow_document_settings() -> None:
    """
    lease가 분석 제한 시간 + 여유이고, 파서 자식 상한이 문서 분석 설정에서 오는지 확인한다.

    :return: 없음.
    """

    documents = DEFAULT_SYSTEM_SETTINGS.documents.model_copy(
        update={"parse_timeout_seconds": 1200, "pdf_max_pages": 120, "office_max_images": 0}
    )

    assert document_lease_seconds(documents) == 1200 + DOCUMENT_LEASE_MARGIN_SECONDS
    limits = parse_limits_of(documents)
    assert (limits.parse_timeout_seconds, limits.pdf_max_pages, limits.office_max_images) == (
        1200,
        120,
        0,
    )
    assert DEFAULT_PARSE_LIMITS.pdf_max_pages == 50


@pytest.mark.parametrize(
    ("base", "per_page", "pages", "expected"),
    [
        (300, 30, 12, 660),
        (300, 0, 12, 300),
        (300, 30, 1, 330),
        (3000, 600, 50, 3600),
    ],
)
def test_parse_timeout_grows_with_pdf_pages_up_to_maximum(
    base: int, per_page: int, pages: int, expected: int
) -> None:
    """
    실제 분석 제한 시간이 기본 시간 + 쪽당 시간 × 쪽수이고, 0이면 그대로, 최대 3600초인지 확인한다.

    :param base: 분석 제한 시간(초).
    :param per_page: 쪽당 추가 시간(초).
    :param pages: PDF 쪽수.
    :param expected: 기대하는 실제 제한 시간(초).
    :return: 없음.
    """

    documents = DEFAULT_SYSTEM_SETTINGS.documents.model_copy(
        update={"parse_timeout_seconds": base, "parse_timeout_per_page_seconds": per_page}
    )

    assert parse_timeout_for_pages(parse_limits_of(documents), pages) == expected
