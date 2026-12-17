"""
검색 chunk 인덱스의 이름·alias·mapping·문서 ID 규칙을 정의한다.

준비 명령(provision)과 worker(색인)가 같은 정의를 쓴다. OpenSearch에 직접 접속하지 않는다.

- 검색은 항상 alias(`folqena-chunks`)로 한다. 색인 세대(generation)마다 실제 인덱스 이름이 다르다.
- 청킹 정책이나 임베딩 모델이 바뀌면 세대 번호를 올린다.
  새 세대 인덱스를 모두 채운 뒤 전환 명령(provision.search_generation switch)이 alias를 옮긴다.
- 임베딩 ingest pipeline과 검색 pipeline은 세대마다 따로 둔다. 새 모델을 등록해도 alias가 가리키는
  이전 세대의 색인·질의 임베딩이 바뀌지 않는다. worker는 색인 요청에 세대 pipeline을 명시해,
  pipeline이 준비되기 전에는 임베딩 없는 chunk를 넣지 않는다.
- 인덱스 `_meta`에 세대·청킹 정책·임베딩 모델을 기록해,
  같은 이름의 인덱스가 다른 정의로 만들어졌는지 확인할 수 있게 한다.
- 권한 범위(project_id)와 삭제 상태(deleted)는 검색 후보 단계 필터에 쓰는 필드다. 검색 결과는
  PostgreSQL 상태로 한 번 더 확인해야 하며, 이 필드만으로 권한을 판단하지 않는다.
"""

from typing import Any
from uuid import UUID

CHUNK_INDEX_ALIAS = "folqena-chunks"
# 1: BAAI/bge-m3, 2: nlpai-lab/KURE-v1(같은 청킹 정책).
CHUNK_INDEX_GENERATION = 2
CHUNK_INDEX_SCHEMA_VERSION = 1

# worker.chunking.CHUNKING_POLICY와 같은 값이어야 한다(단위 검사로 확인).
CHUNKING_POLICY_NAME = "structure_tokens_v1"
EMBEDDING_MODEL = "nlpai-lab/KURE-v1"
EMBEDDING_REVISION = "444abe2a0ef1d6fd226b31de0b94133430b4de8e"
EMBEDDING_DIMENSION = 1024

KOREAN_ENGLISH_ANALYZER = "ko_en"
MAX_CHUNKS_PER_DOCUMENT = 100_000


def chunk_index_name(generation: int = CHUNK_INDEX_GENERATION) -> str:
    """
    세대 번호로 실제 chunk 인덱스 이름을 만든다.

    :param generation: 1 이상의 색인 세대 번호.
    :return: `folqena-chunks-g0001` 형식의 인덱스 이름.
    :raises ValueError: 세대 번호가 1~9999 범위를 벗어난 경우.
    """

    if not 1 <= generation <= 9999:
        raise ValueError("CHUNK_INDEX_GENERATION_OUT_OF_RANGE")

    return f"{CHUNK_INDEX_ALIAS}-g{generation:04d}"


def embedding_pipeline_name(generation: int = CHUNK_INDEX_GENERATION) -> str:
    """
    세대의 임베딩 ingest pipeline 이름을 만든다.

    1세대는 세대별 이름을 쓰기 전에 만든 `folqena-chunks-embedding`을 그대로 쓴다.

    :param generation: 1 이상의 색인 세대 번호.
    :return: pipeline 이름.
    """

    if generation == 1:
        return f"{CHUNK_INDEX_ALIAS}-embedding"

    return f"{chunk_index_name(generation)}-embedding"


def search_pipeline_name(generation: int = CHUNK_INDEX_GENERATION) -> str:
    """
    세대의 검색 pipeline(질의 임베딩 모델 지정·hybrid 점수 결합) 이름을 만든다.

    1세대는 세대별 이름을 쓰기 전에 만든 `folqena-chunks-search`를 그대로 쓴다.

    :param generation: 1 이상의 색인 세대 번호.
    :return: pipeline 이름.
    """

    if generation == 1:
        return f"{CHUNK_INDEX_ALIAS}-search"

    return f"{chunk_index_name(generation)}-search"


