"""
FastAPI 앱·라우트·요청 진행 로그와 오류 응답을 구성하고 종료 시 DB 엔진을 정리한다.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from api.dependencies.answers import close_gateway_client
from api.dependencies.database import get_engine, get_usage_engine
from api.dependencies.search import close_search_client
from api.dependencies.settings import get_settings
from api.request_logging import RequestLoggingMiddleware
from api.routes import (
    admin,
    answers,
    api_keys,
    auth,
    conversations,
    documents,
    health,
    keywords,
    mcp,
    project_settings,
    projects,
    search,
    system_settings,
    system_status,
    usage,
    users,
)
from api.web import routes
from domain.common.config import Environment
from domain.common.logging import configure_logging, log_event

logger = logging.getLogger("folqena.api")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """
    앱 종료 시 공유 OpenSearch·Gateway 클라이언트와 DB 엔진을 정리하고 캐시를 비운다.

    세션 생성은 요청별 dependency가 담당한다. 이 함수는 종료 시 엔진만 정리한다.

    :param _app: FastAPI가 전달하는 앱 객체. 이 함수에서는 사용하지 않는다.
    :return: 앱 종료 시 공유 엔진을 정리하는 비동기 컨텍스트 매니저.
    """

    log_event(logger, "API_STARTED", environment=get_settings().environment.value)
    try:
        yield
    finally:
        await close_search_client()
        await close_gateway_client()
        await get_engine().dispose()
        get_engine.cache_clear()
        await get_usage_engine().dispose()
        get_usage_engine.cache_clear()
        log_event(logger, "API_STOPPED")


def create_app() -> FastAPI:
    """
    설정·미들웨어·오류 처리를 구성한 앱을 반환하고 라우터 등록은 호출자에게 맡긴다.

    :return: 라우터 등록 전의 FastAPI 앱.
    """

    configure_logging()
    settings = get_settings()
    # 동시 요청이 들어오기 전에 공유 엔진을 한 번 준비한다.
    get_engine()
    get_usage_engine()

    application = FastAPI(
        title="Folqena",
        lifespan=lifespan,
        # 프록시 CSP가 Swagger 화면의 CDN 스크립트를 막으므로 화면은 두지 않고 명세(LOCAL)만 연다.
        docs_url=None,
        redoc_url=None,
        openapi_url=None if settings.environment == Environment.PRODUCTION else "/openapi.json",
    )
    application.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    application.add_middleware(RequestLoggingMiddleware)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        """
        검증에 실패한 입력 원문을 노출하지 않고 고정 오류 코드를 반환한다.

        request와 error는 프레임워크 호출 규약상 받으며 오류 원문을 응답이나 로그에 기록하지 않는다.

        :param request: 프레임워크가 전달하는 요청 객체. 이 처리에서는 사용하지 않는다.
        :param error: FastAPI 입력 검증 오류. 입력 원문은 응답에 포함하지 않는다.
        :return: 입력 원문을 제외한 HTTP 422 오류 응답.
        """

        log_event(
            logger,
            "HTTP_INPUT_REJECTED",
            request_id=UUID(request.headers["x-request-id"]),
            http_status=422,
            error_code="INVALID_REQUEST",
        )
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_REQUEST"}})

    application.add_exception_handler(SQLAlchemyError, database_unavailable)

    return application


async def database_unavailable(request: Request, error: Exception) -> JSONResponse:
    """
    DB 예외의 SQL/매개변수/원문을 출력하지 않고 고정 HTTP 503 응답을 반환한다.

    :param request: 프레임워크 호출 규약의 요청 객체. 이 처리에서는 사용하지 않는다.
    :param error: 프레임워크가 전달한 DB 오류. 원문은 응답/로그에 쓰지 않는다.
    :return: DATABASE_UNAVAILABLE 코드만 담은 JSON 응답.
    """

    log_event(
        logger,
        "API_DATABASE_UNAVAILABLE",
        level=logging.ERROR,
        request_id=UUID(request.headers["x-request-id"]),
        http_status=503,
        error_code="DATABASE_UNAVAILABLE",
    )
    return JSONResponse(status_code=503, content={"error": {"code": "DATABASE_UNAVAILABLE"}})


app = create_app()
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(projects.router)
app.include_router(project_settings.router)
app.include_router(api_keys.router)
app.include_router(users.router)
app.include_router(documents.router)
app.include_router(search.router)
app.include_router(answers.router)
app.include_router(conversations.router)
app.include_router(keywords.router)
app.include_router(usage.router)
app.include_router(admin.router)
app.include_router(system_settings.router)
app.include_router(system_status.router)
app.include_router(mcp.router)
app.include_router(routes.router)
