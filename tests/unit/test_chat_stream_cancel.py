"""
채팅 답변 스트림이 브라우저 연결 끊김(답변 멈춤)에서 답변 작업을 바로 취소하는지 검사한다.

답변 작업이 남아 있으면 Gateway 호출이 끝까지 이어져 동시 1건 호출 제한을 붙잡고, 바로 다음 질문이
ANSWER_RATE_LIMITED가 된다. 실제 DB·검색·Gateway 없이 답변 작업과 대화 조회만 바꿔 흐름을 본다.
"""

import asyncio
from collections.abc import AsyncGenerator
from typing import cast
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.types import Message

from api.config import Settings
from api.dependencies.auth import ProjectAccess
from api.routes import conversations
from api.routes.conversations import ClosingStreamingResponse, chat_events, wait_for_disconnect
from api.services.query_search import ApiSearchClient
from api.services.running_answers import RunningAnswers

SETTINGS = Settings(
    db_host="postgres",
    db_password=SecretStr("long-test-password-for-testing"),
    allowed_hosts=["example.test"],
)


async def test_response_closes_events_when_browser_disconnects() -> None:
    """
    조각을 보내다 연결이 끊기면(OSError) 응답이 이벤트 생성기를 닫아 finally가 도는지 확인한다.

    :return: 없음.
    """

    closed = asyncio.Event()

    async def events() -> AsyncGenerator[str]:
        """
        끝없이 이벤트를 내다 닫히면 표시를 남긴다.

        :return: SSE 이벤트를 내는 생성기.
        """

        try:
            while True:
                yield "event: delta\ndata: {}\n\n"
        finally:
            closed.set()

    async def send(message: Message) -> None:
        """
        응답 시작은 받고, 본문 조각부터는 연결이 끊긴 것처럼 실패한다.

        :param message: ASGI 응답 메시지.
        :return: 없음.
        :raises OSError: 본문 조각을 보낼 때.
        """

        if message["type"] == "http.response.body":
            raise OSError("client disconnected")

    response = ClosingStreamingResponse(events(), headers={})

    with pytest.raises(OSError):
        await response.stream_response(send)

    assert closed.is_set()


async def test_wait_for_disconnect_returns_on_disconnect_message() -> None:
    """
    연결 종료 메시지를 받으면 기다림이 끝나는지 확인한다.

    :return: 없음.
    """

    messages: list[Message] = [{"type": "http.request"}, {"type": "http.disconnect"}]

    async def receive() -> Message:
        """
        정해 둔 메시지를 차례로 돌려준다.

        :return: ASGI 요청 메시지.
        """

        return messages.pop(0)

    await asyncio.wait_for(wait_for_disconnect(receive), timeout=1)


