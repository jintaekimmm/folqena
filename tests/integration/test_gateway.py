"""
격리된 LiteLLM·DB와 실제 Mac Ollama 모델의 인증·응답·stream·실패·사용량을 검사한다.

TEST_REAL_MODEL=1일 때만 수행하며 운영 Gateway/DB 대상은 거부한다. 합성 질문만 사용한다.
"""

import asyncio
import hashlib
import json
import os
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_REAL_MODEL") != "1", reason="actual local model required"
    ),
]


class Usage(BaseModel):
    """
    Gateway가 반환한 음수가 아닌 실제 토큰 수를 검증한다.
    """

    model_config = ConfigDict(extra="ignore", strict=True)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


def create_client() -> httpx.AsyncClient:
    """
    고정된 테스트 Gateway에만 접속하는 제한 시간 적용 HTTP 클라이언트를 만든다.

    :return: 호출자가 async with로 닫아야 하는 비동기 클라이언트.
    :raises RuntimeError: 테스트 호스트나 포트가 아닌 경우.
    """

    if (
        os.environ.get("TEST_GATEWAY_HOST") != "gateway-test"
        or os.environ.get("TEST_GATEWAY_PORT") != "4000"
    ):
        raise RuntimeError("GATEWAY_TEST_TARGET_REFUSED")

    return httpx.AsyncClient(
        base_url="http://gateway-test:4000",
        headers={"Authorization": "Bearer " + os.environ["TEST_GATEWAY_API_KEY"]},
        timeout=httpx.Timeout(70, connect=5),
        trust_env=False,
    )


def create_test_engine() -> AsyncEngine:
    """
    운영 DB를 거부하고 Gateway 전용 테스트 DB 연결을 생성한다.

    :return: 호출자가 dispose해야 하는 비동기 DB 엔진.
    :raises RuntimeError: 고정된 테스트 DB가 아닌 경우.
    """

    if (
        os.environ.get("TEST_GATEWAY_DB_HOST") != "gateway-test-db"
        or os.environ.get("TEST_GATEWAY_DB_NAME") != "folqena_gateway_test"
    ):
        raise RuntimeError("GATEWAY_DB_TEST_TARGET_REFUSED")

    return create_async_engine(
        URL.create(
            "postgresql+asyncpg",
            username=os.environ["TEST_GATEWAY_DB_USERNAME"],
            password=os.environ["TEST_GATEWAY_DB_PASSWORD"],
            host="gateway-test-db",
            port=5432,
            database="folqena_gateway_test",
        ),
        pool_size=1,
        max_overflow=0,
    )


def request_context() -> dict[str, str]:
    """
    합성 호출을 서로 구분하는 사용자·프로젝트·run·논리 호출·시도 ID를 만든다.

    실제 제품의 인증 컨텍스트를 구현한 것은 아니며 테스트 도구가 생성한 ID만 사용한다.

    :return: 해당 요청에서만 사용하는 상관 ID.
    """

    return {
        "user_id": "synthetic-local-user",
        "project_id": "synthetic-local-project",
        "run_id": str(uuid4()),
        "logical_call_id": str(uuid4()),
        "attempt_id": str(uuid4()),
    }


async def verify_spend(context: dict[str, str], usage: Usage | None) -> None:
    """
    비동기 적재를 기다려 ID·중복 없음·토큰·원문/키 미저장을 실제 DB에서 확인한다.

    :param context: 해당 요청에 부여한 합성 상관 ID.
    :param usage: 성공 응답의 실제 토큰. None이면 실패 상태만 확인한다.
    :return: 없음.
    """

    engine = create_test_engine()

    try:
        for _ in range(45):
            async with engine.connect() as connection:
                result = await connection.execute(
                    text(
                        'SELECT * FROM "LiteLLM_SpendLogs" WHERE session_id = :run_id '
                        "AND metadata -> 'spend_logs_metadata' ->> 'attempt_id' = :attempt_id"
                    ),
                    {"run_id": context["run_id"], "attempt_id": context["attempt_id"]},
                )
                rows = result.mappings().all()

            if rows:
                break

            await asyncio.sleep(1)

        assert len(rows) == 1
        row = rows[0]
        metadata = row["metadata"]
        assert isinstance(metadata, dict)
        assert metadata["spend_logs_metadata"] == context
        assert (
            row["api_key"]
            == hashlib.sha256(os.environ["TEST_GATEWAY_API_KEY"].encode()).hexdigest()
        )
        assert not row["messages"]
        assert not row["response"]
        assert not row["proxy_server_request"]

        if usage is not None:
            assert row["prompt_tokens"] == usage.prompt_tokens
            assert row["completion_tokens"] == usage.completion_tokens
            assert row["total_tokens"] == usage.total_tokens
            assert row["spend"] == 0
        else:
            assert row["status"] in ("failure", "failed")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_model_digest_and_access_control() -> None:
    """
    실제 호스트 모델 digest·잘못된 키·관리 API 접근 거부를 확인한다.

    :return: 없음.
    """

    async with httpx.AsyncClient(trust_env=False, timeout=10) as native:
        response = await native.get("http://host.docker.internal:11434/api/tags")
        response.raise_for_status()
        models = {model["name"]: model["digest"] for model in response.json()["models"]}
        assert models[os.environ["TEST_MODEL_ALIAS"]] == os.environ["TEST_MODEL_DIGEST"]

    async with create_client() as client:
        unauthorized = await client.get("/v1/models", headers={"Authorization": "Bearer invalid"})
        assert unauthorized.status_code == 401
        forbidden = await client.get("/key/list")
        assert forbidden.status_code in (401, 403)
        allowed = await client.get("/v1/models")
        assert allowed.status_code == 200
        rejected = await client.post(
            "/v1/chat/completions",
            json={"model": "unlisted-model", "messages": [{"role": "user", "content": "test"}]},
        )
        assert rejected.status_code in (400, 401, 403, 404)


