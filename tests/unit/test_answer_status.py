"""
채팅 화면 안내 문구가 쓰는 답변 상태(answer-status)가 답변 기능 꺼짐·답변 모델 없음·준비됨을
채팅과 같은 규칙(project_choice)으로 구분하는지 검사한다.
"""

from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from api.config import Settings
from api.dependencies.auth import ProjectAccess
from api.routes import answers


async def status_with(
    monkeypatch: pytest.MonkeyPatch, answers_enabled: bool, model_name: str | None
) -> dict[str, Any]:
    """
    답변 기능 켜짐 여부와 project_choice가 고른 모델 이름을 바꿔 answer_status를 부른다.

    :param monkeypatch: project_choice를 바꿀 pytest fixture.
    :param answers_enabled: 서버의 답변 기능 켜짐 여부.
    :param model_name: project_choice가 돌려줄 모델 이름(None이면 모델 없음).
    :return: 응답 모델의 dict.
    """

    async def fake_choice(session: object, settings: object, project_id: UUID) -> SimpleNamespace:
        """
        고정 모델 이름을 가진 프로젝트 선택을 돌려준다.

        :param session: 쓰지 않는 DB 세션(실제 함수와 같은 인자).
        :param settings: 쓰지 않는 설정.
        :param project_id: 쓰지 않는 프로젝트 ID.
        :return: model_name만 있는 선택.
        """

        return SimpleNamespace(model_name=model_name)

    monkeypatch.setattr(answers, "project_choice", fake_choice)
    settings = cast(Settings, SimpleNamespace(answers_enabled=answers_enabled))
    access = cast(ProjectAccess, SimpleNamespace(project_id=UUID(int=1)))
    view = await answers.answer_status(access, cast(Any, None), settings)

    return view.model_dump()


@pytest.mark.asyncio
async def test_answer_status_distinguishes_disabled_missing_and_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    답변 기능이 꺼지면 answers_disabled, 켜졌지만 모델이 없으면 no_model,
    있으면 준비됨인지 확인한다.

    :param monkeypatch: project_choice를 바꿀 pytest fixture.
    :return: 없음.
    """

    assert await status_with(monkeypatch, False, "local-chat") == {
        "model_ready": False,
        "reason": "answers_disabled",
    }
    assert await status_with(monkeypatch, True, None) == {
        "model_ready": False,
        "reason": "no_model",
    }
    assert await status_with(monkeypatch, True, "local-chat") == {
        "model_ready": True,
        "reason": None,
    }
