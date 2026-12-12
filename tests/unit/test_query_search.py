"""
API 검색 클라이언트의 질의 임베딩 캐시를 검사한다.

- 처음 보는 질문은 alias·검색 pipeline으로 현재 세대 인덱스와 질의 모델을 찾고, 예측 API로 벡터를
  받아 그 인덱스를 knn으로 검색한다(권한 필터 그대로).
- 같은 질문은 예측 없이 저장한 벡터로 검색하고, 다른 모델·넘친 항목은 다시 예측한다.
- 키워드 검색과 캐시를 끈 경우는 지금처럼 alias를 neural로 검색한다.
- alias·pipeline·예측 응답이 올바르지 않으면 SearchRejected로 거부한다.
OpenSearch에 접속하지 않고 httpx MockTransport로 응답을 정한다.
"""

import json
from typing import Any
from uuid import uuid4

import httpx
import pytest

from api.services.query_search import ApiSearchClient, QueryEmbeddings
from domain.search.chunk_index import CHUNK_INDEX_ALIAS
from domain.search.client import SearchRejected

INDEX = f"{CHUNK_INDEX_ALIAS}-g0002"
PIPELINE = f"{INDEX}-search"
MODEL = "model-a"
VECTOR = [0.25, -0.5, 1.0]


class FakeOpenSearch:
    """
    alias·검색 pipeline·예측·검색 요청에 정해 둔 응답을 주고 받은 요청을 기록하는 처리기다.
    """

    def __init__(self, model: str = MODEL, pipeline: dict[str, Any] | None = None) -> None:
        """
        응답에 쓸 모델 ID와 검색 pipeline 정의를 정한다.

        :param model: pipeline이 가리킬 질의 모델 ID.
        :param pipeline: 검색 pipeline 정의. None이면 model을 기본 모델로 둔 정의를 쓴다.
        :return: 없음.
        """

        default = {"request_processors": [{"neural_query_enricher": {"default_model_id": model}}]}
        self.pipeline = default if pipeline is None else pipeline
        self.requests: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """
        경로에 맞는 응답을 돌려준다.

        :param request: MockTransport가 넘긴 요청.
        :return: 정해 둔 JSON 응답.
        """

        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.requests.append((request.method, path, body))

        if path == f"/{CHUNK_INDEX_ALIAS}/_alias":
            return httpx.Response(200, json={INDEX: {"aliases": {CHUNK_INDEX_ALIAS: {}}}})
        if path == f"/_search/pipeline/{PIPELINE}":
            return httpx.Response(200, json={PIPELINE: self.pipeline})
        if path.startswith("/_plugins/_ml/_predict/text_embedding/"):
            return httpx.Response(200, json={"inference_results": [{"output": [{"data": VECTOR}]}]})
        if path.endswith("/_search"):
            return httpx.Response(200, json={"hits": {"hits": [{"_id": "hit-1"}]}})

        return httpx.Response(404, json={})

    def paths(self, method: str, suffix: str) -> list[str]:
        """
        기록한 요청 중 메서드와 경로 끝이 맞는 경로만 고른다.

        :param method: HTTP 메서드.
        :param suffix: 경로 끝 문자열.
        :return: 맞는 경로 목록(요청 순서).
        """

        return [path for sent, path, _ in self.requests if sent == method and path.endswith(suffix)]

    def predict_count(self) -> int:
        """
        예측 API 호출 수를 센다.

        :return: `_predict` 요청 수.
        """

        return sum("/_predict/" in path for _, path, _ in self.requests)

    def search_bodies(self) -> list[tuple[str, Any]]:
        """
        검색 요청의 경로와 본문을 고른다.

        :return: (경로, 본문) 목록.
        """

        return [(path, body) for _, path, body in self.requests if path.endswith("/_search")]


def make_client(fake: FakeOpenSearch, cache_size: int) -> ApiSearchClient:
    """
    인증서 없이 MockTransport로 응답하는 API 검색 클라이언트를 만든다.

    :param fake: 요청을 받을 가짜 OpenSearch.
    :param cache_size: 질의 임베딩 캐시 크기. 0이면 캐시를 끈다.
    :return: 검사용 클라이언트.
    """

    client = ApiSearchClient.__new__(ApiSearchClient)
    client.client = httpx.AsyncClient(
        base_url="https://search", transport=httpx.MockTransport(fake)
    )
    client.query_embeddings = QueryEmbeddings(cache_size) if cache_size > 0 else None

    return client


