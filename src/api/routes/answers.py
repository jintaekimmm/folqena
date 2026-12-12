"""
인증된 프로젝트의 문서를 근거로 질문에 답하는 API(문서 근거 답변, RAG)를 제공한다.

검색 API와 같은 권한·재확인 규칙으로 출처를 고르고, 모델 답변의 인용 번호를 서버가 확인한다.
유효한 인용이 없으면 답변 대신 근거 부족을 돌려준다. 질문·출처·답변 원문은 로그에 남기지 않는다.

- `POST /api/projects/{project_id}/answers`: 문서 근거 답변.
- `GET /api/projects/{project_id}/answer-status`: 이 프로젝트의 채팅이 답변 모델로 답하는지, 아니면
  근거 문단만 보여 주는지(답변 기능 꺼짐·답변 모델 없음). 채팅 화면의 안내 문구가 쓴다.
"""

import logging
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.config import Settings
from api.dependencies.answers import get_gateway_client
from api.dependencies.auth import (
    ProjectViewerOrKey,
    ProjectViewerWritableOrKey,
)
from api.dependencies.database import get_session, get_usage_engine
from api.dependencies.search import get_search_client
from api.dependencies.settings import get_settings
from api.routes.answer_views import AnswerSourceView, source_view
from api.services.answer_model import AnswerMode
from api.services.answering import AnswerFlowError, AnswerTools, produce_answer, usage_totals
from api.services.answers import AnswerStatus
from api.services.gateway import GatewayClient
from api.services.model_catalog import project_choice
from api.services.query_search import ApiSearchClient
from api.services.usage import track_run
from domain.common.logging import log_event
from domain.search.client import SearchRejected, SearchUnavailable

router = APIRouter(prefix="/api/projects/{project_id}", tags=["answers"])
logger = logging.getLogger("folqena.api.answers")
Session = Annotated[AsyncSession, Depends(get_session)]
Search = Annotated[ApiSearchClient, Depends(get_search_client)]
Gateway = Annotated[GatewayClient, Depends(get_gateway_client)]
# 사용량 기록 전용 풀(요청 세션과 다른 풀)의 엔진.
Engine = Annotated[AsyncEngine, Depends(get_usage_engine)]
AppSettings = Annotated[Settings, Depends(get_settings)]


