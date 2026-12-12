"""
인증된 프로젝트의 문서 chunk를 키워드·벡터·hybrid 방식으로 검색하는 API를 제공한다.

결과는 OpenSearch 후보 단계의 프로젝트·삭제 필터와 PostgreSQL 재확인을 모두 통과한 chunk만 담는다.
본문이 같은 결과는 하나로 합치고 나머지 위치를 duplicates로 함께 준다.
질의 원문과 본문은 로그에 남기지 않는다.
"""

import logging
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.dependencies.auth import ProjectAccess, ProjectViewerOrKey
from api.dependencies.database import get_session, get_usage_engine
from api.dependencies.search import get_search_client
from api.services.search import (
    SearchMode,
    build_search_body,
    collapse_same_content,
    verified_hits,
)
from api.services.synonyms import synonym_terms
from api.services.usage import track_run
from domain.common.logging import log_event
from domain.search.chunk_index import CHUNK_INDEX_ALIAS
from domain.search.client import SearchClient, SearchRejected, SearchUnavailable

router = APIRouter(prefix="/api/projects/{project_id}", tags=["search"])
logger = logging.getLogger("folqena.api.search")
Session = Annotated[AsyncSession, Depends(get_session)]
Search = Annotated[SearchClient, Depends(get_search_client)]
# 사용량 기록 전용 풀(요청 세션과 다른 풀)의 엔진.
Engine = Annotated[AsyncEngine, Depends(get_usage_engine)]


class SearchRequest(BaseModel):
    """
    검색 질의·방식·결과 수를 제한해 받는다. 프로젝트는 인증에서만 정한다.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)
    mode: SearchMode = "hybrid"
    size: int = Field(default=10, ge=1, le=20)


class DuplicateLocation(BaseModel):
    """
    대표 결과와 본문이 같은 다른 chunk의 위치(문서·chunk 순번·페이지)를 반환한다.
    """

    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    filename: str
    chunk_index: int
    page_nos: list[int]


class SearchResult(BaseModel):
    """
    검색된 chunk 하나의 출처(문서·페이지·원래 항목 참조)·본문·검토 사유·점수를 반환한다.
    """

    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    filename: str
    document_status: Literal["succeeded", "needs_review"]
    chunk_index: int
    kind: Literal["text", "table"]
    heading_path: list[str]
    body: str
    page_nos: list[int]
    source_refs: list[str]
    review_issue_ids: list[str]
    score: float
    duplicates: list[DuplicateLocation]


class SearchResponse(BaseModel):
    """
    적용한 검색 방식과 점수 순 결과 목록을 반환한다.
    """

    model_config = ConfigDict(extra="forbid")
    mode: SearchMode
    results: list[SearchResult]


@router.post("/search", response_model=SearchResponse)
async def search_chunks(
    payload: SearchRequest,
    session: Session,
    engine: Engine,
    access: ProjectViewerOrKey,
    search: Search,
    request: Request,
) -> SearchResponse:
    """
    인증된 프로젝트의 chunk를 검색하고 DB 상태로 확인한 결과만 반환한다.

    실행 한 건을 사용량 기록에 남긴다.
    질의 임베딩은 OpenSearch 안에서 계산해 토큰을 기록하지 않는다.

    :param payload: 검증한 질의·방식·결과 수.
    :param session: 요청별 DB 세션.
    :param engine: 사용량 기록용 DB 엔진.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param search: 공유 OpenSearch 클라이언트.
    :param request: 요청 ID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 검색 방식과 결과 목록.
    :raises HTTPException: OpenSearch를 잠시 쓸 수 없거나 임베딩 모델이 준비 중인 경우(503,
        SEARCH_UNAVAILABLE), 검색 요청이 거부된 경우(502, SEARCH_FAILED).
    """

    request_id = UUID(request.headers["x-request-id"])
    return await run_search(payload, session, engine, access, search, request_id)


async def run_search(
    payload: SearchRequest,
    session: AsyncSession,
    engine: AsyncEngine,
    access: ProjectAccess,
    search: SearchClient,
    request_id: UUID,
) -> SearchResponse:
    """
    검색 본체: 동의어를 더해 OpenSearch에 묻고, DB로 다시 확인한 결과를 같은 본문끼리 합친다.

    HTTP 검색 경로와 MCP 검색 도구가 함께 쓴다. 실행 한 건을 사용량 기록에 남긴다.
    OpenSearch를 부르기 전에 세션의 읽기 transaction을 commit해 DB 연결을 돌려준다.

    :param payload: 검증한 질의·방식·결과 수.
    :param session: 요청별 DB 세션.
    :param engine: 사용량 기록용 DB 엔진.
    :param access: 확인한 프로젝트 접근(세션 또는 API 키).
    :param search: 공유 OpenSearch 클라이언트.
    :param request_id: 요청 ID(사용량·로그 상관 ID).
    :return: 검색 방식과 결과 목록.
    :raises HTTPException: 검색 불가(503 SEARCH_UNAVAILABLE)·거부(502 SEARCH_FAILED).
    """

    project = access.project_id
    started = time.monotonic()
    extra_terms = await synonym_terms(session, project, payload.query)
    body = build_search_body(payload.query, payload.mode, project, extra_terms)
    # 지금까지는 읽기만 했으므로 transaction을 끝내 연결을 풀에 돌려준다.
    # OpenSearch 응답을 기다리는 동안 연결을 쥐면 동시 검색 수가 DB 연결 풀 크기에 묶인다.
    # verified_hits는 새 transaction으로 읽는다.
    await session.commit()

    async with track_run(engine, project, request_id, "search", access.user_id):
        try:
            hits = await search.search(CHUNK_INDEX_ALIAS, body)
        except SearchUnavailable:
            raise HTTPException(503, detail={"code": "SEARCH_UNAVAILABLE"}) from None
        except SearchRejected:
            raise HTTPException(502, detail={"code": "SEARCH_FAILED"}) from None

        verified = await verified_hits(session, project, hits)

    results: list[SearchResult] = []
    for group in collapse_same_content(verified, payload.size):
        source = group.hit["_source"]
        document = group.document
        duplicates = [
            DuplicateLocation(
                document_id=other.id,
                filename=other.filename,
                chunk_index=other_hit["_source"]["chunk_index"],
                page_nos=other_hit["_source"]["page_nos"],
            )
            for other_hit, other in group.duplicates
        ]
        results.append(
            SearchResult(
                document_id=document.id,
                filename=document.filename,
                document_status=document.status,
                chunk_index=source["chunk_index"],
                kind=source["kind"],
                heading_path=source["heading_path"],
                body=source["body"],
                page_nos=source["page_nos"],
                source_refs=source["source_refs"],
                review_issue_ids=source["review_issue_ids"],
                score=group.hit["_score"],
                duplicates=duplicates,
            )
        )

    log_event(
        logger,
        "SEARCH_COMPLETED",
        request_id=request_id,
        stage=payload.mode,
        total=len(results),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )

    return SearchResponse(mode=payload.mode, results=results)
