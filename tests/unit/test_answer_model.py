"""
관리자가 고르는 답변 모델 설정의 검증·외부 정책·Gateway 등록 파라미터와
관리 기능 켜짐 규칙을 검사한다.

Gateway·DB에 접속하지 않는다. 실제 등록·전환은 LOCAL·배포 서버에서 확인한다.
"""

from typing import Any, cast
from uuid import UUID

import pytest
from fastapi import HTTPException
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.admin import require_model_admin
from api.dependencies.auth import AuthContext
from api.services import answer_model
from api.services.answer_model import (
    AnswerModelError,
    CustomModelConfig,
    check_policy,
    litellm_params,
)
from api.services.gateway import GatewayClient, GatewayUnavailable, failure_reason
from domain.models.answer_model import AnswerModelSetting


def policy_settings(
    external_allowed: bool = False, master_key: str = "", answers_enabled: bool = True
) -> Settings:
    """
    check_policy·require_model_admin이 읽는 값만 채운 API 설정을 검증 없이 만든다.

    :param external_allowed: 외부 모델 제공자 허용 여부.
    :param master_key: Gateway 관리자 키(빈 값이면 답변 모델 관리 꺼짐).
    :param answers_enabled: 답변 기능 켜짐 여부(꺼지면 답변 모델 관리도 꺼짐).
    :return: 합성 API 설정.
    """

    return Settings.model_construct(
        gateway_allow_external_upstream=external_allowed,
        gateway_master_key=SecretStr(master_key),
        answers_enabled=answers_enabled,
    )


def config(**values: Any) -> CustomModelConfig:
    """
    기본값(조직 안 Ollama)에 일부 값을 바꾼 설정을 만든다.

    :param values: 바꿀 값.
    :return: 검증한 설정.
    """

    base: dict[str, Any] = {
        "kind": "ollama",
        "scope": "internal",
        "model": "folqena-local-chat:500a1f067a9f",
        "host": "192.168.0.20",
        "port": 11434,
    }
    return CustomModelConfig.model_validate({**base, **values})


def test_internal_ollama_params_match_env_default_policy() -> None:
    """
    조직 안 Ollama는 env 기본 모델과 같은 문맥·사고 과정 끄기·단가 0으로 등록하는지 확인한다.

    :return: 없음.
    """

    params = litellm_params(config(tls=True))

    assert params["api_base"] == "https://192.168.0.20:11434"
    assert params["model"] == "ollama_chat/folqena-local-chat:500a1f067a9f"
    assert params["num_ctx"] == 16384 and params["reasoning_effort"] == "none"
    assert "drop_params" not in params
    assert params["input_cost_per_token"] == 0 and "api_key" not in params


def test_openai_compatible_requires_url_and_key_and_keeps_key_out_of_repr() -> None:
    """
    OpenAI 호환은 주소·접속 키가 필요하고,
    키는 등록 파라미터에만 들어가며 설정 표현에는 보이지 않는지 확인한다.

    :return: 없음.
    """

    remote = config(
        kind="openai_compatible",
        host=None,
        port=None,
        base_url="https://llm.example.com/v1/",
        api_key="sk-synthetic-provider",
        model="provider-model",
    )

    assert remote.endpoint() == "https://llm.example.com/v1"
    assert "sk-synthetic-provider" not in repr(remote)
    params = litellm_params(remote)
    assert params["model"] == "openai/provider-model"
    assert params["api_key"] == "sk-synthetic-provider"
    assert params["drop_params"] is True

    with pytest.raises(ValidationError):
        config(kind="openai_compatible", base_url="https://llm.example.com/v1")

    with pytest.raises(ValidationError):
        config(kind="openai_compatible", base_url="https://u:p@llm.example.com", api_key="k")


