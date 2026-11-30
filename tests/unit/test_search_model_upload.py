"""
임베딩 모델 조각 업로드가 429(메모리 차단기)에는 기다렸다가 다시 보내고, 다른 오류와 상한 초과에는
실패하는지 검사한다. OpenSearch에 접속하지 않고 httpx MockTransport로 응답을 정한다.
"""

import httpx
import pytest

from api import search_model
from api.search_index import SearchIndexError
from api.search_model import upload_chunk


class ScriptedResponses:
    """
    정해 둔 상태 코드를 차례로 돌려주는 MockTransport 처리기다.
    """

    def __init__(self, statuses: list[int]) -> None:
        """
        돌려줄 상태 코드 목록을 저장한다.

        :param statuses: 요청마다 차례로 돌려줄 상태 코드.
        :return: 없음.
        """

        self.statuses = list(statuses)
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """
        다음 상태 코드로 응답한다.

        :param request: 쓰지 않는 요청(MockTransport가 넘긴다).
        :return: 정해 둔 상태 코드의 응답.
        """

        self.calls += 1
        return httpx.Response(self.statuses.pop(0))


def client_for(handler: ScriptedResponses) -> httpx.Client:
    """
    정해 둔 응답을 쓰는 HTTP 클라이언트를 만든다.

    :param handler: 응답 처리기.
    :return: 클라이언트(호출자가 닫는다).
    """

    return httpx.Client(base_url="https://search", transport=httpx.MockTransport(handler))


def test_429_is_retried_until_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    429 두 번 뒤 성공하면 오류 없이 끝나고 세 번 보냈는지 확인한다.

    :param monkeypatch: 대기 시간을 0으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(search_model, "UPLOAD_RETRY_SECONDS", 0)
    handler = ScriptedResponses([429, 429, 200])

    with client_for(handler) as client:
        upload_chunk(client, "model", 0, b"chunk")

    assert handler.calls == 3


def test_other_errors_and_persistent_429_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    429가 아닌 오류는 바로, 429가 상한만큼 이어지면 마지막에 실패하는지 확인한다.

    :param monkeypatch: 대기 시간을 0으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(search_model, "UPLOAD_RETRY_SECONDS", 0)
    server_error = ScriptedResponses([500])

    with client_for(server_error) as client, pytest.raises(SearchIndexError, match="_500"):
        upload_chunk(client, "model", 0, b"chunk")

    assert server_error.calls == 1

    busy = ScriptedResponses([429] * search_model.UPLOAD_MAX_ATTEMPTS)

    with client_for(busy) as client, pytest.raises(SearchIndexError, match="_429"):
        upload_chunk(client, "model", 0, b"chunk")

    assert busy.calls == search_model.UPLOAD_MAX_ATTEMPTS
