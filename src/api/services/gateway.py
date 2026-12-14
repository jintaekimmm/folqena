"""
API가 모델 Gateway(LiteLLM, OpenAI 호환 chat completions)에 질의하는 비동기 클라이언트다.

서비스 호출 키(모델·요청 수 제한이 걸린 llm_api 키)만 쓰고 관리자 키는 쓰지 않는다. 사용량 기록을
연결하도록 프로젝트·요청 ID를 Gateway 사용량 metadata로 보낸다. Gateway는 질의·응답 원문을 저장하지
않도록 설정돼 있다. 오류는 고정 코드로 알리고 응답 본문은 예외에 넣지 않는다.

서비스 호출 키는 동시 1건으로 제한돼 있다. 이 API 프로세스(Gateway를 부르는 유일한 프로세스)가
호출을 한 번에 하나씩 보내 다음 호출이 바로 거부(429)되지 않고 앞 호출을 잠시 기다리게 한다.
Gateway는 응답 전에 끊긴 호출의 자리를 모델이 답을 끝낼 때까지 풀지 않는다. 그래서 취소(답변 멈춤)된
호출은 응답(스트리밍이면 첫 조각과 함께 오는 응답 헤더)을 받은 뒤 닫고 나서 자리를 넘긴다.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

import httpx

from api.config import Settings

REQUEST_TIMEOUT_SECONDS = 180
# 앞 모델 호출이 끝나기를 기다리는 최대 시간. 넘으면 호출 제한(ANSWER_RATE_LIMITED)으로 알린다.
MODEL_SLOT_WAIT_SECONDS = 30
SSE_DATA_PREFIX = "data:"
SSE_DONE = "[DONE]"


# Gateway(LiteLLM)는 모델 제공자의 오류 상태를 그대로 돌려준다. 원인을 고정 이름으로 나눈다.
FailureReason = Literal["model_not_found", "auth_failed", "request_rejected", "unreachable"]


class GatewayUnavailable(Exception):
    """
    Gateway·모델에 연결할 수 없거나 시간 안에 답하지 못했음을 알린다. reason에 원인을 담는다.
    """

    def __init__(self, code: str, reason: FailureReason = "unreachable") -> None:
        """
        오류 코드와 원인을 보관한다.

        :param code: 고정 오류 코드(ANSWER_MODEL_UNAVAILABLE 등).
        :param reason: 원인(모델 없음·인증 실패·요청 거부·연결 불가).
        :return: 없음.
        """

        super().__init__(code)
        self.reason: FailureReason = reason


def failure_reason(status_code: int) -> FailureReason:
    """
    Gateway 오류 응답 상태로 원인을 정한다.

    :param status_code: HTTP 상태(300 이상, 429 제외).
    :return: 404는 모델 없음, 401·403은 인증 실패, 400·422는 요청 거부, 그 밖은 연결 불가.
    """

    if status_code == 404:
        return "model_not_found"

    if status_code in (401, 403):
        return "auth_failed"

    if status_code in (400, 422):
        return "request_rejected"

    return "unreachable"


class GatewayRateLimited(Exception):
    """
    호출 키의 요청 수·토큰 수 제한에 걸렸음을 알린다.
    """


@dataclass
class ToolCall:
    """
    모델이 요청한 도구 호출 하나다.
    arguments는 모델이 만든 JSON 문자열 그대로다(검증은 호출자가 한다).
    """

    call_id: str
    name: str
    arguments: str


@dataclass
class ChatResult:
    """
    chat completions 호출 한 번의 응답 문장과 사용량이다.
    토큰·비용·호출 ID는 응답에 없으면 None이다.
    """

    content: str
    model: str
    gateway_call_id: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: Decimal | None
    latency_ms: int
    tool_calls: list[ToolCall] = field(default_factory=list)


def optional_count(value: object) -> int | None:
    """
    usage의 토큰 수 값을 0 이상 정수로 읽는다. 없거나 정수가 아니면 None(미확인)이다.

    :param value: usage 항목 값.
    :return: 토큰 수 또는 None.
    """

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None

    return value


def optional_cost(value: str | None) -> Decimal | None:
    """
    Gateway 응답 헤더의 추정 비용(설정 단가 기준, USD)을 읽는다. 없거나 숫자가 아니면 None이다.

    :param value: x-litellm-response-cost 헤더 값.
    :return: 0 이상 비용 또는 None.
    """

    if value is None:
        return None

    try:
        cost = Decimal(value)
    except InvalidOperation:
        return None

    if not cost.is_finite() or cost < 0:
        return None

    return cost


def tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    """
    응답 메시지에서 도구 호출을 읽는다. 형식이 맞지 않는 항목은 버린다.

    :param message: chat completions 응답의 message.
    :return: 도구 호출 목록.
    """

    calls: list[ToolCall] = []
    for item in message.get("tool_calls") or []:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            continue

        arguments = function.get("arguments")
        calls.append(
            ToolCall(
                call_id=str(item.get("id") or ""),
                name=function["name"],
                arguments=arguments if isinstance(arguments, str) else "{}",
            )
        )

    return calls


@dataclass
class StreamChunk:
    """
    스트리밍 응답 한 줄(SSE data)에서 읽은 글자 조각과, 마지막 조각에만 오는 사용량이다.
    """

    text: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    done: bool = False


def parse_stream_line(line: str) -> StreamChunk | None:
    """
    OpenAI 호환 스트리밍 응답의 SSE 한 줄을 읽는다.

    `data: {...}` 줄의 choices[0].delta.content를 글자 조각으로 읽는다.
    usage(stream_options.include_usage로 마지막에 온다)는 사용량으로 읽는다.
    `data: [DONE]`은 끝 표시다. 빈 줄·주석·data가 아닌 줄은 None이다.

    :param line: 줄바꿈을 뺀 SSE 한 줄.
    :return: 읽은 조각, 또는 무시할 줄이면 None.
    :raises ValueError: data 줄이 JSON이 아닌 경우(STREAM_FORMAT_INVALID).
    """

    if not line.startswith(SSE_DATA_PREFIX):
        return None

    payload = line[len(SSE_DATA_PREFIX) :].strip()
    if payload == SSE_DONE:
        return StreamChunk(text="", done=True)

    try:
        event = json.loads(payload)
    except json.JSONDecodeError:
        raise ValueError("STREAM_FORMAT_INVALID") from None

    text = ""
    choices = event.get("choices") or []

    if choices:
        text = (choices[0].get("delta") or {}).get("content") or ""

    usage = event.get("usage") or {}

    return StreamChunk(
        text=text,
        prompt_tokens=optional_count(usage.get("prompt_tokens")),
        completion_tokens=optional_count(usage.get("completion_tokens")),
    )


class GatewayClient:
    """
    Gateway 연결 하나를 소유한다. close로 연결을 정리한다.
    """

    def __init__(self, settings: Settings) -> None:
        """
        내부 Gateway 주소와 서비스 호출 키로 HTTP 클라이언트를 만든다.

        :param settings: Gateway 주소·호출 키가 있는 API 설정.
        :return: 없음.
        """

        self.client = httpx.AsyncClient(
            base_url=f"http://{settings.gateway_host}:{settings.gateway_port}",
            headers={"Authorization": f"Bearer {settings.gateway_api_key.get_secret_value()}"},
            timeout=REQUEST_TIMEOUT_SECONDS,
            trust_env=False,
        )
        # 서비스 호출 키의 동시 1건 제한과 맞춘 이 프로세스의 모델 호출 자리.
        self.model_slot = asyncio.Lock()

    @asynccontextmanager
    async def reserved_model_slot(self) -> AsyncIterator[None]:
        """
        모델 호출 자리를 잡고, 블록이 끝나면 놓는다.

        :return: 자리를 잡은 동안 블록을 실행하는 컨텍스트 매니저. 놓는 책임은 이 함수에 있다.
        :raises GatewayRateLimited: MODEL_SLOT_WAIT_SECONDS 안에 자리가 나지 않은 경우.
        """

        try:
            async with asyncio.timeout(MODEL_SLOT_WAIT_SECONDS):
                await self.model_slot.acquire()
        except TimeoutError:
            raise GatewayRateLimited("ANSWER_RATE_LIMITED") from None

        try:
            yield
        finally:
            self.model_slot.release()

    async def finish_after_cancel(
        self, sending: asyncio.Future[httpx.Response]
    ) -> httpx.Response | None:
        """
        취소된 호출의 요청이 응답(스트림이면 헤더)을 받거나 실패할 때까지 기다린다.

        기다리는 동안 취소가 다시 와도 요청을 끊지 않는다. 연결이 끊긴 응답 task는
        Starlette(anyio)가 끝날 때까지 거듭 취소하고 그 취소가 답변 작업까지 전해지는데, 그때 요청을
        끊으면 Gateway가 모델이 답을 끝낼 때까지 동시 호출 자리를 잡는다. 기다림은 HTTP 시간 제한
        안에서 끝난다.

        :param sending: 보내는 중인 요청(client.send).
        :return: 받은 응답. 요청이 실패했으면 None.
        """

        while not sending.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait([sending])

        if sending.cancelled() or sending.exception() is not None:
            return None

        return sending.result()

    async def post_until_answered(self, request: httpx.Request) -> httpx.Response:
        """
        요청을 보내고 응답을 받는다. 도중에 취소돼도 응답을 받은 뒤에 취소를 이어 간다.

        끊긴 호출의 자리를 Gateway가 모델이 끝날 때까지 잡고 있으므로, 받고 나서 끝내야 다음 호출이
        거부되지 않는다. 기다리는 시간은 HTTP 시간 제한(REQUEST_TIMEOUT_SECONDS)을 넘지 않는다.

        :param request: 보낼 chat completions 요청.
        :return: 받은 응답(본문까지 읽음).
        :raises httpx.HTTPError: 연결 실패·시간 초과.
        :raises asyncio.CancelledError: 호출자가 취소한 경우(응답을 받거나 실패한 뒤).
        """

        sending = asyncio.ensure_future(self.client.send(request))
        try:
            return await asyncio.shield(sending)
        except asyncio.CancelledError:
            await self.finish_after_cancel(sending)
            raise

    async def open_stream(self, request: httpx.Request) -> httpx.Response:
        """
        스트리밍 요청을 보내 응답 헤더까지 받는다.

        도중에 취소되면 헤더를 받은 뒤 닫고 취소를 이어 간다.

        Gateway는 첫 조각이 나와야 헤더를 보내고, 그 뒤에 끊긴 스트림은 자리를 바로 푼다.

        :param request: 보낼 스트리밍 chat completions 요청.
        :return: 본문을 아직 읽지 않은 응답. 닫는 책임은 호출자에게 있다.
        :raises httpx.HTTPError: 연결 실패·시간 초과.
        :raises asyncio.CancelledError: 호출자가 취소한 경우(헤더를 받아 닫거나 실패한 뒤).
        """

        sending = asyncio.ensure_future(self.client.send(request, stream=True))
        try:
            return await asyncio.shield(sending)
        except asyncio.CancelledError:
            response = await self.finish_after_cancel(sending)
            if response is not None:
                await self.close_stream(response)
            raise

    async def close_stream(self, response: httpx.Response) -> None:
        """
        스트림 응답을 끝까지 닫는다. 닫는 동안 취소가 와도 닫기를 마친 뒤에 취소를 이어 간다.

        닫기가 중간에 끊기면 연결이 남아 Gateway가 동시 호출 자리를 풀지 않는다.

        :param response: 헤더까지 받은 스트림 응답.
        :return: 없음.
        :raises asyncio.CancelledError: 닫는 동안 취소된 경우(닫기를 마친 뒤).
        """

        closing = asyncio.ensure_future(response.aclose())
        cancelled = False
        while not closing.done():
            try:
                await asyncio.wait([closing])
            except asyncio.CancelledError:
                cancelled = True

        if not closing.cancelled():
            # 닫기 실패(연결 오류)는 연결이 이미 끊긴 경우라 더 할 일이 없다. 오류를 꺼내 두어
            # asyncio의 "처리되지 않은 예외" 경고를 막는다.
            closing.exception()

        if cancelled:
            raise asyncio.CancelledError

    async def close(self) -> None:
        """
        HTTP 연결을 닫는다.

        :return: 없음.
        """

        await self.client.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int,
        project_id: UUID,
        request_id: UUID,
        model: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> ChatResult:
        """
        chat completions를 한 번 호출하고 응답 문장과 사용량·Gateway 호출 ID·지연을 돌려준다.

        :param messages: 시스템·사용자 메시지.
        :param max_tokens: 생성 토큰 상한.
        :param project_id: 사용량을 연결할 인증된 프로젝트.
        :param request_id: 사용량을 연결할 API 요청 ID.
        :param model: 부를 Gateway 공개 모델 이름(env 기본 또는 관리자가 고른 custom-chat).
        :param tools: OpenAI 형식 도구 정의. 주면 모델이 도구 호출을 돌려줄 수 있다.
        :return: 응답 문장·Gateway 공개 모델 이름·호출 ID·토큰·추정 비용·지연·도구 호출.
        :raises GatewayRateLimited: 호출 제한에 걸리거나(429) 앞 호출을 기다리다 시간을 넘긴 경우.
        :raises GatewayUnavailable: 연결 실패·시간 초과·그 밖의 오류 응답.
        """

        metadata = {"project_id": str(project_id), "request_id": str(request_id)}
        started = time.monotonic()

        try:
            body: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": 0,
            }
            if tools:
                body["tools"] = tools

            request = self.client.build_request(
                "POST",
                "/v1/chat/completions",
                json=body,
                headers={"x-litellm-spend-logs-metadata": json.dumps(metadata)},
            )
            async with self.reserved_model_slot():
                response = await self.post_until_answered(request)
        except httpx.HTTPError:
            raise GatewayUnavailable("ANSWER_MODEL_UNAVAILABLE") from None

        if response.status_code == 429:
            raise GatewayRateLimited("ANSWER_RATE_LIMITED")

        if response.status_code >= 300:
            reason = failure_reason(response.status_code)
            raise GatewayUnavailable("ANSWER_MODEL_UNAVAILABLE", reason)

        result = response.json()
        usage = result.get("usage") or {}
        message = result["choices"][0]["message"]

        return ChatResult(
            content=message.get("content") or "",
            model=model,
            gateway_call_id=response.headers.get("x-litellm-call-id"),
            prompt_tokens=optional_count(usage.get("prompt_tokens")),
            completion_tokens=optional_count(usage.get("completion_tokens")),
            cost_usd=optional_cost(response.headers.get("x-litellm-response-cost")),
            latency_ms=round((time.monotonic() - started) * 1000),
            tool_calls=tool_calls(message),
        )

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int,
        project_id: UUID,
        request_id: UUID,
        model: str,
        on_text: Callable[[str], Awaitable[None]],
    ) -> ChatResult:
        """
        chat completions를 스트리밍으로 호출해 글자 조각마다 on_text를 부른다.

        끝나면 이어 붙인 전체 응답을 돌려준다.

        사용량은 마지막 조각의 usage를 쓴다. 스트림이 usage 없이 끝나면 토큰 수는 None(미확인)이다.
        추정 비용은 응답 헤더에 있을 때만 쓴다. 도구 호출은 지원하지 않는다.

        :param messages: 시스템·사용자 메시지.
        :param max_tokens: 생성 토큰 상한.
        :param project_id: 사용량을 연결할 인증된 프로젝트.
        :param request_id: 사용량을 연결할 API 요청 ID.
        :param model: 부를 Gateway 공개 모델 이름.
        :param on_text: 글자 조각을 받을 비동기 함수(빈 조각은 넘기지 않는다).
        :return: 이어 붙인 응답 문장·사용량·Gateway 호출 ID·지연.
        :raises GatewayRateLimited: 호출 제한에 걸리거나(429) 앞 호출을 기다리다 시간을 넘긴 경우.
        :raises GatewayUnavailable: 연결 실패·시간 초과·오류 응답·형식이 틀린 스트림.
        """

        metadata = {"project_id": str(project_id), "request_id": str(request_id)}
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        started = time.monotonic()
        parts: list[str] = []
        prompt_tokens: int | None = None
        completion_tokens: int | None = None

        request = self.client.build_request(
            "POST",
            "/v1/chat/completions",
            json=body,
            headers={"x-litellm-spend-logs-metadata": json.dumps(metadata)},
        )

        async with self.reserved_model_slot():
            try:
                response = await self.open_stream(request)
            except httpx.HTTPError:
                raise GatewayUnavailable("ANSWER_MODEL_UNAVAILABLE") from None

            try:
                if response.status_code == 429:
                    raise GatewayRateLimited("ANSWER_RATE_LIMITED")

                if response.status_code >= 300:
                    raise GatewayUnavailable(
                        "ANSWER_MODEL_UNAVAILABLE", failure_reason(response.status_code)
                    )

                call_id = response.headers.get("x-litellm-call-id")
                cost = optional_cost(response.headers.get("x-litellm-response-cost"))

                async for line in response.aiter_lines():
                    try:
                        chunk = parse_stream_line(line)
                    except ValueError:
                        raise GatewayUnavailable("ANSWER_MODEL_UNAVAILABLE") from None

                    if chunk is None:
                        continue

                    if chunk.done:
                        break

                    if chunk.prompt_tokens is not None:
                        prompt_tokens = chunk.prompt_tokens

                    if chunk.completion_tokens is not None:
                        completion_tokens = chunk.completion_tokens

                    if chunk.text:
                        parts.append(chunk.text)
                        await on_text(chunk.text)
            except httpx.HTTPError:
                raise GatewayUnavailable("ANSWER_MODEL_UNAVAILABLE") from None
            finally:
                # 멈춤(취소)으로 여기 오면 스트림을 닫아 Gateway가 자리를 바로 풀게 한다.
                # 취소가 거듭 와도 닫기를 끝낸다.
                await self.close_stream(response)

        return ChatResult(
            content="".join(parts),
            model=model,
            gateway_call_id=call_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost,
            latency_ms=round((time.monotonic() - started) * 1000),
        )
