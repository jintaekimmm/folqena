"""
채팅 답변 스트리밍 규칙을 검사한다: Gateway SSE 줄 해석, 스트림 호출의 조각 전달과 사용량,
화면 미리 보기에서 사고 과정·근거 부족 표식 숨기기, SSE 이벤트 형식.

실제 Gateway·DB에 접속하지 않는다.
스트림 호출은 고정 응답을 돌려주는 httpx MockTransport로 대신한다.
"""

import asyncio
import json
from uuid import UUID

import httpx
import pytest

from api.routes.conversations import sse_event
from api.services.answers import StreamingAnswerText
from api.services.gateway import (
    GatewayClient,
    GatewayRateLimited,
    GatewayUnavailable,
    parse_stream_line,
)

PROJECT_ID = UUID(int=1)
REQUEST_ID = UUID(int=2)


def chunk_line(text: str) -> str:
    """
    글자 조각 하나를 담은 OpenAI 호환 SSE data 줄을 만든다.

    :param text: 조각 글자.
    :return: `data: {...}` 줄.
    """

    return "data: " + json.dumps({"choices": [{"delta": {"content": text}}]})


def test_stream_line_reads_text_usage_and_done() -> None:
    """
    글자 조각·마지막 usage·끝 표시를 읽고, data가 아닌 줄은 무시하며,
    깨진 JSON은 거부하는지 확인한다.

    :return: 없음.
    """

    text = parse_stream_line(chunk_line("안녕"))
    usage = parse_stream_line(
        'data: {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 3}}'
    )
    done = parse_stream_line("data: [DONE]")

    assert text is not None and text.text == "안녕"
    assert usage is not None and (usage.prompt_tokens, usage.completion_tokens) == (12, 3)
    assert done is not None and done.done
    assert parse_stream_line("") is None and parse_stream_line(": keep-alive") is None

    with pytest.raises(ValueError, match="STREAM_FORMAT_INVALID"):
        parse_stream_line("data: {broken")


class FixedResponse:
    """
    모든 요청에 같은 응답을 돌려주는 MockTransport 처리기다.
    """

    def __init__(self, response: httpx.Response) -> None:
        """
        돌려줄 응답을 저장한다.

        :param response: 고정 응답.
        :return: 없음.
        """

        self.response = response

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """
        요청과 관계없이 고정 응답을 돌려준다.

        :param request: 쓰지 않는 요청(MockTransport가 넘긴다).
        :return: 고정 응답.
        """

        return self.response


def fake_gateway(handler: httpx.MockTransport) -> GatewayClient:
    """
    고정 응답 transport를 쓰는 Gateway 클라이언트를 만든다.

    :param handler: 요청마다 고정 응답을 돌려주는 transport.
    :return: 설정 없이 만든 클라이언트.
    """

    gateway = GatewayClient.__new__(GatewayClient)
    gateway.client = httpx.AsyncClient(base_url="http://gateway", transport=handler)
    gateway.model_slot = asyncio.Lock()

    return gateway


async def test_chat_stream_forwards_chunks_and_returns_usage() -> None:
    """
    스트림의 조각을 순서대로 넘기고, 이어 붙인 문장·usage·호출 ID로 결과를 만드는지,
    요청에 stream·include_usage를 넣는지 확인한다.

    :return: 없음.
    """

    seen_bodies: list[dict[str, object]] = []
    body = "\n".join(
        [
            chunk_line("제출 기한은 "),
            "",
            chunk_line("다음 달 말이다 [S1]."),
            'data: {"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 9}}',
            "data: [DONE]",
            "",
        ]
    )

    def respond(request: httpx.Request) -> httpx.Response:
        """
        요청 본문을 기록하고 고정 SSE 응답을 돌려준다.

        :param request: 클라이언트가 보낸 요청.
        :return: SSE 본문과 호출 ID 헤더가 있는 200 응답.
        """

        seen_bodies.append(json.loads(request.content))
        return httpx.Response(200, text=body, headers={"x-litellm-call-id": "call-1"})

    gateway = fake_gateway(httpx.MockTransport(respond))
    received: list[str] = []

    async def collect(text: str) -> None:
        """
        넘어온 조각을 모은다.

        :param text: 조각 글자.
        :return: 없음.
        """

        received.append(text)

    result = await gateway.chat_stream([], 100, PROJECT_ID, REQUEST_ID, "local-chat", collect)
    await gateway.close()

    assert received == ["제출 기한은 ", "다음 달 말이다 [S1]."]
    assert result.content == "제출 기한은 다음 달 말이다 [S1]."
    assert (result.prompt_tokens, result.completion_tokens) == (40, 9)
    assert result.gateway_call_id == "call-1" and result.cost_usd is None
    assert seen_bodies[0]["stream"] is True
    assert seen_bodies[0]["stream_options"] == {"include_usage": True}


