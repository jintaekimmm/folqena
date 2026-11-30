"""
검색 API의 질의 생성(후보 단계 권한·삭제 필터)과 DB 재확인 판정, 입력 제한을 검사한다.

OpenSearch와 DB에 접속하지 않는다. 실제 검색은 LOCAL에서 확인한다.
"""

from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from api.routes.search import SearchRequest
from api.services.search import build_search_body, collapse_same_content, keep_current_hits
from domain.models import Document

PROJECT = UUID("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d")
FILTERS = [{"term": {"project_id": str(PROJECT)}}, {"term": {"deleted": False}}]


def test_hybrid_body_filters_both_candidate_queries() -> None:
    """
    hybrid 질의의 키워드·벡터 후보 양쪽에 프로젝트·삭제 필터가 들어가고,
    벡터를 응답에서 빼는지 확인한다.

    :return: 없음.
    """

    body = build_search_body("지방세 징수", "hybrid", PROJECT)
    keyword, vector = body["query"]["hybrid"]["queries"]

    assert keyword["bool"]["filter"] == FILTERS
    assert vector["neural"]["embedding"]["filter"] == {"bool": {"filter": FILTERS}}
    assert "model_id" not in vector["neural"]["embedding"]
    assert "embedding" not in body["_source"]
    assert "content_sha256" in body["_source"]
    assert body["size"] == 50


@pytest.mark.parametrize("mode", ["vector", "keyword"])
def test_single_mode_bodies_keep_filters(mode: Any) -> None:
    """
    벡터·키워드 단독 질의도 같은 후보 필터를 쓰는지 확인한다.

    :param mode: 검사할 검색 방식.
    :return: 없음.
    """

    query = build_search_body("contract period", mode, PROJECT)["query"]

    if mode == "vector":
        assert query["neural"]["embedding"]["filter"] == {"bool": {"filter": FILTERS}}
    else:
        assert query["bool"]["filter"] == FILTERS


def hit(document: UUID, result_key: str, content: str, chunk: int) -> dict[str, Any]:
    """
    검색 결과 hit 하나를 판정에 필요한 필드만으로 만든다.

    :param document: 문서 ID.
    :param result_key: chunk를 만든 파싱 결과 위치.
    :param content: 본문 해시 대신 쓰는 구분 문자열.
    :param chunk: chunk 순번.
    :return: OpenSearch hit 형식의 dict.
    """

    return {
        "_source": {
            "document_id": str(document),
            "result_key": result_key,
            "content_sha256": content,
            "chunk_index": chunk,
        }
    }


def test_only_current_results_of_verified_documents_are_kept() -> None:
    """
    DB에서 확인되지 않은 문서와 이전 결과로 만든 chunk를 빼고 점수 순서를 지키는지 확인한다.

    :return: 없음.
    """

    current = Document(id=UUID(int=1), project_id=PROJECT, result_key="results/new.json")
    hits = [
        hit(UUID(int=2), "results/x.json", "a", 0),
        hit(UUID(int=1), "results/old.json", "b", 0),
        hit(UUID(int=1), "results/new.json", "c", 1),
    ]

    assert keep_current_hits(hits, {current.id: current}) == [(hits[2], current)]


def test_same_content_is_collapsed_into_highest_result() -> None:
    """
    본문 해시가 같은 결과를 점수가 가장 높은 하나로 합치고 나머지 위치를 모으며,
    합친 결과 수 상한 뒤에도 이미 고른 내용의 위치는 계속 모으는지 확인한다.

    :return: 없음.
    """

    first = Document(id=UUID(int=1), project_id=PROJECT, result_key="r1")
    second = Document(id=UUID(int=2), project_id=PROJECT, result_key="r2")
    verified = [
        (hit(first.id, "r1", "same", 4), first),
        (hit(first.id, "r1", "other", 7), first),
        (hit(second.id, "r2", "same", 4), second),
        (hit(first.id, "r1", "third", 9), first),
        (hit(first.id, "r1", "same", 12), first),
    ]

    groups = collapse_same_content(verified, size=2)

    assert [group.hit["_source"]["content_sha256"] for group in groups] == ["same", "other"]
    assert groups[0].duplicates == [verified[2], verified[4]]
    assert groups[1].duplicates == []


def test_search_request_limits() -> None:
    """
    빈 질의·과도한 결과 수·정의 밖 필드(프로젝트 지정 시도)를 거부하는지 확인한다.

    :return: 없음.
    """

    assert SearchRequest(query="  계약  ").query == "계약"
    with pytest.raises(ValidationError):
        SearchRequest(query="   ")

    with pytest.raises(ValidationError):
        SearchRequest(query="계약", size=21)

    with pytest.raises(ValidationError):
        SearchRequest.model_validate({"query": "계약", "project_id": str(PROJECT)})
