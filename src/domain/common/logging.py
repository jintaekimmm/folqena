"""
worker와 준비 명령의 허용된 이벤트·식별자·처리 수·소요 시간을 JSON 한 줄로 표준 출력에 기록한다.

입력 본문·파일명·URL 쿼리는 기록하지 않는다.
오류 원인을 찾을 수 있도록 예외는 종류(클래스 이름)와 위치(모듈:함수:줄)를 항상 기록한다.
예외 메시지는 입력값(DB 파라미터·검증 입력 등)이 섞일 수 있어
환경변수 LOG_EXCEPTION_MESSAGES=true일 때만 한 줄·최대 500자로 기록한다.
"""

import json
import logging
import math
import os
import re
import sys
import traceback
from datetime import UTC, datetime
from uuid import UUID

LogValue = str | int | float | bool | UUID | None
LOG_FIELDS = {
    "request_id",
    "document_id",
    "job_id",
    "worker_id",
    "attempt",
    "stage",
    "status",
    "error_code",
    "elapsed_ms",
    "bytes",
    "page_no",
    "total_pages",
    "completed",
    "total",
    "lines",
    "characters",
    "method",
    "route",
    "http_status",
    "environment",
    "ocr_device",
    "documents_enabled",
    "retry_seconds",
    "needs_review",
    "search_indexing_enabled",
    "generation",
    "chunks",
    "search_data_removed",
    "prompt_tokens",
    "completion_tokens",
    "project_id",
    "objects",
    "documents",
    "retention_days",
    "exception_type",
    "exception_location",
    "traceback",
    "exception_message",
    "cause_type",
    "exit_code",
    "signal",
    "cpu_seconds",
    "oom_kills",
    "timeout_seconds",
    "auto_retry",
}
# 호출 경로에 남길 최대 프레임 수(가장 안쪽부터). 로그 한 줄이 너무 길어지지 않게 한다.
TRACEBACK_FRAMES = 12
EXCEPTION_MESSAGE_CHARS = 500


class EventFormatter(logging.Formatter):
    """
    고정 이벤트와 허용된 처리 필드만 출력한다.

    레코드에 예외가 붙어 있으면 종류·위치·호출 경로를 더한다.
    """

    def format(self, record: logging.LogRecord) -> str:
        """
        로그 한 건을 UTC 시각과 컴포넌트가 포함된 JSON 한 줄로 직렬화한다.

        :param record: 애플리케이션 이벤트 레코드.
        :return: 문서 본문과 예외 원문이 없는 JSON.
        """

        event = record.getMessage()
        if re.fullmatch(r"[A-Z_]{1,64}", event) is None:
            event = "UNSTRUCTURED_LOG"

        payload: dict[str, LogValue] = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "component": record.name,
            "event": event,
        }
        fields = record.__dict__.get("progress_fields", {})
        if record.exc_info and record.exc_info[1] is not None and isinstance(fields, dict):
            fields = {**exception_fields(record.exc_info[1]), **fields}

        if isinstance(fields, dict):
            for name, value in fields.items():
                if name not in LOG_FIELDS or value is None:
                    continue

                if isinstance(value, UUID):
                    payload[name] = str(value)
                elif isinstance(value, (str, int, float, bool)):
                    if isinstance(value, float) and not math.isfinite(value):
                        continue

                    payload[name] = value

        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> None:
    """
    folqena 로거에 JSON 표준 출력 핸들러를 설치하고 중복 설치를 피한다.

    다른 라이브러리의 로깅 설정은 변경하지 않는다.

    :return: 없음.
    """

    logger = logging.getLogger("folqena")
    if not any(isinstance(handler.formatter, EventFormatter) for handler in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(EventFormatter())
        logger.addHandler(handler)

    logger.setLevel(logging.INFO)
    logger.propagate = False


def frame_path(frames: traceback.StackSummary) -> str:
    """
    호출 프레임을 "모듈:함수:줄" 형식으로 바깥→안쪽 순서로 이어 붙인다.

    안쪽 프레임 최대 TRACEBACK_FRAMES개만 남긴다.
    파일 경로는 site-packages·/app/src 같은 앞부분을 떼고 패키지 경로만 남긴다.
    지역 변수·코드 줄은 넣지 않는다.

    :param frames: traceback 모듈이 만든 프레임 목록.
    :return: 호출 경로 문자열. 프레임이 없으면 빈 문자열.
    """

    parts = []
    for frame in list(frames)[-TRACEBACK_FRAMES:]:
        path = frame.filename.replace("\\", "/")
        for marker in ("/site-packages/", "/src/", "/lib/python"):
            if marker in path:
                path = path.split(marker, 1)[1]
                break
        module = path.removesuffix(".py").replace("/", ".")
        parts.append(f"{module}:{frame.name}:{frame.lineno}")

    return " > ".join(parts)


def exception_fields(error: BaseException) -> dict[str, LogValue]:
    """
    예외에서 원인 추적용 로그 필드(종류·위치·호출 경로·원인 예외 종류)를 만든다.

    다른 예외를 감싼 경우(raise ... from error) 호출 경로와 위치는 원인 예외의 것을 쓴다.
    exception_location은 호출 경로에서 Folqena 코드(api·worker·domain)의 가장 안쪽 프레임이고,
    없으면 가장 안쪽 프레임이다. 메시지는 LOG_EXCEPTION_MESSAGES=true일 때만 넣는다.

    :param error: 기록할 예외.
    :return: LOG_FIELDS에 속한 이름의 필드 사전.
    """

    cause = error.__cause__ or error.__context__
    origin = cause if cause is not None and cause.__traceback__ is not None else error
    frames = traceback.extract_tb(origin.__traceback__)
    path = frame_path(frames)
    steps = path.split(" > ") if path else []
    own = [step for step in steps if step.startswith(("api.", "worker.", "domain."))]
    fields: dict[str, LogValue] = {
        "exception_type": f"{type(error).__module__}.{type(error).__qualname__}",
        "exception_location": (own or steps or [""])[-1] or None,
        "traceback": path or None,
        "cause_type": f"{type(cause).__module__}.{type(cause).__qualname__}" if cause else None,
    }

    if os.environ.get("LOG_EXCEPTION_MESSAGES") == "true":
        message = " ".join(str(error).split())
        fields["exception_message"] = message[:EXCEPTION_MESSAGE_CHARS] or None

    return fields


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    error: BaseException | None = None,
    **fields: LogValue,
) -> None:
    """
    고정 이벤트명과 처리 메타데이터를 애플리케이션 로거에 전달한다.

    :param logger: 컴포넌트를 구분할 로거.
    :param event: 대문자와 밑줄로 구성한 고정 이벤트명.
    :param level: 표준 logging 레벨.
    :param error: 함께 기록할 예외. 주면 exception_fields의 필드를 더한다.
    :param fields: 허용 목록에 속하는 식별자·상태·수치. 원문을 전달하지 않는다.
    :return: 없음.
    """

    if error is not None:
        fields = {**exception_fields(error), **fields}

    logger.log(level, event, extra={"progress_fields": fields})
