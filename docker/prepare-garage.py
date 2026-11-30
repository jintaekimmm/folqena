"""
LOCAL env 또는 격리된 TEST env에 누락된 Garage 설정과 임의 키만 추가한다.

기존 값과 파일은 교체하지 않고 생성한 비밀은 출력하지 않는다.
"""

import argparse
import os
import secrets
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """
    환경을 검증하고 새 Garage 설정을 파일 권한 0600으로 저장한다.

    TEST는 LOCAL과 다른 키·bucket·호스트만 사용한다. 운영 env는 이 도구로 수정하지 않는다.

    :return: 없음.
    :raises ValueError: LOCAL env가 없거나 TEST 파일에 예상하지 않은 대상이 있는 경우.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=("LOCAL", "TEST"))
    arguments = parser.parse_args()
    testing = arguments.environment == "TEST"
    path = ROOT / ".runtime/integration/garage.env" if testing else ROOT / ".env.local"
    prefix = "TEST_" if testing else ""

    if not testing and not path.is_file():
        raise ValueError("PREPARE_LOCAL_ENV_FIRST")

    path.parent.mkdir(parents=True, exist_ok=True)
    current = dotenv_values(path) if path.exists() else {}
    defaults = {
        "GPU_ENABLED": "false",
        "MODEL_HOST": "folqena-test-model" if testing else "folqena-local-model",
        "GARAGE_HOST": "garage-test" if testing else "folqena-local-garage",
        "GARAGE_S3_PORT": "3900",
        "GARAGE_RPC_PORT": "3901",
        "GARAGE_ADMIN_PORT": "3903",
        "GARAGE_CAPACITY_BYTES": "1000000000" if testing else "10000000000",
        "GARAGE_RPC_SECRET": secrets.token_hex(32),
        "GARAGE_ADMIN_TOKEN": secrets.token_urlsafe(32),
        "GARAGE_METRICS_TOKEN": secrets.token_urlsafe(32),
        "S3_REGION": "garage",
        "S3_BUCKET": "folqena-test-documents" if testing else "folqena-local-documents",
        "S3_ACCESS_KEY_ID": "GK" + secrets.token_hex(12),
        "S3_SECRET_ACCESS_KEY": secrets.token_hex(32),
    }

    if testing and current.get("TEST_GARAGE_HOST", "garage-test") != "garage-test":
        raise ValueError("GARAGE_TEST_TARGET_REFUSED")

    additions = []

    for name, value in defaults.items():
        key = prefix + name

        if key not in current or current[key] == "":
            additions.append(f"{key}={value}\n")

    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

    with os.fdopen(descriptor, "a", encoding="utf-8") as output:
        if additions:
            output.write("\n" + "".join(additions))

    path.chmod(0o600)
    print("Garage configuration prepared; existing values preserved. No services started.")


if __name__ == "__main__":
    main()
