"""
사용량 기록의 Gateway 응답 해석(토큰·비용 미확인 구분)과 실행 추적기·오류 코드 규칙을 검사한다.

DB·Gateway에 접속하지 않는다. 실제 저장·집계는 통합 검사에서 확인한다.
"""

from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import HTTPException

from api.services.gateway import ChatResult, optional_cost, optional_count
from api.services.usage import RunTracker, error_code_of


@pytest.mark.parametrize(
    ("value", "expected"),
    [(12, 12), (0, 0), (None, None), (-1, None), ("12", None), (True, None), (1.5, None)],
)
def test_token_count_is_unknown_unless_non_negative_integer(
    value: object, expected: int | None
) -> None:
    """
    토큰 수는 0 이상 정수만 받고, 없거나 형식이 다르면 0이 아니라 None(미확인)으로 읽는지 확인한다.

    :param value: usage 항목 값.
    :param expected: 기대 결과.
    :return: 없음.
    """

    assert optional_count(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", Decimal(0)), ("0.0012", Decimal("0.0012")), (None, None), ("x", None), ("-1", None)],
)
def test_cost_header_is_unknown_unless_non_negative_number(
    value: str | None, expected: Decimal | None
) -> None:
    """
    추정 비용 헤더는 0 이상 숫자만 받고, 없거나 숫자가 아니면 None인지 확인한다.

    :param value: 헤더 값.
    :param expected: 기대 결과.
    :return: 없음.
    """

    assert optional_cost(value) == expected


def test_tracker_keeps_attempt_order_and_unknown_failed_usage() -> None:
    """
    성공·실패 시도를 순서대로 담고, 실패 시도는 토큰·비용·호출 ID를 미확인으로 두는지 확인한다.

    :return: 없음.
    """

    run = RunTracker(run_id=UUID(int=1), project_id=UUID(int=2), kind="answer", user_id=None)
    run.add_failed_call("local-chat", "ANSWER_MODEL_UNAVAILABLE", 180_000)
    run.add_call(
        ChatResult(
            content="답",
            model="local-chat",
            gateway_call_id="call-1",
            prompt_tokens=100,
            completion_tokens=None,
            cost_usd=Decimal(0),
            latency_ms=900,
        )
    )

    failed, succeeded = run.calls
    assert (failed.status, failed.error_code, failed.prompt_tokens) == (
        "failed",
        "ANSWER_MODEL_UNAVAILABLE",
        None,
    )
    assert failed.gateway_call_id is None and failed.cost_usd is None
    assert (succeeded.status, succeeded.gateway_call_id) == ("succeeded", "call-1")
    assert succeeded.completion_tokens is None and succeeded.cost_usd == Decimal(0)


def test_error_code_comes_from_http_detail() -> None:
    """
    HTTP 오류는 detail의 고정 코드를, 코드가 없으면 상태 코드를,
    그 밖의 예외는 내부 오류 코드를 쓰는지 확인한다.

    :return: 없음.
    """

    assert error_code_of(HTTPException(503, detail={"code": "SEARCH_UNAVAILABLE"})) == (
        "SEARCH_UNAVAILABLE"
    )
    assert error_code_of(HTTPException(400, detail="bad")) == "HTTP_400"
    assert error_code_of(RuntimeError("secret text")) == "INTERNAL_ERROR"