@pytest.mark.parametrize(
    "values",
    [
        {"host": None},
        {"port": None},
        {"host": "bad host"},
        {"model": "모델"},
        {"model": ""},
        {"project_id": "x"},
        {"scope": "public"},
    ],
)
def test_invalid_settings_are_rejected(values: dict[str, Any]) -> None:
    """
    Ollama 주소 누락·잘못된 호스트·모델 이름·정의 밖 필드·값을 거부하는지 확인한다.

    :param values: 잘못된 값.
    :return: 없음.
    """

    with pytest.raises(ValidationError):
        config(**values)


def test_external_requires_policy_and_https_and_has_no_zero_cost() -> None:
    """
    외부 제공자는 배포 정책이 허용할 때만, https일 때만 받고 단가를 0으로 두지 않는지 확인한다.

    :return: 없음.
    """

    external = config(scope="external", tls=True)
    with pytest.raises(AnswerModelError) as denied:
        check_policy(external, policy_settings(external_allowed=False))

    assert (denied.value.code, denied.value.status) == ("EXTERNAL_UPSTREAM_NOT_ALLOWED", 403)

    plain = config(scope="external")

    with pytest.raises(AnswerModelError, match="EXTERNAL_UPSTREAM_REQUIRES_HTTPS"):
        check_policy(plain, policy_settings(external_allowed=True))

    check_policy(external, policy_settings(external_allowed=True))
    assert "input_cost_per_token" not in litellm_params(external)


def test_model_admin_requires_gateway_master_key() -> None:
    """
    시스템 관리자라도 Gateway 관리자 키가 없으면 답변 모델 관리가 꺼지고(404), 있으면 통과하는지
    확인한다.

    :return: 없음.
    """

    auth = AuthContext(
        user_id=UUID(int=1),
        login="admin",
        display_name="관리자",
        is_system_admin=True,
        session_id=UUID(int=2),
        csrf_token="c" * 43,
    )
    with pytest.raises(HTTPException) as disabled:
        require_model_admin(auth, policy_settings())

    assert disabled.value.status_code == 404

    assert require_model_admin(auth, policy_settings(master_key="m" * 40)) is auth

    with pytest.raises(HTTPException) as answers_off:
        require_model_admin(auth, policy_settings(master_key="m" * 40, answers_enabled=False))

    assert answers_off.value.status_code == 404


def test_anthropic_defaults_to_official_url_and_must_be_external() -> None:
    """
    Claude API는 주소를 비우면 공식 주소를 쓰고 anthropic/ 모델 이름·접속 키로 등록하며,
    조직 안 위치나 접속 키 없는 설정은 거부하는지 확인한다.

    :return: 없음.
    """

    claude = config(
        kind="anthropic",
        scope="external",
        host=None,
        port=None,
        api_key="sk-ant-synthetic-provider",
        model="claude-sonnet-5-5",
    )

    assert claude.endpoint() == "https://api.anthropic.com"
    params = litellm_params(claude)
    assert params["model"] == "anthropic/claude-sonnet-5-5"
    assert params["api_key"] == "sk-ant-synthetic-provider"
    assert params["api_base"] == "https://api.anthropic.com"
    assert "input_cost_per_token" not in params

    with pytest.raises(ValidationError, match="ANTHROPIC_REQUIRES_EXTERNAL_SCOPE"):
        config(kind="anthropic", scope="internal", api_key="sk-ant-synthetic-provider")

    with pytest.raises(ValidationError, match="API_KEY_REQUIRED"):
        config(kind="anthropic", scope="external")


def test_anthropic_external_policy_requires_permission() -> None:
    """
    외부 제공자를 허용하지 않은 배포에서는 Claude API를 고를 수 없는지 확인한다.

    :return: 없음.
    """

    claude = config(kind="anthropic", scope="external", api_key="sk-ant-synthetic-provider")

    with pytest.raises(AnswerModelError):
        check_policy(claude, policy_settings(external_allowed=False))

    check_policy(claude, policy_settings(external_allowed=True))


