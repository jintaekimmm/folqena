"""
채팅·답변·키워드·모델 관리 API를 실제 HTTP·DB로 검사한다.

모델과 검색 엔진은 tests/fixtures/model_server.py의 가짜 서버라 답변·검색 품질은 확인하지 않는다.
요청 순서, 저장, 사용량 기록, 실패 코드, 스트림·멈춤·연결 끊김 처리를 확인한다.
"""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models.document import Document
from domain.models.usage import UsageModelCall, UsageRun
from tests.fixtures.accounts import admin_client, api_client, check_target, create_project
from tests.fixtures.documents import make_docx
from tests.fixtures.pdf import make_pdf

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("TEST_CHAT") != "1", reason="isolated chat stack required"),
]

MODEL_SERVER = os.environ.get("TEST_MODEL_SERVER", "")
ANSWER = "출장비는 5일 안에 정산한다 [S1]."
OLLAMA = {"kind": "ollama", "scope": "internal", "host": "ollama.test", "port": 11434}


@dataclass
class ChatProject:
    """
    검색할 문단이 있는 프로젝트와 로그인한 관리자 클라이언트다.
    """

    api: httpx.AsyncClient
    project_id: str
    document_id: str

    @property
    def path(self) -> str:
        """
        프로젝트 API의 기준 경로를 만든다.

        :return: `/api/projects/{id}`.
        """

        return f"/api/projects/{self.project_id}"

    async def conversation(self) -> str:
        """
        빈 대화를 만든다.

        :return: 대화 경로.
        """

        created = await self.api.post(f"{self.path}/conversations")
        assert created.status_code == 201

        return f"{self.path}/conversations/{created.json()['id']}"


@asynccontextmanager
async def database_session() -> AsyncIterator[AsyncSession]:
    """
    문서 테스트 DB의 세션을 연다. HTTP로 볼 수 없는 값을 읽을 때만 쓴다.

    :return: 블록이 끝나면 세션과 엔진을 정리하는 DB 세션을 yield한다.
    """

    check_target()
    engine = create_database_engine(load_settings())
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
    finally:
        await engine.dispose()


async def model_state() -> dict[str, Any]:
    """
    가짜 모델 서버가 받은 호출과 등록된 모델을 읽는다.

    :return: 호출 기록.
    """

    async with httpx.AsyncClient(base_url=MODEL_SERVER, trust_env=False) as client:
        state: dict[str, Any] = (await client.get("/test/state")).json()

    return state


async def calls_of(request_id: str) -> list[dict[str, Any]]:
    """
    요청 하나가 부른 모델 호출만 읽는다.

    :param request_id: 요청 ID.
    :return: 호출 순서의 기록.
    """

    return [call for call in (await model_state())["calls"] if call["request_id"] == request_id]


async def add_chunk(project_id: str, document_id: str, result_key: str, number: int) -> None:
    """
    가짜 검색 엔진에 문단 하나를 넣는다. 0번만 검색되고 1번은 앞뒤 문단으로만 읽힌다.

    :param project_id: 문단의 프로젝트.
    :param document_id: 문단의 문서.
    :param result_key: 문서의 현재 분석 결과 위치.
    :param number: 문서 안 순번.
    :return: 없음.
    """

    chunk = {
        "_id": f"{document_id}-{number:05d}",
        "_source": {
            "project_id": project_id,
            "document_id": document_id,
            "result_key": result_key,
            "deleted": False,
            "neighbor_only": number > 0,
            "chunk_index": number,
            "kind": "text",
            "body": f"출장비 정산 기한 문단 {number}",
            "heading_path": ["여비 규정"],
            "source_refs": [f"#/texts/{number}"],
            "page_nos": [1],
            "review_issue_ids": [],
            "content_sha256": f"{document_id}-{number}",
        },
    }
    async with httpx.AsyncClient(base_url=MODEL_SERVER, trust_env=False) as client:
        assert (await client.post("/test/chunks", json=chunk)).status_code == 200


