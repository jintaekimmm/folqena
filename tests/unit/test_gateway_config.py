"""
Gateway의 비밀 포함 URL 인코딩과 키 분리·schema 변경 경계를 서버 실행 없이 확인한다.
"""

import os
import runpy
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_gateway_database_credentials_are_encoded(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    특수 문자가 있는 DB 계정/비밀번호도 URL의 host·경로·query로 해석되지 않는지 검사한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :return: 없음.
    """

    environment = {
        "GATEWAY_DB_HOST": "gateway-db",
        "GATEWAY_DB_PORT": "5432",
        "GATEWAY_DB_NAME": "gateway/db",
        "GATEWAY_DB_USERNAME": "user@name",
        "GATEWAY_DB_PASSWORD": "p@ss:/?# %",
        "GATEWAY_UPSTREAM_HOST": "host.docker.internal",
        "GATEWAY_UPSTREAM_PORT": "11434",
        "GATEWAY_UPSTREAM_MODEL": "synthetic-model",
        "GATEWAY_PORT": "4000",
        "GATEWAY_MASTER_KEY": "sk-synthetic-master",
        "GATEWAY_SALT_KEY": "synthetic-salt",
    }

    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    # 실제 환경을 변경한 내부 URL도 검사 종료 시 원래 값으로 복원한다.
    for name in ("DATABASE_URL", "GATEWAY_UPSTREAM_URL", "LITELLM_MASTER_KEY", "LITELLM_SALT_KEY"):
        monkeypatch.setenv(name, "")

    namespace = runpy.run_path(str(ROOT / "docker/gateway/start.py"))
    namespace["configure_environment"]()
    url = urlsplit(os.environ["DATABASE_URL"])
    assert url.hostname == "gateway-db"
    assert unquote(url.username or "") == environment["GATEWAY_DB_USERNAME"]
    assert unquote(url.password or "") == environment["GATEWAY_DB_PASSWORD"]
    assert unquote(url.path[1:]) == environment["GATEWAY_DB_NAME"]
    assert url.fragment == ""
    assert os.environ["GATEWAY_UPSTREAM_URL"] == "http://host.docker.internal:11434"


def test_gateway_initialization_rejects_admin_key_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    호출 키와 관리자 키를 같은 값으로 지정하면 네트워크 요청 전에 거부하는지 검사한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :return: 없음.
    """

    monkeypatch.setenv("GATEWAY_API_KEY", "sk-synthetic-identical-key-value-12345")
    monkeypatch.setenv("GATEWAY_MASTER_KEY", "sk-synthetic-identical-key-value-12345")
    namespace = runpy.run_path(str(ROOT / "docker/gateway/provision.py"))

    with pytest.raises(RuntimeError, match="GATEWAY_CALLING_KEY_MUST_BE_DISTINCT"):
        namespace["main"]()


def load_start(monkeypatch: pytest.MonkeyPatch, environment: dict[str, str]) -> dict[str, Any]:
    """
    Gateway 시작 스크립트를 합성 환경 변수로 불러온다. 답변 모델 관련 변수는 먼저 비운다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :param environment: 지정할 환경 변수.
    :return: 시작 스크립트의 전역 이름 공간.
    """

    for name in (
        "GATEWAY_UPSTREAM_KIND",
        "GATEWAY_UPSTREAM_SCOPE",
        "GATEWAY_ALLOW_EXTERNAL_UPSTREAM",
        "GATEWAY_UPSTREAM_TLS",
        "GATEWAY_UPSTREAM_BASE_URL",
        "GATEWAY_UPSTREAM_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    return runpy.run_path(str(ROOT / "docker/gateway/start.py"))


def test_default_upstream_is_internal_ollama_with_zero_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    설정이 없으면 조직 안 Ollama로 연결하고 문맥 16K·단가 0을 쓰는지 확인한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :return: 없음.
    """

    start = load_start(
        monkeypatch, {"GATEWAY_UPSTREAM_HOST": "gpu-box.internal", "GATEWAY_UPSTREAM_PORT": "11434"}
    )

    assert start["upstream_url"]("ollama", "internal") == "http://gpu-box.internal:11434"
    params = start["chat_model"]("local-chat", "qwen3:8b")["litellm_params"]
    assert params["model"] == "ollama_chat/qwen3:8b" and params["num_ctx"] == 16384
    assert params["input_cost_per_token"] == 0 and "api_key" not in params


def test_external_upstream_requires_explicit_permission_and_https(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    외부 제공자는 명시적 허용 없이는 거부하고, 허용해도 https가 아니면 거부하며, 허용한 https
    OpenAI 호환 주소는 접속 키를 환경 변수 참조로만 넣고 단가를 지정하지 않는지 확인한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :return: 없음.
    """

    external = {
        "GATEWAY_UPSTREAM_KIND": "openai_compatible",
        "GATEWAY_UPSTREAM_SCOPE": "external",
        "GATEWAY_UPSTREAM_BASE_URL": "https://llm.example.com/v1/",
        "GATEWAY_UPSTREAM_API_KEY": "sk-synthetic-provider",
    }
    start = load_start(monkeypatch, external)

    with pytest.raises(ValueError, match="EXTERNAL_UPSTREAM_NOT_ALLOWED"):
        start["upstream_scope"]()

    start = load_start(monkeypatch, {**external, "GATEWAY_ALLOW_EXTERNAL_UPSTREAM": "true"})
    assert start["upstream_url"]("openai_compatible", "external") == "https://llm.example.com/v1"
    params = start["chat_model"]("local-chat", "provider-model")["litellm_params"]
    assert params["model"] == "openai/provider-model"
    assert params["api_key"] == "os.environ/GATEWAY_UPSTREAM_API_KEY"
    assert "input_cost_per_token" not in params and "num_ctx" not in params

    plain = {**external, "GATEWAY_ALLOW_EXTERNAL_UPSTREAM": "true"}
    plain["GATEWAY_UPSTREAM_BASE_URL"] = "http://llm.example.com/v1"
    start = load_start(monkeypatch, plain)

    with pytest.raises(ValueError, match="EXTERNAL_UPSTREAM_REQUIRES_HTTPS"):
        start["upstream_url"]("openai_compatible", "external")


@pytest.mark.parametrize(
    ("environment", "code"),
    [
        ({"GATEWAY_UPSTREAM_KIND": "bedrock"}, "INVALID_GATEWAY_UPSTREAM_KIND"),
        ({"GATEWAY_UPSTREAM_SCOPE": "public"}, "INVALID_GATEWAY_UPSTREAM_SCOPE"),
    ],
)
def test_unknown_upstream_settings_are_rejected(
    monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], code: str
) -> None:
    """
    정의 밖 연결 방식·위치 값을 거부하는지 확인한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :param environment: 잘못된 설정.
    :param code: 기대 오류 코드.
    :return: 없음.
    """

    start = load_start(monkeypatch, environment)
    with pytest.raises(ValueError, match=code):
        start["upstream_kind"]()
        start["upstream_scope"]()


@pytest.mark.parametrize(
    "base_url",
    ["", "ftp://llm.example.com", "https://user:pw@llm.example.com", "https://llm.example.com?x=1"],
)
def test_openai_compatible_rejects_bad_base_url(
    monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """
    OpenAI 호환 주소가 비었거나 http(s)가 아니거나 계정·query를 담으면 거부하는지 확인한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :param base_url: 잘못된 주소.
    :return: 없음.
    """

    start = load_start(
        monkeypatch,
        {"GATEWAY_UPSTREAM_BASE_URL": base_url, "GATEWAY_UPSTREAM_API_KEY": "sk-synthetic"},
    )
    with pytest.raises(ValueError, match="INVALID_GATEWAY_UPSTREAM_BASE_URL"):
        start["upstream_url"]("openai_compatible", "internal")


def test_anthropic_upstream_uses_official_url_and_requires_external_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Anthropic은 주소를 비우면 공식 주소를 쓰고 anthropic/ 모델 이름과 env 참조 접속 키로 등록하며,
    위치가 internal이면 시작을 거부하는지 확인한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :return: 없음.
    """

    environment = {
        "GATEWAY_UPSTREAM_KIND": "anthropic",
        "GATEWAY_UPSTREAM_SCOPE": "external",
        "GATEWAY_ALLOW_EXTERNAL_UPSTREAM": "true",
        "GATEWAY_UPSTREAM_API_KEY": "sk-ant-synthetic-provider",
    }
    start = load_start(monkeypatch, environment)

    assert start["upstream_url"]("anthropic", "external") == "https://api.anthropic.com"
    params = start["chat_model"]("local-chat", "claude-sonnet-5-5")["litellm_params"]
    assert params["model"] == "anthropic/claude-sonnet-5-5"
    assert params["api_key"] == "os.environ/GATEWAY_UPSTREAM_API_KEY"
    assert "input_cost_per_token" not in params

    with pytest.raises(ValueError, match="ANTHROPIC_REQUIRES_EXTERNAL_SCOPE"):
        start["upstream_url"]("anthropic", "internal")


def test_gateway_starts_without_default_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    기본 모델(GATEWAY_UPSTREAM_MODEL)이 비어 있으면 연결 주소를 검사하지 않고 모델 없이 시작하며,
    기본 모델 없이 큰 모델만 정하면 거부하는지 검사한다.

    :param monkeypatch: pytest가 제공한 환경 변수 복원 도구.
    :return: 없음.
    """

    environment = {
        "GATEWAY_DB_HOST": "gateway-db",
        "GATEWAY_DB_PORT": "5432",
        "GATEWAY_DB_NAME": "gateway",
        "GATEWAY_DB_USERNAME": "gateway",
        "GATEWAY_DB_PASSWORD": "synthetic",
        "GATEWAY_UPSTREAM_HOST": "",
        "GATEWAY_UPSTREAM_PORT": "11434",
        "GATEWAY_UPSTREAM_MODEL": "",
        "GATEWAY_UPSTREAM_MODEL_LARGE": "",
        "GATEWAY_PORT": "4000",
        "GATEWAY_MASTER_KEY": "sk-synthetic-master",
        "GATEWAY_SALT_KEY": "synthetic-salt",
        "GATEWAY_TEST_MODE": "false",
    }
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    for name in ("DATABASE_URL", "LITELLM_MASTER_KEY", "LITELLM_SALT_KEY"):
        monkeypatch.setenv(name, "")

    monkeypatch.delenv("GATEWAY_UPSTREAM_URL", raising=False)

    namespace = runpy.run_path(str(ROOT / "docker/gateway/start.py"))
    namespace["configure_environment"]()

    assert "GATEWAY_UPSTREAM_URL" not in os.environ
    config: dict[str, Any] = namespace["create_config"]()
    assert config["model_list"] == []
    assert config["general_settings"]["store_model_in_db"] is True

    monkeypatch.setenv("GATEWAY_UPSTREAM_MODEL_LARGE", "synthetic-large")

    with pytest.raises(ValueError, match="GATEWAY_UPSTREAM_MODEL_REQUIRED"):
        namespace["configure_environment"]()
