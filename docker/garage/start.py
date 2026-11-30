"""
env의 개별 주소·포트·region으로 TOML을 만들고 Garage 서버를 실행한다.

비밀은 Garage가 지원하는 환경 변수로만 전달하며 설정 파일이나 로그에 쓰지 않는다.
"""

import json
import os
from pathlib import Path


def main() -> None:
    """
    단일 노드 설정을 임시 디렉터리에 작성하고 서버 프로세스로 교체한다.

    :return: 없음. 성공하면 Garage 프로세스로 교체한다.
    :raises ValueError: 포트가 범위를 벗어나거나 RPC 키 형식이 잘못된 경우.
    """

    rpc_secret = os.environ["GARAGE_RPC_SECRET"]

    if len(rpc_secret) != 64 or any(c not in "0123456789abcdef" for c in rpc_secret):
        raise ValueError("INVALID_GARAGE_RPC_SECRET")

    ports = {}

    for name in ("GARAGE_S3_PORT", "GARAGE_RPC_PORT", "GARAGE_ADMIN_PORT"):
        value = int(os.environ[name])

        if not 1 <= value <= 65535:
            raise ValueError("INVALID_GARAGE_PORT")

        ports[name] = value

    content = f"""
metadata_dir = "/var/lib/garage/meta"
data_dir = "/var/lib/garage/data"
db_engine = "lmdb"
metadata_fsync = true
data_fsync = true
replication_factor = 1
rpc_bind_addr = "0.0.0.0:{ports["GARAGE_RPC_PORT"]}"
rpc_public_addr = {json.dumps(os.environ["GARAGE_HOST"] + ":" + str(ports["GARAGE_RPC_PORT"]))}
[s3_api]
s3_region = {json.dumps(os.environ["S3_REGION"])}
api_bind_addr = "0.0.0.0:{ports["GARAGE_S3_PORT"]}"
[admin]
api_bind_addr = "0.0.0.0:{ports["GARAGE_ADMIN_PORT"]}"
"""
    config = Path("/tmp/garage.toml")
    config.write_text(content, encoding="utf-8")
    os.execv("/usr/local/bin/garage", ["garage", "-c", str(config), "server"])


if __name__ == "__main__":
    main()
