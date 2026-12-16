"""
MCP 서버(api.routes.mcp)의 JSON-RPC 처리·Origin 검사와 문서 읽기 도구(api.services.mcp_tools)를
DB·OpenSearch·Garage 없이 검사한다. 인증·저장소·문서 조회는 테스트용 값으로 바꿔 끼운다.
"""

import importlib.metadata
import json
from collections.abc import Iterator
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.auth import ProjectAccess, mcp_key_access
from api.dependencies.database import get_session, get_usage_engine
from api.dependencies.documents import get_storage
from api.dependencies.search import get_search_client
from api.dependencies.settings import get_settings
from api.routes import mcp
from api.services import mcp_tools
from api.services.mcp_tools import ReadArgs
from domain.common.storage import ObjectStorage

PROJECT = UUID("00000000-0000-0000-0000-0000000000aa")
HEADERS = {"x-request-id": str(uuid4()), "authorization": "Bearer fq_test"}


def fake_access() -> ProjectAccess:
    """
    API 키로 확인한 것처럼 고정 프로젝트 접근을 돌려준다.

    :return: 조회자 역할의 프로젝트 접근.
    """

    return ProjectAccess(project_id=PROJECT, user_id=uuid4(), role="viewer", api_key_id=uuid4())


def unused() -> None:
    """
    도구가 쓰지 않는 의존성 자리를 채운다.

    :return: 없음.
    """

    return None


@pytest.fixture
def client() -> Iterator[TestClient]:
    """
    MCP 경로만 단 앱과 의존성을 바꿔 끼운 테스트 클라이언트를 만든다.

    :return: 테스트 클라이언트를 yield하는 이터레이터.
    """

    app = FastAPI()
    app.include_router(mcp.router)
    app.dependency_overrides[mcp_key_access] = fake_access
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(
        allowed_hosts=["folqena.internal"]
    )

    for dependency in (get_session, get_usage_engine, get_search_client, get_storage):
        app.dependency_overrides[dependency] = unused

    with TestClient(app) as test_client:
        yield test_client


def rpc(client: TestClient, method: str, params: dict[str, Any] | None = None, **extra: Any) -> Any:
    """
    JSON-RPC 요청 하나를 보내고 응답 JSON을 돌려준다.

    :param client: 테스트 클라이언트.
    :param method: 메서드 이름.
    :param params: 매개변수.
    :param extra: 요청 객체에 더할 항목(id 등).
    :return: 응답 JSON.
    """

    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method, **extra}
    if params is not None:
        message["params"] = params

    return client.post("/mcp", json=message, headers=HEADERS).json()


def test_initialize_negotiates_version_and_lists_read_only_tools(client: TestClient) -> None:
    """
    지원하는 프로토콜 버전은 그대로, 모르는 버전은 최신 지원 버전으로 답하고
    읽기 전용 도구 3개를 알리는지 확인한다.

    :param client: 테스트 클라이언트.
    :return: 없음.
    """

    known = rpc(client, "initialize", {"protocolVersion": "2025-06-18"})["result"]
    unknown = rpc(client, "initialize", {"protocolVersion": "1999-01-01"})["result"]
    tools = rpc(client, "tools/list")["result"]["tools"]

    assert known["protocolVersion"] == "2025-06-18"
    assert known["serverInfo"] == {
        "name": "folqena",
        "version": importlib.metadata.version("folqena"),
    }
    assert unknown["protocolVersion"] == mcp.SUPPORTED_PROTOCOLS[0]
    assert known["capabilities"] == {"tools": {"listChanged": False}}
    assert [tool["name"] for tool in tools] == [
        "search_documents",
        "list_documents",
        "read_document",
    ]
    assert all(tool["annotations"]["readOnlyHint"] for tool in tools)
    assert "query" in tools[0]["inputSchema"]["properties"]


def test_protocol_errors_and_notifications(client: TestClient) -> None:
    """
    알림은 202, 모르는 메서드·도구·잘못된 인자는 고정 JSON-RPC 오류,
    잘못된 JSON은 parse error인지 확인한다.

    :param client: 테스트 클라이언트.
    :return: 없음.
    """

    notification = client.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=HEADERS
    )
    assert notification.status_code == 202
    assert rpc(client, "resources/list")["error"]["code"] == -32601
    assert rpc(client, "tools/call", {"name": "delete_everything"})["error"]["code"] == -32602
    extra_field = rpc(client, "tools/call", {"name": "list_documents", "arguments": {"x": 1}})
    assert extra_field["error"]["code"] == -32602
    broken = client.post("/mcp", content=b"{not json", headers=HEADERS)
    assert broken.json()["error"]["code"] == -32700
    assert client.get("/mcp", headers=HEADERS).status_code == 405


def test_foreign_origin_is_rejected(client: TestClient) -> None:
    """
    허용 호스트가 아닌 Origin은 403, 허용 호스트 Origin은 통과하는지 확인한다.

    :param client: 테스트 클라이언트.
    :return: 없음.
    """

    message = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    foreign = client.post(
        "/mcp", json=message, headers={**HEADERS, "origin": "https://evil.example"}
    )
    allowed = client.post(
        "/mcp", json=message, headers={**HEADERS, "origin": "https://folqena.internal"}
    )

    assert foreign.status_code == 403
    assert allowed.json()["result"] == {}


