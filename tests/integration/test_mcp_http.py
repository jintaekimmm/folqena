"""
실행 중인 MCP 서버(`/mcp`)를 실제 HTTP로 호출해 외부 AI 도구가 기대하는 동작을 검사한다.

배포와 같은 HTTPS 프록시로 요청하며 서버 코드를 불러오지 않는다.
HTTP 검색·사용량 API도 함께 검사한다.

프로젝트·API 키·문서는 HTTP API와 실제 worker로 준비한다. 임베딩 모델이 없는
환경이라 검색용 chunk는 테스트 OpenSearch에 직접 넣고 키워드 검색으로 확인한다.

문서 테스트 전용 DB가 아니거나 OpenSearch 호스트가 opensearch-test가 아니면 실행을 거부한다.
"""

import asyncio
import hashlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from docx import Document as WordDocument
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models.account import ProjectApiKey
from domain.models.document import Document
from domain.models.usage import UsageRun
from domain.search.chunk_index import CHUNK_INDEX_ALIAS, chunk_document_id
from provision.search_index import SearchIndexSettings, create_client
from tests.fixtures.accounts import admin_client, api_client, check_target, create_project
from tests.fixtures.documents import make_docx
from tests.fixtures.office import make_pptx

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("TEST_MCP") != "1", reason="isolated MCP stack required"),
]

FINISHED_STATUSES = ("succeeded", "needs_review", "failed", "cancelled")
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
MAX_BODY_BYTES = 64 * 1024


@dataclass
class McpProject:
    """
    검사용 프로젝트 하나와 그 프로젝트의 조회 키, 준비 요청에 쓰는 관리자 클라이언트다.
    """

    admin: httpx.AsyncClient
    project_id: str
    key_id: str
    key: str

    @property
    def path(self) -> str:
        """
        프로젝트 API의 기준 경로를 만든다.

        :return: `/api/projects/{id}`.
        """

        return f"/api/projects/{self.project_id}"


async def new_project(admin: httpx.AsyncClient) -> McpProject:
    """
    새 프로젝트와 viewer API 키를 만든다.

    :param admin: 시스템 관리자 클라이언트.
    :return: 검사용 프로젝트.
    """

    project_id = await create_project(admin, "mcp")
    response = await admin.post(
        f"/api/projects/{project_id}/api-keys", json={"name": "mcp", "role": "viewer"}
    )
    assert response.status_code == 201
    created = response.json()

    return McpProject(admin=admin, project_id=project_id, key_id=created["id"], key=created["key"])


@asynccontextmanager
async def mcp_project() -> AsyncIterator[McpProject]:
    """
    관리자로 로그인해 검사용 프로젝트 하나를 준비한다.

    :return: 블록이 끝나면 관리자 연결을 닫는 검사용 프로젝트를 yield한다.
    """

    async with admin_client() as admin:
        yield await new_project(admin)


async def post_mcp(
    key: str | None, content: bytes, headers: dict[str, str] | None = None
) -> httpx.Response:
    """
    검사 대상 서버에 본문을 그대로 보낸다.

    :param key: API 키 원문. None이면 인증 헤더를 보내지 않는다.
    :param content: 요청 본문 bytes.
    :param headers: 추가하거나 바꿀 헤더.
    :return: HTTP 응답.
    """

    sent = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if key is not None:
        sent["Authorization"] = f"Bearer {key}"

    async with api_client() as client:
        return await client.post("/mcp", content=content, headers=sent | (headers or {}))