@asynccontextmanager
async def chat_project(
    filename: str = "여비 규정.docx", content: bytes | None = None
) -> AsyncIterator[ChatProject]:
    """
    문서 하나를 실제로 올려 처리하고, 그 문서의 문단을 검색되게 준비한다.

    :param filename: 올릴 파일 이름.
    :param content: 올릴 파일 내용. None이면 합성 DOCX.
    :return: 블록이 끝나면 연결을 닫는 프로젝트를 yield한다.
    """

    async with admin_client() as api:
        api.timeout = httpx.Timeout(60)
        project_id = await create_project(api, "chat")
        uploaded = await api.post(
            f"/api/projects/{project_id}/documents",
            params={"filename": filename},
            headers={"Idempotency-Key": str(uuid4())},
            content=content or make_docx(),
        )
        assert uploaded.status_code == 202
        document_id = uploaded.json()["id"]
        project = ChatProject(api=api, project_id=project_id, document_id=document_id)

        for _ in range(60):
            document = (await api.get(f"{project.path}/documents/{document_id}")).json()
            if document["status"] == "succeeded":
                break
            await asyncio.sleep(0.5)
        assert document["status"] == "succeeded"

        async with database_session() as session:
            key = await session.scalar(
                select(Document.result_key).where(Document.id == UUID(document_id))
            )
        assert key is not None
        for number in (0, 1):
            await add_chunk(project_id, document_id, key, number)

        yield project


async def usage_of(request_id: str) -> tuple[UsageRun, list[UsageModelCall]]:
    """
    요청의 사용량 실행과 모델 호출 기록을 읽는다. 저장될 때까지 최대 10초 기다린다.

    :param request_id: 요청 ID.
    :return: 실행 한 건과 시도 순서의 모델 호출.
    :raises AssertionError: 기록이 생기지 않은 경우.
    """

    for _ in range(50):
        async with database_session() as session:
            run = await session.get(UsageRun, UUID(request_id))
            if run is not None:
                calls = await session.scalars(
                    select(UsageModelCall)
                    .where(UsageModelCall.run_id == run.id)
                    .order_by(UsageModelCall.attempt)
                )
                return run, list(calls)

        await asyncio.sleep(0.2)

    raise AssertionError("USAGE_RUN_MISSING")


async def read_events(response: httpx.Response) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """
    SSE 응답에서 이벤트 이름과 JSON 값을 차례로 읽는다.

    :param response: 열린 스트림 응답.
    :return: 이벤트를 yield하는 비동기 반복자.
    """

    name = ""
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            yield name, json.loads(line.removeprefix("data: "))


