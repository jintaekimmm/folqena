"""
개별 env에서 DB URL과 답변 모델 주소를 조합하고 LiteLLM 서버 또는 명시적 migration을 실행한다.

답변 모델(upstream)은 설정으로 고른다.

- `GATEWAY_UPSTREAM_KIND=ollama`(기본): `GATEWAY_UPSTREAM_HOST:PORT`의 Ollama.
  같은 Compose의 모델 서버나 다른 장비의 Ollama 모두 된다.
- `GATEWAY_UPSTREAM_KIND=openai_compatible`: `GATEWAY_UPSTREAM_BASE_URL`의 OpenAI 호환 서버
  (vLLM 등 조직 안 GPU 서빙 또는 외부 모델 제공자).
  접속 키 `GATEWAY_UPSTREAM_API_KEY`는 Gateway에만 둔다.
- `GATEWAY_UPSTREAM_KIND=anthropic`: Anthropic Claude API. 항상 외부 제공자라서
  `GATEWAY_UPSTREAM_SCOPE=external`이 필요하다. 주소는 `GATEWAY_UPSTREAM_BASE_URL`(비우면
  https://api.anthropic.com), 접속 키는 `GATEWAY_UPSTREAM_API_KEY`다.
- `GATEWAY_UPSTREAM_SCOPE`: `internal`(기본, 조직 안 장비) 또는 `external`(외부 제공자).
  external이면 문서 내용이 조직 밖으로 나가므로 `GATEWAY_ALLOW_EXTERNAL_UPSTREAM=true`를 명시해야
  시작하고, 주소는 https만 받는다. internal 모델은 비용 단가를 0으로 두고,
  external은 단가를 지정하지 않아 알 수 없으면 미확인이 된다.

`GATEWAY_UPSTREAM_MODEL`이 비어 있으면 서버 기본 모델(`local-chat`)을 만들지 않고 연결 설정도
검사하지 않는다. 이때 Gateway는 모델 없이 시작하고, 시스템 관리자가 웹에서 고른 모델(`custom-chat`,
`catalog-…`)만 Gateway DB에 등록된다.
서빙 프로세스는 schema를 변경하지 않는다. 키·DB URL·입력/응답 본문은 이 도구에서 출력하지 않는다.
"""

import json
import os
import sys
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

UPSTREAM_KINDS = ("ollama", "openai_compatible", "anthropic")
ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"
UPSTREAM_SCOPES = ("internal", "external")
HOST_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")


def valid_host(host: str) -> bool:
    """
    호스트 이름이 비어 있지 않고 영문·숫자·점·하이픈만 쓰는지 확인한다.

    :param host: 확인할 호스트 이름.
    :return: 형식이 맞으면 True.
    """

    return bool(host) and all(character in HOST_CHARACTERS for character in host)


def upstream_kind() -> str:
    """
    답변 모델 연결 방식을 읽는다.

    :return: ollama, openai_compatible 또는 anthropic.
    :raises ValueError: 정의 밖 값인 경우(INVALID_GATEWAY_UPSTREAM_KIND).
    """

    kind = os.environ.get("GATEWAY_UPSTREAM_KIND") or "ollama"
    if kind not in UPSTREAM_KINDS:
        raise ValueError("INVALID_GATEWAY_UPSTREAM_KIND")

    return kind


def upstream_scope() -> str:
    """
    답변 모델 위치(조직 안·밖)를 읽고, 외부이면 명시적 허용을 요구한다.

    :return: internal 또는 external.
    :raises ValueError: 정의 밖 값(INVALID_GATEWAY_UPSTREAM_SCOPE)이거나,
        외부인데 허용하지 않은 경우
        (EXTERNAL_UPSTREAM_NOT_ALLOWED).
    """

    scope = os.environ.get("GATEWAY_UPSTREAM_SCOPE") or "internal"
    if scope not in UPSTREAM_SCOPES:
        raise ValueError("INVALID_GATEWAY_UPSTREAM_SCOPE")

    if scope == "external" and os.environ.get("GATEWAY_ALLOW_EXTERNAL_UPSTREAM") != "true":
        raise ValueError("EXTERNAL_UPSTREAM_NOT_ALLOWED")

    return scope


