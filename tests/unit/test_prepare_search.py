"""
docker/prepare-search.py가 OpenSearch 인증서를 만들고, 보존하고, 만료 전에 바꾸는 규칙을 검사한다.
임시 디렉터리에서 실제 openssl로 만들며 .runtime과 env 파일은 건드리지 않는다.
"""

import runpy
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DAY_SECONDS = 24 * 60 * 60

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl이 없는 이미지")


def load_tool(cert_days: int = 365) -> dict[str, Any]:
    """
    도구 스크립트를 모듈처럼 읽고 새 인증서의 유효 기간을 정한다(main은 실행하지 않는다).

    :param cert_days: 이 도구로 만들 서버·클라이언트 인증서의 유효 기간(일).
    :return: 스크립트의 전역 이름 사전.
    """

    tool = runpy.run_path(str(ROOT / "docker/prepare-search.py"))
    # run_path의 함수는 사본이 아닌 원래 전역을 본다.
    tool["create_certificates"].__globals__["CERT_DAYS"] = cert_days

    return tool


def valid_after(certificate: Path, days: int) -> bool:
    """
    지정한 날 수가 지난 뒤에도 인증서가 유효한지 확인한다.

    :param certificate: PEM 인증서.
    :param days: 지금부터 지난 날 수.
    :return: 유효하면 True.
    """

    result = subprocess.run(
        [
            "openssl",
            "x509",
            "-in",
            str(certificate),
            "-noout",
            "-checkend",
            str(days * DAY_SECONDS),
        ],
        check=False,
        capture_output=True,
    )

    return result.returncode == 0


def test_new_certificates_last_one_year_and_are_kept(tmp_path: Path) -> None:
    """
    새 인증서는 1년 동안 유효하고 CA로 검증되며, 다시 실행해도 그대로인지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    tool = load_tool()
    directory = tmp_path / "local/opensearch"
    marker = tmp_path / "local/.reissued"
    tool["prepare_certificates"](directory, "folqena-local-search", marker=marker)

    for kind in ("node", "admin", "client"):
        certificate = directory / kind / f"{kind}.pem"
        assert valid_after(certificate, 364)
        assert not valid_after(certificate, 366)
        subprocess.run(
            [
                "openssl",
                "verify",
                "-x509_strict",
                "-CAfile",
                str(directory / kind / "ca.pem"),
                str(certificate),
            ],
            check=True,
            capture_output=True,
        )

    before = (directory / "node/node.pem").read_bytes()
    tool["prepare_certificates"](directory, "folqena-local-search", marker=marker)

    assert (directory / "node/node.pem").read_bytes() == before
    assert not marker.exists()


def test_expiring_certificates_are_replaced_and_previous_set_is_kept(tmp_path: Path) -> None:
    """
    만료가 30일 이하로 남은 한 벌은 새것으로 바꾸고, 이전 한 벌과 표시 파일을 남기는지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    directory = tmp_path / "local/opensearch"
    marker = tmp_path / "local/.reissued"
    load_tool(cert_days=29)["prepare_certificates"](directory, "folqena-local-search")
    old = (directory / "client/client.pem").read_bytes()

    load_tool()["prepare_certificates"](directory, "folqena-local-search", marker=marker)

    assert valid_after(directory / "client/client.pem", 364)
    assert (tmp_path / "local/opensearch-previous/client/client.pem").read_bytes() == old
    assert not (tmp_path / "local/opensearch-new").exists()
    assert marker.exists()


def test_force_replaces_valid_certificates(tmp_path: Path) -> None:
    """
    force를 주면 만료가 많이 남은 인증서와 CA도 새로 만드는지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    tool = load_tool()
    directory = tmp_path / "local/opensearch"
    tool["prepare_certificates"](directory, "folqena-local-search")
    old_ca = (directory / "ca.pem").read_bytes()

    tool["prepare_certificates"](directory, "folqena-local-search", force=True)

    assert (directory / "ca.pem").read_bytes() != old_ca


def test_partial_directory_is_refused(tmp_path: Path) -> None:
    """
    파일 일부가 없는 폴더는 바꾸지 않고 오류로 멈추는지 확인한다.

    :param tmp_path: pytest 임시 디렉터리.
    :return: 없음.
    """

    tool = load_tool()
    directory = tmp_path / "local/opensearch"
    tool["prepare_certificates"](directory, "folqena-local-search")
    (directory / "admin/admin-key.pem").unlink()

    with pytest.raises(ValueError, match="PARTIAL_CERTIFICATE_DIRECTORY"):
        tool["prepare_certificates"](directory, "folqena-local-search", force=True)

    assert (directory / "node/node.pem").is_file()
