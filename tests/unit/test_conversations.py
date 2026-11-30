"""
채팅의 대화 제목·이어 묻기 입력(이전 답변 정리)·검색용 질문 해석 규칙을 검사한다.

DB·모델에 접속하지 않는다.
"""

from datetime import UTC, datetime
from uuid import UUID

from api.services.conversations import (
    HISTORY_ANSWER_CHARS,
    build_rewrite_messages,
    make_title,
    parse_rewrite,
)
from domain.models import ConversationMessage


def message(question: str, answer: str) -> ConversationMessage:
    """
    이전 턴 메시지를 만든다.

    :param question: 질문.
    :param answer: 답변.
    :return: 메시지.
    """

    return ConversationMessage(
        id=UUID(int=1),
        conversation_id=UUID(int=2),
        position=0,
        question=question,
        search_question=None,
        answer=answer,
        status="answered",
        mode="rag",
        citations=[],
        source_count=1,
        searches=[],
        usage_run_id=UUID(int=3),
        created_at=datetime.now(UTC),
    )


def test_title_is_first_question_flattened_and_shortened() -> None:
    """
    제목은 첫 질문의 줄바꿈을 공백으로 바꾸고 60자를 넘으면 자르는지 확인한다.

    :return: 없음.
    """

    assert make_title("예산\n  집행 계획은?") == "예산 집행 계획은?"
    long_title = make_title("가" * 80)
    assert len(long_title) == 60 and long_title.endswith("…")


def test_rewrite_input_removes_citations_and_limits_answer() -> None:
    """
    이전 답변의 인용 표시를 지우고 앞 600자만 넣으며, 대화를 자료 영역에 담는지 확인한다.

    :return: 없음.
    """

    history = [message("A 사업 예산은?", "120억 원이다[S1][S2]. " + "가" * 1000)]
    messages = build_rewrite_messages(history, "그 사업 일정은?")

    user = messages[1]["content"]
    assert "[S1]" not in user and "120억 원이다." in user
    assert user.count("가") <= HISTORY_ANSWER_CHARS
    assert user.startswith("<conversation>") and user.endswith("마지막 질문: 그 사업 일정은?")


def test_rewrite_output_keeps_first_line_and_falls_back() -> None:
    """
    다시 쓴 질문은 첫 줄만, 머리말·따옴표 없이 읽고, 비어 있으면 원래 질문을 쓰는지 확인한다.

    :return: 없음.
    """

    assert parse_rewrite('검색용 질문: "A 사업 추진 일정은?"\n설명…', "x") == "A 사업 추진 일정은?"
    assert parse_rewrite("<think>생각</think>\nA 사업 일정", "x") == "A 사업 일정"
    assert parse_rewrite("   \n", "원래 질문") == "원래 질문"
    assert len(parse_rewrite("가" * 500, "x")) == 300
