"""
docker/set-local-hosts.py의 접속 주소 검증, .env.local 값 읽기와 ALLOWED_HOSTS 갱신 규칙을 검사한다.
실제 env 파일·인증서는 건드리지 않는다.
"""

import runpy
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_tool() -> dict[str, Any]:
    """
    도구 스크립트를 모듈처럼 읽는다(main은 실행하지 않는다).

    :return: 스크립트의 전역 이름 사전.
    """

    return runpy.run_path(str(ROOT / "docker/set-local-hosts.py"))


def test_hosts_accept_ip_and_names_and_reject_wildcards() -> None:
    """
    IPv4·IPv6·호스트 이름은 받고 중복은 없애며, 와일드카드·공백·밑줄 이름은 거부하는지 확인한다.

    :return: 없음.
    """

    tool = load_tool()

    assert tool["validate_hosts"](["192.168.0.20", "folqena.internal", "::1", "192.168.0.20"]) == [
        "192.168.0.20",
        "folqena.internal",
        "::1",
    ]

    for bad in ("*.internal", "bad host", "under_score.example", ""):
        with pytest.raises(ValueError, match="INVALID_HOST"):
            tool["validate_hosts"]([bad])


def test_allowed_hosts_line_is_read_and_replaced() -> None:
    """
    마지막 ALLOWED_HOSTS 줄을 JSON으로 읽고 그 줄만 바꾸며, 없으면 끝에 더하는지 확인한다.

    :return: 없음.
    """

    tool = load_tool()
    lines = [
        "A=1",
        'ALLOWED_HOSTS=["localhost"]',
        "DB_PASSWORD=keep",
        'ALLOWED_HOSTS=["localhost","127.0.0.1"]',
    ]

    assert tool["read_allowed_hosts"](lines) == ["localhost", "127.0.0.1"]
    updated = tool["write_allowed_hosts"](lines, ["localhost", "127.0.0.1", "192.168.0.20"])
    assert updated[1] == 'ALLOWED_HOSTS=["localhost"]'
    assert updated[2] == "DB_PASSWORD=keep"
    assert updated[3] == 'ALLOWED_HOSTS=["localhost","127.0.0.1","192.168.0.20"]'
    assert tool["write_allowed_hosts"](["A=1"], ["localhost"])[-1] == 'ALLOWED_HOSTS=["localhost"]'


def test_listed_allowed_hosts_gain_new_addresses_but_wildcard_stays() -> None:
    """
    주소를 나열한 허용 호스트에는 빠진 주소만 뒤에 더하고, `*`이면 그대로 두는지 확인한다.

    :return: 없음.
    """

    tool = load_tool()

    assert tool["add_missing_hosts"](["localhost", "10.0.0.5"], ["10.0.0.5", "kb.example"]) == [
        "localhost",
        "10.0.0.5",
        "kb.example",
    ]
    assert tool["add_missing_hosts"](["*"], ["kb.example"]) == ["*"]


def test_env_value_reads_last_line_without_quotes() -> None:
    """
    같은 이름이 여러 번 있으면 마지막 값을 쓰고, 따옴표를 떼고, 없으면 빈 문자열인지 확인한다.

    :return: 없음.
    """

    tool = load_tool()
    lines = ["TLS_CERT_FILE=./old.crt", 'TLS_CERT_FILE="/etc/ssl/kb/fullchain.pem"', "A=1"]

    assert tool["read_env_value"](lines, "TLS_CERT_FILE") == "/etc/ssl/kb/fullchain.pem"
    assert tool["read_env_value"](lines, "TLS_KEY_FILE") == ""
