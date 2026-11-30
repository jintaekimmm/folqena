"""
LOCAL 또는 격리된 TEST env에 Gateway DB·키를 준비한다. TEST에는 Mac 호스트 모델 연결 설정도 넣는다.

LOCAL은 서버 기본 답변 모델을 정하지 않는다(시스템 관리자가 웹에서 고른다).
Mac 개발에서 호스트 Ollama를 기본 모델로 쓰려면 GATEWAY_UPSTREAM_HOST·GATEWAY_UPSTREAM_MODEL을
직접 넣는다(.env.example의 GATEWAY_UPSTREAM_* 설명).

기존 유효 값을 교체하지 않고 비밀은 출력하지 않는다. 서비스/모델은 시작하거나 다운로드하지 않는다.
"""

import argparse
import os
import secrets
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIGEST = "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"
MODEL_ALIAS = "folqena-local-chat:500a1f067a9f"


def main() -> None:
    """
    대상 환경을 검증하고 누락/빈 변수만 권한 0600 env에 저장한다.

    :return: 없음.
    :raises ValueError: LOCAL 설정이 없거나 TEST 대상이 고정된 서버와 다른 경우.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=("LOCAL", "TEST"))
    arguments = parser.parse_args()
    testing = arguments.environment == "TEST"
    path = ROOT / ".runtime/integration/gateway.env" if testing else ROOT / ".env.local"
    prefix = "TEST_" if testing else ""

    if not testing and not path.is_file():
        raise ValueError("PREPARE_LOCAL_ENV_FIRST")

    path.parent.mkdir(parents=True, exist_ok=True)
    current = dotenv_values(path) if path.exists() else {}
    defaults = {
        "GATEWAY_HOST": "gateway-test" if testing else "folqena-local-gateway",
        "GATEWAY_PORT": "4000",
        "GATEWAY_DB_NAME": "folqena_gateway_test" if testing else "folqena_gateway_local",
        "GATEWAY_DB_USERNAME": "folqena_gateway",
        "GATEWAY_DB_PASSWORD": secrets.token_urlsafe(36),
        "GATEWAY_MASTER_KEY": "sk-" + secrets.token_urlsafe(36),
        "GATEWAY_API_KEY": "sk-" + secrets.token_urlsafe(36),
        "GATEWAY_SALT_KEY": secrets.token_urlsafe(36),
    }

    if testing:
        defaults["GATEWAY_UPSTREAM_HOST"] = "host.docker.internal"
        defaults["GATEWAY_UPSTREAM_PORT"] = "11434"
        defaults["GATEWAY_UPSTREAM_MODEL"] = MODEL_ALIAS
        defaults["GATEWAY_MODEL_DIGEST"] = MODEL_DIGEST
        defaults["GATEWAY_DB_HOST"] = "gateway-test-db"
        defaults["GATEWAY_DB_PORT"] = "5432"

    if testing and current.get("TEST_GATEWAY_DB_HOST", "gateway-test-db") != "gateway-test-db":
        raise ValueError("GATEWAY_TEST_TARGET_REFUSED")

    additions = []

    for name, value in defaults.items():
        key = prefix + name

        if not current.get(key):
            additions.append(f"{key}={value}\n")

    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)

    with os.fdopen(descriptor, "a", encoding="utf-8") as output:
        if additions:
            output.write("\n" + "".join(additions))

    path.chmod(0o600)
    print("Gateway env prepared; existing values preserved. No services or models started.")


if __name__ == "__main__":
    main()
