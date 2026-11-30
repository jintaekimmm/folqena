"""
명시적으로 실행할 때만 Garage 단일 노드 layout·bucket·S3 키 권한을 준비한다.

기존 layout·키·bucket은 보존하고 다른 노드나 변경 대기 layout이 있으면 거부한다.
"""

import json
import os
import re
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def request_api(operation: str, body: dict[str, object] | None = None, query: str = "") -> object:
    """
    env로 지정한 내부 관리 API에 인증된 JSON 요청을 전송한다.

    응답에는 키가 포함될 수 있으므로 본문은 출력하지 않는다.

    :param operation: Garage v2 관리 API 작업 이름.
    :param body: POST 요청 본문. None이면 GET 요청을 보낸다.
    :param query: 인코딩된 조회 문자열.
    :return: JSON으로 해석한 응답 객체.
    """

    host = os.environ["GARAGE_HOST"]
    port = int(os.environ["GARAGE_ADMIN_PORT"])
    request = Request(
        f"http://{host}:{port}/v2/{operation}{query}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["GARAGE_ADMIN_TOKEN"],
            "Content-Type": "application/json",
        },
    )

    with urlopen(request, timeout=30) as response:
        result: object = json.load(response)

    return result


def main() -> None:
    """
    비어 있는 단일 노드만 배치하고 기존 키를 교체하지 않은 채 지정 bucket에 읽기·쓰기를 부여한다.

    기존 키의 비밀 값이 env와 다르면 실패한다.
    bucket 소유권과 새 bucket 생성 권한은 부여하지 않는다.

    :return: 없음.
    :raises RuntimeError: 기존 layout·키가 요청과 다르거나 API 응답 형식이 맞지 않는 경우.
    """

    bucket_name = os.environ["S3_BUCKET"]
    access_key = os.environ["S3_ACCESS_KEY_ID"]
    secret_key = os.environ["S3_SECRET_ACCESS_KEY"]
    capacity = int(os.environ["GARAGE_CAPACITY_BYTES"])

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket_name):
        raise RuntimeError("INVALID_GARAGE_BUCKET")

    if not re.fullmatch(r"GK[0-9a-f]{24}", access_key) or not re.fullmatch(
        r"[0-9a-f]{64}", secret_key
    ):
        raise RuntimeError("INVALID_GARAGE_S3_KEY")

    if capacity < 1_000_000:
        raise RuntimeError("INVALID_GARAGE_CAPACITY")

    for attempt in range(30):
        try:
            status = request_api("GetClusterStatus")
            break
        except URLError:
            if attempt == 29:
                raise

            time.sleep(1)

    layout = request_api("GetClusterLayout")
    assert isinstance(status, dict) and isinstance(layout, dict)
    nodes = status["nodes"]

    if len(nodes) != 1 or not nodes[0]["isUp"] or layout["stagedRoleChanges"]:
        raise RuntimeError("GARAGE_LAYOUT_REQUIRES_MANUAL_REVIEW")

    node_id = nodes[0]["id"]

    if layout["version"] == 0 and not layout["roles"]:
        request_api(
            "UpdateClusterLayout",
            {"roles": [{"id": node_id, "zone": "single-server", "capacity": capacity, "tags": []}]},
        )
        request_api("ApplyClusterLayout", {"version": 1})
    elif (
        len(layout["roles"]) != 1
        or layout["roles"][0]["id"] != node_id
        or layout["roles"][0]["capacity"] != capacity
    ):
        raise RuntimeError("GARAGE_EXISTING_LAYOUT_PRESERVED")

    keys = request_api("ListKeys")
    assert isinstance(keys, list)
    existing = [key for key in keys if key["id"] == access_key]

    if existing:
        key_info = request_api(
            "GetKeyInfo", query="?" + urlencode({"id": access_key, "showSecretKey": "true"})
        )
        assert isinstance(key_info, dict)

        if key_info["secretAccessKey"] != secret_key or key_info["expired"]:
            raise RuntimeError("GARAGE_EXISTING_KEY_PRESERVED")
    else:
        request_api(
            "ImportKey",
            {"accessKeyId": access_key, "secretAccessKey": secret_key, "name": "folqena-storage"},
        )

    buckets = request_api("ListBuckets")
    assert isinstance(buckets, list)
    matches = [bucket for bucket in buckets if bucket_name in bucket["globalAliases"]]

    if matches:
        bucket_id = matches[0]["id"]
    else:
        bucket = request_api("CreateBucket", {"globalAlias": bucket_name})
        assert isinstance(bucket, dict)
        bucket_id = bucket["id"]

    request_api(
        "AllowBucketKey",
        {
            "bucketId": bucket_id,
            "accessKeyId": access_key,
            "permissions": {"read": True, "write": True, "owner": False},
        },
    )
    print("Garage layout, bucket and scoped S3 permissions prepared; existing data preserved.")


if __name__ == "__main__":
    main()
