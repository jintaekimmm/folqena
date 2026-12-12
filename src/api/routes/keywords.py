"""
인증된 프로젝트의 문서에서 질의와 관련된 용어(연관 키워드)를 찾는 API를 제공한다.

- `POST /api/keywords`: 문서 용어만 돌려준다. 모델을 호출하지 않는다.
- `POST /api/keywords/suggestions`: 같은 근거 chunk로 LLM 제안 용어·한영 대응어를 받아 문서 근거와
  대조한다. Gateway가 켜진(답변 사용) 인스턴스에서만 쓸 수 있다.

두 API 모두 검색과 같은 권한 필터·DB 재확인을 거친 chunk만 쓴다.
질의·본문·용어는 로그에 남기지 않는다.
"""

import asyncio
import logging
import time
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.config import Settings
from api.dependencies.answers import get_gateway_client
from api.dependencies.auth import (
    ProjectViewerOrKey,
)
from api.dependencies.database import get_session, get_usage_engine
from api.dependencies.search import get_search_client
from api.dependencies.settings import get_settings
from api.services.db_session import release_connection
from api.services.gateway import (
    ChatResult,
    GatewayClient,
    GatewayRateLimited,
    GatewayUnavailable,
)
from api.services.keywords import (
    CANDIDATE_TERM_FACTOR,
    KEYWORD_SOURCE_CHUNKS,
    SUGGESTION_MAX_TOKENS,
    CheckedSuggestion,
    DocumentTerm,
    TermEvidence,
    build_suggestion_messages,
    build_term_body,
    check_suggestions,
    frequent_terms,
    parse_suggestions,
    plain_text,
    select_document_terms,
    strip_repeated_lines,
)
from api.services.model_catalog import project_choice
from api.services.search import Verified, build_search_body, verified_hits
from api.services.synonyms import synonym_terms
from api.services.usage import RunTracker, track_run
from domain.common.logging import log_event
from domain.search.chunk_index import CHUNK_INDEX_ALIAS, KOREAN_ENGLISH_ANALYZER
from domain.search.client import SearchClient, SearchRejected, SearchUnavailable

router = APIRouter(prefix="/api/projects/{project_id}", tags=["keywords"])
logger = logging.getLogger("folqena.api.keywords")
Session = Annotated[AsyncSession, Depends(get_session)]
Search = Annotated[SearchClient, Depends(get_search_client)]
Gateway = Annotated[GatewayClient, Depends(get_gateway_client)]
# 사용량 기록 전용 풀(요청 세션과 다른 풀)의 엔진.
Engine = Annotated[AsyncEngine, Depends(get_usage_engine)]
AppSettings = Annotated[Settings, Depends(get_settings)]


