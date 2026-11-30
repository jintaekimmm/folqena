"""
실패 원인 진단 로그를 검사한다.

- 예외 종류·위치·호출 경로가 남고, 메시지는 LOG_EXCEPTION_MESSAGES=true일 때만 남는지
- 감싼 예외(raise ... from error)는 원인 예외의 위치를 쓰는지
- 파서 자식의 종료 방식(신호·메모리 한도·오류 파일)별 오류 코드와 faulthandler 위치 읽기
- 파서 자식이 알린 실패 진단이 진행 스키마를 통과하는지
"""

import json
import logging
from io import StringIO
from pathlib import Path

import pytest

from domain.common.logging import EventFormatter, exception_fields, log_event
from worker import documents
from worker.documents import fault_frames, parser_exit_code, signal_name
from worker.parse_document import report_failure
from worker.progress import PREFIX, ParserProgress


def raise_inner() -> None:
    """
    본문처럼 보이는 글자를 메시지에 담은 KeyError를 일으킨다.

    :return: 없음.
    :raises KeyError: 항상.
    """

    raise KeyError("secret-document-text")


def raise_wrapped() -> None:
    """
    안쪽 KeyError를 고정 코드 ValueError로 감싸 다시 일으킨다.

    :return: 없음.
    :raises ValueError: 항상(원인은 KeyError).
    """

    try:
        raise_inner()
    except KeyError as error:
        raise ValueError("OCR_INFERENCE_FAILED") from error


def caught(function: object) -> BaseException:
    """
    함수를 실행해 일으킨 예외를 돌려준다.

    :param function: 인자 없이 예외를 일으키는 함수.
    :return: 잡은 예외.
    """

    try:
        function()  # type: ignore[operator]
    except Exception as error:
        return error

    raise AssertionError("no exception")


