"""
API가 쓰는 OpenSearch 클라이언트: 검색 후보를 가져올 때 같은 질문의 임베딩을 다시 계산하지 않는다.

검색 비용 대부분은 OpenSearch가 CPU로 질문 임베딩을 만드는 데 든다. 그래서 질문 벡터를 직접
받아(ML Commons 예측 API) API 프로세스 메모리에 최근 SEARCH_QUERY_CACHE_SIZE개까지 보관하고,
같은 질문이 다시 오면 저장한 벡터로 knn 검색을 한다. 처음 보는 질문은 임베딩 계산량이 같고
OpenSearch 요청이 하나(alias·pipeline 확인까지 최대 셋) 늘어난다.

정확성 제약:
- 벡터를 만든 모델과 검색할 인덱스가 어긋나지 않도록, alias가 가리키는 실제 인덱스와 그 세대
  검색 pipeline의 질의 모델을 함께 읽어(QUERY_TARGET_TTL_SECONDS 동안 재사용) 그 인덱스를 직접
  검색한다. 세대를 바꾼 직후 최대 그 시간 동안은 이전 세대 인덱스를 검색할 수 있다. 결과 문서는
  어느 경우든 DB로 다시 확인한다.
- 캐시 키는 (모델 ID, 질문 문자열)이다. 모델이 바뀌면 이전 벡터를 쓰지 않는다.
- 캐시에는 질문 문장과 벡터만 있고 권한·검색 결과는 없다. 권한 필터는 매 검색에 그대로 넣는다.
  질문 문장은 로그로 남기지 않으며 프로세스가 끝나면 사라진다.
"""

import time
from array import array
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from api.config import Settings
from api.services.search import SearchMode, build_search_body
from domain.search.chunk_index import CHUNK_INDEX_ALIAS, search_pipeline_name
from domain.search.client import SearchClient, SearchRejected

# alias가 가리키는 인덱스와 질의 모델을 다시 읽기 전까지 재사용하는 시간.
QUERY_TARGET_TTL_SECONDS = 30.0
GENERATION_INDEX_PREFIX = f"{CHUNK_INDEX_ALIAS}-g"


@dataclass(frozen=True)
class SearchTarget:
    """
    alias가 가리키는 실제 인덱스와, 그 인덱스 검색 pipeline이 질문 임베딩에 쓰는 모델이다.
    """

    index: str
    model_id: str


def generation_of(index: str) -> int:
    """
    `folqena-chunks-g0002` 형식의 인덱스 이름에서 세대 번호를 읽는다.

    :param index: alias가 가리키는 인덱스 이름.
    :return: 세대 번호.
    :raises SearchRejected: 세대 인덱스 이름 형식이 아닌 경우(SEARCH_INDEX_NAME_INVALID).
    """

    suffix = index.removeprefix(GENERATION_INDEX_PREFIX)
    is_generation_index = index.startswith(GENERATION_INDEX_PREFIX) and suffix.isdigit()
    if not is_generation_index:
        raise SearchRejected("SEARCH_INDEX_NAME_INVALID")

    return int(suffix)


def query_model_id(pipeline: dict[str, Any]) -> str:
    """
    검색 pipeline 정의에서 neural 질의의 기본 모델 ID를 찾는다.

    :param pipeline: `GET /_search/pipeline/{이름}` 응답 중 해당 pipeline 정의.
    :return: 질의 임베딩 모델 ID.
    :raises SearchRejected: 기본 모델을 정한 처리 단계가 없는 경우(SEARCH_QUERY_MODEL_NOT_FOUND).
    """

    for processor in pipeline.get("request_processors", []):
        enricher = processor.get("neural_query_enricher", {})
        model_id = enricher.get("default_model_id")
        if isinstance(model_id, str) and model_id:
            return model_id

    raise SearchRejected("SEARCH_QUERY_MODEL_NOT_FOUND")


def embedding_values(response: dict[str, Any]) -> array[float]:
    """
    ML Commons 예측 응답에서 문장 임베딩 하나를 float32 배열로 꺼낸다.

    :param response: `_predict` 응답 JSON.
    :return: 임베딩 벡터(float32). 저장 공간을 줄이려고 list 대신 array를 쓴다.
    :raises SearchRejected: 응답에 숫자 벡터가 없는 경우(SEARCH_QUERY_EMBEDDING_INVALID).
    """

    try:
        data = response["inference_results"][0]["output"][0]["data"]
    except (KeyError, IndexError, TypeError):
        raise SearchRejected("SEARCH_QUERY_EMBEDDING_INVALID") from None

    is_number_list = isinstance(data, list) and bool(data)
    is_number_list = is_number_list and all(isinstance(value, int | float) for value in data)
    if not is_number_list:
        raise SearchRejected("SEARCH_QUERY_EMBEDDING_INVALID")

    return array("f", data)


