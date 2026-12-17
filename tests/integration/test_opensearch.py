"""
별도 OpenSearch에서 TLS·인증·Nori·영어 분석·문서 색인과 검색을 검사한다.

opensearch-test 호스트만 허용하며 folqena-test-* 인덱스만 생성하거나 변경한다.
"""

import json
import os
import re
import ssl
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from domain.search.chunk_index import (
    CHUNK_INDEX_GENERATION,
    EMBEDDING_DIMENSION,
    chunk_index_definition,
)
from provision.search_generation import alias_indexes, move_alias
from provision.search_index import (
    SearchIndexError,
    SearchIndexSettings,
    create_client,
    ensure_index,
    verify_analysis,
)

pytestmark = pytest.mark.integration


def search_request(
    path: str,
    method: str = "GET",
    body: dict[str, object] | None = None,
    authenticated: bool = True,
) -> dict[str, object]:
    """
    호스트를 고정해 테스트 OpenSearch에만 인증서 검증을 적용한 HTTPS 요청을 보낸다.

    :param path: 테스트 서버에서 호출할 절대 URL 경로.
    :param method: HTTP 요청 메서드.
    :param body: JSON으로 인코딩할 요청 본문. None이면 본문을 보내지 않는다.
    :param authenticated: True이면 테스트 클라이언트 인증서를 제시한다.
    :return: JSON 객체로 파싱한 서버 응답.
    :raises RuntimeError: 대상 호스트가 격리된 테스트 서버가 아닌 경우.
    """

    if os.environ.get("TEST_OPENSEARCH_HOST") != "opensearch-test":
        raise RuntimeError("OPENSEARCH_TEST_TARGET_REFUSED")

    resource = path.split("/")[1].split("?")[0]

    if (
        method != "GET"
        and path != "/_analyze"
        and not re.fullmatch(r"folqena-test-[a-z0-9-]+", resource)
    ):
        raise RuntimeError("OPENSEARCH_TEST_INDEX_REFUSED")

    certs = Path(os.environ["TEST_OPENSEARCH_CERTS_DIR"])
    context = ssl.create_default_context(cafile=certs / "ca.pem")

    if authenticated:
        context.load_cert_chain(certs / "client.pem", certs / "client-key.pem")

    data = None if body is None else json.dumps(body).encode("utf-8")
    port = int(os.environ.get("TEST_OPENSEARCH_PORT", "9200"))
    request = Request(
        f"https://opensearch-test:{port}{path}",
        method=method,
        data=data,
        headers={"Content-Type": "application/json"},
    )

    try:
        with urlopen(request, context=context, timeout=20) as response:
            result = json.load(response)
    except HTTPError as error:
        # 이 helper는 격리된 테스트 호스트와 합성 데이터만 사용한다.
        if error.code not in (400, 404):
            error.add_note(error.read(4096).decode("utf-8", errors="replace"))

        raise

    assert isinstance(result, dict)

    return result


def tokens(response: dict[str, object]) -> list[str]:
    """
    분석기 응답에서 token 문자열만 검증해 추출한다.

    :param response: OpenSearch analyze API의 JSON 응답.
    :return: 반환 순서대로 추출한 token 문자열 목록.
    """

    values = response["tokens"]
    assert isinstance(values, list)
    result = []

    for value in values:
        assert isinstance(value, dict)
        token = value["token"]
        assert isinstance(token, str)
        result.append(token)

    return result


def hit_ids(response: dict[str, object]) -> list[str]:
    """
    검색 응답에서 결과 문서 ID만 순서대로 검증해 추출한다.

    :param response: OpenSearch search API의 JSON 응답.
    :return: 결과 순서대로의 문서 ID 목록.
    """

    hits = response["hits"]
    assert isinstance(hits, dict)
    values = hits["hits"]
    assert isinstance(values, list)

    return [str(hit["_id"]) for hit in values]


def test_tls_authentication_nori_and_english_analysis() -> None:
    """
    인증서 없는 접근을 거부하고 설치된 Nori·영어 분석기가 실제 토큰을 만드는지 확인한다.

    :return: 없음.
    """

    index = "folqena-test-analysis"

    try:
        search_request(
            f"/{index}",
            "PUT",
            {
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
            },
        )
    except HTTPError as existing:
        assert existing.code == 400
        payload = json.load(existing)
        assert payload["error"]["type"] == "resource_already_exists_exception"

    with pytest.raises(HTTPError) as error:
        search_request("/", authenticated=False)

    assert error.value.code in (401, 403)
    assert "문서" in tokens(
        search_request(
            f"/{index}/_analyze",
            "POST",
            {
                "tokenizer": "nori_tokenizer",
                "text": "업무 문서 검색",
            },
        )
    )
    assert tokens(
        search_request(
            f"/{index}/_analyze",
            "POST",
            {
                "analyzer": "english",
                "text": "Documents searching",
            },
        )
    ) == ["document", "search"]

    with pytest.raises(HTTPError) as denied:
        search_request("/unrelated-test-index")

    assert denied.value.code == 403


