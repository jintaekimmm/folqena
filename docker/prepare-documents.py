"""
LOCAL/TEST의 문서 저장소 설정과 TEST 관리자 비밀번호를 준비한다. 기존 값은 보존하고 --enable으로
기능을 켠다.
"""

import argparse
import os
import secrets
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """
    문서 기능의 새 설정만 준비하고 TEST는 운영/기존 통합 bucket과 다른 키를 생성한다.

    :return: 없음.
    :raises ValueError: LOCAL의 Garage 준비가 없거나 테스트 대상이 잘못된 경우.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=("LOCAL", "TEST"))
    parser.add_argument("--enable", action="store_true")
    arguments = parser.parse_args()
    testing = arguments.environment == "TEST"
    path = ROOT / ".runtime/integration/documents.env" if testing else ROOT / ".env.local"
    path.parent.mkdir(parents=True, exist_ok=True)
    current = dotenv_values(path) if path.exists() else {}

    if not testing and not all(
        current.get(key) for key in ("S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY")
    ):
        raise ValueError("PREPARE_LOCAL_GARAGE_FIRST")

    defaults = {
        "DOCUMENTS_ENABLED": "true" if testing or arguments.enable else "false",
        "S3_HOST": "garage-test" if testing else current.get("GARAGE_HOST", "folqena-local-garage"),
        "S3_PORT": "3900" if testing else current.get("GARAGE_S3_PORT", "3900"),
        "S3_USE_TLS": "false",
    }

    if testing:
        defaults.update(
            {
                "APP_IMAGE_TAG": "0.1.0",
                "DB_USERNAME": "folqena_documents",
                "DB_PASSWORD": secrets.token_urlsafe(36),
                "TEST_ADMIN_PASSWORD": secrets.token_urlsafe(24),
                "TEST_GARAGE_HOST": "garage-test",
                "TEST_GARAGE_S3_PORT": "3900",
                "TEST_GARAGE_RPC_PORT": "3901",
                "TEST_GARAGE_ADMIN_PORT": "3903",
                "TEST_GARAGE_CAPACITY_BYTES": "1000000000",
                "TEST_GARAGE_RPC_SECRET": secrets.token_hex(32),
                "TEST_GARAGE_ADMIN_TOKEN": secrets.token_urlsafe(32),
                "TEST_GARAGE_METRICS_TOKEN": secrets.token_urlsafe(32),
                "TEST_S3_REGION": "garage",
                "TEST_S3_BUCKET": "folqena-documents-test",
                "TEST_S3_ACCESS_KEY_ID": "GK" + secrets.token_hex(12),
                "TEST_S3_SECRET_ACCESS_KEY": secrets.token_hex(32),
            }
        )

    additions = []

    for name, value in defaults.items():
        missing = not current.get(name)
        explicitly_enabled = (
            name == "DOCUMENTS_ENABLED" and arguments.enable and current.get(name) != "true"
        )

        if missing or explicitly_enabled:
            additions.append(f"{name}={value}\n")

    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)

    with os.fdopen(descriptor, "a", encoding="utf-8") as output:
        if additions:
            output.write("\n" + "".join(additions))

    path.chmod(0o600)
    print("Document configuration prepared; existing values preserved. No services started.")


if __name__ == "__main__":
    main()
