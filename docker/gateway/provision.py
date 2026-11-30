"""
관리자 키와 별개의 env 호출 키를 명시적으로 등록하고 기존 키의 동시성 정책을 보존한다.

허용 모델(설정한 Gateway 모델만)과 요청 수·토큰 수 제한은 설정값으로 맞춘다(키는 다시 만들지 않는다).

키 내용·API 응답 본문은 출력하지 않는다. 모델 호출이나 schema 변경은 수행하지 않는다.
"""

import hashlib
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# 문서 근거 답변 한 번에 7천 토큰 안팎을 쓰므로 분당 토큰은 여러 답변을 허용하는 값으로 둔다.
# 동시 요청은 GPU 하나를 순서대로 쓰도록 1개로 유지한다.
RPM_LIMIT = 30
TPM_LIMIT = 131072


def request_api(path: str, body: dict[str, object] | None = None) -> object:
    """
    내부 Gateway 관리 API에 인증된 요청을 보낸다.

    :param path: 내부 서버의 고정 경로와 조회 문자열.
    :param body: POST JSON 본문. None이면 GET을 사용한다.
    :return: JSON으로 해석한 응답 객체.
    """

    host = os.environ["GATEWAY_HOST"]
    port = int(os.environ["GATEWAY_PORT"])
    request = Request(
        f"http://{host}:{port}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["GATEWAY_MASTER_KEY"],
            "Content-Type": "application/json",
        },
    )

    with urlopen(request, timeout=30) as response:
        result: object = json.load(response)

    return result


def main() -> None:
    """
    env의 호출 키를 제한 모델·요청 수·동시성 정책으로 등록하거나 기존 정책 일치를 확인한다.

    기존 키의 동시성 설정이 다르면 자동 갱신하지 않고 실패한다.
    허용 모델 목록(설정한 모델 + 웹에서 등록한 catalog-… 모델)과 요청 수·토큰 수 제한이 다르면
    키를 유지한 채 그 값만 갱신한다.

    :return: 없음.
    :raises RuntimeError: 기존 키 정책이 예상과 다른 경우.
    """

    key = os.environ["GATEWAY_API_KEY"]
    if key == os.environ["GATEWAY_MASTER_KEY"] or not key.startswith("sk-") or len(key) < 32:
        raise RuntimeError("GATEWAY_CALLING_KEY_MUST_BE_DISTINCT")

    # custom-chat은 관리자가 웹에서 등록하는 사용자 지정 답변 모델 이름이다(없어도 허용해 둔다).
    models = ["local-chat", "custom-chat"]
    if os.environ.get("GATEWAY_UPSTREAM_MODEL_LARGE"):
        models.append("local-chat-large")

    if os.environ.get("GATEWAY_TEST_MODE") == "true":
        models.append("test-unavailable-chat")

    hashed = hashlib.sha256(key.encode()).hexdigest()

    try:
        existing = request_api("/key/info?key=" + hashed)
    except HTTPError as error:
        if error.code != 404:
            raise

        request_api(
            "/key/generate",
            {
                "key": key,
                "key_alias": "folqena-local-service",
                "key_type": "llm_api",
                "models": models,
                "max_parallel_requests": 1,
                "rpm_limit": RPM_LIMIT,
                "tpm_limit": TPM_LIMIT,
                "metadata": {"store_prompts_in_spend_logs": False},
            },
        )
    else:
        assert isinstance(existing, dict)
        info = existing["info"]

        if info["max_parallel_requests"] != 1:
            raise RuntimeError("EXISTING_GATEWAY_KEY_POLICY_PRESERVED")

        # 시스템 관리자가 웹에서 등록한 카탈로그 모델(catalog-…) 허용은 그대로 둔다.
        catalog = [name for name in info["models"] if name.startswith("catalog-")]
        desired = models + catalog
        changes: dict[str, object] = {}
        if sorted(info["models"]) != sorted(desired):
            changes["models"] = desired

        if info.get("rpm_limit") != RPM_LIMIT or info.get("tpm_limit") != TPM_LIMIT:
            changes.update({"rpm_limit": RPM_LIMIT, "tpm_limit": TPM_LIMIT})

        if changes:
            request_api("/key/update", {"key": hashed, **changes})
            print("Gateway calling key policy updated: " + ", ".join(sorted(changes)))

    print("Gateway scoped calling key prepared; existing key preserved.")


if __name__ == "__main__":
    main()