def test_index_search_and_vector_plugin() -> None:
    """
    한영 텍스트와 합성 벡터를 색인하고 문서 조회·BM25·벡터 검색이 실행되는지 확인한다.

    합성 데이터만 사용하며 임베딩 모델 품질을 검증한 것으로 간주하지 않는다.

    :return: 없음.
    """

    index = "folqena-test-search"
    # 기존 테스트 인덱스만 삭제한다. 다른 이름이나 운영 서버는 helper가 허용하지 않는다.
    try:
        search_request(f"/{index}", "DELETE")
    except HTTPError as error:
        assert error.code == 404

    search_request(
        f"/{index}",
        "PUT",
        {
            "settings": {
                "index": {"number_of_shards": 1, "number_of_replicas": 0, "knn": True},
                "analysis": {
                    "analyzer": {"korean": {"type": "custom", "tokenizer": "nori_tokenizer"}},
                },
            },
            "mappings": {
                "properties": {
                    "ko": {"type": "text", "analyzer": "korean"},
                    "en": {"type": "text", "analyzer": "english"},
                    "vector": {
                        "type": "knn_vector",
                        "dimension": 3,
                        "method": {
                            "name": "hnsw",
                            "space_type": "l2",
                            "engine": "faiss",
                            "parameters": {"ef_construction": 64, "m": 8},
                        },
                    },
                }
            },
        },
    )
    search_request(
        f"/{index}/_doc/1?refresh=true",
        "PUT",
        {
            "ko": "업무 문서 검색",
            "en": "Documents searching",
            "vector": [1.0, 0.0, 0.0],
        },
    )
    result = search_request(
        f"/{index}/_search",
        "POST",
        {
            "query": {"match": {"ko": "문서"}},
        },
    )
    hits = result["hits"]
    assert isinstance(hits, dict)
    assert hits["total"]["value"] == 1
    vector = search_request(
        f"/{index}/_search",
        "POST",
        {
            "query": {"knn": {"vector": {"vector": [1.0, 0.0, 0.0], "k": 1}}},
        },
    )
    found = vector["hits"]
    assert isinstance(found, dict)
    assert found["hits"][0]["_id"] == "1"


def test_opensearch_persistence() -> None:
    """
    최초 검사에서 기록한 합성 문서를 컨테이너 재시작 뒤에도 조회할 수 있는지 확인한다.

    :return: 없음.
    """

    index = "folqena-test-persistence"
    phase = os.environ.get("TEST_PERSISTENCE_PHASE", "create")

    if phase == "create":
        try:
            search_request(
                f"/{index}",
                "PUT",
                {
                    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                },
            )
        except HTTPError as error:
            assert error.code == 400
            payload = json.load(error)
            assert payload["error"]["type"] == "resource_already_exists_exception"

        search_request(f"/{index}/_doc/keep?refresh=true", "PUT", {"value": "restart-check"})

    result = search_request(f"/{index}/_doc/keep")
    assert result["_source"] == {"value": "restart-check"}


