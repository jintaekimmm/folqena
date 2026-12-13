"""
파서 자식이 페이지·타일 처리 수만 부모 worker에 전달하도록 JSON 진행 계약을 제한한다.
"""

import sys
import threading
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PREFIX = b"FOLQENA_PROGRESS "

# Docling은 OCR·레이아웃·표 단계를 서로 다른 스레드에서 돌려 두 단계가 동시에 진행 줄을 쓸 수 있다.
# print는 본문과 줄바꿈을 따로 써서 두 줄이 한 줄로 섞일 수 있고, 부모는 섞인 줄을
# PARSE_PROGRESS_INVALID로 실패 처리한다. 그래서 한 줄 전체를 이 잠금 안에서 한 번에 쓴다.
PROGRESS_LOCK = threading.Lock()


class ParserProgress(BaseModel):
    """
    자식 출력에서 허용하는 이벤트와 수치만 검증하며 문서 본문·파일명은 받지 않는다.
    """

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    event: Literal[
        "PARSER_STARTED",
        "PDF_PAGES_COUNTED",
        "STRUCTURE_STARTED",
        "TABLE_STARTED",
        "TABLE_PROGRESS",
        "TABLE_FINISHED",
        "PARSER_FINISHED",
        "PARSER_FAILED",
        "PAGE_STARTED",
        "PAGE_FINISHED",
        "OCR_TILE_STARTED",
        "OCR_TILE_FINISHED",
        "WORD_SPACING_STARTED",
        "WORD_SPACING_FINISHED",
    ]
    page_no: int | None = Field(default=None, ge=1, le=100000)
    total_pages: int | None = Field(default=None, ge=0, le=100000)
    completed: int | None = Field(default=None, ge=0, le=100000)
    total: int | None = Field(default=None, ge=1, le=100000)
    lines: int | None = Field(default=None, ge=0, le=1000000)
    characters: int | None = Field(default=None, ge=0, le=8 * 1024**2)
    elapsed_ms: float | None = Field(default=None, ge=0)
    error_code: str | None = Field(default=None, pattern=r"^[A-Z_]{1,64}$")
    # 실패 원인 추적용(PARSER_FAILED): 예외 종류와 "모듈:함수:줄" 호출 경로.
    # 본문·지역 변수는 넣지 않는다.
    exception_type: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.]{1,200}$")
    exception_location: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:<> -]{1,300}$")
    traceback: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:<> -]{1,3000}$")
    cause_type: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.]{1,200}$")
    # LOG_EXCEPTION_MESSAGES=true일 때만 자식이 채운다(한 줄, 최대 500자).
    exception_message: str | None = Field(default=None, max_length=500)


def report_progress(event: ParserProgress) -> None:
    """
    검증한 진행 정보 한 줄을 stdout으로 내보내며 부모가 접두사와 스키마를 다시 검사한다.

    여러 스레드가 동시에 불러도 줄이 섞이지 않도록 줄바꿈까지 포함한 한 줄을
    PROGRESS_LOCK 안에서 write 한 번으로 쓰고 flush한다.

    :param event: 본문 없는 페이지·타일·파서 진행 정보.
    :return: 없음.
    """

    line = PREFIX.decode() + event.model_dump_json(exclude_none=True) + "\n"

    with PROGRESS_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()