@pytest.mark.asyncio
async def test_real_completion_and_usage_without_content_storage() -> None:
    """
    실제 한영 모델 응답과 토큰을 확인하고 같은 ID의 사용량 한 건만 저장되는지 검사한다.

    :return: 없음.
    """

    context = request_context()

    async with create_client() as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"x-litellm-spend-logs-metadata": json.dumps(context)},
            json={
                "model": "local-chat",
                "messages": [
                    {
                        "role": "user",
                        "content": "출처가 필요한 이유를 한영 한 문장씩 설명하세요.",
                    }
                ],
                "max_tokens": 128,
                "metadata": {"session_id": context["run_id"]},
            },
        )
        assert response.status_code == 200
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
        assert isinstance(content, str) and content.strip()
        usage = Usage.model_validate(payload["usage"])
        assert usage.prompt_tokens > 0 and usage.completion_tokens > 0
        assert usage.total_tokens == usage.prompt_tokens + usage.completion_tokens

    await verify_spend(context, usage)


@pytest.mark.asyncio
async def test_stream_completion_and_usage() -> None:
    """
    실제 stream의 완료 표식·응답·최종 usage와 DB 토큰 수 일치를 검사한다.

    :return: 없음.
    """

    context = request_context()
    usage = None
    done = False
    received_text = False

    async with create_client() as client:
        async with client.stream(
            "POST",
            "/v1/chat/completions",
            headers={"x-litellm-spend-logs-metadata": json.dumps(context)},
            json={
                "model": "local-chat",
                "messages": [
                    {
                        "role": "user",
                        "content": "Explain document citations in one English sentence.",
                    }
                ],
                "max_tokens": 96,
                "stream": True,
                "stream_options": {"include_usage": True},
                "metadata": {"session_id": context["run_id"]},
            },
        ) as response:
            assert response.status_code == 200

            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue

                if line == "data: [DONE]":
                    done = True
                    break

                chunk = json.loads(line[6:])

                if chunk.get("usage"):
                    usage = Usage.model_validate(chunk["usage"])

                for choice in chunk.get("choices", []):
                    received_text = received_text or bool(choice.get("delta", {}).get("content"))

    assert done and received_text and usage is not None
    await verify_spend(context, usage)


@pytest.mark.asyncio
async def test_upstream_failure_is_not_replayed_as_success() -> None:
    """
    실제 Ollama의 미설치 모델 실패가 성공으로 바뀌거나 자동 재시도로 중복 저장되지 않는지 검사한다.

    :return: 없음.
    """

    context = request_context()

    for attempt_number in range(2):
        if attempt_number > 0:
            # 명시한 5초 cooldown 뒤에만 다음 upstream 시도를 허용한다.
            await asyncio.sleep(6)

        context["attempt_id"] = str(uuid4())

        async with create_client() as client:
            response = await client.post(
                "/v1/chat/completions",
                headers={"x-litellm-spend-logs-metadata": json.dumps(context)},
                json={
                    "model": "test-unavailable-chat",
                    "messages": [{"role": "user", "content": "synthetic upstream failure"}],
                    "max_tokens": 16,
                    "metadata": {"session_id": context["run_id"]},
                },
            )
            assert response.status_code >= 400
            assert "folqena-test-missing-model" in response.text
            assert "not found" in response.text.lower()

        # 같은 논리 호출을 한 번만 수동 재시도하고 각 시도의 사용량 행을 따로 확인한다.
        await verify_spend(context, None)

    engine = create_test_engine()

    try:
        async with engine.connect() as connection:
            count = await connection.scalar(
                text('SELECT count(*) FROM "LiteLLM_SpendLogs" WHERE session_id = :run_id'),
                {"run_id": context["run_id"]},
            )
            assert count == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stream_cancellation_and_following_request() -> None:
    """
    첫 응답 조각 뒤 연결을 닫고 다음 요청이 완료되는지 확인한다.

    취소한 요청은 최종 usage를 받지 않으므로 토큰 수 0이나 정상 완료로 간주하지 않는다.

    :return: 없음.
    """

    received = False

    async with create_client() as client:
        async with client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "local-chat",
                "messages": [
                    {
                        "role": "user",
                        "content": "Write a long explanation of indexing, retrieval and citations.",
                    }
                ],
                "max_tokens": 256,
                "stream": True,
            },
        ) as response:
            assert response.status_code == 200

            async for line in response.aiter_lines():
                if line.startswith("data: {"):
                    chunk = json.loads(line[6:])

                    if any(
                        choice.get("delta", {}).get("content")
                        for choice in chunk.get("choices", [])
                    ):
                        received = True
                        break

        assert received
        # 서버의 취소 정리와 동시 요청 슬롯 반환을 기다린다.
        await asyncio.sleep(2)
        following = await client.post(
            "/v1/chat/completions",
            json={
                "model": "local-chat",
                "messages": [{"role": "user", "content": "Reply with one short greeting."}],
                "max_tokens": 16,
            },
        )
        assert following.status_code == 200
