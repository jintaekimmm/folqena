"""
LOCAL 또는 격리된 통합 검사에서 사용할 OpenSearch CA·서버·관리자·클라이언트 인증서를 만든다.

유효 기간은 1년이다. 만료까지 30일 이하로 남았거나 `--force`를 주면 CA까지 한 벌을 새로 만들어 바꾸고,
바로 전 한 벌은 `<폴더>-previous`에 남긴다. 그 밖에는 기존 인증서를 그대로 둔다.
LOCAL에서 바꿨으면 `.runtime/local/.search-certificates-reissued` 표시 파일을 만든다. 실행 중인 서비스는
다시 시작해야 새 인증서를 읽으며, docker/setup과 docker/renew-certificates가 다시 시작한 뒤 표시를 지운다.
.env.local의 인증서 폴더가 기본 경로가 아니면 사용자 인증서로 보고 바꾸지 않는다.
운영(PRODUCTION) 인증서는 이 도구로 생성하지 않는다.
"""

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
CERT_DAYS = 365
# CA는 함께 만든 인증서보다 먼저 만료되지 않도록 하루 길게 둔다.
CA_DAYS = CERT_DAYS + 1
RENEW_BEFORE_DAYS = 30
REISSUED_MARKER = ROOT / ".runtime/local/.search-certificates-reissued"


def run_openssl(arguments: list[str]) -> None:
    """
    OpenSSL 명령을 실행하고 키 생성 과정의 출력은 화면에 표시하지 않는다.

    :param arguments: openssl 뒤에 전달할 인자 목록.
    :return: 없음.
    :raises subprocess.CalledProcessError: 인증서 생성 명령이 실패한 경우.
    """

    subprocess.run(["openssl", *arguments], check=True, capture_output=True)


def needs_renewal(certificate: Path) -> bool:
    """
    인증서가 만료됐거나 만료까지 30일 이하로 남았는지 확인한다.

    :param certificate: 확인할 PEM 인증서.
    :return: 새로 만들어야 하면 True. 읽을 수 없는 인증서도 True.
    """

    result = subprocess.run(
        [
            "openssl",
            "x509",
            "-in",
            str(certificate),
            "-noout",
            "-checkend",
            str(RENEW_BEFORE_DAYS * 24 * 60 * 60),
        ],
        check=False,
        capture_output=True,
    )

    return result.returncode != 0


def prepare_certificates(
    directory: Path, hostname: str, *, force: bool = False, marker: Path | None = None
) -> None:
    """
    인증서 한 벌이 없으면 만들고, 만료가 가까우면 새로 만든 한 벌로 바꾼다.

    새 한 벌을 옆 폴더에 모두 만든 뒤 폴더 이름을 바꾸므로, 생성에 실패하면 기존 인증서가 그대로 남는다.

    :param directory: 인증서를 둘 LOCAL 또는 테스트 전용 디렉터리.
    :param hostname: 서버 인증서 SAN에 포함할 Docker DNS 이름.
    :param force: 만료일과 관계없이 새로 만들지 여부.
    :param marker: 기존 한 벌을 바꿀 때 만들 표시 파일. 없으면 만들지 않는다.
    :return: 없음.
    :raises ValueError: 호스트명 형식이 맞지 않거나 기존 인증서 일부가 누락된 경우.
    """

    if not directory.exists():
        create_certificates(directory, hostname)
        print(f"OpenSearch certificates: created ({CERT_DAYS} days)")
        return

    certificates = [directory / "ca.pem"]
    expected = [directory / "ca.pem"]

    for kind in ("node", "admin", "client"):
        certificates.append(directory / kind / f"{kind}.pem")
        expected.extend(
            [
                directory / kind / f"{kind}.pem",
                directory / kind / f"{kind}-key.pem",
                directory / kind / "ca.pem",
            ]
        )

    if not all(path.is_file() for path in expected):
        raise ValueError("PARTIAL_CERTIFICATE_DIRECTORY; inspect existing files before retrying")

    if not force and not any(needs_renewal(path) for path in certificates):
        print(f"OpenSearch certificates: valid for more than {RENEW_BEFORE_DAYS} days, kept")
        return

    replacement = directory.with_name(f"{directory.name}-new")
    previous = directory.with_name(f"{directory.name}-previous")

    # 이전 실행이 중간에 멈춰 남긴, 아직 아무도 쓰지 않은 폴더만 지운다.
    if replacement.exists():
        shutil.rmtree(replacement)

    create_certificates(replacement, hostname)

    if previous.exists():
        shutil.rmtree(previous)

    # 바꾸는 도중 멈춰도 다음 실행이 서비스를 다시 시작하도록 표시를 먼저 남긴다.
    if marker is not None:
        marker.write_text("reissued\n", encoding="utf-8")

    directory.rename(previous)
    replacement.rename(directory)
    print(f"OpenSearch certificates: renewed ({CERT_DAYS} days), previous set in {previous.name}")


