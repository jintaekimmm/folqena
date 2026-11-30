"""
localhost Ollama의 기존 모델 digest를 확인하고 프로젝트 전용 고정 이름만 추가한다.

모델 다운로드·기존 모델 삭제·서버 설정/프로세스 변경을 수행하지 않는다.
"""

import json
import os
from urllib.request import Request, urlopen

# (원본 이름, 프로젝트 고정 이름, 원본 digest). 큰 모델은 사용자가 직접 받은 경우에만 준비한다.
MODELS = (
    (
        "qwen3:8b",
        "folqena-local-chat:500a1f067a9f",
        "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
        True,
    ),
    (
        "qwen3:14b",
        "folqena-local-chat-large:bdbd181c33f2",
        "bdbd181c33f2ed1b31c972991882db3cf4d192569092138a7d29e973cd9debe8",
        False,
    ),
    # 답변 모델 비교 후보(MoE, MXFP4). 선택 모델 자리(local-chat-large)에 연결해 평가한다.
    (
        "gpt-oss:20b",
        "folqena-local-chat-gpt-oss:f38aa0c53da5",
        "f38aa0c53da5f8c49d08c43a99df24ff53167fe68e24664a7777288e7656fdfe",
        False,
    ),
)


def prepare_alias(
    host: str, models: dict[str, str], source: str, target: str, expected: str
) -> None:
    """
    원본 digest가 일치할 때만 Ollama copy API로 기존 가중치를 재사용하는 고정 이름을 만든다.

    :param host: 호스트 Ollama 주소.
    :param models: 현재 모델 이름별 digest.
    :param source: 원본 모델 이름.
    :param target: 프로젝트 고정 이름.
    :param expected: 원본이 가져야 하는 digest.
    :return: 없음.
    :raises RuntimeError: 원본/기존 대상 digest가 다르거나 복사에 실패한 경우.
    """

    if models.get(source) != expected:
        raise RuntimeError(
            "LOCAL_SOURCE_MODEL_DIGEST_MISMATCH; provision explicitly before retrying"
        )

    if target in models:
        if models[target] != expected:
            raise RuntimeError("EXISTING_LOCAL_MODEL_ALIAS_PRESERVED")

        return

    request = Request(
        f"http://{host}:11434/api/copy",
        data=json.dumps({"source": source, "destination": target}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError("LOCAL_MODEL_COPY_FAILED")


def main() -> None:
    """
    고정 모델마다 원본 digest가 일치할 때만 기존 가중치를 재사용하는 이름을 준비한다.

    필수 모델(qwen3:8b)이 없으면 실패한다. 선택 모델(qwen3:14b)은 원본이 없으면 건너뛴다.

    :return: 없음.
    :raises RuntimeError: 필수 원본이 없거나 원본/기존 대상의 digest가 예상과 다른 경우.
    """

    host = os.environ.get("LOCAL_MODEL_HOST", "host.docker.internal")

    if host not in ("host.docker.internal", "127.0.0.1"):
        raise RuntimeError("LOCAL_MODEL_TARGET_REFUSED")

    with urlopen(f"http://{host}:11434/api/tags", timeout=10) as response:
        payload = json.load(response)

    models = {model["name"]: model["digest"] for model in payload["models"]}

    prepared_targets: list[tuple[str, str]] = []

    for source, target, expected, required in MODELS:
        if not required and source not in models:
            print(f"Skipped {source}; not present locally.")
            continue

        prepare_alias(host, models, source, target, expected)
        prepared_targets.append((target, expected))

    with urlopen(f"http://{host}:11434/api/tags", timeout=10) as response:
        prepared = {model["name"]: model["digest"] for model in json.load(response)["models"]}

    for target, expected in prepared_targets:
        if prepared.get(target) != expected:
            raise RuntimeError("PREPARED_LOCAL_MODEL_DIGEST_MISMATCH")

        print(f"Prepared {target}; existing weights reused, no download.")


if __name__ == "__main__":
    main()
