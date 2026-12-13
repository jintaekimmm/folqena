"""
worker가 파서 자식 프로세스에 넘기는 분석 범위 상한(PDF 쪽수·PPTX 슬라이드 수·Office 그림 OCR 수)과
분석 제한 시간·PDF 쪽당 추가 시간이다. PDF의 실제 제한 시간(parse_timeout_for_pages)은 worker 부모의
시간 제한과 구조 분석(Docling)의 문서 시간 제한에 같이 쓴다.

worker는 관리 화면의 문서 분석 설정에서 값을 꺼내 임시 폴더의 limits.json으로 쓰고, 파서 자식은
명령 인자로 받은 그 파일을 이 모델로 검증해 쓴다. 범위는 domain.common.system_settings와 같다.
"""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from domain.common.system_settings import (
    DEFAULT_SYSTEM_SETTINGS,
    OFFICE_MAX_IMAGES,
    PARSE_TIMEOUT_PER_PAGE_SECONDS,
    PARSE_TIMEOUT_SECONDS,
    PDF_MAX_PAGES,
    PPTX_MAX_SLIDES,
    DocumentSettings,
)

# 파서 자식의 모델 추론 스레드 수. OMP_NUM_THREADS와 Docling num_threads에 같이 쓴다.
# Docling은 레이아웃·표 모델을 작업 스레드에서 돌리는데, 그 스레드의 torch는
# OMP_NUM_THREADS를 따른다(1이면 CPU 하나만 쓴다).
# worker 컨테이너의 기본 CPU 한도(WORKER_CPUS 2.0)와 같다.
# OCR(ONNX Runtime)은 domain.common.ocr에서 따로 2를 쓴다.
PARSER_CPU_THREADS = 2


class ParseLimits(BaseModel):
    """
    파서 자식이 지킬 분석 범위 상한이다. 넘으면 PDF_PAGE_LIMIT·PPTX_SLIDE_LIMIT으로 실패하거나,
    그림은 상한까지만 읽고 나머지를 검토 사유로 남긴다.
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
    pdf_max_pages: int = Field(ge=PDF_MAX_PAGES.minimum, le=PDF_MAX_PAGES.maximum, strict=True)
    pptx_max_slides: int = Field(
        ge=PPTX_MAX_SLIDES.minimum, le=PPTX_MAX_SLIDES.maximum, strict=True
    )
    office_max_images: int = Field(
        ge=OFFICE_MAX_IMAGES.minimum, le=OFFICE_MAX_IMAGES.maximum, strict=True
    )


def parse_limits_of(documents: DocumentSettings) -> ParseLimits:
    """
    문서 분석 설정에서 파서 자식에 넘길 상한만 꺼낸다.

    :param documents: 문서를 가져갈 때 읽은 문서 분석 설정.
    :return: 파서 자식용 상한.
    """

    return ParseLimits(
        parse_timeout_seconds=documents.parse_timeout_seconds,
        parse_timeout_per_page_seconds=documents.parse_timeout_per_page_seconds,
        pdf_max_pages=documents.pdf_max_pages,
        pptx_max_slides=documents.pptx_max_slides,
        office_max_images=documents.office_max_images,
    )


def read_parse_limits(path: Path) -> ParseLimits:
    """
    worker가 쓴 limits.json을 읽어 검증한다.

    :param path: 임시 폴더의 limits.json.
    :return: 검증한 상한.
    :raises pydantic.ValidationError: 형식·범위가 맞지 않는 경우.
    """

    return ParseLimits.model_validate_json(path.read_bytes())


def parse_timeout_for_pages(limits: ParseLimits, pages: int) -> int:
    """
    PDF 쪽수를 반영한 실제 분석 제한 시간(초)을 계산한다.

    분석 제한 시간 + 쪽당 추가 시간 × 쪽수이고, 분석 제한 시간 설정의 최댓값(3600초)을 넘지 않는다.
    쪽당 추가 시간이 0이면 쪽수와 관계없이 분석 제한 시간 그대로다.

    :param limits: 문서를 가져갈 때 읽은 분석 범위 상한.
    :param pages: 파서 자식이 센 PDF 쪽수(1 이상, PDF 최대 쪽수 이하).
    :return: 실제 분석 제한 시간(초).
    """

    extended = limits.parse_timeout_seconds + limits.parse_timeout_per_page_seconds * pages

    return min(extended, PARSE_TIMEOUT_SECONDS.maximum)


# 기본 문서 분석 설정의 상한. 직접 호출하는 검사·도구가 상한을 따로 주지 않을 때 쓴다.
DEFAULT_PARSE_LIMITS = parse_limits_of(DEFAULT_SYSTEM_SETTINGS.documents)