@pytest.mark.asyncio
async def test_chat_answers_and_rewrites_the_next_question() -> None:
    """
    첫 질문의 답·인용·제목 저장과, 다음 질문을 이전 대화로 다시 쓰는지 확인한다.

    두 번째 질문의 모델 호출이 사용량에 순서대로 남는지도 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        conversation = await project.conversation()
        first = await project.api.post(
            f"{conversation}/messages", json={"question": "  출장비  기한은? "}
        )
        assert first.status_code == 200, first.text
        message = first.json()
        assert message["answer"] == ANSWER
        assert (message["status"], message["mode"]) == ("answered", "rag")
        assert message["position"] == 0 and message["search_question"] is None
        assert message["source_count"] == 1
        assert message["citations"] == [
            {
                "source_id": "S1",
                "document_id": project.document_id,
                "filename": "여비 규정.docx",
                "document_status": "succeeded",
                "chunk_index": 0,
                "neighbor_chunk_indexes": [1],
                "heading_path": ["여비 규정"],
                "page_nos": [1],
                "source_refs": ["#/texts/0"],
                "excerpt": None,
            }
        ]

        request_id = str(uuid4())
        second = await project.api.post(
            f"{conversation}/messages",
            json={"question": "그건 언제까지야?"},
            headers={"X-Request-ID": request_id},
        )
        assert second.json()["search_question"] == "출장비 정산 기한은?"
        detail = (await project.api.get(conversation)).json()
        assert detail["messages"] == [message, second.json()]
        assert detail["conversation"]["title"] == "출장비 기한은?"

        calls = await calls_of(request_id)
        assert [call["project_id"] for call in calls] == [project.project_id] * 2
        assert "[S1]" not in calls[0]["messages"][1]["content"]
        assert "출장비 정산 기한 문단 1" in calls[1]["messages"][1]["content"]

        run, attempts = await usage_of(request_id)
        assert (run.kind, run.status, run.error_code) == ("chat", "succeeded", None)
        assert [call.attempt for call in attempts] == [1, 2]
        assert [call.prompt_tokens for call in attempts] == [100, 100]
        assert attempts[0].cost_usd == Decimal("0.00012")

        assert (await project.api.delete(conversation)).status_code == 204
        assert (await project.api.get(conversation)).status_code == 404


@pytest.mark.asyncio
async def test_question_keeps_the_chosen_scope() -> None:
    """
    고른 범위로 답하고 그 범위를 메시지에 저장하는지, 범위에 맞는 문서가 없으면 모델을 부르지 않고
    거부하는지 확인한다. 거부한 질문은 저장하지 않는다.

    :return: 없음.
    """

    async with chat_project() as project:
        conversation = await project.conversation()
        whole = await project.api.post(f"{conversation}/messages", json={"question": "기한은?"})
        assert whole.json()["scope"] is None

        chosen = await project.api.post(
            f"{conversation}/messages",
            json={"question": "기한은?", "scope": {"document_ids": [project.document_id]}},
        )
        assert chosen.status_code == 200, chosen.text
        assert chosen.json()["status"] == "answered"
        assert chosen.json()["scope"] == {
            "documents": [{"id": project.document_id, "filename": "여비 규정.docx"}],
            "tags": [],
            "uploaded_from": None,
            "uploaded_before": None,
        }

        request_id = str(uuid4())
        refused = await project.api.post(
            f"{conversation}/messages",
            json={"question": "기한은?", "scope": {"tags": ["없는 태그"]}},
            headers={"X-Request-ID": request_id},
        )
        assert refused.status_code == 409
        assert refused.json() == {"detail": {"code": "SEARCH_SCOPE_EMPTY"}}
        assert await calls_of(request_id) == []
        detail = (await project.api.get(conversation)).json()
        assert detail["messages"] == [whole.json(), chosen.json()]


@pytest.mark.asyncio
async def test_ratings_are_saved_and_shown_to_administrators() -> None:
    """
    답변 평가의 저장·덮어쓰기·지우기와 입력 확인, 관리자 목록의 거르기와 개수를 확인한다.

    다른 대화의 메시지는 평가할 수 없고, 대화를 지우면 평가도 목록에서 사라져야 한다.

    :return: 없음.
    """

    async with chat_project() as project:
        conversation = await project.conversation()
        other = await project.conversation()
        sent = []
        for question in ("기한은?", "한도는?"):
            response = await project.api.post(
                f"{conversation}/messages", json={"question": question}
            )
            assert response.status_code == 200, response.text
            sent.append(response.json())
        assert [message["rating"] for message in sent] == [None, None]
        first, second = (f"{conversation}/messages/{message['id']}/rating" for message in sent)

        assert (await project.api.put(first, json={"value": "good"})).status_code == 200
        bad = {"value": "bad", "reason": "source", "comment": " 다른 규정을 봤다 "}
        saved = await project.api.put(second, json=bad)
        assert saved.status_code == 200, saved.text
        rating = saved.json()["rating"]
        assert rating.pop("rated_at")
        assert rating == bad | {"comment": "다른 규정을 봤다"}
        invalid: list[dict[str, Any]] = [
            {},
            {"value": "great"},
            {"value": "bad", "reason": "기타"},
            {"value": "good", "comment": "좋다"},
            {"value": "bad", "comment": "가" * 501},
        ]
        for payload in invalid:
            assert (await project.api.put(first, json=payload)).status_code == 422, payload
        missing = await project.api.put(
            f"{other}/messages/{sent[0]['id']}/rating", json={"value": "good"}
        )
        assert missing.status_code == 404
        assert missing.json() == {"detail": {"code": "MESSAGE_NOT_FOUND"}}

        rated = f"{project.path}/rated-answers"
        listed = (await project.api.get(rated)).json()
        assert (listed["total"], listed["counts"]) == (2, {"good": 1, "bad": 1})
        assert [item["id"] for item in listed["items"]] == [sent[1]["id"], sent[0]["id"]]
        filtered = (await project.api.get(rated, params={"value": "bad"})).json()
        assert filtered["total"] == 1
        assert filtered["items"][0]["question"] == "한도는?"
        assert (await project.api.get(rated, params={"value": "great"})).status_code == 422

        removed = await project.api.delete(second)
        assert removed.json()["rating"] is None
        detail = (await project.api.get(conversation)).json()
        assert [bool(item["rating"]) for item in detail["messages"]] == [True, False]
        assert (await project.api.delete(conversation)).status_code == 204
        assert (await project.api.get(rated)).json()["total"] == 0


@pytest.mark.asyncio
def agent_body(**changes: Any) -> dict[str, Any]:
    """
    올바른 에이전트 설정을 만든다.

    :param changes: 바꿀 항목.
    :return: 에이전트 API의 요청 본문.
    """

    return {
        "name": "여비 도우미",
        "description": "여비 규정을 찾습니다",
        "instructions": "기한을 먼저 적는다",
        "model_id": None,
        "tools": ["search_documents", "read_neighbors"],
        "max_model_calls": 3,
        "document_ids": [],
        "tags": [],
        **changes,
    }


async def test_agents_answer_with_their_own_rules() -> None:
    """
    에이전트의 지시문·도구·문서 범위가 답변에 적용되고, 지운 뒤에도 이름이 남는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        agents = f"{project.path}/agents"
        created = await project.api.post(
            agents, json=agent_body(document_ids=[project.document_id])
        )
        assert created.status_code == 200, created.text
        agent = created.json()["items"][0]
        assert agent["documents"] == [{"id": project.document_id, "filename": "여비 규정.docx"}]

        conversation = await project.conversation()
        request = {"question": "출장비 정산 기한은?", "agent_id": agent["id"]}
        events = []
        async with project.api.stream(
            "POST", f"{conversation}/messages/stream", json=request
        ) as response:
            request_id = response.headers["X-Request-ID"]
            events = [event async for event in read_events(response)]
        steps = [data for name, data in events if name == "step"]
        assert steps == [{"kind": "search", "query": "정산 기한"}, {"kind": "answer"}]
        assert events[-1][0] == "done"
        assert events[-1][1]["agent"] == {"id": agent["id"], "name": "여비 도우미"}
        assert events[-1][1]["mode"] == "agentic"

        calls = await calls_of(request_id)
        assert len(calls) == 3
        # 조사할 때는 시스템 지시에, 답을 쓸 때는 질문 뒤에 지시문을 넣는다.
        *research, answer = [call["messages"] for call in calls]
        assert all("기한을 먼저 적는다" in messages[0]["content"] for messages in research)
        assert "기한을 먼저 적는다" not in answer[0]["content"]
        question_part, found, style = answer[-1]["content"].rpartition("기한을 먼저 적는다")
        assert found and "출장비 정산 기한은?" in question_part
        assert "출장비 정산 기한은?" not in style

        # 도구가 없으면 처음 검색 결과만으로 답한다.
        changed = await project.api.put(f"{agents}/{agent['id']}", json=agent_body(tools=[]))
        assert changed.status_code == 200 and changed.json()["items"][0]["documents"] == []
        second = await project.conversation()
        plain = await project.api.post(f"{second}/messages", json=request)
        assert plain.status_code == 200 and plain.json()["mode"] == "rag"
        assert len(await calls_of(plain.headers["X-Request-ID"])) == 1

        # 에이전트가 볼 수 없는 문서는 질문 범위로 골라도 찾지 않는다.
        await project.api.put(
            f"{agents}/{agent['id']}", json=agent_body(document_ids=[str(uuid4())])
        )
        outside = await project.api.post(
            f"{second}/messages", json={**request, "scope": {"document_ids": [project.document_id]}}
        )
        assert outside.status_code == 409
        assert outside.json()["detail"]["code"] == "SEARCH_SCOPE_EMPTY"

        assert (await project.api.delete(f"{agents}/{agent['id']}")).status_code == 204
        saved = (await project.api.get(conversation)).json()["messages"][0]
        assert saved["agent"] == {"id": None, "name": "여비 도우미"}
        missing = await project.api.post(f"{second}/messages", json=request)
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "AGENT_NOT_FOUND"


