"""
LOCAL 환경의 자체 서명 HTTPS 인증서를 접속 주소(IP·도메인)에 맞춘다. `docker/setup`이 쓴다.

입력: 명령 인자로 받은 주소 목록(`FOLQENA_HOSTS`를 쉼표로 나눈 값).
동작:
- .env.local의 TLS_CERT_FILE이 기본 경로(`./.runtime/local/tls.crt`)가 아니면 사용자 인증서로 보고
  인증서를 만들거나 바꾸지 않는다(파일이 있는지는 setup이 호스트에서 확인한다).
- 기본 경로면 원하는 주소 = `localhost`, `127.0.0.1` + 인자 주소.
  인자가 없으면 지금 인증서에 든 주소를 그대로 쓴다.
  인증서가 없거나, 주소가 다르거나, 만료까지 7일 이하로 남았으면
  같은 경로에 새 자체 서명 인증서(365일)를 만든다.
  키는 nginx(UID 101)가 읽도록 0644, `.runtime`·`.runtime/local`은 0700으로 둔다.
- 인증서를 새로 만들었으면 `.runtime/local/.certificate-reissued` 표시 파일을 만든다.
  setup이 프록시를 다시 시작하고 지운다.
- ALLOWED_HOSTS가 `*` 없이 주소를 나열한 목록이면, 인자 주소 중 빠진 것을 그 목록에 더한다.
  지우지는 않으며, `*`이면 바꾸지 않는다.
출력: 인증서 상태 한 줄(`certificate: …`)과 바뀐 항목. 비밀 값은 출력하지 않는다.
종료 코드: 성공 0, .env.local 없음 1, 잘못된 주소 2.
"""

import ipaddress
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env.local"
RUNTIME_DIRECTORY = ROOT / ".runtime"
CERT_DIRECTORY = RUNTIME_DIRECTORY / "local"
CERT_FILE = CERT_DIRECTORY / "tls.crt"
KEY_FILE = CERT_DIRECTORY / "tls.key"
REISSUED_MARKER = CERT_DIRECTORY / ".certificate-reissued"
DEFAULT_CERT_SETTING = "./.runtime/local/tls.crt"
BASE_HOSTS = ("localhost", "127.0.0.1")
CERT_DAYS = 365
RENEW_BEFORE = timedelta(days=7)
HOSTNAME_PATTERN = re.compile(
    r"^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$"
)


def is_ip(host: str) -> bool:
    """
    주소가 IPv4·IPv6 주소인지 확인한다.

    :param host: 주소.
    :return: IP 주소면 True.
    """

    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False

    return True


def validate_hosts(hosts: list[str]) -> list[str]:
    """
    주소 목록을 검증하고 순서를 유지한 채 중복을 없앤다.

    :param hosts: 주소 목록.
    :return: 검증한 주소 목록.
    :raises ValueError: IP도 호스트 이름도 아니거나 와일드카드가 있는 경우(INVALID_HOST).
    """

    valid: list[str] = []
    for host in hosts:
        if not (is_ip(host) or HOSTNAME_PATTERN.match(host)):
            raise ValueError("INVALID_HOST")

        if host not in valid:
            valid.append(host)

    return valid


def read_allowed_hosts(lines: list[str]) -> list[str]:
    """
    .env.local 줄에서 마지막 ALLOWED_HOSTS 값을 읽는다.

    :param lines: env 파일 줄.
    :return: 주소 목록(없거나 읽을 수 없으면 빈 목록).
    """

    value = ""
    for line in lines:
        if line.startswith("ALLOWED_HOSTS="):
            value = line.split("=", 1)[1].strip().strip("'")

    try:
        hosts = json.loads(value) if value else []
    except json.JSONDecodeError:
        return []

    return [host for host in hosts if isinstance(host, str)]


def write_allowed_hosts(lines: list[str], hosts: list[str]) -> list[str]:
    """
    마지막 ALLOWED_HOSTS 줄을 새 값으로 바꾸고, 없으면 끝에 더한다.

    :param lines: env 파일 줄.
    :param hosts: 새 주소 목록.
    :return: 바꾼 줄 목록.
    """

    new_line = "ALLOWED_HOSTS=" + json.dumps(hosts, separators=(",", ":"))
    positions = [index for index, line in enumerate(lines) if line.startswith("ALLOWED_HOSTS=")]
    updated = list(lines)

    if positions:
        updated[positions[-1]] = new_line
    else:
        updated.append(new_line)

    return updated


def read_env_value(lines: list[str], name: str) -> str:
    """
    env 파일 줄에서 이름이 같은 마지막 줄의 값을 읽는다(앞뒤 따옴표는 뗀다).

    :param lines: env 파일 줄.
    :param name: 변수 이름.
    :return: 값. 없으면 빈 문자열.
    """

    value = ""
    for line in lines:
        if line.startswith(f"{name}="):
            value = line.split("=", 1)[1].strip().strip("'\"")

    return value


