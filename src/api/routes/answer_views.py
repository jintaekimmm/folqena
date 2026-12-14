"""
답변 API와 채팅 API가 함께 쓰는 출처(인용) 응답 형식이다.

모델 답변의 인용에는 출처 본문을 넣지 않고, 모델 없이 근거 문단만 돌려줄 때만 짧은 발췌를 넣는다.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from api.services.answers import AnswerSource, source_excerpt


class AnswerSourceView(BaseModel):
    """
    모델에 넘긴 출처 하나의 번호와 위치(문서·chunk·페이지·제목 경로·문서 항목 참조)를 반환한다.

    source_refs가 없던 때 저장된 대화 인용은 빈 목록으로 읽는다.
    """

    model_config = ConfigDict(extra="forbid")
    source_id: str
    document_id: UUID
    filename: str
    document_status: Literal["succeeded", "needs_review"]
    chunk_index: int
    neighbor_chunk_indexes: list[int]
    heading_path: list[str]
    page_nos: list[int]
    # 출처 chunk가 나온 문서 항목 참조(예: #/texts/3, #/tables/0). 분석 보기에서 강조에 쓴다.
    source_refs: list[str] = Field(default_factory=list)
    # 답변 모델 없이 근거 문단만 보여 줄 때의 본문 발췌. 모델 답변의 인용에는 넣지 않는다.
    excerpt: str | None = None


def source_view(source: AnswerSource, with_excerpt: bool = False) -> AnswerSourceView:
    """
    출처를 응답 형식으로 바꾼다. 모델 답변의 인용에는 본문을 넣지 않는다(검색·결과 API로 읽는다).

    :param source: 검색으로 고른 출처.
    :param with_excerpt: True면 본문 발췌(source_excerpt)를 함께 넣는다(모델 없는 근거 문단 응답).
    :return: 응답용 출처.
    """

    return AnswerSourceView(
        source_id=source.source_id,
        document_id=source.document.id,
        filename=source.document.filename,
        document_status=source.document.status,
        chunk_index=source.chunk_index,
        neighbor_chunk_indexes=source.neighbor_indexes,
        heading_path=source.heading_path,
        page_nos=source.page_nos,
        source_refs=source.source_refs,
        excerpt=source_excerpt(source.body) if with_excerpt else None,
    )