def test_exception_fields_keep_type_and_location_but_not_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    기본으로는 종류·위치·호출 경로만 남기고 메시지는 빼며,
    설정하면 메시지를 한 줄로 남기는지 확인한다.

    :param monkeypatch: LOG_EXCEPTION_MESSAGES를 바꿀 pytest fixture.
    :return: 없음.
    """

    monkeypatch.delenv("LOG_EXCEPTION_MESSAGES", raising=False)
    fields = exception_fields(caught(raise_inner))

    assert fields["exception_type"] == "builtins.KeyError"
    assert ":raise_inner:" in str(fields["exception_location"])
    assert "raise_inner" in str(fields["traceback"])
    assert "exception_message" not in fields
    assert "secret-document-text" not in json.dumps(fields)

    monkeypatch.setenv("LOG_EXCEPTION_MESSAGES", "true")
    assert "secret-document-text" in str(exception_fields(caught(raise_inner))["exception_message"])


def test_wrapped_exception_reports_cause_location() -> None:
    """
    고정 코드로 감싼 예외는 원인 예외의 종류와 위치(안쪽 함수)를 남기는지 확인한다.

    :return: 없음.
    """

    fields = exception_fields(caught(raise_wrapped))

    assert fields["exception_type"] == "builtins.ValueError"
    assert fields["cause_type"] == "builtins.KeyError"
    assert ":raise_inner:" in str(fields["exception_location"])


def test_log_event_and_formatter_add_exception_fields() -> None:
    """
    log_event(error=...)와 logger의 exc_info 모두 예외 필드를 JSON 로그에 넣는지 확인한다.

    :return: 없음.
    """

    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(EventFormatter())
    logger = logging.getLogger("folqena.test.diagnostics")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    try:
        log_event(logger, "STEP_FAILED", level=logging.ERROR, error=caught(raise_inner))
        try:
            raise_inner()
        except KeyError:
            logger.exception("UNEXPECTED_FAILURE")
    finally:
        logger.removeHandler(handler)

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [record["event"] for record in records] == ["STEP_FAILED", "UNEXPECTED_FAILURE"]
    for record in records:
        assert record["exception_type"] == "builtins.KeyError"
        assert "raise_inner" in record["traceback"]
        assert "secret-document-text" not in json.dumps(record)


def test_parser_exit_codes_explain_how_the_child_ended() -> None:
    """
    자식이 알린 코드 > 메모리 한도 > SIGKILL > 네이티브 비정상 종료 > 그 밖 순서로
    코드를 고르는지 확인한다.

    :return: 없음.
    """

    assert parser_exit_code(1, "PPTX_SLIDE_LIMIT", None) == "PPTX_SLIDE_LIMIT"
    assert parser_exit_code(-9, None, 1) == "PARSE_MEMORY_LIMIT"
    assert parser_exit_code(-9, None, 0) == "PARSE_KILLED"
    assert parser_exit_code(-9, None, None) == "PARSE_KILLED"
    assert parser_exit_code(-11, None, None) == "PARSE_CRASHED"
    assert parser_exit_code(1, None, None) == "DOCUMENT_PARSE_FAILED"
    assert signal_name(-9) == "SIGKILL"
    assert signal_name(1) is None


def test_fault_frames_and_oom_counter_are_read_from_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    faulthandler 출력의 프레임을 바깥→안쪽 "모듈:함수:줄"로 읽고,
    cgroup oom_kill 수를 읽는지 확인한다.

    :param tmp_path: 합성 파일을 둘 임시 폴더.
    :param monkeypatch: cgroup 파일 경로를 바꿀 pytest fixture.
    :return: 없음.
    """

    fault = tmp_path / "result.fault"
    fault.write_text(
        "Fatal Python error: Segmentation fault\n\n"
        "Current thread 0x0001 (most recent call first):\n"
        '  File "/app/.venv/lib/python3.13/site-packages/onnxruntime/session.py", line 220 in run\n'
        '  File "/app/src/domain/common/ocr.py", line 290 in recognize\n'
        '  File "/app/src/worker/parse_office.py", line 88 in parse_office\n',
        encoding="utf-8",
    )
    assert fault_frames(fault) == (
        "worker.parse_office:parse_office:88 > domain.common.ocr:recognize:290 > "
        "onnxruntime.session:run:220"
    )
    assert fault_frames(tmp_path / "missing.fault") is None

    events = tmp_path / "memory.events"
    events.write_text("low 0\nhigh 0\nmax 3\noom 1\noom_kill 2\n", encoding="utf-8")
    monkeypatch.setattr(documents, "MEMORY_EVENTS", events)
    assert documents.cgroup_oom_kills() == 2

    monkeypatch.setattr(documents, "MEMORY_EVENTS", tmp_path / "absent")
    assert documents.cgroup_oom_kills() is None


def test_parser_failure_report_passes_progress_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    파서 자식의 실패 보고가 .error 파일과
    진행 스키마를 통과하는 PARSER_FAILED 한 줄을 남기는지 확인한다.

    :param tmp_path: 결과 파일을 둘 임시 폴더.
    :param capsys: 표준 출력을 읽을 pytest fixture.
    :param monkeypatch: LOG_EXCEPTION_MESSAGES를 끌 pytest fixture.
    :return: 없음.
    """

    monkeypatch.delenv("LOG_EXCEPTION_MESSAGES", raising=False)
    output = tmp_path / "result.json"

    report_failure(output, "DOCUMENT_PARSE_FAILED", caught(raise_wrapped))

    assert (tmp_path / "result.error").read_text() == "DOCUMENT_PARSE_FAILED"
    line = capsys.readouterr().out.strip().encode()
    assert line.startswith(PREFIX)
    event = ParserProgress.model_validate_json(line[len(PREFIX) :])
    assert event.event == "PARSER_FAILED"
    assert event.exception_type == "builtins.ValueError"
    assert event.cause_type == "builtins.KeyError"
    assert event.exception_location is not None and ":raise_inner:" in event.exception_location
    assert event.exception_message is None
