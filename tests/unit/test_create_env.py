"""
docker/create-env가 예시 파일에서 환경 파일을 만들고
비밀 값을 형식에 맞게 채우는지 검사한다.

저장소의 스크립트와 예시 파일을 임시 폴더에 복사해 실행하므로
실제 .env·.env.local은 건드리지 않는다.
"""

import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SECRET_FORMATS = {
    "DB_PASSWORD": r"[0-9a-f]{64}",
    "GARAGE_RPC_SECRET": r"[0-9a-f]{64}",
    "GARAGE_ADMIN_TOKEN": r"[0-9a-f]{64}",
    "GARAGE_METRICS_TOKEN": r"[0-9a-f]{64}",
    "S3_ACCESS_KEY_ID": r"GK[0-9a-f]{24}",
    "S3_SECRET_ACCESS_KEY": r"[0-9a-f]{64}",
    "GATEWAY_DB_PASSWORD": r"[0-9a-f]{64}",
    "GATEWAY_MASTER_KEY": r"sk-[0-9a-f]{64}",
    "GATEWAY_API_KEY": r"sk-[0-9a-f]{64}",
    "GATEWAY_SALT_KEY": r"[0-9a-f]{64}",
}


def copy_tool(destination: Path) -> Path:
    """
    스크립트와 두 예시 파일을 임시 저장소 구조로 복사한다.

    :param destination: 임시 저장소 루트.
    :return: 복사한 스크립트 경로.
    """

    (destination / "docker").mkdir()
    script = destination / "docker" / "create-env"
    shutil.copy(ROOT / "docker" / "create-env", script)
    shutil.copy(ROOT / ".env.local.example", destination / ".env.local.example")
    shutil.copy(ROOT / ".env.example", destination / ".env.example")

    return script


def read_values(path: Path) -> dict[str, str]:
    """
    env 파일의 이름=값 줄을 읽는다. 같은 이름이 두 번 나오면 실패한다.

    :param path: env 파일.
    :return: 이름별 값.
    """

    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue

        name, value = line.split("=", 1)
        assert name not in values, f"duplicate {name}"
        values[name] = value

    return values


@pytest.mark.parametrize(
    ("environment", "target"), [("LOCAL", ".env.local"), ("PRODUCTION", ".env")]
)
def test_create_env_fills_secrets_once(tmp_path: Path, environment: str, target: str) -> None:
    """
    비밀 값을 형식에 맞는 서로 다른 무작위 값으로 채우고, 파일을 0600으로 만들고,
    이미 있으면 바꾸지 않고 종료 코드 1로 끝나는지 확인한다.

    :param tmp_path: pytest가 제공하는 임시 폴더.
    :param environment: 스크립트 인자.
    :param target: 만들어질 파일 이름.
    :return: 없음.
    """

    script = copy_tool(tmp_path)

    created = subprocess.run(["sh", str(script), environment], capture_output=True, text=True)
    assert created.returncode == 0, created.stderr

    path = tmp_path / target
    values = read_values(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    for name, pattern in SECRET_FORMATS.items():
        assert re.fullmatch(pattern, values[name]), name

    secrets = [values[name] for name in SECRET_FORMATS]
    assert len(set(secrets)) == len(secrets)
    assert values["ALLOWED_HOSTS"] == '["*"]'

    before = path.read_text(encoding="utf-8")
    again = subprocess.run(["sh", str(script), environment], capture_output=True, text=True)
    assert again.returncode == 1
    assert path.read_text(encoding="utf-8") == before
    assert values["DB_PASSWORD"] not in created.stdout + created.stderr