def add_missing_hosts(current: list[str], hosts: list[str]) -> list[str]:
    """
    주소를 나열한 허용 호스트 목록에 빠진 주소를 뒤에 더한다. `*`가 있으면 그대로 돌려준다.

    :param current: 지금 ALLOWED_HOSTS 목록.
    :param hosts: 접속에 쓸 주소.
    :return: 더한 뒤의 목록(바꿀 필요가 없으면 current와 같은 내용).
    """

    if "*" in current:
        return current

    return current + [host for host in hosts if host not in current]


def certificate_state() -> tuple[set[str], datetime] | None:
    """
    현재 인증서의 SAN 주소와 만료 시각을 읽는다.

    :return: (SAN 주소 집합, 만료 시각), 파일이 없거나 읽을 수 없으면 None.
    """

    if not CERT_FILE.is_file():
        return None

    result = subprocess.run(
        ["openssl", "x509", "-in", str(CERT_FILE), "-noout", "-enddate", "-ext", "subjectAltName"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None

    names: set[str] = set()
    expires: datetime | None = None

    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("notAfter="):
            expires = datetime.strptime(line.split("=", 1)[1], "%b %d %H:%M:%S %Y %Z").replace(
                tzinfo=UTC
            )

        for entry in line.split(","):
            entry = entry.strip()
            if entry.startswith(("DNS:", "IP Address:")):
                names.add(entry.split(":", 1)[1].strip())

    if expires is None:
        return None

    return names, expires


def issue_certificate(hosts: list[str]) -> None:
    """
    주소 목록을 SAN에 넣은 자체 서명 인증서와 키를 같은 경로에 새로 만든다.

    :param hosts: 인증서에 넣을 주소.
    :return: 없음.
    :raises subprocess.CalledProcessError: openssl이 실패한 경우.
    """

    san = ",".join(f"IP:{host}" if is_ip(host) else f"DNS:{host}" for host in hosts)
    # 비밀 값과 키가 있는 폴더라 소유자만 들어갈 수 있게 한다.
    # 컨테이너는 bind mount로 파일을 읽으므로 상위 폴더 권한의 영향을 받지 않는다.
    CERT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    RUNTIME_DIRECTORY.chmod(0o700)
    CERT_DIRECTORY.chmod(0o700)
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-sha256",
            "-nodes",
            "-keyout",
            str(KEY_FILE),
            "-out",
            str(CERT_FILE),
            "-days",
            str(CERT_DAYS),
            "-subj",
            f"/CN={hosts[-1] if len(hosts) > len(BASE_HOSTS) else 'localhost'}",
            "-addext",
            f"subjectAltName={san}",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    KEY_FILE.chmod(0o644)
    REISSUED_MARKER.write_text("reissued\n", encoding="utf-8")


def main() -> int:
    """
    주소를 검증하고 자체 서명 인증서(사용자 인증서면 확인만)와 나열형 허용 호스트를 맞춘다.

    :return: 종료 코드(성공 0, .env.local 없음 1, 잘못된 주소 2).
    """

    if not ENV_FILE.is_file():
        print("LOCAL_ENV_FILE_MISSING: run docker/create-env LOCAL first", file=sys.stderr)
        return 1

    requested = [
        host.strip() for argument in sys.argv[1:] for host in argument.split(",") if host.strip()
    ]
    try:
        extra = validate_hosts(requested)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    allowed = read_allowed_hosts(lines)
    widened = add_missing_hosts(allowed, extra)
    if widened != allowed:
        ENV_FILE.write_text("\n".join(write_allowed_hosts(lines, widened)) + "\n", encoding="utf-8")
        print("allowed hosts: " + ", ".join(widened))

    cert_setting = read_env_value(lines, "TLS_CERT_FILE")
    # 사용자 인증서는 저장소 밖에 있을 수 있어 이 도구 컨테이너에서는 안 보인다.
    # 파일이 있는지는 setup이 호스트에서 확인한다.
    if cert_setting and cert_setting != DEFAULT_CERT_SETTING:
        print(f"certificate: your own ({cert_setting}); setup does not change it")
        if extra:
            print("FOLQENA_HOSTS only changes the self-signed certificate; it was not used")
        return 0

    state = certificate_state()
    if not extra and state is not None:
        extra = sorted(state[0] - set(BASE_HOSTS))

    desired = list(BASE_HOSTS) + [host for host in extra if host not in BASE_HOSTS]
    now = datetime.now(UTC)
    needs_new = state is None or state[0] != set(desired) or state[1] - now <= RENEW_BEFORE

    if needs_new:
        issue_certificate(desired)
        print(f"certificate: self-signed, issued for {', '.join(desired)} ({CERT_DAYS} days)")
    else:
        print(f"certificate: self-signed for {', '.join(desired)}, expires {state[1]:%Y-%m-%d}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