class AnswerRequest(BaseModel):
    """
    질문과 근거로 쓸 출처 수를 제한해 받는다. 프로젝트는 인증에서만 정한다.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)
    sources: int = Field(default=5, ge=1, le=8)


class AnswerUsage(BaseModel):
    """
    모델 호출의 토큰 사용량. 모델을 부르지 않았으면 0, 응답에 사용량이 없으면 None(미확인)이다.
    """

    model_config = ConfigDict(extra="forbid")
    prompt_tokens: int | None
    completion_tokens: int | None


class AnswerResponse(BaseModel):
    """
    답변 상태·답변·인용 출처·넘긴 출처 전체·지운 인용 수·사용량을 반환한다.
    """

    model_config = ConfigDict(extra="forbid")
    status: AnswerStatus
    answer: str
    citations: list[AnswerSourceView]
    sources: list[AnswerSourceView]
    removed_citations: int
    usage: AnswerUsage
    # rag: 질문으로 한 번 검색. agentic: 모델이 검색을 반복해 출처를 고름(searches에 검색어).
    mode: AnswerMode
    searches: list[str]
    # 동의어 사전·검색어 확장으로 키워드 검색에 덧붙인 말.
    expanded_terms: list[str]


class AnswerStatusView(BaseModel):
    """
    채팅이 답변 모델로 답하는지 알려 준다.

    reason은 답하지 못할 때만 채운다.
    answers_disabled는 서버의 답변 기능(ANSWERS_ENABLED)이 꺼진 것,
    no_model은 켜져 있지만 시스템 기본·프로젝트 선택 답변 모델이 아직 없는 것이다.
    """

    model_ready: bool
    reason: Literal["answers_disabled", "no_model"] | None


@router.get("/answer-status", response_model=AnswerStatusView)
async def answer_status(
    access: ProjectViewerOrKey, session: Session, settings: AppSettings
) -> AnswerStatusView:
    """
    채팅의 답변 방식을 정하는 것과 같은 규칙(project_choice)으로 답변 모델이 있는지 확인한다.

    :param access: 경로 프로젝트에서 확인한 역할(조회자 이상).
    :param session: 요청별 DB 세션.
    :param settings: API 설정(답변 기능 켜짐 여부·env 기본 모델).
    :return: 답변 모델로 답하면 model_ready=True, 아니면 이유.
    """

    if not settings.answers_enabled:
        return AnswerStatusView(model_ready=False, reason="answers_disabled")

    choice = await project_choice(session, settings, access.project_id)
    if choice.model_name is None:
        return AnswerStatusView(model_ready=False, reason="no_model")

    return AnswerStatusView(model_ready=True, reason=None)


@router.post("/answers", response_model=AnswerResponse)
async def answer_question(
    payload: AnswerRequest,
    session: Session,
    engine: Engine,
    access: ProjectViewerWritableOrKey,
    search: Search,
    gateway: Gateway,
    settings: AppSettings,
    request: Request,
) -> AnswerResponse:
    """
    인증된 프로젝트의 문서를 근거로 질문에 답한다.

    실행 한 건과 모델 호출 시도를 사용량 기록에 남긴다(실패 포함).

    :param payload: 검증한 질문·출처 수.
    :param session: 요청별 DB 세션.
    :param engine: 사용량 기록용 DB 엔진(요청 세션과 별도 트랜잭션).
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 모델 Gateway 클라이언트.
    :param settings: API 설정(시스템 기본 답변 모델·방식).
    :param request: 요청 ID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 답변 상태·답변·인용·출처·사용량.
    :raises HTTPException: 검색 불가(503 SEARCH_UNAVAILABLE)·검색 거부(502 SEARCH_FAILED)·
        모델 불가(503 ANSWER_MODEL_UNAVAILABLE)·호출 제한(429 ANSWER_RATE_LIMITED)·
        답변 모델을 아직 고르지 않음(409 ANSWER_MODEL_NOT_CONFIGURED).
    """

    project = access.project_id
    started = time.monotonic()
    request_id = UUID(request.headers["x-request-id"])

    async with track_run(engine, project, request_id, "answer", access.user_id) as run:
        choice = await project_choice(session, settings, project)
        if choice.model_name is None:
            raise HTTPException(409, detail={"code": "ANSWER_MODEL_NOT_CONFIGURED"})

        tools = AnswerTools(
            session=session,
            search=search,
            gateway=gateway,
            project_id=project,
            request_id=request_id,
            model=choice.model_name,
            run=run,
            query_expansion=choice.query_expansion,
        )
        try:
            outcome = await produce_answer(
                tools, payload.question, payload.sources, choice.answer_mode
            )
        except SearchUnavailable:
            raise HTTPException(503, detail={"code": "SEARCH_UNAVAILABLE"}) from None
        except SearchRejected:
            raise HTTPException(502, detail={"code": "SEARCH_FAILED"}) from None
        except AnswerFlowError as error:
            raise HTTPException(error.status, detail={"code": error.code}) from None

        prompt_tokens, completion_tokens = usage_totals(run)
        response = AnswerResponse(
            status=outcome.status,
            answer=outcome.answer,
            citations=[source_view(source) for source in outcome.citations],
            sources=[source_view(source) for source in outcome.sources],
            removed_citations=outcome.removed_citations,
            usage=AnswerUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
            mode=outcome.mode,
            searches=outcome.searches,
            expanded_terms=outcome.expanded_terms,
        )

    log_event(
        logger,
        "ANSWER_COMPLETED",
        request_id=request_id,
        status=response.status,
        total=len(response.citations),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )

    return response
