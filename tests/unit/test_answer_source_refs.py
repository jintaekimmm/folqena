"""
답변·채팅 인용 응답이 출처 chunk의 문서 항목 참조(source_refs)를 넘기는지,
참조가 없던 때 저장된 인용도 그대로 읽히는지 검사한다. DB·검색에 접속하지 않는다.
"""

from uuid import UUID

from api.routes.answer_views import AnswerSourceView, source_view
from api.services.answers import AnswerSource
from domain.models import Document

DOCUMENT = Document(id=UUID(int=3), filename="계획서.pdf", status="succeeded", result_key="r1")


def test_source_view_carries_source_refs() -> None:
    """
    출처의 문서 항목 참조가 응답에 그대로 실리는지 확인한다.

    :return: 없음.
    """

    source = AnswerSource(
        source_id="S1",
        document=DOCUMENT,
        chunk_index=2,
        heading_path=["일정"],
        page_nos=[3],
        body="제출 기한은 다음 달 말이다.",
        source_refs=["#/texts/12", "#/tables/0"],
    )

    assert source_view(source).source_refs == ["#/texts/12", "#/tables/0"]


def test_stored_citation_without_source_refs_reads_as_empty() -> None:
    """
    source_refs가 생기기 전에 대화에 저장된 인용(JSON)을 빈 참조로 읽는지 확인한다.

    :return: 없음.
    """

    stored = {
        "source_id": "S1",
        "document_id": str(DOCUMENT.id),
        "filename": "계획서.pdf",
        "document_status": "succeeded",
        "chunk_index": 2,
        "neighbor_chunk_indexes": [],
        "heading_path": ["일정"],
        "page_nos": [3],
        "excerpt": None,
    }

    assert AnswerSourceView.model_validate(stored).source_refs == []