class QueryEmbeddings:
    """
    (모델 ID, 질문) → 벡터를 최근 사용 순으로 최대 max_entries개 보관하는 프로세스 메모리 캐시다.
    """

    def __init__(self, max_entries: int) -> None:
        """
        빈 캐시를 만든다.

        :param max_entries: 보관할 최대 벡터 수(1 이상).
        :return: 없음.
        """

        self.max_entries = max_entries
        self.vectors: OrderedDict[tuple[str, str], array[float]] = OrderedDict()
        self.target_value: SearchTarget | None = None
        self.target_expires_at = 0.0

    async def target(self, search: SearchClient) -> SearchTarget:
        """
        alias가 가리키는 인덱스와 그 세대의 질의 모델을 읽는다. 읽은 값은 잠시 재사용한다.

        :param search: OpenSearch 클라이언트.
        :return: 검색할 인덱스와 질의 모델.
        :raises SearchRejected: alias가 인덱스 하나를 가리키지 않거나 질의 모델을 찾지 못한 경우.
        :raises SearchUnavailable: OpenSearch에 닿지 못한 경우.
        """

        now = time.monotonic()
        if self.target_value is not None and now < self.target_expires_at:
            return self.target_value

        # 인덱스 이름 없이 `/_alias/{이름}`을 물으면 보안 플러그인이
        # 모든 인덱스 권한을 요구한다(403).
        aliases = await search.send("GET", f"/{CHUNK_INDEX_ALIAS}/_alias")
        if len(aliases) != 1:
            raise SearchRejected("SEARCH_ALIAS_INVALID")

        index = next(iter(aliases))
        pipeline_name = search_pipeline_name(generation_of(index))
        pipelines = await search.send("GET", f"/_search/pipeline/{pipeline_name}")
        if pipeline_name not in pipelines:
            raise SearchRejected("SEARCH_QUERY_MODEL_NOT_FOUND")

        self.target_value = SearchTarget(
            index=index, model_id=query_model_id(pipelines[pipeline_name])
        )
        self.target_expires_at = now + QUERY_TARGET_TTL_SECONDS

        return self.target_value

    async def vector(self, search: SearchClient, model_id: str, text: str) -> list[float]:
        """
        질문 벡터를 캐시에서 꺼내거나, 없으면 모델로 만들어 보관한다.

        :param search: OpenSearch 클라이언트.
        :param model_id: 질의 임베딩 모델 ID.
        :param text: 질문 문장(검색 요청과 같은 문자열).
        :return: 질문 임베딩.
        :raises SearchRejected: 예측 응답에 벡터가 없는 경우.
        :raises SearchUnavailable: OpenSearch에 닿지 못했거나 모델이 아직 준비되지 않은 경우.
        """

        key = (model_id, text)
        cached = self.vectors.get(key)
        if cached is not None:
            self.vectors.move_to_end(key)
            return cached.tolist()

        response = await search.send(
            "POST",
            f"/_plugins/_ml/_predict/text_embedding/{model_id}",
            json={"text_docs": [text], "target_response": ["sentence_embedding"]},
        )
        values = embedding_values(response)

        self.vectors[key] = values
        if len(self.vectors) > self.max_entries:
            self.vectors.popitem(last=False)

        return values.tolist()


class ApiSearchClient(SearchClient):
    """
    질의 임베딩 캐시를 함께 가진 API용 OpenSearch 클라이언트다. 프로세스에서 하나만 만든다.
    """

    def __init__(self, settings: Settings) -> None:
        """
        OpenSearch 연결과, 설정 크기가 1 이상이면 질의 임베딩 캐시를 만든다.

        :param settings: OpenSearch 접속과 SEARCH_QUERY_CACHE_SIZE가 있는 API 설정.
        :return: 없음.
        """

        super().__init__(settings)
        cache_size = settings.search_query_cache_size
        self.query_embeddings = QueryEmbeddings(cache_size) if cache_size > 0 else None

    async def candidates(
        self, query: str, mode: SearchMode, project_id: UUID, extra_terms: Sequence[str] = ()
    ) -> list[dict[str, Any]]:
        """
        build_search_body와 같은 조건으로 검색 후보를 가져온다.

        캐시가 꺼졌거나 키워드 검색이면 alias를 그대로 검색한다(질문 임베딩은 OpenSearch가 만든다).
        그 밖에는 질문 벡터를 캐시에서 꺼내거나 만들어, 같은 모델 세대의 인덱스를 knn으로 검색한다.

        :param query: 사용자 질의.
        :param mode: hybrid, vector, keyword 중 하나.
        :param project_id: 인증된 프로젝트.
        :param extra_terms: 키워드 검색에 덧붙일 말.
        :return: 점수 순 hit 목록.
        :raises SearchUnavailable: OpenSearch에 닿지 못했거나 모델이 준비되지 않은 경우.
        :raises SearchRejected: 요청이 거부됐거나 alias·질의 모델 설정이 올바르지 않은 경우.
        """

        if self.query_embeddings is None or mode == "keyword":
            body = build_search_body(query, mode, project_id, extra_terms)
            return await self.search(CHUNK_INDEX_ALIAS, body)

        target = await self.query_embeddings.target(self)
        vector = await self.query_embeddings.vector(self, target.model_id, query)
        body = build_search_body(query, mode, project_id, extra_terms, query_vector=vector)

        return await self.search(target.index, body)
