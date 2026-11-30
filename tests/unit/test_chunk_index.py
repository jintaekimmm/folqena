"""
검색 chunk 인덱스 정의가 청킹 정책·chunk 필드와 맞는지, 이름·문서 ID 규칙이 결정적인지 검사한다.

OpenSearch에 접속하지 않는다. 실제 생성·분석기 동작은 통합 검사에서 확인한다.
"""

from uuid import UUID

import pytest

from domain.search.chunk_index import (
    CHUNK_INDEX_ALIAS,
    CHUNK_INDEX_GENERATION,
    CHUNKING_POLICY_NAME,
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL,
    chunk_document_id,
    chunk_index_definition,
    chunk_index_name,
    embedding_pipeline_name,
    search_pipeline_name,
)
from worker.chunking import CHUNKING_POLICY, Chunk

DOCUMENT_ID = UUID("0b7c1f8e-2d4a-4c55-9a51-3f1e2a6b7c90")


def test_definition_matches_worker_policy_and_chunk_fields() -> None:
    """
    인덱스 _meta의 청킹 정책이 worker 정책과 같고, chunk 필드가 모두 mapping에 있는지 확인한다.

    :return: 없음.
    """

    mappings = chunk_index_definition()["mappings"]

    assert mappings["_meta"]["chunking_policy"] == CHUNKING_POLICY.name == CHUNKING_POLICY_NAME
    assert mappings["dynamic"] == "strict"
    chunk_fields = set(Chunk.model_fields) - {"index"}
    assert chunk_fields <= set(mappings["properties"])
    assert {"project_id", "document_id", "deleted", "embedding"} <= set(mappings["properties"])


def test_definition_vector_and_text_fields() -> None:
    """
    임베딩 필드가 임베딩 모델 차원(1024)·내적 공간이고,
    검색 본문이 한국어·영어 분석기를 쓰는지 확인한다.

    :return: 없음.
    """

    definition = chunk_index_definition()
    properties = definition["mappings"]["properties"]
    analyzer = properties["text"]["analyzer"]

    assert properties["embedding"]["dimension"] == EMBEDDING_DIMENSION == 1024
    assert properties["embedding"]["method"]["space_type"] == "innerproduct"
    assert analyzer in definition["settings"]["analysis"]["analyzer"]
    assert properties["body"]["index"] is False
    assert definition["settings"]["index"]["knn"] is True


def test_index_name_and_document_id_rules() -> None:
    """
    세대별 인덱스 이름과 문서 ID가 결정적이고 범위를 검사하는지 확인한다.

    :return: 없음.
    """

    assert chunk_index_name(1) == f"{CHUNK_INDEX_ALIAS}-g0001"
    assert chunk_index_name(1).startswith("folqena-")
    assert chunk_document_id(DOCUMENT_ID, 7) == f"{DOCUMENT_ID}-00007"
    assert chunk_document_id(DOCUMENT_ID, 7) == chunk_document_id(DOCUMENT_ID, 7)

    with pytest.raises(ValueError, match="CHUNK_INDEX_GENERATION_OUT_OF_RANGE"):
        chunk_index_name(0)

    with pytest.raises(ValueError, match="CHUNK_INDEX_OUT_OF_RANGE"):
        chunk_document_id(DOCUMENT_ID, -1)


def test_pipeline_names_are_per_generation() -> None:
    """
    1세대는 기존 pipeline 이름을 유지하고, 이후 세대는 세대 인덱스 이름을 붙인 별도 pipeline을 쓰며,
    인덱스 _meta에 현재 임베딩 모델이 기록되는지 확인한다.

    :return: 없음.
    """

    assert embedding_pipeline_name(1) == "folqena-chunks-embedding"
    assert search_pipeline_name(1) == "folqena-chunks-search"
    assert embedding_pipeline_name(2) == "folqena-chunks-g0002-embedding"
    assert search_pipeline_name(2) == "folqena-chunks-g0002-search"
    assert embedding_pipeline_name() == embedding_pipeline_name(CHUNK_INDEX_GENERATION)
    assert embedding_pipeline_name(1) != embedding_pipeline_name(2)
    assert chunk_index_definition()["mappings"]["_meta"]["embedding_model"] == EMBEDDING_MODEL
