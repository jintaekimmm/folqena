"""
고정한 Mac 로컬 모델로 합성 질문을 실행하고 GPU 적재·토큰·지연만 결과 파일에 기록한다.

질문·응답·내부 reasoning·사용자 장치 식별자·키는 결과 파일에 저장하지 않는다.
"""

import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

MODEL = "folqena-local-chat:500a1f067a9f"
DIGEST = "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"
ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """
    Mac 호스트의 실제 모델 응답과 GPU 메모리를 확인하고 원문 없는 JSON 결과를 저장한다.

    :return: 없음.
    :raises RuntimeError: 허용하지 않은 호스트·digest 불일치·빈 응답·GPU 미사용인 경우.
    """

    host = os.environ.get("LOCAL_MODEL_HOST", "host.docker.internal")

    if host not in ("host.docker.internal", "127.0.0.1"):
        raise RuntimeError("LOCAL_MODEL_TARGET_REFUSED")

    with urlopen(f"http://{host}:11434/api/tags", timeout=10) as response:
        tags = json.load(response)

    if not any(model["name"] == MODEL and model["digest"] == DIGEST for model in tags["models"]):
        raise RuntimeError("LOCAL_MODEL_DIGEST_MISMATCH")

    request = Request(
        f"http://{host}:11434/api/chat",
        data=json.dumps(
            {
                "model": MODEL,
                "stream": False,
                "think": False,
                "keep_alive": "5m",
                "options": {"num_ctx": 4096, "num_predict": 96, "temperature": 0},
                "messages": [
                    {"role": "user", "content": "출처가 필요한 이유를 한 문장으로 설명하세요."}
                ],
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )

    with urlopen(request, timeout=120) as response:
        result = json.load(response)

    if not result["done"] or not result["message"].get("content", "").strip():
        raise RuntimeError("LOCAL_MODEL_RESPONSE_INCOMPLETE")

    with urlopen(f"http://{host}:11434/api/ps", timeout=10) as response:
        loaded = json.load(response)

    matching = [model for model in loaded["models"] if model["name"] == MODEL]

    if len(matching) != 1 or matching[0]["size_vram"] <= 0:
        raise RuntimeError("LOCAL_MODEL_GPU_NOT_USED")

    metrics = {
        "model": MODEL,
        "digest": DIGEST,
        "execution": "actual-mac-metal",
        "gpu_memory_bytes": matching[0]["size_vram"],
        "model_memory_bytes": matching[0]["size"],
        "prompt_tokens": result["prompt_eval_count"],
        "completion_tokens": result["eval_count"],
        "total_duration_ns": result["total_duration"],
        "eval_duration_ns": result["eval_duration"],
    }
    path = ROOT / ".runtime/local/model-verification.json"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump(metrics, output, indent=2)

    print(json.dumps(metrics))


if __name__ == "__main__":
    main()
