"""
HTTP 요청 UUID와 응답 상태·라우트 이름·처리 시간을 기록하고 요청 ID를 응답에 돌려준다.
"""

import asyncio
import logging
import time
from uuid import UUID, uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from domain.common.logging import log_event

logger = logging.getLogger("folqena.api.requests")


class LoggedResponse:
    """
    요청 한 건의 응답 상태를 보관하고 요청 UUID를 응답 헤더에 추가한다.
    """

    def __init__(self, send: Send, request_id: UUID) -> None:
        """
        원래 전송 함수와 요청 ID를 보관한다.

        :param send: ASGI 응답 전송 함수.
        :param request_id: 검증된 요청 UUID.
        :return: 없음.
        """

        self.send = send
        self.request_id = request_id
        self.status = 500

    async def __call__(self, message: Message) -> None:
        """
        응답 시작 상태를 기록하고 정규화한 요청 UUID를 헤더로 돌려준다.

        :param message: 다음 앱이 생성한 ASGI 응답 메시지.
        :return: 없음.
        """

        if message["type"] == "http.response.start":
            self.status = message["status"]
            message = dict(message)
            message["headers"] = [
                (name, value)
                for name, value in message.get("headers", [])
                if name.lower() != b"x-request-id"
            ] + [(b"x-request-id", str(self.request_id).encode())]

        await self.send(message)


class RequestLoggingMiddleware:
    """
    요청 헤더의 UUID만 수용하고 raw URL·쿼리·본문·인증 헤더는 로그에서 제외한다.
    """

    def __init__(self, app: ASGIApp) -> None:
        """
        다음 ASGI 앱을 보관한다.

        :param app: 요청 ID를 정규화한 후 호출할 앱.
        :return: 없음.
        """

        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        요청마다 ID를 정규화하고 응답 전송이 끝날 때 상태와 소요 시간을 기록한다.

        :param scope: ASGI 요청 메타데이터. 앱 state에는 저장하지 않는다.
        :param receive: 원본 본문을 읽지 않고 앱에 전달할 수신 함수.
        :param send: 요청 ID를 추가한 응답을 전송할 함수.
        :return: 없음.
        """

        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        scope = dict(scope)
        headers = list(scope.get("headers", []))
        values = [value for name, value in headers if name.lower() == b"x-request-id"]
        request_id = uuid4()

        if len(values) == 1 and len(values[0]) == 36:
            try:
                request_id = UUID(values[0].decode("ascii"))
            except (ValueError, UnicodeError):
                pass

        scope["headers"] = [
            (name, value) for name, value in headers if name.lower() != b"x-request-id"
        ] + [(b"x-request-id", str(request_id).encode())]
        method = scope.get("method", "OTHER")

        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
            method = "OTHER"

        started = time.monotonic()
        response = LoggedResponse(send, request_id)
        # 정기 health probe는 실패만 남겨 작업 진행 로그가 묻히지 않도록 한다.
        quiet = scope.get("path") == "/health"

        if not quiet:
            log_event(logger, "HTTP_REQUEST_STARTED", request_id=request_id, method=method)

        event = "HTTP_REQUEST_FINISHED"
        failure: Exception | None = None
        try:
            await self.app(scope, receive, response)
        except asyncio.CancelledError:
            event = "HTTP_REQUEST_CANCELLED"
            raise
        except Exception as error:
            event = "HTTP_REQUEST_FAILED"
            failure = error
            raise
        finally:
            route = getattr(scope.get("route"), "path", "unmatched")
            if not quiet or response.status >= 400:
                log_event(
                    logger,
                    event,
                    level=logging.ERROR if event == "HTTP_REQUEST_FAILED" else logging.INFO,
                    request_id=request_id,
                    method=method,
                    route=route,
                    http_status=response.status,
                    elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                    error=failure,
                )
