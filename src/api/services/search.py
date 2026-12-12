"""
인증된 프로젝트의 chunk 검색 질의를 만들고, OpenSearch 결과를 PostgreSQL 상태로 다시 확인한다.

- 권한 범위(project_id)와 삭제 상태(deleted) 필터를 키워드·벡터 후보 단계에 모두 넣는다.
- 결과 문서가 같은 프로젝트이고 삭제되지 않았으며 완료·검토 필요 상태이고
  chunk가 문서의 현재 결과로 만든 것일 때만
  반환한다. 색인 정리가 늦거나 실패해도 다른 프로젝트·이전 결과·처리 중 문서가 노출되지 않는다.
- 확인을 통과한 결과 중 본문 해시(content_sha256)가 같은 chunk는 점수가 가장 높은 하나로 합치고,
  나머지 위치(문서·chunk·페이지)를 함께 돌려준다. 같은 파일을 여러 번 올렸거나 문서 안에 같은 문구가
  반복돼도 결과와 RAG 문맥에 같은 내용이 두 번 들어가지 않는다. 색인 데이터는 문서별로 그대로 둔다.
- 검색 방식은 hybrid(키워드 BM25 + 벡터, 점수 정규화 가중 결합), vector, keyword 중 하나다.
  결합과 neural 기본 모델은 인덱스의 기본 검색 pipeline이 적용한다.
"""

from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.models import Document

SearchMode = Literal["hybrid", "vector", "keyword"]
SEARCHABLE_STATUSES = ("succeeded", "needs_review")
# 키워드·벡터 각각에서 hybrid 결합에 넣는 후보 수. 검색 평가와 같은 값이다.
# DB 확인에서 빠지거나 같은 내용으로 합쳐지는 결과를 감안해, 방식과 관계없이 이만큼 가져온다.
# 중복이 이보다 많으면 요청 수보다 적은 결과가 나올 수 있다.
CANDIDATE_DEPTH = 50
SOURCE_FIELDS = [
    "document_id",
    "result_key",
    "chunk_index",
    "kind",
    "heading_path",
    "body",
    "page_nos",
    "source_refs",
    "review_issue_ids",
    "content_sha256",
]


def candidate_filters(project_id: UUID) -> list[dict[str, Any]]:
    """
    검색 후보를 인증된 프로젝트의 삭제되지 않은 chunk로 제한하는 필터를 만든다.

    :param project_id: 인증 의존성이 반환한 프로젝트.
    :return: bool filter 절 목록.
    """

    return [{"term": {"project_id": str(project_id)}}, {"term": {"deleted": False}}]


def build_search_body(
    query: str,
    mode: SearchMode,
    project_id: UUID,
    extra_terms: Sequence[str] = (),
    query_vector: Sequence[float] | None = None,
) -> dict[str, Any]:
    """
    검색 방식에 맞는 OpenSearch 검색 요청 본문을 만든다.

    extra_terms(동의어·검색어 확장)는 키워드 검색에만 "또는" 조건으로 덧붙인다. 질의 단어가 문서에
    없어도 덧붙인 말로 찾을 수 있다. 의미(벡터) 검색은 원래 질의만 쓴다.

    :param query: 사용자 질의.
    :param mode: hybrid, vector, keyword 중 하나.
    :param project_id: 인증된 프로젝트.
    :param extra_terms: 키워드 검색에 덧붙일 말.
    :param query_vector: 미리 만든 질문 임베딩. None이면 OpenSearch가 질문 문장으로 만든다(neural).
        있으면 같은 k·필터의 knn 절로 검색한다.
    :return: 후보 CANDIDATE_DEPTH개를 가져오는 검색 요청 본문. 임베딩 벡터는 응답에 넣지 않는다.
    """

    filters = candidate_filters(project_id)
    keyword_clauses: list[dict[str, Any]] = [{"match": {"text": query}}]

    if extra_terms:
        # 덧붙인 말은 원래 질의보다 조금 낮게 센다.
        keyword_clauses.append({"match": {"text": {"query": " ".join(extra_terms), "boost": 0.8}}})

    keyword = {"bool": {"should": keyword_clauses, "minimum_should_match": 1, "filter": filters}}
    vector_filter = {"bool": {"filter": filters}}
    vector: dict[str, Any]
    if query_vector is None:
        vector = {
            "neural": {
                "embedding": {"query_text": query, "k": CANDIDATE_DEPTH, "filter": vector_filter}
            }
        }
    else:
        vector = {
            "knn": {
                "embedding": {
                    "vector": list(query_vector),
                    "k": CANDIDATE_DEPTH,
                    "filter": vector_filter,
                }
            }
        }

    if mode == "keyword":
        search_query: dict[str, Any] = keyword
    elif mode == "vector":
        search_query = vector
    else:
        search_query = {
            "hybrid": {"pagination_depth": CANDIDATE_DEPTH, "queries": [keyword, vector]}
        }

    return {"size": CANDIDATE_DEPTH, "_source": SOURCE_FIELDS, "query": search_query}