async def test_agent_settings_are_checked() -> None:
    """
    잘못된 설정·같은 이름·없는 모델을 거부하고, 다른 프로젝트의 에이전트를 쓸 수 없는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        agents = f"{project.path}/agents"
        invalid: list[dict[str, Any]] = [
            {"name": " "},
            {"name": "가" * 51},
            {"instructions": ""},
            {"instructions": "가" * 2001},
            {"tools": ["run_shell"]},
            {"max_model_calls": 1},
            {"max_model_calls": 7},
            {"max_model_calls": True},
            {"document_ids": ["x"]},
            {"project_id": str(uuid4())},
        ]
        for changes in invalid:
            response = await project.api.post(agents, json=agent_body(**changes))
            assert response.status_code == 422, changes

        unknown_model = await project.api.post(agents, json=agent_body(model_id=str(uuid4())))
        assert unknown_model.status_code == 404
        assert (await project.api.post(agents, json=agent_body(name="Trip"))).status_code == 200
        taken = await project.api.post(agents, json=agent_body(name="trip"))
        assert taken.status_code == 409
        assert taken.json()["detail"]["code"] == "AGENT_NAME_TAKEN"
        agent_id = (await project.api.get(agents)).json()["items"][0]["id"]

        other_id = await create_project(project.api, "other-agents")
        other = f"/api/projects/{other_id}"
        created = await project.api.post(f"{other}/conversations")
        messages = f"{other}/conversations/{created.json()['id']}/messages"
        body = {"question": "기한은?", "agent_id": agent_id}
        assert (await project.api.post(messages, json=body)).status_code == 404
        assert (await project.api.delete(f"{other}/agents/{agent_id}")).status_code == 404


async def test_stream_sends_previews_and_the_saved_message() -> None:
    """
    스트림이 조각을 차례로 보내고 저장한 메시지로 끝나는지, 대화 표식을 숨기는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        for question, shown, status, source_count in (
            ("출장비 기한은?", "출장비는 5일 안에 정산한다 [S1][S9].", "answered", 1),
            ("인사", "안녕하세요.", "conversation", 0),
        ):
            conversation = await project.conversation()
            events = []
            async with project.api.stream(
                "POST", f"{conversation}/messages/stream", json={"question": question}
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                async for event in read_events(response):
                    events.append(event)

            assert events[0] == ("step", {"kind": "answer"})
            assert [name for name, _ in events[1:-1]] == ["delta"] * (len(events) - 2)
            assert "".join(data["text"] for _, data in events[1:-1]) == shown
            assert events[-1][0] == "done"
            saved = events[-1][1]
            assert (saved["status"], saved["source_count"]) == (status, source_count)
            assert (await project.api.get(conversation)).json()["messages"] == [saved]


@pytest.mark.asyncio
async def test_stopped_and_abandoned_streams_free_the_model() -> None:
    """
    멈춤 요청과 브라우저 연결 끊김이 모델 연결을 닫고 저장하지 않으며, 사용량에 취소로 남고,
    바로 다음 질문에 답하는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        conversation = await project.conversation()
        before = (await model_state())["disconnected"]

        stopped_id = str(uuid4())
        async with project.api.stream(
            "POST",
            f"{conversation}/messages/stream",
            json={"question": "멈춤"},
            headers={"X-Request-ID": stopped_id},
        ) as response:
            events = read_events(response)
            assert (await anext(events))[0] == "step"
            assert (await anext(events))[0] == "delta"
            stop = await project.api.post(f"{conversation}/messages/stop")
            assert stop.json() == {"running": False}
            assert await anext(events) == ("error", {"code": "ANSWER_STOPPED", "status": 409})

        abandoned_id = str(uuid4())
        async with project.api.stream(
            "POST",
            f"{conversation}/messages/stream",
            json={"question": "멈춤"},
            headers={"X-Request-ID": abandoned_id},
        ) as response:
            abandoned = read_events(response)
            assert [(await anext(abandoned))[0] for _ in range(2)] == ["step", "delta"]

        for request_id in (stopped_id, abandoned_id):
            run, attempts = await usage_of(request_id)
            assert (run.status, run.error_code) == ("failed", "REQUEST_CANCELLED")
            assert attempts == []

        assert (await model_state())["disconnected"] == before + 2
        assert (await project.api.get(conversation)).json()["messages"] == []
        answered = await project.api.post(f"{conversation}/messages", json={"question": "다시"})
        assert answered.status_code == 200


@pytest.mark.asyncio
async def test_slow_answers_and_parallel_questions() -> None:
    """
    35초 걸리는 답변이 서버의 읽기 제한 시간에 끊기지 않는지 확인한다.

    같은 대화의 동시 질문은 하나만 저장되는지, 모델 호출이 겹치지 않는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        slow = await project.api.post(f"{project.path}/answers", json={"question": "긴대기"})
        assert slow.status_code == 200, slow.text
        assert slow.json()["answer"] == ANSWER

        conversation = await project.conversation()
        both = await asyncio.gather(
            *(
                project.api.post(f"{conversation}/messages", json={"question": text})
                for text in ("하나", "둘")
            )
        )
        assert sorted(item.status_code for item in both) == [200, 409]
        refused = next(item for item in both if item.status_code == 409)
        assert refused.json() == {"detail": {"code": "CONVERSATION_BUSY"}}
        assert (await model_state())["most_active"] == 1


@pytest.mark.asyncio
async def test_failed_questions_are_not_saved() -> None:
    """
    모델 호출 제한이 일반 요청은 429, 스트림은 error 이벤트로 나가고 저장되지 않는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        conversation = await project.conversation()
        request_id = str(uuid4())
        limited = await project.api.post(
            f"{conversation}/messages",
            json={"question": "호출제한"},
            headers={"X-Request-ID": request_id},
        )
        assert limited.status_code == 429
        assert limited.json() == {"detail": {"code": "ANSWER_RATE_LIMITED"}}
        run, attempts = await usage_of(request_id)
        assert run.error_code == "ANSWER_RATE_LIMITED"
        assert [call.error_code for call in attempts] == ["ANSWER_RATE_LIMITED"]

        async with project.api.stream(
            "POST", f"{conversation}/messages/stream", json={"question": "호출제한"}
        ) as response:
            events = [event async for event in read_events(response)]
        assert events == [
            ("step", {"kind": "answer"}),
            ("error", {"code": "ANSWER_RATE_LIMITED", "status": 429}),
        ]
        assert (await project.api.get(conversation)).json()["messages"] == []

        for payload in (
            {},
            {"question": " "},
            {"question": "가" * 1001},
            {"question": "a", "b": 1},
        ):
            invalid = await project.api.post(f"{conversation}/messages/stream", json=payload)
            assert invalid.status_code == 422
        missing = f"{project.path}/conversations/{uuid4()}/messages/stream"
        assert (await project.api.post(missing, json={"question": "a"})).status_code == 404


@pytest.mark.asyncio
async def test_answers_and_keywords_with_an_api_key() -> None:
    """
    API 키로 답변·키워드·제안을 쓸 수 있고 대화는 볼 수 없는지 확인한다.

    에이전트 방식이 도구로 한 번 더 검색해 답하는지도 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        created = await project.api.post(
            f"{project.path}/api-keys", json={"name": "answers", "role": "viewer"}
        )
        api, path = project.api, project.path
        key = {"Authorization": f"Bearer {created.json()['key']}"}

        status = await api.get(f"{path}/answer-status", headers=key)
        assert status.json() == {"model_ready": True, "reason": None}
        answer = (
            await api.post(f"{path}/answers", json={"question": "기한은?"}, headers=key)
        ).json()
        assert answer["answer"] == ANSWER
        assert answer["removed_citations"] == 1
        assert answer["usage"] == {"prompt_tokens": 100, "completion_tokens": 10}
        assert answer["citations"] == answer["sources"]

        keywords = (await api.post(f"{path}/keywords", json={"query": "정산"}, headers=key)).json()
        assert keywords == {"source_chunks": 1, "terms": []}
        suggested = await api.post(
            f"{path}/keywords/suggestions", json={"query": "정산"}, headers=key
        )
        body = suggested.json()
        assert body["usage"] == {"prompt_tokens": 100, "completion_tokens": 10}
        assert body["suggestions"][0]["term"] == "출장비"
        assert body["suggestions"][0]["in_documents"] is True
        async with api_client(headers=key) as key_only:
            assert (await key_only.get(f"{path}/answer-status")).status_code == 200
            assert (await key_only.get(f"{path}/conversations")).status_code == 401

        chosen = {"model_id": None, "answer_mode": "agentic"}
        assert (await api.put(f"{path}/settings", json=chosen)).status_code == 200
        agentic = (await api.post(f"{path}/answers", json={"question": "기한은?"})).json()
        assert agentic["mode"] == "agentic"
        assert agentic["searches"] == ["기한은?", "정산 기한"]
        assert agentic["citations"][0]["neighbor_chunk_indexes"] == [1]


@pytest.mark.asyncio
async def test_synonyms_reach_the_search() -> None:
    """
    64KB가 넘는 동의어 사전을 저장하고, 답변이 동의어를 덧붙여 검색했다고 알리는지 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        large = [[f"{number:03d}{'가' * 40}{n}" for n in range(20)] for number in range(499)]
        groups = [["출장비", " 여비 ", "여비"], *large]
        saved = await project.api.put(f"{project.path}/synonyms", json={"groups": groups})
        assert saved.status_code == 200, saved.text
        assert saved.json()["groups"] == [["출장비", "여비"], *large]
        assert (await project.api.get(f"{project.path}/synonyms")).json() == saved.json()

        answer = await project.api.post(f"{project.path}/answers", json={"question": "출장비는?"})
        assert answer.json()["expanded_terms"] == ["여비"]

        for invalid in ([["가" * 51, "나"]], [["a", "b"]] * 501, [["a", 1]], None):
            refused = await project.api.put(f"{project.path}/synonyms", json={"groups": invalid})
            assert refused.status_code == 422


@pytest.mark.asyncio
async def test_models_are_registered_tested_and_removed() -> None:
    """
    카탈로그 모델의 등록·프로젝트 선택·실제 이름 기록·삭제와, 시험 실패 때 되돌리기를 확인한다.

    :return: 없음.
    """

    async with chat_project() as project:
        api = project.api
        added = await api.post(
            "/api/admin/models",
            json={"display_name": "시험 모델", "config": {**OLLAMA, "model": "good"}},
        )
        assert added.status_code == 201, added.text
        model = added.json()
        assert (model["endpoint"], model["has_api_key"]) == ("http://ollama.test:11434", False)
        state = await model_state()
        gateway_name = "catalog-" + model["id"].replace("-", "")[:12]
        assert gateway_name in state["allowed"]

        chosen = {"model_id": model["id"], "answer_mode": None, "query_expansion": False}
        settings = (await api.put(f"{project.path}/settings", json=chosen)).json()
        assert settings["effective_model"] == "시험 모델"
        request_id = str(uuid4())
        await api.post(
            f"{project.path}/answers",
            json={"question": "기한은?"},
            headers={"X-Request-ID": request_id},
        )
        assert [call["model"] for call in await calls_of(request_id)] == [gateway_name]
        _, attempts = await usage_of(request_id)
        assert [call.model for call in attempts] == ["good"]

        failed = await api.post(
            "/api/admin/models",
            json={"display_name": "없는 모델", "config": {**OLLAMA, "model": "missing"}},
        )
        assert failed.status_code == 422
        assert failed.json() == {"detail": {"code": "ANSWER_MODEL_NOT_FOUND"}}
        after = await model_state()
        assert after["allowed"] == state["allowed"]
        assert after["models"] == state["models"]

        assert (await api.delete(f"/api/admin/models/{model['id']}")).status_code == 204
        assert (await api.delete(f"/api/admin/models/{model['id']}")).status_code == 404
        assert gateway_name not in (await model_state())["allowed"]
        settings = (await api.get(f"{project.path}/settings")).json()
        assert (settings["model_id"], settings["effective_model"]) == (None, "local-chat")


@pytest.mark.asyncio
async def test_page_images_are_sent_only_to_models_that_read_them() -> None:
    """
    그림을 읽는 모델에서만 페이지 이미지를 켤 수 있고, 켜면 마지막 답변 호출에만 원본 쪽이
    들어가는지 확인한다. 켠 뒤 그림을 거절하면 글자만으로 다시 부르지 않고 실패하는지도 확인한다.

    :return: 없음.
    """

    async with chat_project("여비 규정.pdf", make_pdf()) as project:
        api, path = project.api, f"{project.path}/settings"
        models = {}
        for name in ("vision", "blind", "text"):
            added = await api.post(
                "/api/admin/models",
                json={"display_name": name, "config": {**OLLAMA, "model": name}},
            )
            assert added.status_code == 201, added.text
            models[name] = added.json()["id"]

        def choice(name: str) -> dict[str, Any]:
            """
            페이지 이미지를 켜고 모델을 고른 설정을 만든다.

            :param name: 등록한 모델 이름.
            :return: 설정 저장 요청 본문.
            """

            return {"model_id": models[name], "answer_mode": None, "page_images": True}

        for name in ("blind", "text"):
            refused = await api.put(path, json=choice(name))
            assert refused.status_code == 422
            assert refused.json() == {"detail": {"code": "ANSWER_MODEL_CANNOT_READ_IMAGES"}}
            assert (await api.get(path)).json()["page_images"] is False

        saved = await api.put(path, json=choice("vision"))
        assert saved.status_code == 200 and saved.json()["page_images"] is True

        request_id = str(uuid4())
        answer = await api.post(
            f"{project.path}/answers",
            json={"question": "기한은?"},
            headers={"X-Request-ID": request_id},
        )
        assert answer.status_code == 200, answer.text
        assert answer.json()["page_image_count"] == 1
        (call,) = await calls_of(request_id)
        text, picture = call["messages"][-1]["content"]
        assert text["type"] == "text" and "기한은?" in text["text"]
        assert picture["image_url"]["url"].startswith("data:image/png;base64,iVBOR")

        # 설정을 저장한 뒤 모델이 그림을 받지 않게 된 상황을 만든다.
        async with httpx.AsyncClient(base_url=MODEL_SERVER, trust_env=False) as client:
            name = "catalog-" + models["vision"].replace("-", "")[:12]
            registered = next(
                item for item in (await model_state())["models"] if item["model_name"] == name
            )
            await client.post("/model/delete", json={"id": registered["model_info"]["id"]})
        rejected = await api.post(f"{project.path}/answers", json={"question": "기한은?"})
        assert rejected.status_code == 409
        assert rejected.json() == {"detail": {"code": "ANSWER_IMAGES_REJECTED"}}

        for model_id in models.values():
            assert (await api.delete(f"/api/admin/models/{model_id}")).status_code == 204


@pytest.mark.asyncio
async def test_system_model_changes_and_falls_back() -> None:
    """
    시스템 기본 모델·방식 변경과, 시험 실패 때 서버 기본으로 되돌리기를 확인한다.

    접속 키가 응답에 나오지 않는지도 확인한다.

    :return: 없음.
    """

    secret = "sk-secret-value-for-test"
    path = "/api/admin/answer-model"
    async with admin_client() as api:
        external = {"kind": "openai_compatible", "scope": "external", "model": "good"}
        changed = await api.put(
            path, json={**external, "base_url": "https://models.test/v1/", "api_key": secret}
        )
        assert changed.status_code == 200, changed.text
        view = changed.json()
        assert (view["source"], view["gateway_model"]) == ("custom", "custom-chat")
        assert (view["endpoint"], view["has_api_key"]) == ("https://models.test/v1", True)
        assert secret not in changed.text

        plain = await api.put(
            path, json={**external, "base_url": "http://models.test", "api_key": secret}
        )
        assert plain.status_code == 422
        assert plain.json() == {"detail": {"code": "EXTERNAL_UPSTREAM_REQUIRES_HTTPS"}}
        assert (await api.get(path)).json()["source"] == "custom"

        mode = await api.put("/api/admin/answer-mode", json={"mode": "agentic"})
        assert (mode.json()["answer_mode"], mode.json()["source"]) == ("agentic", "custom")

        failed = await api.put(path, json={**OLLAMA, "model": "missing"})
        assert failed.json() == {"detail": {"code": "ANSWER_MODEL_NOT_FOUND"}}
        view = (await api.get(path)).json()
        assert (view["source"], view["model"], view["answer_mode"]) == ("default", None, "agentic")
        assert not any(
            item["model_name"] == "custom-chat" for item in (await model_state())["models"]
        )

        assert (await api.post(f"{path}/reset")).status_code == 200
        restored = await api.put("/api/admin/answer-mode", json={"mode": None})
        assert restored.json()["answer_mode_is_default"] is True
        assert len(restored.json()["recent_changes"]) == 5
        assert (await api.put("/api/admin/answer-mode", json={})).status_code == 422