async def test_first_question_searches_generation_index_with_predicted_vector() -> None:
    """
    처음 보는 질문은 현재 세대 인덱스를 미리 받은 벡터의 knn으로 검색하고 권한 필터를 유지한다.

    :return: 없음.
    """

    fake = FakeOpenSearch()
    client = make_client(fake, cache_size=8)
    project = uuid4()

    hits = await client.candidates("연차 규정", "hybrid", project)

    assert [hit["_id"] for hit in hits] == ["hit-1"]
    assert fake.paths("POST", f"/_predict/text_embedding/{MODEL}")
    path, body = fake.search_bodies()[0]
    assert path == f"/{INDEX}/_search"
    vector_clause = body["query"]["hybrid"]["queries"][1]
    assert "neural" not in vector_clause
    assert vector_clause["knn"]["embedding"]["vector"] == VECTOR
    filters = vector_clause["knn"]["embedding"]["filter"]["bool"]["filter"]
    assert {"term": {"project_id": str(project)}} in filters
    assert {"term": {"deleted": False}} in filters


async def test_repeated_question_reuses_vector_and_target() -> None:
    """
    같은 질문은 예측·alias 조회 없이 저장한 벡터로 검색한다.

    :return: 없음.
    """

    fake = FakeOpenSearch()
    client = make_client(fake, cache_size=8)

    await client.candidates("연차 규정", "hybrid", uuid4())
    await client.candidates("연차 규정", "vector", uuid4())

    assert fake.predict_count() == 1
    assert len(fake.paths("GET", f"/{CHUNK_INDEX_ALIAS}/_alias")) == 1
    assert len(fake.search_bodies()) == 2


async def test_cache_evicts_least_recently_used_question() -> None:
    """
    크기를 넘으면 가장 오래 쓰지 않은 질문을 버리고, 그 질문은 다시 예측한다.

    :return: 없음.
    """

    fake = FakeOpenSearch()
    client = make_client(fake, cache_size=1)

    await client.candidates("첫 질문", "hybrid", uuid4())
    await client.candidates("둘째 질문", "hybrid", uuid4())
    await client.candidates("첫 질문", "hybrid", uuid4())

    assert fake.predict_count() == 3


async def test_vectors_are_keyed_by_model() -> None:
    """
    같은 질문이라도 모델이 다르면 저장한 벡터를 쓰지 않는다.

    :return: 없음.
    """

    fake = FakeOpenSearch()
    client = make_client(fake, cache_size=8)
    embeddings = client.query_embeddings
    assert embeddings is not None

    await embeddings.vector(client, "model-a", "연차 규정")
    await embeddings.vector(client, "model-b", "연차 규정")

    assert fake.predict_count() == 2


@pytest.mark.parametrize(("mode", "cache_size"), [("keyword", 8), ("hybrid", 0)])
async def test_keyword_or_disabled_cache_searches_alias_without_prediction(
    mode: str, cache_size: int
) -> None:
    """
    키워드 검색이나 캐시를 끈 경우는 예측 없이 alias를 검색한다(벡터는 OpenSearch가 만든다).

    :param mode: 검색 방식.
    :param cache_size: 캐시 크기.
    :return: 없음.
    """

    fake = FakeOpenSearch()
    client = make_client(fake, cache_size=cache_size)

    await client.candidates("연차 규정", "keyword" if mode == "keyword" else "hybrid", uuid4())

    assert fake.predict_count() == 0
    path, body = fake.search_bodies()[0]
    assert path == f"/{CHUNK_INDEX_ALIAS}/_search"
    assert "knn" not in json.dumps(body)


async def test_pipeline_without_query_model_is_rejected() -> None:
    """
    검색 pipeline에 질의 모델이 없으면 검색하지 않고 SearchRejected로 거부한다.

    :return: 없음.
    """

    fake = FakeOpenSearch(pipeline={"request_processors": []})
    client = make_client(fake, cache_size=8)

    with pytest.raises(SearchRejected):
        await client.candidates("연차 규정", "hybrid", uuid4())

    assert fake.search_bodies() == []
