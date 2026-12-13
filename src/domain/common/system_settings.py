"""
관리 화면의 시스템 설정(문서 분석·사용량 기록·로그인 보안) 값과 허용 범위를 정하고 DB에서 읽는다.

API는 이 모델로 관리자의 입력을 검증해 저장하고, API·worker는 필요할 때마다 load_system_settings로
현재 값을 읽는다. 설정 행(system_settings, id=1)은 migration이 기본값으로 만든다.
행이 없으면(migration 전 등) 기본값을 쓴다.
"""

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from domain.models.system_setting import SYSTEM_SETTING_ID, SystemSetting

MEGABYTE = 1024 * 1024


@dataclass(frozen=True)
class SettingRange:
    """
    정수 설정 하나의 허용 범위와 기본값이다.
    DB CHECK 제약도 같은 범위다(migration 0001_initial·0002).
    """

    minimum: int
    maximum: int
    default: int


# 문서 하나의 분석 제한 시간(파서 자식 프로세스의 실제 경과 시간, 초). 넘으면 PARSE_TIMEOUT.
PARSE_TIMEOUT_SECONDS = SettingRange(60, 3600, 300)
# PDF 한 쪽마다 분석 제한 시간에 더하는 시간(초). 0이면 쪽수와 관계없이 위 제한 시간만 쓴다.
# 실제 제한 시간은 worker.parse_limits.parse_timeout_for_pages로 계산한다(최대 3600초).
PARSE_TIMEOUT_PER_PAGE_SECONDS = SettingRange(0, 600, 30)
# 올릴 수 있는 파일 크기(바이트). 프록시(nginx)가 11MB보다 큰 요청을 먼저 막으므로 최대 10MB.
MAX_UPLOAD_BYTES = SettingRange(1 * MEGABYTE, 10 * MEGABYTE, 5 * MEGABYTE)
# 분석할 수 있는 PDF 쪽수. 넘으면 PDF_PAGE_LIMIT. 쪽이 많을수록 분석 시간·결과 크기가 늘어난다.
PDF_MAX_PAGES = SettingRange(1, 300, 50)
# 분석할 수 있는 PPTX 슬라이드 수. 넘으면 PPTX_SLIDE_LIMIT.
PPTX_MAX_SLIDES = SettingRange(1, 1000, 300)
# Office 파일 하나에서 OCR로 읽을 그림 수. 넘는 그림은 읽지 않고 검토 사유로 남긴다.
# 0이면 그림을 읽지 않는다.
OFFICE_MAX_IMAGES = SettingRange(0, 512, 64)
# 사용량 기록 보관 일수. 0이면 지우지 않는다.
USAGE_RETENTION_DAYS = SettingRange(0, 3650, 0)
# 연속으로 틀리면 계정을 잠그는 로그인 실패 횟수.
LOGIN_MAX_FAILURES = SettingRange(3, 20, 5)
# 계정 잠금 시간(분).
LOGIN_LOCK_MINUTES = SettingRange(1, 1440, 15)
# 활동이 없으면 로그아웃하는 시간(시간).
SESSION_IDLE_HOURS = SettingRange(1, 24, 8)
# 활동과 관계없이 다시 로그인해야 하는 기간(일).
SESSION_MAX_DAYS = SettingRange(1, 30, 7)

# 일시 오류·worker 중단으로 끊긴 문서를 자동으로 다시 처리할지의 기본값(끔).
DEFAULT_DOCUMENT_AUTO_RETRY = False
# 자동 재시도를 켰을 때 한 문서를 처리하는 최대 시도 수(첫 시도 포함).
DOCUMENT_MAX_ATTEMPTS = 3


class DocumentSettings(BaseModel):
    """
    문서 분석 설정이다. worker는 문서를 가져갈 때 한 번 읽어 그 문서 처리 동안 쓴다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    parse_timeout_seconds: int = Field(
        ge=PARSE_TIMEOUT_SECONDS.minimum, le=PARSE_TIMEOUT_SECONDS.maximum, strict=True
    )
    parse_timeout_per_page_seconds: int = Field(
        ge=PARSE_TIMEOUT_PER_PAGE_SECONDS.minimum,
        le=PARSE_TIMEOUT_PER_PAGE_SECONDS.maximum,
        strict=True,
    )
    auto_retry: bool = Field(strict=True)
    max_upload_bytes: int = Field(
        ge=MAX_UPLOAD_BYTES.minimum, le=MAX_UPLOAD_BYTES.maximum, strict=True
    )
    pdf_max_pages: int = Field(ge=PDF_MAX_PAGES.minimum, le=PDF_MAX_PAGES.maximum, strict=True)
    pptx_max_slides: int = Field(
        ge=PPTX_MAX_SLIDES.minimum, le=PPTX_MAX_SLIDES.maximum, strict=True
    )
    office_max_images: int = Field(
        ge=OFFICE_MAX_IMAGES.minimum, le=OFFICE_MAX_IMAGES.maximum, strict=True
    )


class UsageSettings(BaseModel):
    """
    사용량 기록 설정이다. worker가 1시간마다 읽어 지난 기록을 지운다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    retention_days: int = Field(
        ge=USAGE_RETENTION_DAYS.minimum, le=USAGE_RETENTION_DAYS.maximum, strict=True
    )