def test_wildcard_hosts_do_not_restrict_origin(client: TestClient) -> None:
    """
    허용 호스트가 `*`(모든 주소)이면 어떤 Origin도 통과하는지 확인한다.

    :param client: 테스트 클라이언트.
    :return: 없음.
    """

    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(allowed_hosts=["*"])
    message = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    response = client.post(
        "/mcp", json=message, headers={**HEADERS, "origin": "https://any.example"}
    )

    assert response.json()["result"] == {}


def test_list_documents_call_returns_structured_content(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    tools/call이 도구 결과를 글자·구조화 결과로 함께 돌려주고, 키의 프로젝트로 호출하는지 확인한다.

    :param client: 테스트 클라이언트.
    :param monkeypatch: 도구 함수를 바꿔 끼울 pytest 도구.
    :return: 없음.
    """

    seen: dict[str, Any] = {}

    async def fake_list(session: object, project_id: UUID, args: object) -> dict[str, Any]:
        """
        호출 인자를 기록하고 고정 목록을 돌려준다.

        :param session: 쓰지 않는 세션.
        :param project_id: 키의 프로젝트.
        :param args: 검증한 입력.
        :return: 고정 목록.
        """

        seen["project"] = project_id
        return {"total": 1, "documents": [{"filename": "합성.docx"}]}

    monkeypatch.setattr(mcp, "list_documents", fake_list)
    result = rpc(client, "tools/call", {"name": "list_documents", "arguments": {"limit": 5}})[
        "result"
    ]

    assert seen["project"] == PROJECT
    assert result["isError"] is False
    assert result["structuredContent"]["documents"][0]["filename"] == "합성.docx"
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


class FakeStorage:
    """
    분석 결과 JSON 하나를 돌려주는 가짜 객체 저장소다.
    """

    def __init__(self, payload: dict[str, Any]) -> None:
        """
        돌려줄 결과를 보관한다.

        :param payload: 결과 JSON.
        :return: 없음.
        """

        self.payload = payload

    async def request(self, method: str, key: str) -> bytes:
        """
        결과 JSON을 bytes로 돌려준다.

        :param method: HTTP 메서드(GET만 쓴다).
        :param key: 객체 키.
        :return: 결과 JSON bytes.
        """

        return json.dumps(self.payload).encode()


async def test_read_document_slices_blocks_and_fills_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    블록을 start·max_blocks로 잘라 next_start를 알려 주고,
    표 블록은 셀 글자로 채우며, page로 거르는지 확인한다.

    :param monkeypatch: 문서 조회를 바꿔 끼울 pytest 도구.
    :return: 없음.
    """

    document_id = uuid4()

    class Found:
        """
        조회된 문서 대신 쓰는 값이다.
        """

        id = document_id
        filename = "합성.docx"
        status = "succeeded"
        result_key = "projects/p/documents/d/results/r.json"

    async def fake_find(session: object, project_id: UUID, wanted: UUID) -> Found:
        """
        고정 문서를 돌려준다.

        :param session: 쓰지 않는 세션.
        :param project_id: 키의 프로젝트.
        :param wanted: 찾는 문서 ID.
        :return: 고정 문서.
        """

        return Found()

    cells = [
        {"text": text, "start_row_offset_idx": row, "start_col_offset_idx": column}
        for row, column, text in [(0, 0, "항목"), (0, 1, "금액"), (1, 0, "인건비"), (1, 1, "300")]
    ]
    payload = {
        "document": {"tables": [{"self_ref": "#/tables/0", "data": {"table_cells": cells}}]},
        "reading": {
            "blocks": [
                {
                    "kind": "section_header",
                    "page_nos": [1],
                    "text": "예산",
                    "source_refs": ["#/texts/0"],
                },
                {"kind": "table", "page_nos": [1], "text": "", "source_refs": ["#/tables/0"]},
                {
                    "kind": "text",
                    "page_nos": [2],
                    "text": "둘째 쪽 문단",
                    "source_refs": ["#/texts/1"],
                },
            ]
        },
    }
    monkeypatch.setattr(mcp_tools, "find_document", fake_find)
    storage = cast(ObjectStorage, FakeStorage(payload))
    session = cast(AsyncSession, None)

    first = await mcp_tools.read_document(
        session, storage, PROJECT, ReadArgs(document_id=document_id, max_blocks=2)
    )
    second = await mcp_tools.read_document(
        session, storage, PROJECT, ReadArgs(document_id=document_id, start=first["next_start"])
    )
    page_two = await mcp_tools.read_document(
        session, storage, PROJECT, ReadArgs(document_id=document_id, page=2)
    )

    assert [block["index"] for block in first["blocks"]] == [0, 1]
    assert first["blocks"][1]["text"] == "항목 | 금액\n인건비 | 300"
    assert first["next_start"] == 2
    assert [block["text"] for block in second["blocks"]] == ["둘째 쪽 문단"]
    assert second["next_start"] is None
    assert [block["index"] for block in page_two["blocks"]] == [2]
