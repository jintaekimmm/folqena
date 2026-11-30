"""
관리자가 웹에서 고른 답변 모델(사용자 지정 모델)을 검증해 Gateway에 등록하고,
현재 쓸 모델 이름을 정한다.

- 기본값은 Gateway env로 정한 `local-chat`이다. 설정 행이 없거나 default면 그것을 쓴다.
- 사용자 지정 모델은 Gateway 모델 관리 API로 `custom-chat` 이름에 등록한다(이전 등록은 지우고 새로
  등록). 접속 키는 Gateway에만 넘기며 Gateway가 자기 DB에 암호화해 저장한다.
  플랫폼 DB에는 유무만 남긴다.
- 외부 제공자(scope=external)는 배포 정책 `GATEWAY_ALLOW_EXTERNAL_UPSTREAM=true`일 때만 고를 수 있고
  https 주소만 받는다. 웹에서 이 정책을 바꿀 수 없다.
- Gateway 관리 요청은 관리자 키로 하며, 오류는 고정 코드로만 알리고 응답 본문은 담지 않는다.
"""

import asyncio
import hashlib
from datetime import UTC, datetime
from typing import Literal, Self
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.services.gateway import (
    FailureReason,
    GatewayClient,
    GatewayRateLimited,
    GatewayUnavailable,
)
from domain.models import AnswerModelChange, AnswerModelSetting

CUSTOM_MODEL_NAME = "custom-chat"
SETTING_ROW_ID = 1
GATEWAY_ADMIN_TIMEOUT_SECONDS = 30
# Gateway(LiteLLM)의 DB 연결이 잠깐 끊기면 관리 요청이 5xx가 된다(배포 서버 실측).
# 다시 보내도 결과가 같은 조회·삭제만 한 번 더 시도한다.
# 등록(/model/new)은 중복을 막으려고 재시도하지 않는다.
RETRY_DELAY_SECONDS = 2
NON_RETRYABLE_PATHS = frozenset({"/model/new"})
HOST_PATTERN = r"^[a-zA-Z0-9.-]+$"
TEST_MAX_TOKENS = 16
TEST_MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]


class AnswerModelError(Exception):
    """
    답변 모델 설정을 적용하지 못했음을 고정 코드로 알린다.
    """

    def __init__(self, code: str, status: int) -> None:
        """
        오류 코드와 돌려줄 HTTP 상태를 담는다.

        :param code: 고정 오류 코드.
        :param status: 응답 HTTP 상태.
        :return: 없음.
        """

        super().__init__(code)
        self.code = code
        self.status = status


# Anthropic Claude API 공식 주소. 관리자가 주소를 비우면 이 주소를 쓴다.
ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"