def upstream_url(kind: str, scope: str) -> str:
    """
    답변 모델 주소를 검증해 LiteLLM api_base로 쓸 URL을 만든다.

    :param kind: 연결 방식.
    :param scope: 모델 위치.
    :return: 끝의 / 를 뺀 URL.
    :raises ValueError: 포트·호스트·주소 형식이 잘못됐거나, 외부 주소가 https가 아니거나,
        anthropic인데 위치가 external이 아닌 경우(ANTHROPIC_REQUIRES_EXTERNAL_SCOPE).
    """

    if kind == "anthropic" and scope != "external":
        raise ValueError("ANTHROPIC_REQUIRES_EXTERNAL_SCOPE")

    if kind == "ollama":
        if not 1 <= int(os.environ["GATEWAY_UPSTREAM_PORT"]) <= 65535:
            raise ValueError("INVALID_GATEWAY_PORT")

        if not valid_host(os.environ["GATEWAY_UPSTREAM_HOST"]):
            raise ValueError("INVALID_GATEWAY_HOST")

        scheme = "https" if os.environ.get("GATEWAY_UPSTREAM_TLS") == "true" else "http"
        host = os.environ["GATEWAY_UPSTREAM_HOST"]
        url = f"{scheme}://{host}:{int(os.environ['GATEWAY_UPSTREAM_PORT'])}"
    else:
        default_url = ANTHROPIC_DEFAULT_URL if kind == "anthropic" else ""
        url = (os.environ.get("GATEWAY_UPSTREAM_BASE_URL") or default_url).rstrip("/")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not valid_host(parts.hostname or ""):
            raise ValueError("INVALID_GATEWAY_UPSTREAM_BASE_URL")

        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("INVALID_GATEWAY_UPSTREAM_BASE_URL")

        if not os.environ.get("GATEWAY_UPSTREAM_API_KEY"):
            raise ValueError("GATEWAY_UPSTREAM_API_KEY_REQUIRED")

    if scope == "external" and not url.startswith("https://"):
        raise ValueError("EXTERNAL_UPSTREAM_REQUIRES_HTTPS")

    return url


def default_model() -> str:
    """
    env로 정한 서버 기본 답변 모델 이름을 읽는다.

    :return: 모델 이름. 정하지 않았으면 빈 문자열.
    :raises ValueError: 기본 모델 없이 큰 모델만 정한 경우(GATEWAY_UPSTREAM_MODEL_REQUIRED).
    """

    model = os.environ.get("GATEWAY_UPSTREAM_MODEL", "")
    if not model and os.environ.get("GATEWAY_UPSTREAM_MODEL_LARGE", ""):
        raise ValueError("GATEWAY_UPSTREAM_MODEL_REQUIRED")

    return model


def configure_environment() -> None:
    """
    분리된 DB 변수와 모델 host/port로 vendor가 요구하는 내부 URL을 설정한다.

    :return: 없음.
    :raises ValueError: 포트·host 형식이 잘못됐거나 답변 모델 설정이 정책에 맞지 않는 경우.
    """

    for name in ("GATEWAY_DB_PORT", "GATEWAY_PORT"):
        if not 1 <= int(os.environ[name]) <= 65535:
            raise ValueError("INVALID_GATEWAY_PORT")

    if not valid_host(os.environ["GATEWAY_DB_HOST"]):
        raise ValueError("INVALID_GATEWAY_HOST")

    username = quote(os.environ["GATEWAY_DB_USERNAME"], safe="")
    password = quote(os.environ["GATEWAY_DB_PASSWORD"], safe="")
    database = quote(os.environ["GATEWAY_DB_NAME"], safe="")
    host = os.environ["GATEWAY_DB_HOST"]
    port = int(os.environ["GATEWAY_DB_PORT"])
    query = urlencode({"connection_limit": 5, "pool_timeout": 10})
    os.environ["DATABASE_URL"] = (
        f"postgresql://{username}:{password}@{host}:{port}/{database}?{query}"
    )

    # 서버 기본 모델이 없으면 연결 주소도 쓰지 않으므로 만들지 않는다.
    # 웹에서 고른 모델은 Gateway DB에 자기 주소를 가진다.
    if default_model():
        os.environ["GATEWAY_UPSTREAM_URL"] = upstream_url(upstream_kind(), upstream_scope())

    os.environ["LITELLM_MASTER_KEY"] = os.environ["GATEWAY_MASTER_KEY"]
    os.environ["LITELLM_SALT_KEY"] = os.environ["GATEWAY_SALT_KEY"]


