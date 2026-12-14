"""
프로젝트 채팅 API(대화 목록·생성·조회·삭제, 질문 보내기)를 제공한다. viewer 이상이면 쓸 수 있다.

- `GET|POST /api/projects/{project_id}/conversations`
- `GET|DELETE /api/projects/{project_id}/conversations/{conversation_id}`
- `POST /api/projects/{project_id}/conversations/{conversation_id}/messages`: 질문을 보내면
  이전 대화로 검색용 질문을 만들고(이전 답변이 있을 때만), 프로젝트 설정의 답변 모델·방식으로
  문서 근거 답변을 만든 뒤 저장한다. 답변이 꺼진 인스턴스(ANSWERS_ENABLED=false)에서는 모델을
  부르지 않고 질문으로 한 번 검색해 근거 문단(발췌 포함)만 sources_only로 저장한다.
  실패(검색·모델)한 질문은 저장하지 않는다.
- `POST /api/projects/{project_id}/conversations/{conversation_id}/messages/stream`: 같은 처리를
  SSE로 돌려준다. 답변 생성 중에는 미리 보기 글자(delta)를, 끝나면 저장한 메시지(done)를 보낸다.
- `POST /api/projects/{project_id}/conversations/{conversation_id}/messages/stop`: 이 대화에서
  진행 중인 스트림 답변을 취소하고, 모델 호출 자리를 놓을 때까지 최대 STOP_WAIT_SECONDS 기다린다.
  응답의 running이 true면 아직 정리 중이므로 화면은 다시 요청한다.

대화는 만든 사용자만 본다. 실행·모델 호출은 사용량 기록(kind=chat)에 남긴다. 질문·답변 원문은
로그에 남기지 않는다.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from starlette.types import Receive, Send

from api.config import Settings
from api.dependencies.answers import get_optional_gateway_client
from api.dependencies.auth import ProjectAccess, ProjectViewer, ProjectViewerWritable
from api.dependencies.database import get_engine, get_session, get_usage_engine
from api.dependencies.search import get_search_client
from api.dependencies.settings import get_settings
from api.routes.answer_views import AnswerSourceView, source_view
from api.routes.paging import MAX_LIMIT, Offset, Page
from api.services.answer_model import AnswerMode
from api.services.answering import (
    AnswerFlowError,
    AnswerOutcome,
    AnswerTools,
    call_model,
    produce_answer,
    produce_sources_only,
    usage_totals,
)
from api.services.answers import AnswerStatus
from api.services.conversations import (
    REWRITE_MAX_TOKENS,
    ConversationError,
    build_rewrite_messages,
    conversation_messages,
    create_conversation,
    delete_conversation,
    find_conversation,
    list_conversations,
    next_position,
    parse_rewrite,
    recent_history,
    save_message,
)
from api.services.db_session import release_connection
from api.services.gateway import GatewayClient
from api.services.model_catalog import ProjectChoice, project_choice
from api.services.query_search import ApiSearchClient
from api.services.running_answers import RunningAnswers, shared_running_answers
from api.services.usage import RunTracker, track_run
from domain.common.logging import log_event
from domain.models import Conversation, ConversationMessage
from domain.search.client import SearchRejected, SearchUnavailable

router = APIRouter(prefix="/api/projects/{project_id}/conversations", tags=["conversations"])
logger = logging.getLogger("folqena.api.conversations")
Session = Annotated[AsyncSession, Depends(get_session)]
Search = Annotated[ApiSearchClient, Depends(get_search_client)]
OptionalGateway = Annotated[GatewayClient | None, Depends(get_optional_gateway_client)]
Engine = Annotated[AsyncEngine, Depends(get_engine)]
# 사용량 기록 전용 풀(요청 세션과 다른 풀)의 엔진.
UsageEngine = Annotated[AsyncEngine, Depends(get_usage_engine)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Running = Annotated[RunningAnswers, Depends(shared_running_answers)]
CHAT_SOURCE_COUNT = 5
# 답변 미리 보기 글자를 받는 비동기 함수(스트림 API의 queue.put).
TextSink = Callable[[str], Awaitable[None]]
DEFAULT_CONVERSATION_PAGE = 30
# 멈춤 요청 하나가 정리 완료를 기다리는 최대 초. nginx 기본 응답 대기(15초)보다 짧게 두고,
# 더 걸리면 화면이 다시 요청한다.
STOP_WAIT_SECONDS = 10


class ConversationView(BaseModel):
    """
    대화 목록의 한 항목이다.
    """

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageView(BaseModel):
    """
    대화 안의 질문과 답변이다. search_question은 이어 묻기로 다시 쓴 검색용 질문이다.
    """

    id: UUID
    position: int
    question: str
    search_question: str | None
    answer: str
    status: AnswerStatus
    mode: AnswerMode
    citations: list[AnswerSourceView]
    source_count: int
    searches: list[str]
    expanded_terms: list[str]
    created_at: datetime


class ConversationDetail(BaseModel):
    """
    대화와 메시지 전체다.
    """

    conversation: ConversationView
    messages: list[MessageView]


class StopView(BaseModel):
    """
    답변 멈춤 결과다. running이 true면 아직 정리(모델 호출 자리 반환) 중이다.
    """

    running: bool


class MessageRequest(BaseModel):
    """
    새 질문이다.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)