def create_certificates(directory: Path, hostname: str) -> None:
    """
    호스트명 검증용 서버 인증서와 역할별 클라이언트 인증서를 새 디렉터리에 생성한다.

    로컬 Docker 비특권 사용자가 키를 읽도록 파일을 0644로 만든다.
    호스트 접근은 상위 디렉터리 0700으로 제한한다. 운영 키는 소유자와 권한을 별도로 지정해야 한다.

    :param directory: 인증서를 생성할 LOCAL 또는 테스트 전용 디렉터리.
    :param hostname: 서버 인증서 SAN에 포함할 Docker DNS 이름.
    :return: 없음.
    :raises ValueError: 호스트명 형식이 맞지 않는 경우.
    """

    if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", hostname):
        raise ValueError("INVALID_SEARCH_HOSTNAME")

    directory.mkdir(parents=True, mode=0o700)
    os.chmod(directory.parent, 0o700)
    ca = directory / "ca.pem"
    ca_key = directory / "ca-key.pem"
    run_openssl(
        [
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-sha256",
            "-nodes",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca),
            "-days",
            str(CA_DAYS),
            "-subj",
            "/CN=folqena-local-search-ca",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
        ]
    )
    ca_key.chmod(0o600)

    for kind, common_name in (
        ("node", "folqena-search-node"),
        ("admin", "folqena-search-admin"),
        ("client", "folqena-search-client"),
    ):
        target = directory / kind
        target.mkdir(mode=0o755)
        request = directory / f"{kind}.csr"
        extensions = directory / f"{kind}.ext"
        usage = "serverAuth,clientAuth" if kind == "node" else "clientAuth"
        contents = (
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always,issuer\n"
            f"extendedKeyUsage={usage}\n"
        )

        if kind == "node":
            contents += (
                f"subjectAltName=DNS:{hostname},DNS:opensearch-test,DNS:localhost,IP:127.0.0.1\n"
            )

        extensions.write_text(contents, encoding="utf-8")
        key = target / f"{kind}-key.pem"
        run_openssl(
            [
                "req",
                "-new",
                "-newkey",
                "rsa:3072",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(request),
                "-subj",
                f"/CN={common_name}",
            ]
        )
        run_openssl(
            [
                "x509",
                "-req",
                "-in",
                str(request),
                "-CA",
                str(ca),
                "-CAkey",
                str(ca_key),
                "-CAcreateserial",
                "-days",
                str(CERT_DAYS),
                "-sha256",
                "-extfile",
                str(extensions),
                "-out",
                str(target / f"{kind}.pem"),
            ]
        )
        key.chmod(0o644)
        shutil.copyfile(ca, target / "ca.pem")


def create_test_proxy_certificate() -> None:
    """
    격리된 proxy-test 서버의 HTTPS 검사에 사용할 인증서를 시험용 OpenSearch CA로 서명해 만든다.

    기존 인증서는 만료가 30일 넘게 남았고 지금의 시험용 CA로 서명된 경우에만 그대로 둔다.

    :return: 없음.
    :raises ValueError: 키와 인증서 중 일부만 존재하는 경우.
    """

    directory = ROOT / ".runtime/integration"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    certificate = directory / "tls.crt"
    key = directory / "tls.key"
    trusted_ca = directory / "tls-ca.crt"
    current_ca = directory / "opensearch/ca.pem"

    if all(path.is_file() for path in (certificate, key, trusted_ca)):
        same_ca = trusted_ca.read_bytes() == current_ca.read_bytes()

        if same_ca and not needs_renewal(certificate):
            return

    elif any(path.exists() for path in (certificate, key, trusted_ca)):
        raise ValueError("PARTIAL_TEST_PROXY_CERTIFICATE")

    request = directory / "proxy.csr"
    extensions = directory / "proxy.ext"
    extensions.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid:always,issuer\n"
        "subjectAltName=DNS:proxy-test,DNS:localhost\n",
        encoding="utf-8",
    )
    run_openssl(
        [
            "req",
            "-new",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(request),
            "-subj",
            "/CN=proxy-test",
        ]
    )
    run_openssl(
        [
            "x509",
            "-req",
            "-in",
            str(request),
            "-CA",
            str(current_ca),
            "-CAkey",
            str(directory / "opensearch/ca-key.pem"),
            "-CAcreateserial",
            "-days",
            str(CERT_DAYS),
            "-sha256",
            "-extfile",
            str(extensions),
            "-out",
            str(certificate),
        ]
    )
    shutil.copyfile(current_ca, trusted_ca)
    key.chmod(0o644)


def main() -> None:
    """
    LOCAL 또는 TEST 경로에만 인증서를 준비·갱신하고 LOCAL의 누락된 검색 설정만 추가한다.

    :return: 없음.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=["LOCAL", "TEST"])
    parser.add_argument("--force", action="store_true")
    arguments = parser.parse_args()

    if arguments.environment == "TEST":
        prepare_certificates(
            ROOT / ".runtime/integration/opensearch", "opensearch-test", force=arguments.force
        )
        create_test_proxy_certificate()
        return

    env_file = ROOT / ".env.local"
    values = dotenv_values(env_file)
    hostname = values.get("OPENSEARCH_HOST") or "folqena-local-search"
    defaults = {
        "OPENSEARCH_HOST": hostname,
        "OPENSEARCH_PORT": "9200",
        "OPENSEARCH_CERTS_DIR": "./.runtime/local/opensearch/node",
        "OPENSEARCH_ADMIN_CERTS_DIR": "./.runtime/local/opensearch/admin",
        "OPENSEARCH_CLIENT_CERTS_DIR": "./.runtime/local/opensearch/client",
    }
    directory_names = [name for name in defaults if name.endswith("_CERTS_DIR")]

    if any((values.get(name) or defaults[name]) != defaults[name] for name in directory_names):
        print("OpenSearch certificates: your own (OPENSEARCH_*CERTS_DIR in .env.local), not changed")
    else:
        prepare_certificates(
            ROOT / ".runtime/local/opensearch",
            hostname,
            force=arguments.force,
            marker=REISSUED_MARKER,
        )

    missing = {name: value for name, value in defaults.items() if name not in values}

    if missing:
        with env_file.open("a", encoding="utf-8") as output:
            output.write("\n# OpenSearch TLS 인증서와 Docker 접속 주소\n")
            for name, value in missing.items():
                output.write(f"{name}={value}\n")


if __name__ == "__main__":
    main()