Verified = tuple[dict[str, Any], Document]


class CollapsedHit:
    """
    같은 본문을 가진 결과 묶음이다. 대표(점수가 가장 높은 것)와 나머지 위치를 보관한다.
    """

    def __init__(self, hit: dict[str, Any], document: Document) -> None:
        """
        대표 결과로 묶음을 시작한다.

        :param hit: 대표 OpenSearch hit.
        :param document: 대표 결과의 문서 행.
        :return: 없음.
        """

        self.hit = hit
        self.document = document
        self.duplicates: list[Verified] = []


async def verified_hits(
    session: AsyncSession, project_id: UUID, hits: list[dict[str, Any]]
) -> list[Verified]:
    """
    검색 결과 중 DB 상태로 확인한 chunk만 점수 순서대로 남긴다.

    :param session: 요청별 DB 세션.
    :param project_id: 인증된 프로젝트.
    :param hits: OpenSearch hit 목록.
    :return: (hit, 문서 행) 목록. 같은 프로젝트·검색 가능 상태·현재 결과인 것만 담는다.
    """

    document_ids = {UUID(hit["_source"]["document_id"]) for hit in hits}
    if not document_ids:
        return []

    rows = await session.scalars(
        select(Document).where(
            Document.id.in_(document_ids),
            Document.project_id == project_id,
            Document.status.in_(SEARCHABLE_STATUSES),
            Document.deleted_at.is_(None),
        )
    )

    return keep_current_hits(hits, {document.id: document for document in rows})


def keep_current_hits(
    hits: list[dict[str, Any]], documents: dict[UUID, Document]
) -> list[Verified]:
    """
    DB에서 확인한 문서의 현재 결과로 만든 chunk만 점수 순서대로 남긴다.

    :param hits: OpenSearch hit 목록.
    :param documents: 같은 프로젝트·검색 가능 상태로 확인한 문서(ID별).
    :return: (hit, 문서 행) 목록.
    """

    verified: list[Verified] = []
    for hit in hits:
        document = documents.get(UUID(hit["_source"]["document_id"]))
        if document is None or document.result_key != hit["_source"]["result_key"]:
            continue

        verified.append((hit, document))

    return verified


def collapse_same_content(verified: list[Verified], size: int) -> list[CollapsedHit]:
    """
    본문 해시가 같은 결과를 처음 나온(점수가 가장 높은) 결과 하나로 합친다.

    합친 결과 수가 size에 이르면 멈추되, 이미 고른 결과와 같은 내용인 나머지 위치는 계속 모은다.

    :param verified: DB 확인을 통과한 점수 순 결과.
    :param size: 반환할 최대 결과 수.
    :return: 점수 순 결과 묶음 목록.
    """

    groups: dict[str, CollapsedHit] = {}
    for hit, document in verified:
        content = hit["_source"]["content_sha256"]
        group = groups.get(content)
        if group is not None:
            group.duplicates.append((hit, document))
        elif len(groups) < size:
            groups[content] = CollapsedHit(hit, document)

    return list(groups.values())
