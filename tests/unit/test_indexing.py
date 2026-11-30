"""
파싱 결과에서 chunk 색인 문서를 만드는 규칙과 OpenSearch 오류 재시도 분류를 검사한다.

합성 Docling 문서만 쓰며 DB·Garage·OpenSearch에 접속하지 않는다.
실제 큐·색인 흐름은 LOCAL에서 확인한다.
"""

import json
from datetime import UTC, datetime
from uuid import UUID

import pytest
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.labels import DocItemLabel

from domain.common.reading import build_reading_result
from domain.models import Document
from domain.search.chunk_index import chunk_document_id, chunk_index_definition
from domain.search.client import is_retryable
from worker.indexing import IndexingFailure, build_index_documents

DOCUMENT = Document(
    id=UUID("6f1c2a9e-0b7d-4e3a-8c55-2d9f1e4b7a10"),
    project_id=UUID("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"),
)
RESULT_KEY = "projects/p/documents/d/results/r.json"
INDEXED_AT = datetime(2026, 11, 23, tzinfo=UTC)


def parse_result() -> bytes:
    """
    제목과 문단 두 개가 있는 합성 문서로 worker 파싱 결과 형식의 JSON을 만든다.

    :return: document·reading·quality를 가진 파싱 결과 JSON.
    """

    document = DoclingDocument(name="public synthetic")
    document.add_heading(text="재정 현황", level=1)
    document.add_text(label=DocItemLabel.TEXT, text="지방세 징수 실적은 전년보다 증가했다.")
    document.add_text(label=DocItemLabel.TEXT, text="Annual statistics of local tax revenue.")
    payload = {
        "schema_version": 2,
        "document": document.export_to_dict(),
        "reading": build_reading_result(document).model_dump(mode="json"),
        "quality": {"status": "passed", "issues": []},
    }

    return json.dumps(payload, ensure_ascii=False).encode()


def test_index_documents_have_deterministic_ids_and_mapping_fields() -> None:
    """
    chunk 색인 문서가 결정적 ID·권한·삭제·결과 위치 필드를 갖고,
    mapping에 없는 필드가 없는지 확인한다.

    :return: 없음.
    """

    documents = build_index_documents(parse_result(), DOCUMENT, RESULT_KEY, len, INDEXED_AT)
    again = build_index_documents(parse_result(), DOCUMENT, RESULT_KEY, len, INDEXED_AT)
    allowed = set(chunk_index_definition()["mappings"]["properties"])

    assert documents == again
    assert [document_id for document_id, _ in documents][0] == chunk_document_id(DOCUMENT.id, 0)
    first = documents[0][1]
    assert first["project_id"] == str(DOCUMENT.project_id)
    assert first["document_id"] == str(DOCUMENT.id)
    assert first["result_key"] == RESULT_KEY
    assert first["deleted"] is False
    assert first["heading_path"] == ["재정 현황"]
    assert "지방세 징수 실적" in first["text"]
    assert all(set(source) <= allowed and "embedding" not in source for _, source in documents)


def test_invalid_parse_result_is_not_retried() -> None:
    """
    문서·읽기 순서가 없는 결과는 다시 시도하지 않는 고정 오류로 거부하는지 확인한다.

    :return: 없음.
    """

    with pytest.raises(IndexingFailure) as failure:
        build_index_documents(b'{"schema_version": 2}', DOCUMENT, RESULT_KEY, len, INDEXED_AT)

    assert failure.value.code == "CHUNK_SOURCE_INVALID"
    assert failure.value.retry is False


def test_retryable_search_errors() -> None:
    """
    429·5xx·임베딩 모델 미준비만 다시 시도할 오류로 분류하는지 확인한다.

    :return: 없음.
    """

    assert is_retryable(429, "")
    assert is_retryable(503, "")
    assert is_retryable(400, "Model not ready yet. Please deploy the model first.")
    assert not is_retryable(400, "mapper_parsing_exception")
    assert not is_retryable(403, "security_exception")


def test_result_without_reading_order_rebuilds_it() -> None:
    """
    읽기 순서를 저장하기 전에 만든 결과도 같은 규칙으로 읽기 순서를 다시 만들어 청킹하는지 확인한다.

    :return: 없음.
    """

    payload = json.loads(parse_result())
    current = build_index_documents(
        json.dumps(payload).encode(), DOCUMENT, RESULT_KEY, len, INDEXED_AT
    )
    del payload["reading"]
    rebuilt = build_index_documents(
        json.dumps(payload).encode(), DOCUMENT, RESULT_KEY, len, INDEXED_AT
    )

    assert rebuilt == current


def test_old_quality_formats_index_without_issue_links() -> None:
    """
    품질 정보가 없거나 식별자 없는 검토 사유만 있는 예전 결과도 사유 연결 없이 색인하는지 확인한다.

    :return: 없음.
    """

    payload = json.loads(parse_result())
    payload["quality"]["issues"] = [{"code": "LOW_CONFIDENCE", "page_no": 1}]
    old_issues = build_index_documents(
        json.dumps(payload).encode(), DOCUMENT, RESULT_KEY, len, INDEXED_AT
    )
    del payload["quality"]
    no_quality = build_index_documents(
        json.dumps(payload).encode(), DOCUMENT, RESULT_KEY, len, INDEXED_AT
    )

    assert old_issues == no_quality
    assert all(source["review_issue_ids"] == [] for _, source in old_issues)
