"""
답변 모델이 꺼진 인스턴스의 채팅 규칙을 검사한다: 근거 문단 발췌 만들기, 저장 상태 읽기,
꺼진 Gateway 의존성, 모델 없이 출처만 고르는 흐름.

DB·OpenSearch·Gateway에 접속하지 않는다.
검색과 동의어 조회는 고정 결과를 돌려주는 대체 함수로 바꾼다.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.answers import get_optional_gateway_client
from api.routes.answer_views import source_view
from api.routes.conversations import stored_status
from api.services import answering
from api.services.answering import produce_sources_only
from api.services.answers import (
    EXCERPT_MAX_CHARS,
    INSUFFICIENT_MESSAGE,
    SOURCES_ONLY_MESSAGE,
    AnswerSource,
    source_excerpt,
)
from api.services.query_search import ApiSearchClient
from domain.models import Document

PROJECT_ID = UUID(int=10)


def synthetic_source(body: str) -> AnswerSource:
    """
    합성 문서 하나를 가리키는 출처를 만든다.

    :param body: 출처 본문.
    :return: S1 출처.
    """

    document = Document(id=UUID(int=1), filename="합성-안내문.pdf", status="succeeded")
    return AnswerSource(
        source_id="S1",
        document=document,
        chunk_index=0,
        heading_path=["개요"],
        page_nos=[1],
        body=body,
    )


def test_excerpt_flattens_whitespace_and_tables() -> None:
    """
    발췌는 줄바꿈·연속 공백을 공백 하나로 합치고 표 HTML 태그를 남기지 않는지 확인한다.

    :return: 없음.
    """

    body = "제출 기한은\n\n  다음 달 말이다.\n<table><tr><td>항목</td><td>금액</td></tr></table>"

    excerpt = source_excerpt(body)

    assert excerpt.startswith("제출 기한은 다음 달 말이다.")
    assert "<table>" not in excerpt and "<td>" not in excerpt
    assert "항목" in excerpt and "금액" in excerpt


def test_long_excerpt_is_cut_with_ellipsis() -> None:
    """
    상한보다 긴 본문은 상한 글자까지만 남기고 말줄임표를 붙이는지 확인한다.

    :return: 없음.
    """

    excerpt = source_excerpt("가" * (EXCERPT_MAX_CHARS + 50))

    assert excerpt == "가" * EXCERPT_MAX_CHARS + "…"


def test_source_view_includes_excerpt_only_when_requested() -> None:
    """
    모델 답변의 인용에는 본문이 없고, 근거 문단 응답에만 발췌가 들어가는지 확인한다.

    :return: 없음.
    """

    source = synthetic_source("Quarterly report summary")

    assert source_view(source).excerpt is None
    assert source_view(source, with_excerpt=True).excerpt == "Quarterly report summary"


def test_stored_status_reads_sources_only() -> None:
    """
    저장된 세 상태를 그대로 읽는지 확인한다.

    :return: 없음.
    """

    assert stored_status("answered") == "answered"
    assert stored_status("sources_only") == "sources_only"
    assert stored_status("insufficient_evidence") == "insufficient_evidence"


def test_optional_gateway_is_none_when_answers_are_disabled() -> None:
    """
    답변이 꺼진 설정에서는 Gateway 클라이언트를 만들지 않고 None을 주는지 확인한다.

    :return: 없음.
    """

    settings = Settings.model_construct(answers_enabled=False, gateway_api_key=SecretStr(""))

    assert get_optional_gateway_client(settings) is None


def unused_search() -> ApiSearchClient:
    """
    인증서 없이 만든 검색 클라이언트 자리표시를 돌려준다. 출처 수집을 대체하므로 접속하지 않는다.

    :return: 초기화하지 않은 ApiSearchClient.
    """

    return ApiSearchClient.__new__(ApiSearchClient)


def replace_search(
    monkeypatch: pytest.MonkeyPatch, sources: list[AnswerSource], seen: dict[str, Any]
) -> None:
    """
    answering 모듈의 동의어 조회와 출처 수집을 고정 결과로 바꾼다.

    :param monkeypatch: pytest 대체 도구.
    :param sources: 출처 수집이 돌려줄 결과.
    :param seen: 출처 수집에 넘어온 질문·덧붙인 말을 기록할 사전.
    :return: 없음.
    """

    async def fixed_synonyms(session: Any, project_id: UUID, query: str) -> list[str]:
        """
        고정 동의어 하나를 돌려준다.

        :param session: 쓰지 않는 DB 세션(대체 함수라 접속하지 않는다).
        :param project_id: 쓰지 않는 프로젝트 ID.
        :param query: 쓰지 않는 질문.
        :return: 고정 동의어 목록.
        """

        return ["마감일"]

    async def fixed_sources(
        session: Any,
        project: UUID,
        search: Any,
        question: str,
        count: int,
        extra_terms: Sequence[str] = (),
    ) -> list[AnswerSource]:
        """
        넘어온 인자를 기록하고 고정 출처를 돌려준다.

        :param session: 쓰지 않는 DB 세션.
        :param project: 프로젝트 ID.
        :param search: 쓰지 않는 검색 클라이언트.
        :param question: 검색 질문.
        :param count: 출처 수.
        :param extra_terms: 키워드 검색에 덧붙인 말.
        :return: 고정 출처 목록.
        """

        seen.update(question=question, count=count, extra_terms=list(extra_terms))
        return sources

    monkeypatch.setattr(answering, "synonym_terms", fixed_synonyms)
    monkeypatch.setattr(answering, "collect_sources", fixed_sources)


async def test_sources_only_returns_found_sources_without_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    출처가 있으면 sources_only 상태·고정 안내문과 함께
    고른 출처를 모두 인용으로 돌려주는지 확인한다.

    :param monkeypatch: pytest 대체 도구.
    :return: 없음.
    """

    seen: dict[str, Any] = {}
    source = synthetic_source("제출 기한은 다음 달 말이다.")
    replace_search(monkeypatch, [source], seen)

    outcome = await produce_sources_only(
        AsyncSession(), PROJECT_ID, unused_search(), "제출 기한?", 5
    )

    assert outcome.status == "sources_only"
    assert outcome.answer == SOURCES_ONLY_MESSAGE
    assert outcome.citations == [source] and outcome.sources == [source]
    assert outcome.mode == "rag" and outcome.expanded_terms == ["마감일"]
    assert seen == {"question": "제출 기한?", "count": 5, "extra_terms": ["마감일"]}


async def test_sources_only_without_sources_is_insufficient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    출처가 없으면 근거 부족 상태와 안내문을 돌려주는지 확인한다.

    :param monkeypatch: pytest 대체 도구.
    :return: 없음.
    """

    replace_search(monkeypatch, [], {})

    outcome = await produce_sources_only(
        AsyncSession(), PROJECT_ID, unused_search(), "없는 내용", 5
    )

    assert outcome.status == "insufficient_evidence"
    assert outcome.answer == INSUFFICIENT_MESSAGE
    assert outcome.citations == []