def chat_model(name: str, upstream: str) -> dict[str, object]:
    """
    답변 모델 하나를 공개 이름으로 노출하는 LiteLLM 모델 설정을 만든다.

    Ollama는 문서 근거 답변(RAG)의 출처·지시문이 들어가도록 문맥 16K를 요청하고
    사고 과정을 끈다.
    OpenAI 호환 서버·Anthropic은 서버 쪽 문맥 설정을 따르고 접속 키를 env에서 읽는다.
    조직 안 모델은 단가 0, 외부 모델은 단가를 지정하지 않는다.
    Gateway가 모르는 외부 모델이면 비용은 미확인으로 남는다.

    :param name: Gateway 공개 모델 이름.
    :param upstream: Ollama 고정 모델 이름, OpenAI 호환 서버 또는 Anthropic의 모델 이름.
    :return: model_list 항목.
    """

    params: dict[str, object] = {
        "api_base": "os.environ/GATEWAY_UPSTREAM_URL",
        "max_tokens": 1024,
        "temperature": 0,
        "timeout": 180,
    }
    kind = upstream_kind()

    if kind == "ollama":
        params.update(
            {"model": "ollama_chat/" + upstream, "num_ctx": 16384, "reasoning_effort": "none"}
        )
    else:
        provider = "anthropic/" if kind == "anthropic" else "openai/"
        # 외부·OpenAI 호환 모델은 지원하지 않는 매개변수
        # (예: 추론 모델의 temperature=0)를 빼고 보낸다.
        params.update(
            {
                "model": provider + upstream,
                "api_key": "os.environ/GATEWAY_UPSTREAM_API_KEY",
                "drop_params": True,
            }
        )

    if upstream_scope() == "internal":
        params.update({"input_cost_per_token": 0, "output_cost_per_token": 0})

    return {"model_name": name, "litellm_params": params}


def create_config() -> dict[str, object]:
    """
    env 기본 모델(있으면)·재시도 없음·원문 저장 금지 정책으로 LiteLLM 설정을 만든다.

    테스트 모드에서만 존재하지 않는 로컬 모델 경로를 추가해 upstream 실패를 검사한다.

    :return: JSON/YAML로 저장할 LiteLLM 설정.
    """

    models: list[dict[str, object]] = []
    if default_model():
        models.append(chat_model("local-chat", default_model()))

    # 선택: 더 큰 답변 모델. 고정 이름이 env에 있을 때만 같은 설정으로 추가한다.
    large_model = os.environ.get("GATEWAY_UPSTREAM_MODEL_LARGE", "")
    if large_model:
        models.append(chat_model("local-chat-large", large_model))

    if os.environ.get("GATEWAY_TEST_MODE") == "true":
        models.append(
            {
                "model_name": "test-unavailable-chat",
                "litellm_params": {
                    "model": "ollama_chat/folqena-test-missing-model:never-provisioned",
                    "api_base": "os.environ/GATEWAY_UPSTREAM_URL",
                    "timeout": 10,
                },
            }
        )

    return {
        "model_list": models,
        "litellm_settings": {
            "turn_off_message_logging": True,
            "set_verbose": False,
            "request_timeout": 180,
            "num_retries": 0,
            "cache": False,
        },
        "router_settings": {"num_retries": 0, "timeout": 180, "fallbacks": [], "cooldown_time": 5},
        "general_settings": {
            "master_key": "os.environ/GATEWAY_MASTER_KEY",
            "database_url": "os.environ/DATABASE_URL",
            "database_connection_pool_limit": 5,
            "proxy_batch_write_at": 5,
            # 관리자가 웹에서 등록한 사용자 지정 모델(custom-chat)을 Gateway DB에 저장·암호화한다.
            "store_model_in_db": True,
            "store_prompts_in_spend_logs": False,
            "disable_spend_logs": False,
            "disable_reset_budget": True,
            "disable_end_user_cost_tracking": True,
        },
    }


def main() -> None:
    """
    config를 tmpfs에 쓰고 serve 또는 schema migration 전용 CLI로 프로세스를 교체한다.

    :return: 없음. 성공하면 LiteLLM 프로세스로 교체한다.
    :raises ValueError: 실행 모드가 serve/migrate가 아닌 경우.
    """

    mode = sys.argv[1] if len(sys.argv) == 2 else ""

    if mode not in ("serve", "migrate"):
        raise ValueError("GATEWAY_MODE_MUST_BE_SERVE_OR_MIGRATE")

    configure_environment()
    os.environ["DISABLE_SCHEMA_UPDATE"] = "false" if mode == "migrate" else "true"
    config = Path("/tmp/folqena-gateway.json")
    config.write_text(json.dumps(create_config()), encoding="utf-8")
    arguments = ["litellm", "--config", str(config)]

    if mode == "migrate":
        arguments.append("--skip_server_startup")
    else:
        arguments.extend(
            ["--host", "0.0.0.0", "--port", os.environ["GATEWAY_PORT"], "--num_workers", "1"]
        )

    os.execvp("litellm", arguments)


if __name__ == "__main__":
    main()
