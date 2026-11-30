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
from worker.parse_limits import DEFAULT_PARSE_LIMITS, parse_limits_of


def test_defaults_match_previous_fixed_values() -> None:
    """
    기본값이 이전 고정값(5분·자동 재시도 안 함·5MB·PDF 50쪽·PPTX 300장·그림 64개·보관 무기한·
    5번/15분 잠금·8시간/7일 세션)과 같은지 확인한다.

    :return: 없음.
    """

    documents = DEFAULT_SYSTEM_SETTINGS.documents
    assert documents.model_dump() == {
        "parse_timeout_seconds": 300,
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