async def test_disconnect_cancels_answer_before_any_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    보낼 글자가 하나도 없는 동안(검색 중 등) 연결이 끊겨도 답변 작업을 바로 취소하는지 확인한다.

    :param monkeypatch: 대화 조회와 답변 작업을 바꾸는 도구.
    :return: 없음.
    """

    answer_cancelled = asyncio.Event()

    async def owned(*_: object) -> object:
        """
        대화 조회를 대신한다(이 검사는 대화 내용을 쓰지 않는다).

        :return: 빈 대화 대신 쓸 객체.
        """

        return object()

    async def answer_forever(*_: object) -> object:
        """
        끝나지 않는 답변 작업. 취소되면 표시를 남긴다.

        :return: 돌려주지 않는다(취소될 때까지 기다린다).
        :raises asyncio.CancelledError: 취소될 때.
        """

        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            answer_cancelled.set()
            raise
        return object()

    disconnect = asyncio.Event()

    async def receive() -> Message:
        """
        disconnect가 켜지면 연결 종료 메시지를 돌려준다.

        :return: ASGI 연결 종료 메시지.
        """

        await disconnect.wait()
        return {"type": "http.disconnect"}

    monkeypatch.setattr(conversations, "owned_conversation", owned)
    monkeypatch.setattr(conversations, "answer_and_store", answer_forever)
    engine = create_async_engine("postgresql+asyncpg://user:password@localhost/unused")
    access = ProjectAccess(project_id=uuid4(), user_id=uuid4(), role="member")
    # 답변 작업을 바꿨으므로 검색 클라이언트는 쓰이지 않는다.
    search = cast(ApiSearchClient, object())

    running = RunningAnswers()
    conversation_id = uuid4()

    events = chat_events(
        engine,
        engine,
        search,
        None,
        SETTINGS,
        access,
        conversation_id,
        "질문",
        uuid4(),
        receive,
        running,
    )
    reading = asyncio.ensure_future(anext(events, None))
    await asyncio.sleep(0.05)
    disconnect.set()

    assert await asyncio.wait_for(reading, timeout=1) is None
    assert answer_cancelled.is_set()
    assert conversation_id not in running.tasks
    await engine.dispose()


async def test_stop_api_cancel_ends_open_stream_with_stopped_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    연결이 살아 있는 동안 멈춤 기록으로 답변을 취소하면 스트림이 ANSWER_STOPPED로 끝나는지 확인한다.

    :param monkeypatch: 대화 조회와 답변 작업을 바꾸는 도구.
    :return: 없음.
    """

    async def owned(*_: object) -> object:
        """
        대화 조회를 대신한다(이 검사는 대화 내용을 쓰지 않는다).

        :return: 빈 대화 대신 쓸 객체.
        """

        return object()

    async def answer_forever(*_: object) -> object:
        """
        취소될 때까지 끝나지 않는 답변 작업.

        :return: 돌려주지 않는다.
        """

        await asyncio.Event().wait()
        return object()

    async def receive_never() -> Message:
        """
        연결이 끊기지 않는 요청을 흉내 낸다.

        :return: 돌려주지 않는다.
        """

        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    monkeypatch.setattr(conversations, "owned_conversation", owned)
    monkeypatch.setattr(conversations, "answer_and_store", answer_forever)
    engine = create_async_engine("postgresql+asyncpg://user:password@localhost/unused")
    access = ProjectAccess(project_id=uuid4(), user_id=uuid4(), role="member")
    search = cast(ApiSearchClient, object())
    running = RunningAnswers()
    conversation_id = uuid4()

    events = chat_events(
        engine,
        engine,
        search,
        None,
        SETTINGS,
        access,
        conversation_id,
        "질문",
        uuid4(),
        receive_never,
        running,
    )
    reading = asyncio.ensure_future(anext(events, None))
    await asyncio.sleep(0.05)

    assert await running.stop(conversation_id, wait_seconds=1) is False

    event = await asyncio.wait_for(reading, timeout=1)
    assert event is not None
    assert '"code": "ANSWER_STOPPED"' in event
    assert await anext(events, None) is None
    assert conversation_id not in running.tasks
    await engine.dispose()


async def test_repeated_cancel_of_response_does_not_cut_answer_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    연결이 끊긴 뒤 응답 task가 거듭 취소돼도(Starlette·anyio) 답변 작업에는 취소가 한 번만 가서
    정리(Gateway 응답 대기·사용량 저장)를 끝까지 하고, 끝난 뒤에야 작업 기록에서 빠지는지 확인한다.

    :param monkeypatch: 대화 조회와 답변 작업을 바꾸는 도구.
    :return: 없음.
    """

    cleaned = asyncio.Event()

    async def owned(*_: object) -> object:
        """
        대화 조회를 대신한다(이 검사는 대화 내용을 쓰지 않는다).

        :return: 빈 대화 대신 쓸 객체.
        """

        return object()

    async def answer_with_slow_cleanup(*_: object) -> object:
        """
        취소되면 0.2초 동안 정리한 뒤 끝나는 답변 작업. 정리 중 다시 취소되면 정리가 끊긴다.

        :return: 돌려주지 않는다.
        :raises asyncio.CancelledError: 정리를 마친 뒤.
        """

        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)
            cleaned.set()
            raise
        return object()

    async def receive() -> Message:
        """
        바로 연결 종료 메시지를 돌려준다.

        :return: ASGI 연결 종료 메시지.
        """

        await asyncio.sleep(0.05)
        return {"type": "http.disconnect"}

    monkeypatch.setattr(conversations, "owned_conversation", owned)
    monkeypatch.setattr(conversations, "answer_and_store", answer_with_slow_cleanup)
    engine = create_async_engine("postgresql+asyncpg://user:password@localhost/unused")
    access = ProjectAccess(project_id=uuid4(), user_id=uuid4(), role="member")
    search = cast(ApiSearchClient, object())
    running = RunningAnswers()
    conversation_id = uuid4()

    events = chat_events(
        engine,
        engine,
        search,
        None,
        SETTINGS,
        access,
        conversation_id,
        "질문",
        uuid4(),
        receive,
        running,
    )
    reading = asyncio.ensure_future(anext(events, None))
    await asyncio.sleep(0.1)
    for _ in range(5):
        reading.cancel()
        await asyncio.sleep(0.01)

    assert conversation_id in running.tasks
    assert await running.stop(conversation_id, wait_seconds=1) is False
    assert cleaned.is_set()
    assert conversation_id not in running.tasks
    await engine.dispose()