class KeywordRequest(BaseModel):
    """
    연관 키워드 질의와 반환할 용어 수다. 정의 밖 필드(프로젝트 지정 등)는 거부한다.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)
    size: int = Field(default=15, ge=1, le=30)


class EvidenceView(BaseModel):
    """
    용어가 글자 그대로 나온 chunk 위치다.
    """

    document_id: UUID
    filename: str
    chunk_index: int
    page_nos: list[int]


class DocumentTermView(BaseModel):
    """
    문서에서 고른 용어다. score는 통계 점수이며 사실 관계의 강도가 아니다.

    basis가 distinctive면 프로젝트 전체보다 근거 문단에 유난히 많은 용어(전경·배경 비교 점수),
    frequent면 근거 문단 여러 곳에 자주 나온 용어(나온 문단 비율)다.
    """

    term: str
    origin: Literal["document"] = "document"
    basis: Literal["distinctive", "frequent"]
    score: float
    chunk_count: int
    evidence: list[EvidenceView]


class KeywordResponse(BaseModel):
    """
    문서 용어 목록과 용어를 뽑은 근거 chunk 수다.
    """

    model_config = ConfigDict(extra="forbid")
    source_chunks: int
    terms: list[DocumentTermView]


class SuggestionView(BaseModel):
    """
    LLM이 제안한 용어다. in_documents가 False면 근거 chunk에 없는 새 용어다.
    """

    term: str
    origin: Literal["llm"] = "llm"
    counterpart: str | None
    reason: str
    in_documents: bool
    evidence: list[EvidenceView]


class SuggestionUsage(BaseModel):
    """
    LLM 제안 호출의 토큰 사용량이다. 관측하지 못하면 None이다.
    """

    prompt_tokens: int | None
    completion_tokens: int | None


class SuggestionResponse(BaseModel):
    """
    LLM 제안 목록과 근거 chunk 수·사용량이다.
    """

    model_config = ConfigDict(extra="forbid")
    source_chunks: int
    suggestions: list[SuggestionView]
    usage: SuggestionUsage


def evidence_views(evidence: list[TermEvidence]) -> list[EvidenceView]:
    """
    근거 위치를 응답 형식으로 바꾼다.

    :param evidence: 서비스가 찾은 근거 위치.
    :return: 응답용 근거 목록.
    """

    return [
        EvidenceView(
            document_id=item.document_id,
            filename=item.filename,
            chunk_index=item.chunk_index,
            page_nos=item.page_nos,
        )
        for item in evidence
    ]


async def source_chunks(
    session: AsyncSession, project: UUID, search: SearchClient, query: str
) -> list[Verified]:
    """
    hybrid 검색 후 DB 확인을 통과한 상위 chunk를 고른다.

    :param session: 요청별 DB 세션.
    :param project: 인증된 프로젝트.
    :param search: 공유 OpenSearch 클라이언트.
    :param query: 사용자 질의.
    :return: 점수 순 최대 KEYWORD_SOURCE_CHUNKS개의 (hit, 문서) 목록.
    :raises HTTPException: 검색 불가(503 SEARCH_UNAVAILABLE)·검색 거부(502 SEARCH_FAILED).
    """

    try:
        extra_terms = await synonym_terms(session, project, query)
        body = build_search_body(query, "hybrid", project, extra_terms)
        # OpenSearch를 기다리는 동안 DB 연결을 쥐지 않는다.
        await release_connection(session)
        hits = await search.search(CHUNK_INDEX_ALIAS, body)
    except SearchUnavailable:
        raise HTTPException(503, detail={"code": "SEARCH_UNAVAILABLE"}) from None
    except SearchRejected:
        raise HTTPException(502, detail={"code": "SEARCH_FAILED"}) from None

    verified = await verified_hits(session, project, hits)
    # 이어지는 용어 집계·모델 호출을 기다리는 동안 DB 연결을 쥐지 않는다.
    await release_connection(session)

    return verified[:KEYWORD_SOURCE_CHUNKS]


async def term_buckets(
    search: SearchClient,
    chunk_ids: list[str],
    project: UUID,
    size: int,
    filter_duplicates: bool,
) -> list[dict[str, Any]]:
    """
    전경 chunk의 significant_text 후보 용어를 점수 순으로 읽는다.

    :param search: 공유 OpenSearch 클라이언트.
    :param chunk_ids: 전경 chunk 문서 ID.
    :param project: 인증된 프로젝트.
    :param size: 고를 후보 수.
    :param filter_duplicates: 반복 문구를 빼고 셀지 여부.
    :return: significant_text buckets.
    """

    body = build_term_body(chunk_ids, project, size, filter_duplicates)
    aggregations = await search.aggregate(CHUNK_INDEX_ALIAS, body)
    buckets: list[dict[str, Any]] = aggregations.get("terms", {}).get("buckets", [])

    return buckets


async def document_terms(
    search: SearchClient, project: UUID, query: str, size: int, sources: list[Verified]
) -> list[DocumentTerm]:
    """
    전경 chunk에서 문서 용어 후보를 세고 질의 토큰·근거 없는 용어를 빼 고른다.

    반복 문구 제거로 후보가 요청 수보다 적게 남으면 제거 없이 다시 센다. 그래도 요청 수보다 적으면
    (문서가 적어 비교할 배경이 없는 경우) 근거 문단에 자주 나온 용어로 채운다.

    :param search: 공유 OpenSearch 클라이언트.
    :param project: 인증된 프로젝트.
    :param query: 사용자 질의.
    :param size: 반환할 최대 용어 수.
    :param sources: DB 확인을 통과한 전경 chunk.
    :return: 근거가 있는 문서 용어 목록.
    :raises HTTPException: 검색 불가(503 SEARCH_UNAVAILABLE)·검색 거부(502 SEARCH_FAILED).
    """

    chunk_ids = [hit["_id"] for hit, _ in sources]
    candidate_size = size * CANDIDATE_TERM_FACTOR

    try:
        buckets = await term_buckets(search, chunk_ids, project, candidate_size, True)
        if len(buckets) < size:
            buckets = await term_buckets(search, chunk_ids, project, candidate_size, False)

        query_tokens = await search.analyze(CHUNK_INDEX_ALIAS, KOREAN_ENGLISH_ANALYZER, query)
        selected = select_document_terms(buckets, sources, set(query_tokens), size)
        if len(selected) < size:
            # 문서가 적으면 비교할 배경이 없어 두드러진 용어가 부족하다. 자주 나온 용어로 채운다.
            # 표 HTML 태그를 빼고, 머리말·꼬리말처럼 여러 문단에 똑같이 나오는 줄도 빼고 센다.
            bodies = strip_repeated_lines(
                [plain_text(hit["_source"]["body"]) for hit, _ in sources]
            )
            chunk_tokens = await asyncio.gather(
                *(
                    search.analyze(CHUNK_INDEX_ALIAS, KOREAN_ENGLISH_ANALYZER, body)
                    for body in bodies
                )
            )
            excluded = set(query_tokens) | {term.term for term in selected}
            selected += frequent_terms(list(chunk_tokens), sources, excluded, size - len(selected))
    except SearchUnavailable:
        raise HTTPException(503, detail={"code": "SEARCH_UNAVAILABLE"}) from None
    except SearchRejected:
        raise HTTPException(502, detail={"code": "SEARCH_FAILED"}) from None

    return selected


async def suggestion_model(
    gateway: GatewayClient,
    model: str,
    messages: list[dict[str, str]],
    project: UUID,
    request_id: UUID,
    run: RunTracker,
) -> ChatResult:
    """
    제안 모델을 한 번 부르고 성공·실패 시도를 실행 기록에 더한다.

    :param gateway: 공유 모델 Gateway 클라이언트.
    :param model: 부를 Gateway 공개 모델 이름.
    :param messages: 시스템·사용자 메시지.
    :param project: 인증된 프로젝트.
    :param request_id: API 요청 ID.
    :param run: 실행 기록 추적기.
    :return: 모델 응답과 사용량.
    :raises HTTPException: 모델 불가(503 KEYWORD_MODEL_UNAVAILABLE)·호출 제한
        (429 KEYWORD_RATE_LIMITED).
    """

    started = time.monotonic()
    try:
        result = await gateway.chat(messages, SUGGESTION_MAX_TOKENS, project, request_id, model)
    except GatewayRateLimited:
        elapsed = round((time.monotonic() - started) * 1000)
        run.add_failed_call(model, "KEYWORD_RATE_LIMITED", elapsed)
        raise HTTPException(429, detail={"code": "KEYWORD_RATE_LIMITED"}) from None
    except GatewayUnavailable:
        elapsed = round((time.monotonic() - started) * 1000)
        run.add_failed_call(model, "KEYWORD_MODEL_UNAVAILABLE", elapsed)
        raise HTTPException(503, detail={"code": "KEYWORD_MODEL_UNAVAILABLE"}) from None

    run.add_call(result)

    return result


@router.post("/keywords", response_model=KeywordResponse)
async def find_keywords(
    payload: KeywordRequest,
    session: Session,
    engine: Engine,
    access: ProjectViewerOrKey,
    search: Search,
    request: Request,
) -> KeywordResponse:
    """
    질의와 관련된 문서 용어를 근거와 함께 돌려준다. 실행 한 건을 사용량 기록에 남긴다.

    :param payload: 검증한 질의·용어 수.
    :param session: 요청별 DB 세션.
    :param engine: 사용량 기록용 DB 엔진.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param search: 공유 OpenSearch 클라이언트.
    :param request: 요청 ID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 근거 chunk 수와 문서 용어 목록. 관련 chunk가 없으면 빈 목록.
    :raises HTTPException: 검색 불가(503 SEARCH_UNAVAILABLE)·검색 거부(502 SEARCH_FAILED).
    """

    project = access.project_id
    started = time.monotonic()
    request_id = UUID(request.headers["x-request-id"])

    async with track_run(engine, project, request_id, "keywords", access.user_id):
        sources = await source_chunks(session, project, search, payload.query)
        terms: list[DocumentTerm] = []
        if sources:
            terms = await document_terms(search, project, payload.query, payload.size, sources)

    log_event(
        logger,
        "KEYWORDS_COMPLETED",
        request_id=request_id,
        total=len(terms),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )

    return KeywordResponse(
        source_chunks=len(sources),
        terms=[
            DocumentTermView(
                term=term.term,
                basis="frequent" if term.basis == "frequent" else "distinctive",
                score=term.score,
                chunk_count=term.chunk_count,
                evidence=evidence_views(term.evidence),
            )
            for term in terms
        ],
    )


@router.post("/keywords/suggestions", response_model=SuggestionResponse)
async def suggest_keywords(
    payload: KeywordRequest,
    session: Session,
    engine: Engine,
    access: ProjectViewerOrKey,
    search: Search,
    gateway: Gateway,
    settings: AppSettings,
    request: Request,
) -> SuggestionResponse:
    """
    상위 근거 chunk를 자료로 LLM 제안 용어·대응어를 받고 문서 근거와 대조한다.

    실행 한 건과 모델 호출 시도를 사용량 기록에 남긴다(실패 포함).

    :param payload: 검증한 질의. size는 쓰지 않는다(제안은 최대 10개).
    :param session: 요청별 DB 세션.
    :param engine: 사용량 기록용 DB 엔진.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param search: 공유 OpenSearch 클라이언트.
    :param gateway: 공유 모델 Gateway 클라이언트.
    :param settings: API 설정(env 기본 답변 모델 이름).
    :param request: 요청 ID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 근거 chunk 수·제안 목록·사용량. 관련 chunk가 없으면 모델을 호출하지 않는다.
    :raises HTTPException: 검색 불가·거부(503·502), 모델 불가(503 KEYWORD_MODEL_UNAVAILABLE),
        호출 제한(429 KEYWORD_RATE_LIMITED), 답변 모델을 아직 고르지 않음(409
        KEYWORD_MODEL_NOT_CONFIGURED).
    """

    project = access.project_id
    started = time.monotonic()
    request_id = UUID(request.headers["x-request-id"])

    async with track_run(engine, project, request_id, "keyword_suggestions", access.user_id) as run:
        sources = await source_chunks(session, project, search, payload.query)
        usage = SuggestionUsage(prompt_tokens=None, completion_tokens=None)
        checked: list[CheckedSuggestion] = []
        if sources:
            messages = build_suggestion_messages(payload.query, sources)
            model = (await project_choice(session, settings, project)).model_name
            await release_connection(session)
            if model is None:
                raise HTTPException(409, detail={"code": "KEYWORD_MODEL_NOT_CONFIGURED"})

            result = await suggestion_model(gateway, model, messages, project, request_id, run)
            usage = SuggestionUsage(
                prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens
            )
            checked = check_suggestions(parse_suggestions(result.content), sources)

    log_event(
        logger,
        "KEYWORD_SUGGESTIONS_COMPLETED",
        request_id=request_id,
        total=len(checked),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )

    return SuggestionResponse(
        source_chunks=len(sources),
        suggestions=[
            SuggestionView(
                term=item.suggestion.term,
                counterpart=item.suggestion.counterpart,
                reason=item.suggestion.reason,
                in_documents=bool(item.evidence),
                evidence=evidence_views(item.evidence),
            )
            for item in checked
        ],
        usage=usage,
    )