async def rpc(
    key: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    message_id: int | str = 1,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """
    JSON-RPC 요청 하나를 보낸다.

    :param key: API 키 원문. None이면 인증 헤더를 보내지 않는다.
    :param method: MCP 메서드 이름.
    :param params: 메서드 인자. None이면 넣지 않는다.
    :param message_id: 요청 id.
    :param headers: 추가 헤더.
    :return: HTTP 응답.
    """

    message: dict[str, Any] = {"jsonrpc": "2.0", "id": message_id, "method": method}
    if params is not None:
        message["params"] = params

    return await post_mcp(key, json.dumps(message).encode(), headers)


async def call_tool(
    key: str, name: str, arguments: dict[str, Any], expect_error: bool = False
) -> dict[str, Any]:
    """
    도구를 호출하고, 글자 결과와 구조화 결과가 같은지 확인한 뒤 구조화 결과를 돌려준다.

    :param key: API 키 원문.
    :param name: 도구 이름.
    :param arguments: 도구 인자.
    :param expect_error: 도구 실패(isError)를 기대하면 True.
    :return: structuredContent.
    """

    response = await rpc(key, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is expect_error, result["structuredContent"].get("error")
    assert [item["type"] for item in result["content"]] == ["text"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    structured = result["structuredContent"]
    assert isinstance(structured, dict)

    return structured


async def upload(project: McpProject, filename: str, content: bytes) -> str:
    """
    문서를 올리고 worker 처리가 끝날 때까지 최대 30초 기다린다.

    :param project: 검사용 프로젝트.
    :param filename: 저장할 파일 이름.
    :param content: 파일 bytes.
    :return: 처리에 성공한 문서 ID.
    :raises AssertionError: 업로드·처리가 실패했거나 시간이 지난 경우.
    """

    response = await project.admin.post(
        f"{project.path}/documents",
        params={"filename": filename},
        headers={"Idempotency-Key": str(uuid4())},
        content=content,
    )
    assert response.status_code == 202, response.status_code
    document_id = str(response.json()["id"])

    for _ in range(60):
        status = await project.admin.get(f"{project.path}/documents/{document_id}")
        body = status.json()
        if body["status"] in FINISHED_STATUSES:
            assert body["status"] == "succeeded", body["error_code"]
            return document_id

        await asyncio.sleep(0.5)

    raise AssertionError("DOCUMENT_PROCESSING_TIMEOUT")


@asynccontextmanager
async def database_session() -> AsyncIterator[AsyncSession]:
    """
    문서 테스트 DB의 세션을 연다. HTTP로 만들 수 없는 상태를 준비하거나 기록을 확인할 때만 쓴다.

    :return: 블록이 끝나면 세션과 엔진을 정리하는 DB 세션을 yield한다.
    """

    check_target()
    engine = create_database_engine(load_settings())
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
    finally:
        await engine.dispose()


async def current_result_key(document_id: str) -> str:
    """
    문서의 현재 분석 결과 위치를 DB에서 읽는다.

    :param document_id: 처리를 마친 문서 ID.
    :return: 결과 객체 키.
    """

    async with database_session() as session:
        key = await session.scalar(
            select(Document.result_key).where(Document.id == UUID(document_id))
        )

    assert key is not None

    return key


async def set_document(document_id: str, **values: Any) -> None:
    """
    문서 행의 열을 바꿔 HTTP로 만들기 어려운 상태를 준비한다.

    :param document_id: 바꿀 문서 ID.
    :param values: 열 이름과 새 값.
    :return: 없음.
    """

    async with database_session() as session:
        await session.execute(
            update(Document).where(Document.id == UUID(document_id)).values(**values)
        )
        await session.commit()


def index_chunk(project_id: str, document_id: str, result_key: str, number: int, body: str) -> None:
    """
    테스트 OpenSearch에 본문 chunk 하나를 넣고 바로 검색되게 한다.

    :param project_id: chunk의 프로젝트.
    :param document_id: chunk의 문서.
    :param result_key: chunk를 만든 분석 결과 위치.
    :param number: 문서 안 chunk 번호.
    :param body: 본문.
    :return: 없음.
    :raises RuntimeError: 격리된 테스트 OpenSearch가 아닌 경우.
    """

    settings = SearchIndexSettings()
    if settings.opensearch_host != "opensearch-test":
        raise RuntimeError("OPENSEARCH_TEST_TARGET_REFUSED")

    source = {
        "project_id": project_id,
        "document_id": document_id,
        "result_key": result_key,
        "deleted": False,
        "chunk_index": number,
        "kind": "text",
        "text": body,
        "body": body,
        "heading_path": ["여비 규정", "제3조"],
        "source_refs": [f"#/texts/{number}"],
        "page_nos": [number + 1],
        "review_issue_ids": [],
        "content_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "indexed_at": datetime.now(UTC).isoformat(),
    }
    path = f"/{CHUNK_INDEX_ALIAS}/_doc/{chunk_document_id(UUID(document_id), number)}"
    with create_client(settings) as client:
        response = client.put(path, params={"refresh": "true"}, json=source)

    assert response.status_code in (200, 201), response.status_code


def long_docx() -> bytes:
    """
    한 번에 읽을 수 있는 20,000자를 나눠 확인하도록 9,000자 문단 세 개의 DOCX를 만든다.

    :return: DOCX bytes.
    """

    document = WordDocument()
    for letter in ("가", "나", "다"):
        document.add_paragraph(letter * 9_000)

    output = BytesIO()
    document.save(output)

    return output.getvalue()


async def assert_refused(response: httpx.Response, status: int, code: str) -> None:
    """
    HTTP 오류 상태와 고정 오류 코드를 확인한다.

    :param response: 검사할 응답.
    :param status: 기대하는 HTTP 상태.
    :param code: 기대하는 오류 코드.
    :return: 없음.
    """

    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}


@pytest.mark.asyncio
async def test_only_valid_project_keys_are_accepted() -> None:
    """
    키 없음·잘못된 키·세션 쿠키만·만료·폐기된 키는 401이고 인증 방식을 알리는지,
    보관한 프로젝트의 키는 읽기를 계속할 수 있는지 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        missing = await rpc(None, "ping")
        await assert_refused(missing, 401, "API_KEY_REQUIRED")
        assert missing.headers["www-authenticate"] == "Bearer"

        invalid = await rpc("fq_not-a-real-key", "ping")
        await assert_refused(invalid, 401, "API_KEY_INVALID")
        assert invalid.headers["www-authenticate"] == "Bearer"

        cookies = "; ".join(f"{name}={value}" for name, value in project.admin.cookies.items())
        assert cookies
        session_only = await rpc(None, "ping", headers={"Cookie": cookies})
        await assert_refused(session_only, 401, "API_KEY_REQUIRED")

        assert (await rpc(project.key, "ping")).json()["result"] == {}
        archived = await project.admin.post(f"{project.path}/archive")
        assert archived.status_code == 200
        assert (await call_tool(project.key, "list_documents", {}))["total"] == 0

        expired = await new_project(project.admin)
        async with database_session() as session:
            await session.execute(
                update(ProjectApiKey)
                .where(ProjectApiKey.id == UUID(expired.key_id))
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
            await session.commit()
        await assert_refused(await rpc(expired.key, "ping"), 401, "API_KEY_INVALID")

        revoked = await new_project(project.admin)
        removed = await project.admin.delete(f"{revoked.path}/api-keys/{revoked.key_id}")
        assert removed.status_code == 204
        await assert_refused(await rpc(revoked.key, "ping"), 401, "API_KEY_INVALID")


@pytest.mark.asyncio
async def test_transport_rules() -> None:
    """
    GET은 405, 허용하지 않은 Origin은 403, 64KB를 넘는 본문은 413, 알림은 본문 없는 202인지와
    보낸 요청 ID를 응답 헤더로 돌려주는지 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        async with api_client() as client:
            stream = await client.get("/mcp", headers={"Authorization": f"Bearer {project.key}"})
        assert stream.status_code == 405
        assert stream.headers["allow"] == "POST"

        foreign = await rpc(project.key, "ping", headers={"Origin": "https://evil.example"})
        await assert_refused(foreign, 403, "ORIGIN_NOT_ALLOWED")
        allowed = await rpc(project.key, "ping", headers={"Origin": "https://localhost:8443"})
        assert allowed.status_code == 200

        message = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        largest = message + b" " * (MAX_BODY_BYTES - len(message))
        assert (await post_mcp(project.key, largest)).status_code == 200
        too_large = await post_mcp(project.key, largest + b" ")
        await assert_refused(too_large, 413, "MCP_BODY_TOO_LARGE")

        notification = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        accepted = await post_mcp(project.key, notification.encode())
        assert accepted.status_code == 202
        assert accepted.content == b""

        request_id = str(uuid4())
        echoed = await rpc(project.key, "ping", headers={"X-Request-ID": request_id})
        assert echoed.headers["x-request-id"] == request_id


@pytest.mark.asyncio
async def test_initialize_and_tool_list() -> None:
    """
    지원하는 프로토콜 버전은 그대로, 모르는 버전은 최신 버전으로 답하는지와 도구 3개의 이름·입력
    조건·읽기 전용 표시를 확인한다. 설명 문구와 JSON Schema의 표기 차이는 검사하지 않는다.

    :return: 없음.
    """

    async with mcp_project() as project:
        for requested, expected in (
            ("2025-11-25", "2025-11-25"),
            ("2025-06-18", "2025-06-18"),
            ("2025-03-26", "2025-03-26"),
            ("1999-01-01", "2025-11-25"),
        ):
            response = await rpc(project.key, "initialize", {"protocolVersion": requested})
            result = response.json()["result"]
            assert result["protocolVersion"] == expected
            assert result["capabilities"] == {"tools": {"listChanged": False}}
            assert result["serverInfo"]["name"] == "folqena"
            assert result["serverInfo"]["version"]
            assert result["instructions"]

        tools = (await rpc(project.key, "tools/list")).json()["result"]["tools"]

    schemas = {tool["name"]: tool["inputSchema"] for tool in tools}
    assert {name: set(schema["properties"]) for name, schema in schemas.items()} == {
        "search_documents": {"query", "size", "mode", "document_ids", "tags"},
        "list_documents": {"filename", "limit", "offset"},
        "read_document": {"document_id", "start", "max_blocks", "page"},
    }
    assert schemas["search_documents"]["required"] == ["query"]
    assert not schemas["list_documents"].get("required")
    assert schemas["read_document"]["required"] == ["document_id"]
    assert all(schema["additionalProperties"] is False for schema in schemas.values())
    for tool in tools:
        assert tool["description"]
        assert tool["annotations"] == {"readOnlyHint": True, "openWorldHint": False}


@pytest.mark.asyncio
async def test_protocol_errors_keep_the_request_id() -> None:
    """
    깨진 JSON·JSON-RPC가 아닌 본문·모르는 메서드와 도구가 HTTP 200의 고정 오류 코드로 답하고,
    숫자·문자열 요청 id를 그대로 돌려주는지 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        for content, code in (
            (b"{not json", PARSE_ERROR),
            (b"[]", INVALID_REQUEST),
            (b'{"id": 1, "method": "ping"}', INVALID_REQUEST),
            (b'{"jsonrpc": "1.0", "id": 1, "method": "ping"}', INVALID_REQUEST),
            (b'{"jsonrpc": "2.0", "id": 1}', INVALID_REQUEST),
        ):
            response = await post_mcp(project.key, content)
            assert response.status_code == 200
            assert response.json()["jsonrpc"] == "2.0"
            assert response.json()["id"] is None
            assert response.json()["error"]["code"] == code

        for message_id in (7, "요청-7"):
            succeeded = await rpc(project.key, "ping", message_id=message_id)
            assert succeeded.json() == {"jsonrpc": "2.0", "id": message_id, "result": {}}
            unknown = await rpc(project.key, "resources/list", message_id=message_id)
            assert unknown.json()["id"] == message_id
            assert unknown.json()["error"]["code"] == METHOD_NOT_FOUND

        for params in (
            {},
            {"name": "delete_everything"},
            {"name": "list_documents", "arguments": 1},
        ):
            refused = await rpc(project.key, "tools/call", params)
            assert refused.json()["error"]["code"] == INVALID_PARAMS


@pytest.mark.asyncio
async def test_tool_arguments_are_limited() -> None:
    """
    각 도구의 빠진 인자·모르는 인자·범위를 벗어난 값이 도구를 실행하지 않고 -32602로 거부되며,
    오류에 입력 원문이 들어가지 않는지 확인한다.

    :return: 없음.
    """

    document_id = str(uuid4())
    refused: list[tuple[str, dict[str, Any]]] = [
        ("search_documents", {}),
        ("search_documents", {"query": ""}),
        ("search_documents", {"query": "   "}),
        ("search_documents", {"query": "비밀원문" * 126}),
        ("search_documents", {"query": "비밀원문", "size": 0}),
        ("search_documents", {"query": "비밀원문", "size": 21}),
        ("search_documents", {"query": "비밀원문", "mode": "fuzzy"}),
        ("search_documents", {"query": "비밀원문", "project_id": document_id}),
        ("search_documents", {"query": "비밀원문", "document_ids": ["비밀원문"]}),
        ("search_documents", {"query": "비밀원문", "tags": []}),
        ("list_documents", {"limit": 0}),
        ("list_documents", {"limit": 51}),
        ("list_documents", {"offset": -1}),
        ("list_documents", {"offset": 10_001}),
        ("list_documents", {"filename": ""}),
        ("list_documents", {"filename": "가" * 101}),
        ("list_documents", {"비밀원문": 1}),
        ("read_document", {}),
        ("read_document", {"document_id": "비밀원문"}),
        ("read_document", {"document_id": document_id, "start": -1}),
        ("read_document", {"document_id": document_id, "max_blocks": 0}),
        ("read_document", {"document_id": document_id, "max_blocks": 61}),
        ("read_document", {"document_id": document_id, "page": 0}),
    ]

    async with mcp_project() as project:
        for name, arguments in refused:
            response = await rpc(project.key, "tools/call", {"name": name, "arguments": arguments})
            body = response.json()
            assert response.status_code == 200
            assert body.get("error", {}).get("code") == INVALID_PARAMS, (name, arguments)
            assert "비밀원문" not in json.dumps(body, ensure_ascii=False)


@pytest.mark.asyncio
async def test_list_documents_pages_filters_and_isolates() -> None:
    """
    최근 올린 순서·쪽 넘김·파일 이름 검색(`%`·`_`는 글자 그대로)을 확인하고,
    삭제한 문서와 다른 프로젝트의 문서가 나오지 않는지 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        first = await upload(project, "여비_규정.docx", make_docx(1))
        second = await upload(project, "여비 규정 100%.docx", make_docx(2))
        third = await upload(project, "Security Policy.docx", make_docx(3))

        listed = await call_tool(project.key, "list_documents", {})
        assert listed["total"] == 3
        assert [item["document_id"] for item in listed["documents"]] == [third, second, first]
        newest = listed["documents"][0]
        assert set(newest) == {
            "document_id",
            "filename",
            "status",
            "readable",
            "uploaded_at",
            "tags",
        }
        assert newest["filename"] == "Security Policy.docx"
        assert newest["status"] == "succeeded"
        assert newest["readable"] is True
        assert datetime.fromisoformat(newest["uploaded_at"]).tzinfo is not None

        middle = await call_tool(project.key, "list_documents", {"limit": 1, "offset": 1})
        assert middle["total"] == 3
        assert [item["document_id"] for item in middle["documents"]] == [second]

        for filename, expected in (
            ("규정", [second, first]),
            ("security", [third]),
            ("_", [first]),
            ("%", [second]),
            ("없는 이름", []),
        ):
            found = await call_tool(project.key, "list_documents", {"filename": filename})
            assert [item["document_id"] for item in found["documents"]] == expected, filename
            assert found["total"] == len(expected)

        deleted = await project.admin.delete(
            f"{project.path}/documents/{third}", params={"remove_search_data": "false"}
        )
        assert deleted.status_code == 200
        remaining = await call_tool(project.key, "list_documents", {})
        assert [item["document_id"] for item in remaining["documents"]] == [second, first]

        other = await new_project(project.admin)
        assert await call_tool(other.key, "list_documents", {}) == {"total": 0, "documents": []}


@pytest.mark.asyncio
async def test_read_document_returns_blocks_in_parts() -> None:
    """
    블록 번호·표 글자·이어 읽기 위치·쪽 거르기와 한 번에 20,000자 제한을 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        slides = await upload(project, "분기 계획.pptx", make_pptx())
        whole = await call_tool(project.key, "read_document", {"document_id": slides})
        blocks = whole["blocks"]
        assert whole["document_id"] == slides
        assert whole["filename"] == "분기 계획.pptx"
        assert whole["next_start"] is None
        assert whole["total_blocks"] == len(blocks) >= 4
        assert [block["index"] for block in blocks] == list(range(len(blocks)))
        assert all(set(block) == {"index", "kind", "page_nos", "text"} for block in blocks)
        tables = [block["text"] for block in blocks if block["kind"] == "table"]
        assert tables == ["항목 | 금액\n인건비 | 1200\n장비 | 0"]

        part = await call_tool(
            project.key, "read_document", {"document_id": slides, "max_blocks": 2}
        )
        assert part["blocks"] == blocks[:2]
        assert part["next_start"] == 2
        rest = await call_tool(
            project.key, "read_document", {"document_id": slides, "start": part["next_start"]}
        )
        assert rest["blocks"] == blocks[2:]
        assert rest["next_start"] is None

        page = await call_tool(project.key, "read_document", {"document_id": slides, "page": 2})
        assert page["blocks"] == [block for block in blocks if 2 in block["page_nos"]]
        assert page["blocks"]
        assert page["total_blocks"] == len(blocks)
        beyond = await call_tool(project.key, "read_document", {"document_id": slides, "page": 99})
        assert beyond["blocks"] == []
        assert beyond["next_start"] is None

        long = await upload(project, "긴 문단.docx", long_docx())
        limited = await call_tool(project.key, "read_document", {"document_id": long})
        assert [block["text"][0] for block in limited["blocks"]] == ["가", "나"]
        assert limited["next_start"] == 2


@pytest.mark.asyncio
async def test_read_document_refuses_unavailable_documents() -> None:
    """
    없는 문서·다른 프로젝트·삭제한 문서, 분석을 마치지 않은 문서, 저장소에 결과가 없는 문서를
    각각 정해진 도구 오류로 알리는지 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        document_id = await upload(project, "여비 규정.docx", make_docx())
        arguments = {"document_id": document_id}
        other = await new_project(project.admin)

        async def error_of(key: str, wanted: dict[str, Any]) -> str:
            """
            실패를 기대하고 read_document를 불러 오류 코드를 돌려준다.

            :param key: API 키 원문.
            :param wanted: 도구 인자.
            :return: 도구 오류 코드.
            """

            result = await call_tool(key, "read_document", wanted, expect_error=True)
            assert set(result) == {"error"}

            return str(result["error"])

        assert await error_of(project.key, {"document_id": str(uuid4())}) == "DOCUMENT_NOT_FOUND"
        assert await error_of(other.key, arguments) == "DOCUMENT_NOT_FOUND"

        result_key = await current_result_key(document_id)
        await set_document(document_id, result_key=f"{result_key}-missing")
        assert await error_of(project.key, arguments) == "RESULT_UNAVAILABLE"
        await set_document(document_id, result_key=result_key, status="failed")
        assert await error_of(project.key, arguments) == "RESULT_NOT_READY"
        listed = await call_tool(project.key, "list_documents", {})
        assert listed["documents"][0]["readable"] is False

        await set_document(document_id, status="succeeded")
        deleted = await project.admin.delete(
            f"{project.path}/documents/{document_id}", params={"remove_search_data": "false"}
        )
        assert deleted.status_code == 200
        assert await error_of(project.key, arguments) == "DOCUMENT_NOT_FOUND"


@pytest.mark.asyncio
async def test_search_documents_returns_only_current_project_chunks() -> None:
    """
    키워드 검색 결과의 내용·점수 순서·결과 수 제한·같은 본문 합치기를 확인하고, 다른 프로젝트·
    이전 분석 결과·삭제한 문서의 chunk가 나오지 않는지 확인한다.

    :return: 없음.
    """

    strong = "출장비 신청 기한은 출장비 사용 뒤 5일이다."
    weak = "숙박 영수증과 교통비 자료를 모아 회계 담당에게 내면 출장비 정산이 끝난다."
    arguments = {"query": "출장비", "mode": "keyword"}

    async with mcp_project() as project:
        first = await upload(project, "여비 규정.docx", make_docx(1))
        copy = await upload(project, "여비 규정 사본.docx", make_docx(2))
        first_key = await current_result_key(first)
        index_chunk(project.project_id, first, first_key, 0, strong)
        index_chunk(project.project_id, first, first_key, 1, weak)
        index_chunk(project.project_id, first, "results/old.json", 2, "이전 출장비 기준")
        index_chunk(project.project_id, copy, await current_result_key(copy), 0, strong)

        other = await new_project(project.admin)
        foreign = await upload(other, "다른 프로젝트.docx", make_docx(3))
        foreign_body = "다른 프로젝트의 출장비 기준"
        index_chunk(other.project_id, foreign, await current_result_key(foreign), 0, foreign_body)

        results = (await call_tool(project.key, "search_documents", arguments))["results"]
        assert [item["text"] for item in results] == [strong, weak]
        assert results[0]["score"] > results[1]["score"] > 0
        second = dict(results[1])
        second.pop("score")
        assert second == {
            "document_id": first,
            "filename": "여비 규정.docx",
            "page_nos": [2],
            "heading_path": ["여비 규정", "제3조"],
            "kind": "text",
            "text": weak,
        }

        limited = await call_tool(project.key, "search_documents", arguments | {"size": 1})
        assert [item["text"] for item in limited["results"]] == [strong]
        nothing = await call_tool(
            project.key, "search_documents", {"query": "양자역학", "mode": "keyword"}
        )
        assert nothing == {"results": []}

        found = await call_tool(other.key, "search_documents", arguments)
        assert [item["text"] for item in found["results"]] == [foreign_body]

        for document_id in (first, copy):
            deleted = await project.admin.delete(
                f"{project.path}/documents/{document_id}", params={"remove_search_data": "false"}
            )
            assert deleted.status_code == 200
        # 검색 엔진의 삭제 표시가 늦어도(이 환경은 색인 작업을 끔) DB 상태로 걸러야 한다.
        assert await call_tool(project.key, "search_documents", arguments) == {"results": []}


@pytest.mark.asyncio
async def test_search_is_limited_to_the_chosen_documents() -> None:
    """
    실제 검색 엔진에서 파일·태그·올린 시각으로 좁힌 검색이 그 문서의 문단만 돌려주는지 확인한다.

    맞는 문서가 없거나 다른 프로젝트 문서를 고르면 프로젝트 전체가 아니라 빈 결과여야 한다.
    태그 저장의 정리·상한·권한과 태그 목록, 태그로 거른 파일 목록도 확인한다.

    :return: 없음.
    """

    async with mcp_project() as project:
        old = await upload(project, "여비 규정 2025.docx", make_docx(1))
        new = await upload(project, "여비 규정 2026.docx", make_docx(2))
        for document_id, body in ((old, "출장비 기한은 5일이다."), (new, "출장비 기한은 7일이다.")):
            index_chunk(
                project.project_id, document_id, await current_result_key(document_id), 0, body
            )

        saved = await project.admin.put(
            f"{project.path}/documents/{new}/tags", json={"tags": [" 시행 중 ", "여비", "여비"]}
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["tags"] == ["시행 중", "여비"]
        await project.admin.put(f"{project.path}/documents/{old}/tags", json={"tags": ["여비"]})
        assert (await project.admin.get(f"{project.path}/tags")).json() == {
            "items": [{"tag": "시행 중", "documents": 1}, {"tag": "여비", "documents": 2}]
        }
        listed = await project.admin.get(f"{project.path}/documents", params={"tag": "시행 중"})
        assert [item["id"] for item in listed.json()["items"]] == [new]
        for invalid in (["가" * 31], [""], [str(number) for number in range(11)], "여비", None):
            refused = await project.admin.put(
                f"{project.path}/documents/{new}/tags", json={"tags": invalid}
            )
            assert refused.status_code == 422, invalid

        other = await new_project(project.admin)
        foreign = await upload(other, "다른 프로젝트.docx", make_docx(3))
        index_chunk(
            other.project_id, foreign, await current_result_key(foreign), 0, "다른 출장비 기한"
        )
        uploaded = {
            item["id"]: item["created_at"]
            for item in (await project.admin.get(f"{project.path}/documents")).json()["items"]
        }

        cases: list[tuple[dict[str, Any], set[str]]] = [
            ({}, {old, new}),
            ({"tags": [], "document_ids": None}, {old, new}),
            ({"document_ids": [old]}, {old}),
            ({"tags": ["시행 중"]}, {new}),
            ({"tags": ["시행 중", "여비"]}, {old, new}),
            ({"tags": ["시행 중"], "document_ids": [old]}, set()),
            ({"tags": ["없는 태그"]}, set()),
            ({"document_ids": [foreign]}, set()),
            ({"uploaded_from": uploaded[new]}, {new}),
            ({"uploaded_before": uploaded[new]}, {old}),
        ]
        for scope, expected in cases:
            found = await project.admin.post(
                f"{project.path}/search",
                json={"query": "출장비", "mode": "keyword", "scope": scope},
            )
            assert found.status_code == 200, found.text
            assert {item["document_id"] for item in found.json()["results"]} == expected, scope

        invalid_scopes: list[Any] = [
            {"project_id": old},
            {"uploaded_from": "2026-01-01"},
            [],
            "여비",
        ]
        for invalid_scope in invalid_scopes:
            refused = await project.admin.post(
                f"{project.path}/search",
                json={"query": "출장비", "mode": "keyword", "scope": invalid_scope},
            )
            assert refused.status_code == 422, invalid_scope

        tagged = await call_tool(
            project.key,
            "search_documents",
            {"query": "출장비", "mode": "keyword", "tags": ["시행 중"]},
        )
        assert [item["document_id"] for item in tagged["results"]] == [new]


@pytest.mark.asyncio
async def test_administrators_can_inspect_chunks_and_ranks() -> None:
    """
    문서의 검색용 문단을 순서대로 나눠 읽고, 질문의 방식별 순위를 보는 두 API를 확인한다.

    이 환경에는 임베딩 모델이 없으므로 의미 검색 실패가 코드로 나오고 키워드 순위는 남아야 한다.
    이전 분석 결과로 만든 문단은 세기만 하고, API 키로는 쓸 수 없다.

    :return: 없음.
    """

    bodies = ["출장비 신청 기한은 출장비 사용 뒤 5일이다.", "숙박비 한도", "교통비와 출장비 정산"]
    async with mcp_project() as project:
        document = await upload(project, "여비 규정.docx", make_docx(1))
        result_key = await current_result_key(document)
        for number, body in enumerate(bodies):
            index_chunk(project.project_id, document, result_key, number, body)
        index_chunk(project.project_id, document, "results/old.json", 7, "이전 출장비 기준")

        path = f"{project.path}/documents/{document}/chunks"
        first = (await project.admin.get(path, params={"limit": 2})).json()
        assert (first["total"], first["offset"], first["limit"]) == (3, 0, 2)
        assert [item["body"] for item in first["items"]] == bodies[:2]
        rest = (await project.admin.get(path, params={"offset": 2})).json()
        assert rest["total"] == 3
        assert [item["body"] for item in rest["items"]] == bodies[2:]
        assert (await project.admin.get(path, params={"limit": 51})).status_code == 422

        response = await project.admin.post(
            f"{project.path}/search/inspection", json={"query": "출장비 기한"}
        )
        assert response.status_code == 200, response.text
        inspection = response.json()
        assert "출장" in "".join(inspection["tokens"])
        assert inspection["semantic_error"] == "SEARCH_FAILED"
        assert inspection["excluded"] == 1
        assert [item["chunk_index"] for item in inspection["chunks"]] == [0, 2]
        assert [item["keyword"]["rank"] for item in inspection["chunks"]] == [1, 2]
        assert all(item["hybrid"] is None for item in inspection["chunks"])
        assert inspection["chunks"][0]["filename"] == "여비 규정.docx"

        async with api_client() as client:
            refused = await client.get(path, headers={"Authorization": f"Bearer {project.key}"})
            assert refused.status_code == 401


@pytest.mark.asyncio
async def test_search_usage_and_unavailable_model_are_recorded() -> None:
    """
    성공한 검색과 질의 모델이 없어 실패한 검색이 요청 ID로 사용량에 한 건씩 남고,
    실패는 도구 오류(SEARCH_FAILED)로 알리는지 확인한다. 이 환경에는 임베딩 모델이 없다.

    :return: 없음.
    """

    async with mcp_project() as project:
        outcomes: dict[UUID, str] = {}
        for mode, expected in (("keyword", "succeeded"), ("hybrid", "failed")):
            request_id = uuid4()
            response = await rpc(
                project.key,
                "tools/call",
                {"name": "search_documents", "arguments": {"query": "출장비", "mode": mode}},
                headers={"X-Request-ID": str(request_id)},
            )
            result = response.json()["result"]
            assert result["isError"] is (expected == "failed")
            if expected == "failed":
                assert result["structuredContent"] == {"error": "SEARCH_FAILED"}
            outcomes[request_id] = expected

        async with database_session() as session:
            runs = await session.scalars(
                select(UsageRun).where(UsageRun.project_id == UUID(project.project_id))
            )
            recorded = {run.id: (run.kind, run.status) for run in runs}

    assert recorded == {run_id: ("search", status) for run_id, status in outcomes.items()}


@pytest.mark.asyncio
async def test_search_api_returns_locations_and_records_usage() -> None:
    """
    HTTP 검색 API가 API 키로 출처·중복 위치를 돌려주고 입력·키를 확인하는지, 실행이 사용량 API에
    성공·실패로 보이는지 확인한다. 이 환경에는 임베딩 모델이 없어 hybrid 검색은 실패한다.

    :return: 없음.
    """

    body = "출장비 신청 기한은 출장비 사용 뒤 5일이다."

    async with mcp_project() as project:
        first = await upload(project, "여비 규정.docx", make_docx(1))
        copy = await upload(project, "여비 규정 사본.docx", make_docx(2))
        index_chunk(project.project_id, first, await current_result_key(first), 0, body)
        index_chunk(project.project_id, copy, await current_result_key(copy), 4, body)
        other = await new_project(project.admin)

        async def search(
            payload: dict[str, Any], key: str = project.key, path: str = project.path
        ) -> httpx.Response:
            """
            검사 대상 서버의 검색 API를 API 키로 부른다.

            :param payload: 검색 요청 본문.
            :param key: API 키 원문.
            :param path: 프로젝트 API의 기준 경로.
            :return: HTTP 응답.
            """

            async with api_client() as client:
                return await client.post(
                    f"{path}/search", json=payload, headers={"Authorization": f"Bearer {key}"}
                )

        response = await search({"query": " 출장비 ", "mode": "keyword"})
        assert response.status_code == 200
        found = response.json()
        assert found["mode"] == "keyword"
        assert len(found["results"]) == 1
        result = found["results"][0]
        assert result.pop("score") > 0

        # 점수가 같은 두 문단 중 어느 쪽이 대표인지는 정해져 있지 않다.
        locations = [
            {
                "document_id": first,
                "filename": "여비 규정.docx",
                "chunk_index": 0,
                "page_nos": [1],
            },
            {
                "document_id": copy,
                "filename": "여비 규정 사본.docx",
                "chunk_index": 4,
                "page_nos": [5],
            },
        ]
        representative = {name: result.pop(name) for name in locations[0]}
        duplicates = result.pop("duplicates")
        assert len(duplicates) == 1
        assert representative in locations and duplicates[0] in locations
        assert representative != duplicates[0]
        assert result == {
            "document_status": "succeeded",
            "kind": "text",
            "heading_path": ["여비 규정", "제3조"],
            "body": body,
            "source_refs": [f"#/texts/{representative['chunk_index']}"],
            "review_issue_ids": [],
        }

        await assert_refused(await search({"query": "출장비"}), 502, "SEARCH_FAILED")
        for invalid in ({"query": "  "}, {"query": "가" * 501}, {"query": "가", "size": 21}):
            assert (await search(invalid)).status_code == 422
        keyword = {"query": "출장비", "mode": "keyword"}
        await assert_refused(await search(keyword, key="fq_wrong"), 401, "API_KEY_INVALID")
        await assert_refused(await search(keyword, path=other.path), 404, "PROJECT_NOT_FOUND")

        async with api_client() as admin:
            admin.cookies.update(project.admin.cookies)
            usage = (await admin.get(f"{project.path}/usage")).json()

    totals = usage["totals"]
    assert (totals["runs"], totals["failed"], totals["model_calls"]) == (2, 1, 0)
    assert totals["tokens"] is None
    assert [(kind["kind"], kind["runs"]) for kind in usage["runs"]] == [("search", 2)]
    assert {run["error_code"] for run in usage["recent"]} == {None, "SEARCH_FAILED"}
    assert [user["login"] for user in usage["users"]] == ["test-admin"]