def test_unused_master_key_does_not_block_search_only_deployment() -> None:
    """
    답변이 꺼진 배포에서는 Gateway 관리자 키가 env에 있어도(준비 도구가 미리 만든 경우)
    API 설정이 통과하고, 답변이 켜지면 짧은 관리자 키는 거부하는지 확인한다.

    :return: 없음.
    """

    search_only = Settings(
        db_host="postgres",
        db_password=SecretStr("long-test-password-for-testing"),
        allowed_hosts=["example.test"],
        gateway_master_key=SecretStr("short"),
    )
    assert search_only.answers_enabled is False

    with pytest.raises(ValidationError, match="ADMIN_API_CONFIGURATION_REQUIRED"):
        Settings(
            db_host="postgres",
            db_password=SecretStr("long-test-password-for-testing"),
            allowed_hosts=["example.test"],
            documents_enabled=True,
            s3_host="garage",
            s3_bucket="documents",
            s3_access_key_id=SecretStr("GK" + "a" * 24),
            s3_secret_access_key=SecretStr("s" * 64),
            search_enabled=True,
            opensearch_host="search",
            answers_enabled=True,
            gateway_host="gateway",
            gateway_api_key=SecretStr("k" * 40),
            gateway_master_key=SecretStr("short"),
        )


async def test_active_model_is_none_until_one_is_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    env 기본 모델이 없고 관리자도 고르지 않았으면 None, 관리자가 고르면 custom-chat,
    env 기본 모델이 있으면 그 이름을 돌려주는지 확인한다(DB 대신 설정 행을 바꿔 끼운다).

    :param monkeypatch: pytest 대체 도구.
    :return: 없음.
    """

    stored: dict[str, AnswerModelSetting | None] = {"row": None}

    async def fixed_setting(session: AsyncSession) -> AnswerModelSetting | None:
        """
        저장된 설정 행 대신 시험 값을 돌려준다.

        :param session: 쓰지 않는 DB 세션(원래 함수와 같은 모양).
        :return: 시험용 설정 행 또는 None.
        """

        return stored["row"]

    monkeypatch.setattr(answer_model, "current_setting", fixed_setting)
    no_default = Settings.model_construct(gateway_model="")
    with_default = Settings.model_construct(gateway_model="local-chat")

    assert await answer_model.active_model_name(AsyncSession(), no_default) is None
    assert await answer_model.active_model_name(AsyncSession(), with_default) == "local-chat"

    stored["row"] = AnswerModelSetting(id=1, source="custom", has_api_key=False)
    assert await answer_model.active_model_name(AsyncSession(), no_default) == "custom-chat"


@pytest.mark.parametrize(
    ("status", "code", "http_status"),
    [
        (404, "ANSWER_MODEL_NOT_FOUND", 422),
        (401, "ANSWER_MODEL_AUTH_FAILED", 422),
        (403, "ANSWER_MODEL_AUTH_FAILED", 422),
        (400, "ANSWER_MODEL_REQUEST_REJECTED", 502),
        (500, "ANSWER_MODEL_UNREACHABLE", 502),
    ],
)
async def test_model_test_failure_is_reported_by_cause(
    status: int, code: str, http_status: int
) -> None:
    """
    등록 시험 호출이 실패하면 Gateway 오류 상태에 따라 모델 없음·키 오류·요청 거부·연결 불가로
    나눠 알리는지 확인한다.

    :param status: Gateway가 돌려준 HTTP 상태.
    :param code: 기대하는 오류 코드.
    :param http_status: 기대하는 API 응답 상태.
    :return: 없음.
    """

    class FailingGateway:
        """
        정해진 상태의 실패를 내는 가짜 Gateway다.
        """

        async def chat(self, *args: object) -> None:
            """
            Gateway 오류 상태를 원인으로 바꿔 실패를 낸다.

            :param args: 쓰지 않는 호출 인자.
            :return: 없음.
            :raises GatewayUnavailable: 항상.
            """

            raise GatewayUnavailable("ANSWER_MODEL_UNAVAILABLE", failure_reason(status))

    with pytest.raises(AnswerModelError) as raised:
        await answer_model.test_model(
            cast(GatewayClient, FailingGateway()), "custom-chat", UUID(int=1)
        )

    assert (raised.value.code, raised.value.status) == (code, http_status)
