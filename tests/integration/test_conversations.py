"""
실제 API·PostgreSQL로 대화 생성·목록·삭제와 사용자별 격리, 답변 멈춤 API, 답변 기능이 꺼진
인스턴스의 질문 거부를 검사한다. 문서 테스트 스택은 답변 기능이 꺼져 있다
(실제 답변은 LOCAL에서 확인한다).
"""

import os

import pytest

from tests.fixtures.accounts import admin_client, create_member, create_project, login

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


@pytest.mark.asyncio
async def test_conversations_are_private_to_their_owner() -> None:
    """
    같은 프로젝트의 다른 사용자는 내 대화를 보거나 지울 수 없고, 꺼진 답변 기능은 404인지 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin)
        owner = await create_member(admin, project_id, "viewer")
        other = await create_member(admin, project_id, "member")

    base = f"/api/projects/{project_id}/conversations"
    async with login(*owner) as api:
        created = await api.post(base)
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        assert [item["id"] for item in (await api.get(base)).json()["items"]] == [conversation_id]
        detail = (await api.get(f"{base}/{conversation_id}")).json()
        assert detail["messages"] == [] and detail["conversation"]["title"] == "새 대화"

        # 채팅 화면 안내 문구가 쓰는 상태: 이 스택은 답변 기능이 꺼져 있다.
        status = await api.get(f"/api/projects/{project_id}/answer-status")
        assert status.json() == {"model_ready": False, "reason": "answers_disabled"}

        disabled = await api.post(f"{base}/{conversation_id}/messages", json={"question": "질문"})
        assert disabled.status_code == 404
        # 검색·답변 의존성이 먼저 거부한다(이 스택은 검색도 꺼져 있다).
        assert disabled.json()["detail"]["code"] in {"SEARCH_DISABLED", "ANSWERS_DISABLED"}

        # 진행 중인 답변이 없으면 멈춤은 바로 끝났다고 답한다(viewer도 멈출 수 있다).
        stopped = await api.post(f"{base}/{conversation_id}/messages/stop")
        assert stopped.status_code == 200
        assert stopped.json() == {"running": False}

        async with login(*other) as stranger:
            assert (await stranger.get(base)).json()["items"] == []
            stop_hidden = await stranger.post(f"{base}/{conversation_id}/messages/stop")
            assert stop_hidden.status_code == 404
            hidden = await stranger.get(f"{base}/{conversation_id}")
            assert hidden.status_code == 404
            assert (await stranger.delete(f"{base}/{conversation_id}")).status_code == 404

        assert (await api.delete(f"{base}/{conversation_id}")).status_code == 204
        assert (await api.get(base)).json()["items"] == []
