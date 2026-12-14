"""
Gateway 클라이언트가 모델 호출을 한 번에 하나씩 보내고, 취소(답변 멈춤)된 호출은 Gateway가 자리를
풀 수 있을 때(응답·응답 헤더를 받은 뒤)까지 자리를 지키는지 검사한다.

Gateway(LiteLLM)는 응답 전에 끊긴 호출의 동시 호출 자리를 모델이 답을 끝낼 때까지 풀지 않는다.
실제 Gateway 대신 응답 시점을 조절하는 비동기 transport를 쓴다.
"""

import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

import httpx
import pytest

from api.services import gateway as gateway_module
from api.services.gateway import GatewayClient, GatewayRateLimited

PROJECT_ID = UUID(int=1)
REQUEST_ID = UUID(int=2)
STREAM_BODY = 'data: {"choices": [{"delta": {"content": "답"}}]}\n\ndata: [DONE]\n\n'
ANSWER_BODY = {"choices": [{"message": {"content": "답"}}], "usage": {}}


class HeldResponses(httpx.AsyncBaseTransport):
    """
    release가 켜질 때까지 응답을 미루는 transport. 받은 요청 수와 닫힌 스트림 수를 센다.
    """

    def __init__(self) -> None:
        """
        미루기 신호와 세는 값을 만든다.

        :return: 없음.
        """

        self.release = asyncio.Event()
        self.received = asyncio.Event()
        self.requests = 0
        self.closed_streams = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """
        요청을 세고 release를 기다린 뒤 스트리밍이면 SSE, 아니면 JSON 응답을 돌려준다.

        :param request: 클라이언트가 보낸 요청.
        :return: 200 응답.
        """

        self.requests += 1
        self.received.set()
        await self.release.wait()

        if b'"stream":true' in request.content.replace(b" ", b""):
            return httpx.Response(200, stream=ClosingStream(self))

        return httpx.Response(200, json=ANSWER_BODY)


class ClosingStream(httpx.AsyncByteStream):
    """
    고정 SSE 본문을 내고, 닫히면 transport에 알린다.
    """

    def __init__(self, transport: HeldResponses) -> None:
        """
        닫힘을 알릴 transport를 기억한다.

        :param transport: 닫힌 스트림 수를 세는 transport.
        :return: 없음.
        """

        self.transport = transport

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """
        고정 SSE 본문을 한 번에 낸다.

        :return: 본문 바이트를 내는 비동기 반복자.
        """

        yield STREAM_BODY.encode()

    async def aclose(self) -> None:
        """
        닫힌 스트림 수를 하나 늘린다.

        :return: 없음.
        """

        self.transport.closed_streams += 1


def held_gateway(transport: HeldResponses) -> GatewayClient:
    """
    응답을 미루는 transport를 쓰는 Gateway 클라이언트를 만든다.

    :param transport: 응답 시점을 조절하는 transport.
    :return: 설정 없이 만든 클라이언트.
    """

    gateway = GatewayClient.__new__(GatewayClient)
    gateway.client = httpx.AsyncClient(base_url="http://gateway", transport=transport)
    gateway.model_slot = asyncio.Lock()

    return gateway


async def ignore_text(text: str) -> None:
    """
    스트림 글자를 버린다.

    :param text: 조각 글자.
    :return: 없음.
    """


async def test_cancelled_stream_keeps_slot_until_headers_and_then_closes() -> None:
    """
    헤더 전에 취소된 스트림이 헤더를 받은 뒤 닫히고,
    그때까지 다음 호출은 자리를 기다리는지 확인한다.

    :return: 없음.
    """

    transport = HeldResponses()
    gateway = held_gateway(transport)

    stopped = asyncio.ensure_future(
        gateway.chat_stream([], 10, PROJECT_ID, REQUEST_ID, "local-chat", ignore_text)
    )
    await transport.received.wait()
    stopped.cancel()
    await asyncio.sleep(0.05)

    following = asyncio.ensure_future(gateway.chat([], 10, PROJECT_ID, REQUEST_ID, "local-chat"))
    await asyncio.sleep(0.05)

    assert not stopped.done()
    assert transport.requests == 1

    transport.release.set()
    with pytest.raises(asyncio.CancelledError):
        await stopped

    result = await asyncio.wait_for(following, timeout=1)
    await gateway.close()

    assert transport.closed_streams == 1
    assert transport.requests == 2
    assert result.content == "답"


async def test_cancelled_call_keeps_slot_until_answered() -> None:
    """
    응답 전에 취소된 일반 호출이 응답을 받을 때까지 끝나지 않는지(자리를 지키는지) 확인한다.

    :return: 없음.
    """

    transport = HeldResponses()
    gateway = held_gateway(transport)

    stopped = asyncio.ensure_future(gateway.chat([], 10, PROJECT_ID, REQUEST_ID, "local-chat"))
    await transport.received.wait()
    stopped.cancel()
    await asyncio.sleep(0.05)

    assert not stopped.done()
    assert gateway.model_slot.locked()

    transport.release.set()
    with pytest.raises(asyncio.CancelledError):
        await stopped

    assert not gateway.model_slot.locked()
    await gateway.close()


async def test_waiting_too_long_for_slot_is_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    앞 호출이 자리를 오래 잡고 있으면 기다리던 호출이 ANSWER_RATE_LIMITED로 끝나는지 확인한다.

    :param monkeypatch: 기다림 상한을 줄이는 도구.
    :return: 없음.
    """

    monkeypatch.setattr(gateway_module, "MODEL_SLOT_WAIT_SECONDS", 0.05)
    transport = HeldResponses()
    gateway = held_gateway(transport)

    first = asyncio.ensure_future(gateway.chat([], 10, PROJECT_ID, REQUEST_ID, "local-chat"))
    await transport.received.wait()

    with pytest.raises(GatewayRateLimited, match="ANSWER_RATE_LIMITED"):
        await gateway.chat([], 10, PROJECT_ID, REQUEST_ID, "local-chat")

    transport.release.set()
    await first
    await gateway.close()


@pytest.mark.parametrize("streaming", [True, False])
async def test_repeated_cancel_still_waits_for_gateway_response(streaming: bool) -> None:
    """
    취소가 여러 번 와도(연결이 끊긴 응답 task를 anyio가 계속 취소하며 답변 작업까지 전해지는 경우)
    Gateway 응답(스트림이면 헤더)을 받을 때까지 요청을 끊지 않고 자리를 지키는지 확인한다.

    :param streaming: True면 스트리밍 호출, False면 일반 호출.
    :return: 없음.
    """

    transport = HeldResponses()
    gateway = held_gateway(transport)

    if streaming:
        call = gateway.chat_stream([], 10, PROJECT_ID, REQUEST_ID, "local-chat", ignore_text)
    else:
        call = gateway.chat([], 10, PROJECT_ID, REQUEST_ID, "local-chat")
    stopped = asyncio.ensure_future(call)
    await transport.received.wait()

    for _ in range(3):
        stopped.cancel()
        await asyncio.sleep(0.02)

    assert not stopped.done()
    assert gateway.model_slot.locked()

    transport.release.set()
    with pytest.raises(asyncio.CancelledError):
        await stopped

    assert not gateway.model_slot.locked()
    if streaming:
        assert transport.closed_streams == 1
    await gateway.close()