class SecuritySettings(BaseModel):
    """
    로그인 잠금·세션 유지 설정이다. API가 로그인과 세션 확인 때마다 읽는다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    login_max_failures: int = Field(
        ge=LOGIN_MAX_FAILURES.minimum, le=LOGIN_MAX_FAILURES.maximum, strict=True
    )
    login_lock_minutes: int = Field(
        ge=LOGIN_LOCK_MINUTES.minimum, le=LOGIN_LOCK_MINUTES.maximum, strict=True
    )
    session_idle_hours: int = Field(
        ge=SESSION_IDLE_HOURS.minimum, le=SESSION_IDLE_HOURS.maximum, strict=True
    )
    session_max_days: int = Field(
        ge=SESSION_MAX_DAYS.minimum, le=SESSION_MAX_DAYS.maximum, strict=True
    )


class SystemSettingsValues(BaseModel):
    """
    세 구역(문서 분석·사용량 기록·로그인 보안)의 현재 값이다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    documents: DocumentSettings
    usage: UsageSettings
    security: SecuritySettings


# 설정 행이 없거나 관리자가 "기본값으로"를 고를 때 쓰는 값.
DEFAULT_SYSTEM_SETTINGS = SystemSettingsValues(
    documents=DocumentSettings(
        parse_timeout_seconds=PARSE_TIMEOUT_SECONDS.default,
        parse_timeout_per_page_seconds=PARSE_TIMEOUT_PER_PAGE_SECONDS.default,
        auto_retry=DEFAULT_DOCUMENT_AUTO_RETRY,
        max_upload_bytes=MAX_UPLOAD_BYTES.default,
        pdf_max_pages=PDF_MAX_PAGES.default,
        pptx_max_slides=PPTX_MAX_SLIDES.default,
        office_max_images=OFFICE_MAX_IMAGES.default,
    ),
    usage=UsageSettings(retention_days=USAGE_RETENTION_DAYS.default),
    security=SecuritySettings(
        login_max_failures=LOGIN_MAX_FAILURES.default,
        login_lock_minutes=LOGIN_LOCK_MINUTES.default,
        session_idle_hours=SESSION_IDLE_HOURS.default,
        session_max_days=SESSION_MAX_DAYS.default,
    ),
)


# 각 구역 필드와 system_settings 열 이름의 대응.
DOCUMENT_COLUMNS = {
    "parse_timeout_seconds": "document_parse_timeout_seconds",
    "parse_timeout_per_page_seconds": "document_parse_timeout_per_page_seconds",
    "auto_retry": "document_auto_retry",
    "max_upload_bytes": "document_max_upload_bytes",
    "pdf_max_pages": "document_pdf_max_pages",
    "pptx_max_slides": "document_pptx_max_slides",
    "office_max_images": "document_office_max_images",
}
USAGE_COLUMNS = {"retention_days": "usage_retention_days"}
SECURITY_COLUMNS = {
    "login_max_failures": "login_max_failures",
    "login_lock_minutes": "login_lock_minutes",
    "session_idle_hours": "session_idle_hours",
    "session_max_days": "session_max_days",
}


async def load_system_settings(
    database: AsyncConnection | AsyncSession,
) -> tuple[SystemSettingsValues, datetime | None]:
    """
    system_settings 행을 읽어 세 구역의 값을 만든다.

    :param database: 비동기 DB 연결 또는 세션(읽기만 한다).
    :return: (현재 값, 마지막 변경 시각). 행이 없으면 기본값과 None. 바꾼 적이 없으면 시각은 None.
    """

    result = await database.execute(
        select(SystemSetting.__table__).where(SystemSetting.id == SYSTEM_SETTING_ID)
    )
    row = result.mappings().one_or_none()

    if row is None:
        return DEFAULT_SYSTEM_SETTINGS, None

    values = SystemSettingsValues(
        documents=DocumentSettings.model_validate(
            {field: row[column] for field, column in DOCUMENT_COLUMNS.items()}
        ),
        usage=UsageSettings.model_validate(
            {field: row[column] for field, column in USAGE_COLUMNS.items()}
        ),
        security=SecuritySettings.model_validate(
            {field: row[column] for field, column in SECURITY_COLUMNS.items()}
        ),
    )

    return values, row["updated_at"]