async def test_chat_stream_maps_errors_to_gateway_exceptions() -> None:
    """
    429는 호출 제한, 그 밖의 오류 응답과 깨진 스트림은 모델 불가로 바꾸는지 확인한다.

    :return: 없음.
    """

    async def ignore(text: str) -> None:
        """
        조각을 버린다.

        :param text: 조각 글자.
        :return: 없음.
        """

    cases: list[tuple[httpx.Response, type[Exception]]] = [
        (httpx.Response(429), GatewayRateLimited),
        (httpx.Response(500), GatewayUnavailable),
        (httpx.Response(200, text="data: {broken\n"), GatewayUnavailable),
    ]

    for response, expected in cases:
        gateway = fake_gateway(httpx.MockTransport(FixedResponse(response)))
        with pytest.raises(expected):
            await gateway.chat_stream([], 100, PROJECT_ID, REQUEST_ID, "local-chat", ignore)

        await gateway.close()


async def preview_of(deltas: list[str]) -> list[str]:
    """
    조각들을 미리 보기 필터에 넣고 화면으로 넘어간 글자를 돌려준다.

    :param deltas: 모델 조각 목록.
    :return: 필터가 넘긴 글자 목록.
    """

    shown: list[str] = []

    async def show(text: str) -> None:
        """
        넘어온 미리 보기 글자를 모은다.

        :param text: 미리 보기 글자.
        :return: 없음.
        """

        shown.append(text)

    preview = StreamingAnswerText(show)

    for delta in deltas:
        await preview.push(delta)

    return shown


async def test_preview_hides_thinking_split_across_chunks() -> None:
    """
    조각 사이에 나뉜 <think>…</think>를 넘기지 않고 그 뒤 본문만 넘기는지 확인한다.

    :return: 없음.
    """

    shown = await preview_of(["<thi", "nk>속으로 생각", "</think>\n\n답은 ", "A입니다 [S1]"])

    assert "".join(shown) == "답은 A입니다 [S1]"


async def test_preview_hides_no_evidence_token() -> None:
    """
    근거 부족 표식은 조각으로 나뉘어 와도 화면에 넘기지 않는지 확인한다.

    :return: 없음.
    """

    assert await preview_of(["NO_", "EVI", "DENCE"]) == []


async def test_preview_releases_text_once_it_cannot_be_the_token() -> None:
    """
    표식의 앞부분처럼 보이던 글자도 표식이 아님이 드러나면 넘기는지 확인한다.

    :return: 없음.
    """

    shown = await preview_of(["NO", "T이 아니라 이렇습니다"])

    assert "".join(shown) == "NOT이 아니라 이렇습니다"


def test_sse_event_is_one_json_line_per_event() -> None:
    """
    이벤트가 event·data 줄과 빈 줄로 끝나고,
    data 안의 줄바꿈은 JSON 이스케이프로 남는지 확인한다.

    :return: 없음.
    """

    event = sse_event("delta", {"text": "첫 줄\n둘째 줄"})

    assert event == 'event: delta\ndata: {"text": "첫 줄\\n둘째 줄"}\n\n'


async def test_preview_hides_conversation_token_and_shows_reply() -> None:
    """
    대화 표식은 조각으로 나뉘어 와도 넘기지 않고, 그 뒤 답변 글자만 넘기는지 확인한다.

    :return: 없음.
    """

    shown = await preview_of(["CONV", "ERSA", "TION\n", "안녕하세요", "!"])

    assert "".join(shown) == "안녕하세요!"