def chunk_document_id(document_id: UUID, chunk_index: int) -> str:
    """
    문서 ID와 chunk 순번으로 OpenSearch 문서 ID를 만든다.

    같은 문서를 다시 색인해도 같은 ID가 나오므로 재시도가 중복 문서를 만들지 않는다.
    청킹 정책과 모델은 인덱스 세대로 구분하므로 ID에 넣지 않는다.

    :param document_id: PostgreSQL 문서 ID.
    :param chunk_index: 문서 안의 0부터 시작하는 chunk 순번.
    :return: `<문서 UUID>-<5자리 순번>` 형식의 ID.
    :raises ValueError: 순번이 0 미만이거나 문서당 chunk 상한 이상인 경우.
    """

    if not 0 <= chunk_index < MAX_CHUNKS_PER_DOCUMENT:
        raise ValueError("CHUNK_INDEX_OUT_OF_RANGE")

    return f"{document_id}-{chunk_index:05d}"


def chunk_index_definition(generation: int = CHUNK_INDEX_GENERATION) -> dict[str, Any]:
    """
    chunk 인덱스 생성 요청 본문(settings, mappings)을 만든다.

    단일 노드라 shard 1개·replica 0개다. 정의에 없는 필드는 거부한다(dynamic strict).
    인용·표시에만 쓰는 필드는 색인하지 않고 _source에만 둔다.
    임베딩은 정규화한 벡터라 내적(innerproduct)이 코사인 유사도와 같다.
    임베딩 ingest pipeline은 모델 등록 단계에서 index.default_pipeline으로 연결한다.

    :param generation: 색인 세대 번호.
    :return: 인덱스 생성 요청 본문.
    """

    stored_keyword = {"type": "keyword", "index": False, "doc_values": False}
    return {
        "settings": {
            "index": {"number_of_shards": 1, "number_of_replicas": 0, "knn": True},
            "analysis": {
                "tokenizer": {
                    "ko_nori": {"type": "nori_tokenizer", "decompound_mode": "mixed"},
                },
                "analyzer": {
                    KOREAN_ENGLISH_ANALYZER: {
                        "type": "custom",
                        "tokenizer": "ko_nori",
                        "filter": ["lowercase"],
                    },
                },
            },
        },
        "mappings": {
            "dynamic": "strict",
            "_meta": {
                "schema_version": CHUNK_INDEX_SCHEMA_VERSION,
                "generation": generation,
                "chunking_policy": CHUNKING_POLICY_NAME,
                "embedding_model": EMBEDDING_MODEL,
                "embedding_revision": EMBEDDING_REVISION,
            },
            "properties": {
                "project_id": {"type": "keyword"},
                "document_id": {"type": "keyword"},
                # 같은 문서를 다시 파싱하면 결과 위치가 바뀐다. 이전 결과의 chunk를 지울 때 쓴다.
                "result_key": {"type": "keyword"},
                "deleted": {"type": "boolean"},
                "chunk_index": {"type": "integer"},
                "kind": {"type": "keyword"},
                "text": {"type": "text", "analyzer": KOREAN_ENGLISH_ANALYZER},
                "body": {"type": "text", "index": False},
                "heading_path": stored_keyword,
                "source_refs": stored_keyword,
                "page_nos": {"type": "integer"},
                "review_issue_ids": {"type": "keyword"},
                "content_sha256": stored_keyword,
                "indexed_at": {"type": "date"},
                "embedding": {
                    "type": "knn_vector",
                    "dimension": EMBEDDING_DIMENSION,
                    "method": {
                        "name": "hnsw",
                        "engine": "faiss",
                        "space_type": "innerproduct",
                    },
                },
            },
        },
    }
