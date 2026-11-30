"""
LOCAL 또는 격리된 통합 검사에서 사용할 OpenSearch CA·서버·관리자·클라이언트 인증서를 만든다.

기존 인증서가 있으면 교체하지 않는다. 운영 인증서는 이 도구로 생성하지 않는다.
"""

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def run_openssl(arguments: list[str]) -> None:
    """
    OpenSSL 명령을 실행하고 키 생성 과정의 출력은 화면에 표시하지 않는다.

    :param arguments: openssl 뒤에 전달할 인자 목록.
    :return: 없음.
    :raises subprocess.CalledProcessError: 인증서 생성 명령이 실패한 경우.
    """

    subprocess.run(["openssl", *arguments], check=True, capture_output=True)


def create_certificates(directory: Path, hostname: str) -> None:
    """
    호스트명 검증용 서버 인증서와 역할별 클라이언트 인증서를 새 디렉터리에 생성한다.

    로컬 Docker 비특권 사용자가 키를 읽도록 파일을 0644로 만든다.
    호스트 접근은 상위 디렉터리 0700으로 제한한다. 운영 키는 소유자와 권한을 별도로 지정해야 한다.

    :param directory: 인증서를 생성할 LOCAL 또는 테스트 전용 디렉터리.
    :param hostname: 서버 인증서 SAN에 포함할 Docker DNS 이름.
    :return: 없음.
    :raises ValueError: 호스트명 형식이 맞지 않거나 기존 인증서 일부가 누락된 경우.
    """

    if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", hostname):
        raise ValueError("INVALID_SEARCH_HOSTNAME")

    expected = [
        directory / "node/node-key.pem",
        directory / "node/node.pem",
        directory / "admin/admin-key.pem",
        directory / "admin/admin.pem",
        directory / "client/client-key.pem",
        directory / "client/client.pem",
    ]

    if directory.exists():
        if all(path.is_file() for path in expected):
            print("Existing OpenSearch certificates preserved.")
            return

        raise ValueError("PARTIAL_CERTIFICATE_DIRECTORY; inspect existing files before retrying")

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
            "365",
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
                "30",
                "-sha256",
                "-extfile",
                str(extensions),
                "-out",
                str(target / f"{kind}.pem"),
            ]
        )
        key.chmod(0o644)
        shutil.copyfile(ca, target / "ca.pem")

    print("Created 30-day LOCAL/test OpenSearch certificates. No services started.")


def create_test_proxy_certificate() -> None:
    """
    격리된 proxy-test 서버의 HTTPS 검사에 사용할 인증서를 만들고 기존 파일은 보존한다.

    :return: 없음.
    :raises ValueError: 키와 인증서 중 일부만 존재하는 경우.
    """

    directory = ROOT / ".runtime/integration"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    certificate = directory / "tls.crt"
    key = directory / "tls.key"
    trusted_ca = directory / "tls-ca.crt"

    if all(path.is_file() for path in (certificate, key, trusted_ca)):
        return

    if any(path.exists() for path in (certificate, key, trusted_ca)):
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
            str(directory / "opensearch/ca.pem"),
            "-CAkey",
            str(directory / "opensearch/ca-key.pem"),
            "-CAcreateserial",
            "-days",
            "30",
            "-sha256",
            "-extfile",
            str(extensions),
            "-out",
            str(certificate),
        ]
    )
    shutil.copyfile(directory / "opensearch/ca.pem", trusted_ca)
    key.chmod(0o644)


def main() -> None:
    """
    LOCAL 또는 TEST 경로에만 인증서를 준비하고 LOCAL의 누락된 검색 설정만 추가한다.

    :return: 없음.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=["LOCAL", "TEST"])
    arguments = parser.parse_args()

    if arguments.environment == "TEST":
        create_certificates(ROOT / ".runtime/integration/opensearch", "opensearch-test")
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
    create_certificates(ROOT / ".runtime/local/opensearch", hostname)
    missing = {name: value for name, value in defaults.items() if name not in values}

    if missing:
        with env_file.open("a", encoding="utf-8") as output:
            output.write("\n# OpenSearch TLS 인증서와 Docker 접속 주소\n")
            for name, value in missing.items():
                output.write(f"{name}={value}\n")


if __name__ == "__main__":
    main()