def test_chunk_index_definition_on_real_opensearch() -> None:
    """
    운영 chunk 인덱스 정의로 테스트 인덱스를 만들고 준비 명령의 보존·불일치 거부·분석기 확인,
    정의 밖 필드 거부, 프로젝트·삭제 필터와 벡터 검색이 실제로 동작하는지 확인한다.

    합성 문구와 합성 벡터만 사용한다. 임베딩 모델 품질은 검증하지 않는다.

    :return: 없음.
    """

    index = "folqena-test-chunks-g0001"
    try:
        search_request(f"/{index}", "DELETE")
    except HTTPError as error:
        assert error.code == 404

    settings = SearchIndexSettings(
        opensearch_host="opensearch-test",
        opensearch_port=int(os.environ.get("TEST_OPENSEARCH_PORT", "9200")),
        opensearch_client_certs_dir=Path(os.environ["TEST_OPENSEARCH_CERTS_DIR"]),
    )
    definition = chunk_index_definition()

    with create_client(settings) as client:
        assert ensure_index(client, index, definition) == "created"
        assert ensure_index(client, index, definition) == "preserved"
        changed = chunk_index_definition(generation=CHUNK_INDEX_GENERATION + 1)
        with pytest.raises(SearchIndexError, match="SEARCH_INDEX_DEFINITION_MISMATCH"):
            ensure_index(client, index, changed)

        verify_analysis(client, index)

    with pytest.raises(HTTPError) as strict:
        search_request(f"/{index}/_doc/unknown", "PUT", {"unknown_field": "x"})

    assert strict.value.code == 400

    vector = [0.0] * EMBEDDING_DIMENSION
    vector[0] = 1.0
    base = {
        "document_id": "doc-1",
        "result_key": "results/doc-1.json",
        "chunk_index": 0,
        "kind": "text",
        "text": "재정 > 지방세\n지방세 징수 실적은 전년보다 증가했다.",
        "body": "지방세 징수 실적은 전년보다 증가했다.",
        "heading_path": ["재정", "지방세"],
        "source_refs": ["#/texts/3"],
        "page_nos": [1],
        "review_issue_ids": [],
        "content_sha256": "0" * 64,
        "indexed_at": "2026-11-23T00:00:00Z",
        "embedding": vector,
    }
    documents = {
        "visible": {**base, "project_id": "project-a", "deleted": False},
        "deleted": {**base, "project_id": "project-a", "deleted": True},
        "other-project": {**base, "project_id": "project-b", "deleted": False},
    }

    for document_id, source in documents.items():
        search_request(f"/{index}/_doc/{document_id}?refresh=true", "PUT", source)

    allowed = {
        "bool": {"filter": [{"term": {"project_id": "project-a"}}, {"term": {"deleted": False}}]}
    }
    keyword = search_request(
        f"/{index}/_search",
        "POST",
        {"query": {"bool": {"must": [{"match": {"text": "지방세 징수"}}], **allowed["bool"]}}},
    )
    assert hit_ids(keyword) == ["visible"]

    nearest = search_request(
        f"/{index}/_search",
        "POST",
        {"query": {"knn": {"embedding": {"vector": vector, "k": 10, "filter": allowed}}}},
    )
    assert hit_ids(nearest) == ["visible"]

    # 다시 파싱한 문서의 이전 결과 chunk만 앱 인증서의 delete_by_query로 지운다.
    # scroll을 여러 번 쓰도록 묶음 크기를 1로 둔다(scroll 권한까지 확인).
    for number in range(3):
        result_key = "results/new.json" if number == 2 else "results/old.json"
        source = {**base, "project_id": "project-a", "deleted": False, "chunk_index": number}
        search_request(
            f"/{index}/_doc/reparsed-{number}?refresh=true",
            "PUT",
            {**source, "document_id": "doc-reparsed", "result_key": result_key},
        )

    stale = {
        "bool": {
            "filter": [{"term": {"document_id": "doc-reparsed"}}],
            "must_not": [{"term": {"result_key": "results/new.json"}}],
        }
    }
    deleted = search_request(
        f"/{index}/_delete_by_query?refresh=true&conflicts=proceed&scroll_size=1",
        "POST",
        {"query": stale},
    )
    assert deleted["deleted"] == 2
    remaining = search_request(
        f"/{index}/_search", "POST", {"query": {"term": {"document_id": "doc-reparsed"}}}
    )
    assert hit_ids(remaining) == ["reparsed-2"]

    # 검색 데이터를 남긴 삭제는 임베딩을 다시 계산하지 않고(pipeline 끔) 삭제 표시만 바꾼다.
    flagged = search_request(
        f"/{index}/_update_by_query?refresh=true&conflicts=proceed&pipeline=_none",
        "POST",
        {
            "query": {"term": {"document_id": "doc-reparsed"}},
            "script": {
                "source": "ctx._source.deleted = params.deleted",
                "lang": "painless",
                "params": {"deleted": True},
            },
        },
    )
    assert flagged["updated"] == 1
    hidden = search_request(
        f"/{index}/_search",
        "POST",
        {
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"document_id": "doc-reparsed"}},
                        *allowed["bool"]["filter"][1:],
                    ]
                }
            }
        },
    )
    assert hit_ids(hidden) == []


def test_generation_alias_moves_in_one_request() -> None:
    """
    세대 전환 명령의 alias 조회·이동이 이전 인덱스를 빼고 새 인덱스를 한 요청에서 붙이는지,
    다시 옮겨도 결과가 같은지 확인한다.

    테스트 전용 이름(`folqena-test-gen`)만 쓰며 운영 alias·인덱스를 건드리지 않는다.

    :return: 없음.
    """

    alias = "folqena-test-gen"
    old_index = f"{alias}-g0001"
    new_index = f"{alias}-g0002"

    for index in (old_index, new_index):
        try:
            search_request(f"/{index}", "DELETE")
        except HTTPError as error:
            assert error.code == 404

        search_request(f"/{index}", "PUT", {"settings": {"number_of_replicas": 0}})

    settings = SearchIndexSettings(
        opensearch_host="opensearch-test",
        opensearch_port=int(os.environ.get("TEST_OPENSEARCH_PORT", "9200")),
        opensearch_client_certs_dir=Path(os.environ["TEST_OPENSEARCH_CERTS_DIR"]),
    )
    try:
        with create_client(settings) as client:
            assert alias_indexes(client, alias) == set()
            move_alias(client, alias, set(), old_index)
            assert alias_indexes(client, alias) == {old_index}

            move_alias(client, alias, {old_index}, new_index)
            assert alias_indexes(client, alias) == {new_index}
            move_alias(client, alias, set(), new_index)
            assert alias_indexes(client, alias) == {new_index}
    finally:
        for index in (old_index, new_index):
            search_request(f"/{index}", "DELETE")