def conversation_view(conversation: Conversation) -> ConversationView:
    """
    대화를 응답 형식으로 바꾼다.

    :param conversation: 대화.
    :return: 응답 형식 대화.
    """

    return ConversationView(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


def stored_status(value: str) -> AnswerStatus:
    """
    저장된 답변 상태를 읽는다(CHECK 제약으로 네 값만 있다).

    :param value: 저장된 값.
    :return: answered, sources_only, conversation 또는 insufficient_evidence.
    """

    if value == "answered":
        return "answered"

    if value == "sources_only":
        return "sources_only"

    if value == "conversation":
        return "conversation"

    return "insufficient_evidence"


def stored_mode(value: str) -> AnswerMode:
    """
    저장된 답변 방식을 읽는다(CHECK 제약으로 두 값만 있다).

    :param value: 저장된 값.
    :return: rag 또는 agentic.
    """

    if value == "agentic":
        return "agentic"

    return "rag"


def message_view(message: ConversationMessage) -> MessageView:
    """
    메시지를 응답 형식으로 바꾼다. 저장된 인용은 저장할 때 검증한 형식이다.

    :param message: 메시지.
    :return: 응답 형식 메시지.
    """

    return MessageView(
        id=message.id,
        position=message.position,
        question=message.question,
        search_question=message.search_question,
        answer=message.answer,
        status=stored_status(message.status),
        mode=stored_mode(message.mode),
        citations=[AnswerSourceView.model_validate(item) for item in message.citations],
        source_count=message.source_count,
        searches=list(message.searches),
        expanded_terms=list(message.expanded_terms or []),
        created_at=message.created_at,
    )


async def owned_conversation(
    session: AsyncSession, access: ProjectAccess, conversation_id: UUID
) -> Conversation:
    """
    로그인 사용자의 프로젝트 대화를 찾는다.

    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param conversation_id: 대화 ID.
    :return: 대화.
    :raises HTTPException: 없거나 다른 사용자의 대화(404 CONVERSATION_NOT_FOUND).
    """

    conversation = await find_conversation(
        session, access.project_id, access.user_id, conversation_id
    )
    if conversation is None:
        raise HTTPException(404, detail={"code": "CONVERSATION_NOT_FOUND"})

    return conversation


@router.get("", response_model=Page[ConversationView])
async def my_conversations(
    access: ProjectViewer,
    session: Session,
    offset: Offset = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_CONVERSATION_PAGE,
) -> Page[ConversationView]:
    """
    내 대화 목록을 최근 순으로 한 쪽씩 돌려준다.

    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 요청별 DB 세션.
    :param offset: 건너뛸 대화 수.
    :param limit: 이번 쪽 최대 대화 수(1~100).
    :return: 대화 한 쪽과 전체 대화 수.
    """

    rows, total = await list_conversations(
        session, access.project_id, access.user_id, offset, limit
    )
    return Page[ConversationView](
        items=[conversation_view(row) for row in rows], total=total, offset=offset, limit=limit
    )


@router.post("", response_model=ConversationView, status_code=201)
async def new_conversation(access: ProjectViewerWritable, session: Session) -> ConversationView:
    """
    빈 대화를 만든다.

    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 요청별 DB 세션.
    :return: 만든 대화.
    """

    conversation = await create_conversation(session, access.project_id, access.user_id)
    return conversation_view(conversation)


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def conversation_detail(
    conversation_id: UUID, access: ProjectViewer, session: Session
) -> ConversationDetail:
    """
    대화와 메시지를 돌려준다.

    :param conversation_id: 대화 ID.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 요청별 DB 세션.
    :return: 대화와 메시지.
    """

    conversation = await owned_conversation(session, access, conversation_id)
    messages = await conversation_messages(session, conversation.id)

    return ConversationDetail(
        conversation=conversation_view(conversation),
        messages=[message_view(message) for message in messages],
    )


@router.delete("/{conversation_id}", status_code=204)
async def remove_conversation(
    conversation_id: UUID, access: ProjectViewer, session: Session
) -> Response:
    """
    대화를 지운다.

    :param conversation_id: 대화 ID.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    """

    conversation = await owned_conversation(session, access, conversation_id)
    await delete_conversation(session, conversation.id)

    return Response(status_code=204)


async def answer_with_model(
    session: AsyncSession,
    search: ApiSearchClient,
    gateway: GatewayClient,
    choice: ProjectChoice,
    model_name: str,
    conversation: Conversation,
    question: str,
    request_id: UUID,
    run: RunTracker,
    on_text: TextSink | None,
) -> tuple[AnswerOutcome, str | None]:
    """
    프로젝트 설정의 답변 모델·방식으로 질문에 답한다.

    이전 대화가 있으면 먼저 모델로 검색용 질문을 다시 쓴다. 모델 호출은 run에 기록된다.
    on_text를 주면 최종 답변을 스트리밍으로 받아 미리 보기 글자를 넘긴다.

    :param session: 요청별 DB 세션.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 Gateway 클라이언트.
    :param choice: 프로젝트가 쓸 답변 방식·질문 확장 설정.
    :param model_name: 부를 Gateway 모델 이름(choice.model_name을 확인한 값).
    :param conversation: 질문을 저장할 대화.
    :param question: 새 질문.
    :param request_id: 요청 ID(사용량·Gateway 상관 ID).
    :param run: 이 요청의 사용량 기록기.
    :param on_text: 답변 미리 보기 글자를 받을 함수. None이면 스트리밍하지 않는다.
    :return: 답변 결과와 다시 쓴 검색용 질문(다시 쓰지 않았으면 None).
    :raises SearchUnavailable: 검색 서버에 닿지 못한 경우.
    :raises SearchRejected: 검색 요청이 거부된 경우.
    :raises AnswerFlowError: 모델 호출이 실패한 경우.
    """

    project = conversation.project_id
    tools = AnswerTools(
        session=session,
        search=search,
        gateway=gateway,
        project_id=project,
        request_id=request_id,
        model=model_name,
        run=run,
        query_expansion=choice.query_expansion,
        on_text=on_text,
    )

    search_question: str | None = None
    history = await recent_history(session, conversation.id)
    # 질문 다시 쓰기·검색·답변 모델을 기다리는 동안 DB 연결을 쥐지 않는다. 대화 순번 충돌은
    # 저장 때 고유 제약으로 막으므로 읽기 transaction을 끝까지 유지할 필요가 없다.
    await release_connection(session)

    if history:
        rewrite = await call_model(
            gateway,
            model_name,
            project,
            request_id,
            run,
            build_rewrite_messages(history, question),
            REWRITE_MAX_TOKENS,
        )
        search_question = parse_rewrite(rewrite.content, question)

    outcome = await produce_answer(
        tools, search_question or question, CHAT_SOURCE_COUNT, choice.answer_mode
    )

    return outcome, search_question


async def answer_and_store(
    session: AsyncSession,
    engine: AsyncEngine,
    search: ApiSearchClient,
    gateway: GatewayClient | None,
    settings: Settings,
    access: ProjectAccess,
    conversation: Conversation,
    question: str,
    request_id: UUID,
    on_text: TextSink | None,
) -> ConversationMessage:
    """
    질문에 문서 근거로 답하고 대화에 저장한다. 실행·모델 호출은 사용량(kind=chat)에 남긴다.

    gateway가 None(답변이 꺼진 인스턴스)이거나 고른 답변 모델이 없으면 모델 없이 근거 문단만
    저장하고, 이어 묻기용 질문
    다시 쓰기도 하지 않는다. 실패(검색·모델)한 질문은 저장하지 않는다.

    :param session: 이 처리에 쓰는 DB 세션.
    :param engine: 사용량 기록용 DB 엔진.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 Gateway 클라이언트. 답변이 꺼진 인스턴스면 None.
    :param settings: API 설정.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param conversation: 질문을 저장할 대화(같은 세션에서 읽은 것).
    :param question: 새 질문.
    :param request_id: 요청 ID(사용량·Gateway 상관 ID).
    :param on_text: 답변 미리 보기 글자를 받을 함수. None이면 스트리밍하지 않는다.
    :return: 저장한 메시지.
    :raises HTTPException: 메시지 상한(409 CONVERSATION_FULL), 동시 질문(409 CONVERSATION_BUSY),
        검색 불가(503)·거부(502), 모델 불가(503)·호출 제한(429).
    """

    started = time.monotonic()
    project = access.project_id

    async with track_run(engine, project, request_id, "chat", access.user_id) as run:
        try:
            position = await next_position(session, conversation.id)
        except ConversationError as error:
            raise HTTPException(409, detail={"code": error.code}) from None

        search_question: str | None = None
        # 답변이 꺼졌거나, 켜졌어도 아직 고른 답변 모델이 없으면 모델 없이 근거 문단만 보여 준다.
        choice = await project_choice(session, settings, project) if gateway else None
        try:
            if gateway is None or choice is None or choice.model_name is None:
                outcome = await produce_sources_only(
                    session, project, search, question, CHAT_SOURCE_COUNT
                )
            else:
                outcome, search_question = await answer_with_model(
                    session,
                    search,
                    gateway,
                    choice,
                    choice.model_name,
                    conversation,
                    question,
                    request_id,
                    run,
                    on_text,
                )
        except SearchUnavailable:
            raise HTTPException(503, detail={"code": "SEARCH_UNAVAILABLE"}) from None
        except SearchRejected:
            raise HTTPException(502, detail={"code": "SEARCH_FAILED"}) from None
        except AnswerFlowError as error:
            raise HTTPException(error.status, detail={"code": error.code}) from None

        shows_excerpts = outcome.status == "sources_only"
        message = ConversationMessage(
            id=uuid4(),
            conversation_id=conversation.id,
            position=position,
            question=question,
            search_question=search_question,
            answer=outcome.answer,
            status=outcome.status,
            mode=outcome.mode,
            citations=[
                source_view(source, with_excerpt=shows_excerpts).model_dump(mode="json")
                for source in outcome.citations
            ],
            source_count=len(outcome.sources),
            searches=outcome.searches,
            expanded_terms=outcome.expanded_terms,
            usage_run_id=request_id,
            created_at=datetime.now(UTC),
        )
        try:
            await save_message(session, conversation, message)
        except IntegrityError:
            raise HTTPException(409, detail={"code": "CONVERSATION_BUSY"}) from None

    prompt_tokens, completion_tokens = usage_totals(run)
    log_event(
        logger,
        "CHAT_ANSWERED",
        request_id=request_id,
        status=outcome.status,
        total=len(outcome.citations),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )

    return message


@router.post("/{conversation_id}/messages", response_model=MessageView)
async def send_message(
    conversation_id: UUID,
    payload: MessageRequest,
    access: ProjectViewerWritable,
    session: Session,
    engine: UsageEngine,
    search: Search,
    gateway: OptionalGateway,
    settings: AppSettings,
    request: Request,
) -> MessageView:
    """
    질문에 문서 근거로 답하고 대화에 저장한 메시지를 한 번에 돌려준다.

    :param conversation_id: 대화 ID.
    :param payload: 새 질문.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 요청별 DB 세션.
    :param engine: 사용량 기록용 DB 엔진.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 Gateway 클라이언트. 답변이 꺼진 인스턴스면 None.
    :param settings: API 설정.
    :param request: 요청 ID를 읽을 요청.
    :return: 저장한 메시지.
    :raises HTTPException: 없는 대화(404)와 answer_and_store의 오류.
    """

    conversation = await owned_conversation(session, access, conversation_id)
    message = await answer_and_store(
        session,
        engine,
        search,
        gateway,
        settings,
        access,
        conversation,
        payload.question,
        UUID(request.headers["x-request-id"]),
        None,
    )

    return message_view(message)


def sse_event(name: str, data: dict[str, Any]) -> str:
    """
    Server-Sent Events 한 건을 만든다. data는 한 줄 JSON이라 줄바꿈으로 이벤트가 나뉘지 않는다.

    :param name: 이벤트 이름(delta·done·error).
    :param data: JSON으로 보낼 값.
    :return: `event:`·`data:` 줄과 빈 줄로 끝나는 이벤트 문자열.
    """

    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class ClosingStreamingResponse(StreamingResponse):
    """
    응답을 끝내면(정상 종료·브라우저 연결 끊김·오류 모두) 이벤트 생성기를 닫는 SSE 응답.

    Starlette(ASGI 2.4)는 연결이 끊기면 다음 조각을 보내다 실패한 자리에서 응답만 끝내고 생성기를
    닫지 않는다. 그러면 생성기의 finally(답변 작업 취소)가 돌지 않아 모델 호출이 끝까지 이어진다.
    """

    def __init__(self, events: AsyncGenerator[str], headers: dict[str, str]) -> None:
        """
        닫을 이벤트 생성기를 기억하고 text/event-stream 응답을 만든다.

        :param events: 보낼 SSE 이벤트 생성기. 응답이 끝나면 이 클래스가 닫는다.
        :param headers: 응답 헤더.
        :return: 없음.
        """

        super().__init__(events, media_type="text/event-stream", headers=headers)
        self.events = events

    async def stream_response(self, send: Send) -> None:
        """
        이벤트를 보낸 뒤 어떤 경우에도 생성기를 닫는다(생성기의 finally가 답변 작업을 취소한다).

        :param send: ASGI send.
        :return: 없음.
        :raises OSError: 브라우저 연결이 끊겨 보내지 못한 경우
            (Starlette가 ClientDisconnect로 바꾼다).
        """

        try:
            await super().stream_response(send)
        finally:
            await self.events.aclose()


async def wait_for_disconnect(receive: Receive) -> None:
    """
    브라우저가 연결을 끊을 때까지 기다린다.

    요청 본문은 이미 읽었으므로 다음 메시지는 연결 종료뿐이다.

    :param receive: 요청의 ASGI receive.
    :return: 없음(http.disconnect를 받으면 끝난다).
    """

    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return


async def chat_events(
    engine: AsyncEngine,
    usage_engine: AsyncEngine,
    search: ApiSearchClient,
    gateway: GatewayClient | None,
    settings: Settings,
    access: ProjectAccess,
    conversation_id: UUID,
    question: str,
    request_id: UUID,
    receive: Receive,
    running: RunningAnswers,
) -> AsyncGenerator[str]:
    """
    채팅 답변을 SSE 이벤트로 흘려보낸다: 미리 보기 글자는 delta, 저장한 메시지는 done, 실패는 error.

    응답을 보내는 동안 요청 세션은 이미 닫혀 있을 수 있어 자체 DB 세션을 연다.
    답변 처리는 별도 task로 돌리고 미리 보기 글자를 queue로 받는다.
    브라우저가 연결을 끊으면(답변 멈춤) 보낼 글자가 없을 때도 바로 알아채 task를 취소한다.
    그러면 Gateway 호출도 끊겨 다음 질문이 호출 제한(동시 1건)에 걸리지 않는다.
    사용량에는 취소로 남는다.
    답변 작업은 running에 기록해 멈춤 API가 취소·정리 완료를 기다릴 수 있게 한다. 멈춤 API가 먼저
    취소했는데 연결이 아직 살아 있으면 error(ANSWER_STOPPED)를 보낸다.
    delta는 인용 확인 전 미리 보기이며, 화면은 done의 메시지로 바꿔 보여 줘야 한다.

    :param engine: 이 스트림의 DB 세션을 여는 엔진.
    :param usage_engine: 사용량 기록 전용 엔진.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 Gateway 클라이언트. 답변이 꺼진 인스턴스면 None.
    :param settings: API 설정.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param conversation_id: 소유를 확인한 대화 ID.
    :param question: 새 질문.
    :param request_id: 요청 ID.
    :param receive: 연결 종료를 알아챌 요청의 ASGI receive.
    :param running: 진행 중인 답변 작업 기록.
    :return: SSE 이벤트 문자열을 차례로 내는 비동기 생성기. 끝나거나 닫히면 답변 작업을 취소하고
        정리를 기다린 뒤 세션을 닫는다. 작업 기록은 작업이 끝날 때 지운다.
    """

    previews: asyncio.Queue[str] = asyncio.Queue()
    disconnected = asyncio.ensure_future(wait_for_disconnect(receive))
    next_preview: asyncio.Future[str] | None = None
    async with AsyncSession(engine, expire_on_commit=False) as session:
        conversation = await owned_conversation(session, access, conversation_id)
        work = asyncio.create_task(
            answer_and_store(
                session,
                usage_engine,
                search,
                gateway,
                settings,
                access,
                conversation,
                question,
                request_id,
                previews.put,
            )
        )
        running.add(conversation_id, work)
        # 기록은 작업이 실제로 끝날 때 지운다. 응답이 먼저 끝나도 멈춤 API가 정리를 기다릴 수 있다.
        work.add_done_callback(partial(running.discard, conversation_id))
        try:
            while not work.done() or not previews.empty():
                next_preview = asyncio.ensure_future(previews.get())
                await asyncio.wait(
                    {work, next_preview, disconnected}, return_when=asyncio.FIRST_COMPLETED
                )
                if disconnected.done():
                    # 답변을 받던 브라우저가 떠났다. finally가 답변 작업을 취소한다.
                    return

                if next_preview.done():
                    yield sse_event("delta", {"text": next_preview.result()})
                else:
                    next_preview.cancel()

            if work.cancelled():
                # 멈춤 API가 이 답변을 취소했다.
                yield sse_event("error", {"code": "ANSWER_STOPPED", "status": 409})
                return

            try:
                message = work.result()
            except HTTPException as error:
                code = error.detail.get("code") if isinstance(error.detail, dict) else None
                yield sse_event("error", {"code": code, "status": error.status_code})
                return

            yield sse_event("done", message_view(message).model_dump(mode="json"))
        finally:
            disconnected.cancel()
            if next_preview is not None:
                next_preview.cancel()

            if not work.done():
                # 멈춤 API가 이미 취소했으면 다시 취소하지 않는다. 다시 취소하면 Gateway 응답을
                # 기다리는 정리가 끊겨 모델 호출 자리를 잡은 호출이 남는다.
                if work.cancelling() == 0:
                    work.cancel()
                # 연결이 끊긴 응답 task는 Starlette(anyio)가 끝날 때까지 거듭 취소한다. work를 바로
                # await하면 그 취소가 답변 작업에 전해져 Gateway 응답 대기와 사용량 저장이 끊긴다.
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(work)


@router.post("/{conversation_id}/messages/stream")
async def stream_message(
    conversation_id: UUID,
    payload: MessageRequest,
    access: ProjectViewerWritable,
    session: Session,
    engine: Engine,
    usage_engine: UsageEngine,
    search: Search,
    gateway: OptionalGateway,
    settings: AppSettings,
    running: Running,
    request: Request,
) -> StreamingResponse:
    """
    질문에 답하는 과정을 SSE(text/event-stream)로 돌려준다. 대화가 없으면 스트림을 열기 전에 404다.

    이벤트는 세 가지다.
    `delta`(`{"text"}`): 인용 확인 전 미리 보기 글자.
    `done`: 저장한 메시지(일반 API 응답과 같은 형식).
    `error`(`{"code", "status"}`): 실패.
    프록시가 버퍼링하지 않도록 X-Accel-Buffering: no를 보낸다.

    :param conversation_id: 대화 ID.
    :param payload: 새 질문.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 소유 확인에만 쓰는 요청별 DB 세션.
    :param engine: 스트림 처리 세션을 여는 DB 엔진.
    :param usage_engine: 사용량 기록 전용 DB 엔진.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 Gateway 클라이언트. 답변이 꺼진 인스턴스면 None.
    :param settings: API 설정.
    :param running: 진행 중인 답변 작업 기록(멈춤 API가 쓴다).
    :param request: 요청 ID를 읽을 요청.
    :return: SSE 스트리밍 응답.
    :raises HTTPException: 없거나 다른 사용자의 대화(404 CONVERSATION_NOT_FOUND).
    """

    await owned_conversation(session, access, conversation_id)
    events = chat_events(
        engine,
        usage_engine,
        search,
        gateway,
        settings,
        access,
        conversation_id,
        payload.question,
        UUID(request.headers["x-request-id"]),
        request.receive,
        running,
    )

    return ClosingStreamingResponse(
        events, headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.post("/{conversation_id}/messages/stop", response_model=StopView)
async def stop_message(
    conversation_id: UUID,
    access: ProjectViewer,
    session: Session,
    running: Running,
) -> StopView:
    """
    이 대화에서 진행 중인 스트림 답변을 취소하고 정리 완료를 최대 STOP_WAIT_SECONDS 기다린다.

    보관한 프로젝트에서도 멈출 수 있게 viewer 권한만 본다. 진행 중인 답변이 없으면 바로 끝난다.

    :param conversation_id: 대화 ID.
    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 소유 확인에만 쓰는 요청별 DB 세션.
    :param running: 진행 중인 답변 작업 기록.
    :return: 아직 정리 중인 답변이 있는지.
    :raises HTTPException: 없거나 다른 사용자의 대화(404 CONVERSATION_NOT_FOUND).
    """

    await owned_conversation(session, access, conversation_id)
    await release_connection(session)
    still_running = await running.stop(conversation_id, STOP_WAIT_SECONDS)

    return StopView(running=still_running)