class CustomModelConfig(BaseModel):
    """
    관리자가 입력한 사용자 지정 답변 모델 설정이다. 정의 밖 필드는 거부한다.

    ollama는 host·port(·tls), openai_compatible은 base_url·api_key를 쓴다.
    anthropic(Claude API)은 api_key를 쓰고 base_url을 비우면 공식 주소를 쓴다. 항상 외부 제공자다.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["ollama", "openai_compatible", "anthropic"]
    scope: Literal["internal", "external"]
    model: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:/@+-]+$")
    host: str | None = Field(default=None, max_length=253, pattern=HOST_PATTERN)
    port: int | None = Field(default=None, ge=1, le=65535)
    tls: bool = False
    base_url: str | None = Field(default=None, max_length=512)
    api_key: SecretStr | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validate_endpoint(self) -> Self:
        """
        연결 방식에 필요한 주소가 있고 형식이 맞는지 확인한다.

        :return: 검증한 설정 자신.
        :raises ValueError: ollama에 host·port가 없거나, anthropic의 위치가 external이 아니거나,
            주소가 http(s)가 아니거나 계정·query를 담은 경우, 접속 키 길이가 범위를 벗어난 경우.
        """

        if self.kind == "ollama":
            if not self.host or self.port is None:
                raise ValueError("OLLAMA_HOST_AND_PORT_REQUIRED")

            return self

        if self.kind == "anthropic" and self.scope != "external":
            raise ValueError("ANTHROPIC_REQUIRES_EXTERNAL_SCOPE")

        parts = urlsplit(self.endpoint())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("INVALID_BASE_URL")

        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("INVALID_BASE_URL")

        key = self.api_key.get_secret_value() if self.api_key else ""
        if not 1 <= len(key) <= 512:
            raise ValueError("API_KEY_REQUIRED")

        return self

    def endpoint(self) -> str:
        """
        Gateway api_base로 쓸 주소를 만든다.

        :return: 끝의 / 를 뺀 URL.
        """

        if self.kind == "ollama":
            scheme = "https" if self.tls else "http"
            return f"{scheme}://{self.host}:{self.port}"

        if self.kind == "anthropic" and not self.base_url:
            return ANTHROPIC_DEFAULT_URL

        return (self.base_url or "").rstrip("/")


def check_policy(config: CustomModelConfig, settings: Settings) -> None:
    """
    배포 정책에 맞는지 확인한다. 외부 제공자는 정책 허용과 https가 모두 필요하다.

    :param config: 검증한 사용자 지정 설정.
    :param settings: API 설정(배포 정책 포함).
    :return: 없음.
    :raises AnswerModelError: 외부 제공자가 허용되지 않은 경우(403 EXTERNAL_UPSTREAM_NOT_ALLOWED),
        외부 주소가 https가 아닌 경우(422 EXTERNAL_UPSTREAM_REQUIRES_HTTPS).
    """

    if config.scope != "external":
        return

    if not settings.gateway_allow_external_upstream:
        raise AnswerModelError("EXTERNAL_UPSTREAM_NOT_ALLOWED", 403)

    if not config.endpoint().startswith("https://"):
        raise AnswerModelError("EXTERNAL_UPSTREAM_REQUIRES_HTTPS", 422)


def litellm_params(config: CustomModelConfig) -> dict[str, object]:
    """
    Gateway(LiteLLM) 모델 등록용 litellm_params를 만든다. env 기본 모델과 같은 정책을 따른다.

    Ollama는 문맥 16K·사고 과정 끄기, OpenAI 호환·Anthropic은 접속 키를 넣는다.
    OpenAI 호환·Anthropic은 모델마다 받는 매개변수가 달라(예: 추론 모델은 temperature=1만 허용)
    `drop_params`로 그 모델이 지원하지 않는 매개변수를 빼고 보낸다.
    조직 안 모델은 단가 0, 외부 모델은 단가를 지정하지 않는다.

    :param config: 검증한 사용자 지정 설정.
    :return: litellm_params.
    """

    params: dict[str, object] = {
        "api_base": config.endpoint(),
        "max_tokens": 1024,
        "temperature": 0,
        "timeout": 180,
    }
    if config.kind == "ollama":
        params.update(
            {"model": "ollama_chat/" + config.model, "num_ctx": 16384, "reasoning_effort": "none"}
        )
    else:
        key = config.api_key.get_secret_value() if config.api_key else ""
        provider = "anthropic/" if config.kind == "anthropic" else "openai/"
        params.update({"model": provider + config.model, "api_key": key, "drop_params": True})

    if config.scope == "internal":
        params.update({"input_cost_per_token": 0, "output_cost_per_token": 0})

    return params


class GatewayAdmin:
    """
    Gateway 관리자 키로 모델을 등록·삭제하고 서비스 호출 키의 허용 모델을 바꾼다.
    요청마다 연결을 열고 닫는다.
    """

    def __init__(self, settings: Settings) -> None:
        """
        Gateway 주소·관리자 키와 서비스 호출 키의 해시를 보관한다.

        :param settings: Gateway 주소·관리자 키·호출 키가 있는 API 설정.
        :return: 없음.
        """

        self.base_url = f"http://{settings.gateway_host}:{settings.gateway_port}"
        self.master_key = settings.gateway_master_key.get_secret_value()
        # Gateway는 키를 SHA-256 해시로 찾는다. 키 원문은 관리 요청에 보내지 않는다.
        calling_key = settings.gateway_api_key.get_secret_value()
        self.calling_key_hash = hashlib.sha256(calling_key.encode()).hexdigest()

    async def request(
        self, client: httpx.AsyncClient, method: str, path: str, body: object | None = None
    ) -> dict[str, object]:
        """
        관리 요청 하나를 보내고 JSON 응답을 돌려준다. 조회·삭제는 연결 실패·5xx에 한 번 재시도한다.

        :param client: 관리 요청용 HTTP 클라이언트.
        :param method: HTTP 메서드.
        :param path: Gateway 경로.
        :param body: JSON 본문.
        :return: 응답 JSON(객체가 아니면 빈 dict).
        :raises AnswerModelError: 연결 실패·오류 응답(502 GATEWAY_ADMIN_FAILED).
        """

        attempts = 1 if path in NON_RETRYABLE_PATHS else 2
        response: httpx.Response | None = None

        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(RETRY_DELAY_SECONDS)

            try:
                response = await client.request(method, path, json=body)
            except httpx.HTTPError:
                response = None
                continue

            if response.status_code < 500:
                break

        if response is None or response.status_code >= 300:
            raise AnswerModelError("GATEWAY_ADMIN_FAILED", 502)

        payload = response.json() if response.content else {}

        return payload if isinstance(payload, dict) else {}

    def open_client(self) -> httpx.AsyncClient:
        """
        관리자 키를 넣은 관리 요청용 HTTP 클라이언트를 만든다. 호출자가 async with로 닫는다.

        :return: Gateway 관리 클라이언트.
        """

        return httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.master_key}"},
            timeout=GATEWAY_ADMIN_TIMEOUT_SECONDS,
            trust_env=False,
        )

    async def model_ids(self, client: httpx.AsyncClient, model_name: str) -> list[str]:
        """
        Gateway DB에 그 이름으로 등록된 모델(웹에서 등록한 것)의 ID를 모은다.

        :param client: 관리 요청용 HTTP 클라이언트.
        :param model_name: Gateway 공개 모델 이름.
        :return: 모델 ID 목록.
        """

        info = await self.request(client, "GET", "/model/info")
        rows = info.get("data", [])
        ids: list[str] = []

        for row in rows if isinstance(rows, list) else []:
            model_info = row.get("model_info") or {}
            if row.get("model_name") == model_name and model_info.get("db_model"):
                ids.append(str(model_info["id"]))

        return ids

    async def replace_model(self, model_name: str, params: dict[str, object] | None) -> None:
        """
        그 이름의 기존 등록을 지우고, params가 있으면 새로 등록한다.

        :param model_name: Gateway 공개 모델 이름.
        :param params: 새 litellm_params. None이면 지우기만 한다.
        :return: 없음.
        :raises AnswerModelError: Gateway 관리 요청이 실패한 경우.
        """

        async with self.open_client() as client:
            for model_id in await self.model_ids(client, model_name):
                await self.request(client, "POST", "/model/delete", {"id": model_id})

            if params is not None:
                await self.request(
                    client,
                    "POST",
                    "/model/new",
                    {"model_name": model_name, "litellm_params": params},
                )

    async def replace_custom_model(self, params: dict[str, object] | None) -> None:
        """
        시스템 기본 사용자 지정 모델(custom-chat)을 바꾼다.

        :param params: 새 litellm_params. None이면 지우기만 한다.
        :return: 없음.
        :raises AnswerModelError: Gateway 관리 요청이 실패한 경우.
        """

        await self.replace_model(CUSTOM_MODEL_NAME, params)

    async def change_key_models(self, add: str | None, remove: str | None) -> None:
        """
        서비스 호출 키의 허용 모델 목록에 이름을 더하거나 뺀다. 다른 항목은 그대로 둔다.

        :param add: 더할 모델 이름.
        :param remove: 뺄 모델 이름.
        :return: 없음.
        :raises AnswerModelError: Gateway 관리 요청이 실패하거나 키 정보 형식이 다른 경우.
        """

        async with self.open_client() as client:
            info = await self.request(client, "GET", f"/key/info?key={self.calling_key_hash}")
            details = info.get("info")
            current = details.get("models") if isinstance(details, dict) else None
            if not isinstance(current, list):
                raise AnswerModelError("GATEWAY_ADMIN_FAILED", 502)

            models = [str(name) for name in current if name != remove]
            if add is not None and add not in models:
                models.append(add)

            if sorted(models) != sorted(str(name) for name in current):
                await self.request(
                    client, "POST", "/key/update", {"key": self.calling_key_hash, "models": models}
                )


# 시험 호출 실패 원인 → (오류 코드, HTTP 상태).
# 입력을 고쳐야 하는 경우는 422, 제공자 쪽 문제는 502다.
TEST_FAILURES: dict[FailureReason, tuple[str, int]] = {
    "model_not_found": ("ANSWER_MODEL_NOT_FOUND", 422),
    "auth_failed": ("ANSWER_MODEL_AUTH_FAILED", 422),
    "request_rejected": ("ANSWER_MODEL_REQUEST_REJECTED", 502),
    "unreachable": ("ANSWER_MODEL_UNREACHABLE", 502),
}


async def test_model(gateway: GatewayClient, model_name: str, request_id: UUID) -> None:
    """
    등록한 모델에 짧은 시험 요청을 서비스 호출 키로 보낸다.

    :param gateway: 공유 모델 Gateway 클라이언트(서비스 호출 키).
    :param model_name: 시험할 Gateway 공개 모델 이름.
    :param request_id: API 요청 ID.
    :return: 없음.
    :raises AnswerModelError: 시험 호출이 실패한 경우. 원인별로 제공자에 그 모델이 없음(422
        ANSWER_MODEL_NOT_FOUND), 접속 키 오류(422 ANSWER_MODEL_AUTH_FAILED), 제공자가 요청을 거부
        (502 ANSWER_MODEL_REQUEST_REJECTED), 연결 불가·시간 초과(502 ANSWER_MODEL_UNREACHABLE),
        호출 제한(502 ANSWER_MODEL_TEST_FAILED).
    """

    # 프로젝트에 속하지 않은 관리 시험 호출이라 Gateway metadata의 프로젝트는 0 UUID로 둔다.
    project = UUID(int=0)
    try:
        await gateway.chat(TEST_MESSAGES, TEST_MAX_TOKENS, project, request_id, model_name)
    except GatewayUnavailable as error:
        code, status = TEST_FAILURES[error.reason]
        raise AnswerModelError(code, status) from None
    except GatewayRateLimited:
        raise AnswerModelError("ANSWER_MODEL_TEST_FAILED", 502) from None


async def current_setting(session: AsyncSession) -> AnswerModelSetting | None:
    """
    현재 답변 모델 설정 행을 읽는다.

    :param session: 요청별 DB 세션.
    :return: 설정 행. 아직 없으면 None(env 기본 모델).
    """

    return await session.get(AnswerModelSetting, SETTING_ROW_ID)


async def active_model_name(session: AsyncSession, settings: Settings) -> str | None:
    """
    답변·LLM 제안에 쓸 시스템 기본 Gateway 공개 모델 이름을 정한다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정(env 기본 모델 이름).
    :return: 관리자가 고른 모델이 있으면 custom-chat, 없으면 env 기본 모델 이름.
        둘 다 없으면 None(아직 답변 모델이 없음).
    """

    setting = await current_setting(session)
    if setting is not None and setting.source == "custom":
        return CUSTOM_MODEL_NAME

    return settings.gateway_model or None


AnswerMode = Literal["rag", "agentic"]


async def active_answer_mode(session: AsyncSession, settings: Settings) -> AnswerMode:
    """
    답변 방식을 정한다. 관리자가 고른 값이 있으면 그것, 없으면 env 기본이다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정(env 기본 답변 방식).
    :return: rag 또는 agentic.
    """

    setting = await current_setting(session)
    if setting is not None and setting.answer_mode == "agentic":
        return "agentic"

    if setting is not None and setting.answer_mode == "rag":
        return "rag"

    return settings.answer_mode


async def save_answer_mode(session: AsyncSession, mode: AnswerMode | None) -> None:
    """
    답변 방식을 저장하고 변경 이력을 한 건 더한다. None이면 env 기본으로 되돌린다.
    commit은 이 함수가 한다.

    설정 행이 없으면 답변 모델은 기본값(default)인 행을 새로 만든다. 답변 모델 선택은 바꾸지 않는다.

    :param session: 요청별 DB 세션.
    :param mode: rag·agentic 또는 None.
    :return: 없음.
    """

    now = datetime.now(UTC)
    statement = insert(AnswerModelSetting).values(
        id=SETTING_ROW_ID, source="default", has_api_key=False, answer_mode=mode, updated_at=now
    )
    statement = statement.on_conflict_do_update(
        index_elements=[AnswerModelSetting.id], set_={"answer_mode": mode, "updated_at": now}
    )
    await session.execute(statement)
    setting = await session.scalar(
        select(AnswerModelSetting)
        .where(AnswerModelSetting.id == SETTING_ROW_ID)
        .execution_options(populate_existing=True)
    )
    session.add(
        AnswerModelChange(
            id=uuid4(),
            source=setting.source if setting else "default",
            kind=setting.kind if setting else None,
            scope=setting.scope if setting else None,
            endpoint=setting.endpoint if setting else None,
            model=setting.model if setting else None,
            has_api_key=bool(setting and setting.has_api_key),
            answer_mode=mode,
            changed_at=now,
        )
    )
    await session.commit()


async def save_setting(
    session: AsyncSession, config: CustomModelConfig | None, has_api_key: bool
) -> AnswerModelSetting:
    """
    설정 행을 바꾸고 변경 이력을 한 건 더한다. commit은 이 함수가 한다.

    :param session: 요청별 DB 세션.
    :param config: 사용자 지정 설정. None이면 env 기본값으로 되돌린다.
    :param has_api_key: 접속 키를 등록했는지 여부.
    :return: 저장한 설정 행.
    :raises AnswerModelError: 저장 뒤 행을 읽지 못한 경우(500 ANSWER_MODEL_SETTING_NOT_SAVED).
    """

    now = datetime.now(UTC)
    values: dict[str, object] = {
        "source": "custom" if config else "default",
        "kind": config.kind if config else None,
        "scope": config.scope if config else None,
        "endpoint": config.endpoint() if config else None,
        "model": config.model if config else None,
        "has_api_key": has_api_key,
    }
    statement = insert(AnswerModelSetting).values(id=SETTING_ROW_ID, updated_at=now, **values)
    statement = statement.on_conflict_do_update(
        index_elements=[AnswerModelSetting.id], set_={**values, "updated_at": now}
    )
    await session.execute(statement)
    current_mode = await session.scalar(
        select(AnswerModelSetting.answer_mode).where(AnswerModelSetting.id == SETTING_ROW_ID)
    )
    session.add(AnswerModelChange(id=uuid4(), changed_at=now, answer_mode=current_mode, **values))
    await session.commit()
    # 앞서 같은 세션에서 읽은 행이 있으면 갱신 전 값이 남아 있으므로 DB 값으로 덮어 읽는다.
    query = (
        select(AnswerModelSetting)
        .where(AnswerModelSetting.id == SETTING_ROW_ID)
        .execution_options(populate_existing=True)
    )
    setting = await session.scalar(query)

    if setting is None:
        raise AnswerModelError("ANSWER_MODEL_SETTING_NOT_SAVED", 500)

    return setting
