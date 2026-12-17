"""
DOC·PPT·XLS 변환을 검사한다: 본문·표·출처 유지, 외부 주소 차단, 열 수 없는 파일, 변환기 없음.

검사 이미지의 실제 LibreOffice를 실행한다. 네트워크는 이 프로세스가 연 127.0.0.1 서버만 쓴다.
"""

import hashlib
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from docx import Document as WordDocument

from tests.fixtures.legacy_office import make_legacy_office
from tests.fixtures.office import make_pptx, make_xlsx
from worker import legacy_office
from worker.documents import ParsedResultGate
from worker.legacy_office import convert_legacy_office, write_profile
from worker.parse_document import parse


def parse_legacy(directory: Path, suffix: str, content: bytes) -> dict[str, Any]:
    """
    구형 Office 파일을 운영 파서 함수로 변환하고, 게시 전 검증까지 통과한 결과를 읽는다.

    :param directory: 임시 디렉터리.
    :param suffix: 확장자.
    :param content: 같은 종류의 새 형식 파일.
    :return: 결과 JSON.
    """

    legacy = make_legacy_office(suffix, content)
    source = directory / f"original{suffix}"
    source.write_bytes(legacy)
    output = directory / "result.json"
    parse(source, output)
    ParsedResultGate.model_validate_json(output.read_bytes())
    payload = json.loads(output.read_bytes())
    assert isinstance(payload, dict)
    # 원본 기록은 변환한 파일이 아니라 올린 파일을 가리킨다.
    assert payload["checksum"] == hashlib.sha256(legacy).hexdigest()
    assert payload["parser"]["converter"].startswith("libreoffice ")

    return payload


def make_word_document() -> bytes:
    """
    제목·문단과 2열 표가 있는 DOCX를 만든다.

    :return: DOCX bytes.
    """

    document = WordDocument()
    document.add_heading("여비 규정", level=1)
    document.add_paragraph("숙박비는 실비로 준다.")
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip(table._cells, ("구분", "금액", "숙박", "0"), strict=True):
        cell.text = text

    # Word 문서는 표로 끝나지 않는다. 마지막 문단이 없으면 LibreOffice가 DOC로 저장할 때 표를 푼다.
    document.add_paragraph("끝")
    output = BytesIO()
    document.save(output)

    return output.getvalue()


def test_doc_keeps_headings_and_tables(tmp_path: Path) -> None:
    """
    DOC의 제목·문단·표 칸이 남는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    payload = parse_legacy(tmp_path, ".doc", make_word_document())
    blocks = [(block["kind"], block["text"]) for block in payload["reading"]["blocks"]]
    cells = payload["document"]["tables"][0]["data"]["table_cells"]

    assert blocks[:2] == [("section_header", "여비 규정"), ("text", "숙박비는 실비로 준다.")]
    assert [cell["text"] for cell in cells] == ["구분", "금액", "숙박", "0"]


def test_ppt_keeps_slide_numbers(tmp_path: Path) -> None:
    """
    PPT의 글자와 표가 슬라이드 번호를 출처로 갖는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    payload = parse_legacy(tmp_path, ".ppt", make_pptx())
    pages = {block["text"]: block["page_nos"] for block in payload["reading"]["blocks"]}

    assert pages["분기 계획 / Quarterly plan"] == [1]
    assert pages["예산 요약"] == [2]
    assert payload["office"] == {"format": "pptx", "slides": 2}


def test_xls_keeps_sheets_and_zero(tmp_path: Path) -> None:
    """
    XLS의 시트 순서와 0·빈 값 구분이 남는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    payload = parse_legacy(tmp_path, ".xls", make_xlsx())
    cells = {
        (cell["start_row_offset_idx"], cell["start_col_offset_idx"]): cell["text"]
        for cell in payload["document"]["tables"][0]["data"]["table_cells"]
    }

    assert payload["office"]["sheets"][0]["name"] == "예산"
    assert cells[(2, 1)] == "0"
    assert cells.get((3, 1), "") == ""


@pytest.mark.parametrize("is_protected", [False, True])
def test_external_resources_are_not_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_protected: bool
) -> None:
    """
    문서가 가리키는 외부 주소에 접속하지 않는지 확인한다.

    외부 그림을 HTML로 가리키는 것이 가장 단순하므로, 이 검사에서만 HTML 변환을 허용한다.
    보안 설정을 뺀 실행에서는 접속이 일어나야 이 검사가 의미 있다.

    :param tmp_path: 임시 디렉터리.
    :param monkeypatch: 보안 설정을 빼는 pytest 도구.
    :param is_protected: 운영 설정으로 실행하는지 여부.
    :return: 없음.
    """

    requests: list[str] = []

    class Listener(BaseHTTPRequestHandler):
        """
        받은 요청 경로를 기록하는 서버다.
        """

        def do_GET(self) -> None:
            """
            경로를 기록하고 빈 응답을 준다.

            :return: 없음.
            """

            requests.append(self.path)
            self.send_response(200)
            self.end_headers()

        do_HEAD = do_GET
        do_OPTIONS = do_GET

    monkeypatch.setitem(legacy_office.CONVERSIONS, ".html", (".docx", "MS Word 2007 XML"))
    if not is_protected:
        monkeypatch.setattr(legacy_office, "write_profile", lambda directory: None)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Listener)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    source = tmp_path / "original.html"
    source.write_text(
        f'<html><body>본문<img src="http://127.0.0.1:{server.server_port}/a.png"></body></html>'
    )
    try:
        convert_legacy_office(source)
    finally:
        server.shutdown()
        server.server_close()

    assert bool(requests) is not is_protected


def test_failures_have_fixed_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    손상된 파일·시간 초과·변환기 없음이 각각 고정 오류 코드로 실패하는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :param monkeypatch: 제한 시간과 프로그램 경로를 바꾸는 pytest 도구.
    :return: 없음.
    """

    def source(name: str) -> Path:
        """
        새 폴더에 내용이 깨진 DOC를 쓴다.

        :param name: 폴더 이름.
        :return: 파일 경로.
        """

        directory = tmp_path / name
        directory.mkdir()
        path = directory / "original.doc"
        path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(5000))
        return path

    with pytest.raises(ValueError, match="OFFICE_CONVERSION_FAILED"):
        convert_legacy_office(source("broken"))

    monkeypatch.setattr(legacy_office, "CONVERSION_SECONDS", 0.001)
    with pytest.raises(ValueError, match="OFFICE_CONVERSION_TIMEOUT"):
        convert_legacy_office(source("slow"))

    monkeypatch.setattr(legacy_office, "OFFICE_PROGRAM", Path("/없음"))
    with pytest.raises(ValueError, match="OFFICE_CONVERTER_UNAVAILABLE"):
        convert_legacy_office(source("missing"))


def test_profile_disables_macros_and_links(tmp_path: Path) -> None:
    """
    설정 파일을 LibreOffice가 실제로 읽는지, 알려진 설정 경로만 쓰는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    write_profile(tmp_path / "profile")
    settings = (tmp_path / "profile/user/registrymodifications.xcu").read_text()
    registry = subprocess.run(
        ["grep", "-c", "DisableMacrosExecution", "/usr/lib/libreoffice/share/registry/main.xcd"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert '<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value>' in settings
    assert int(registry.stdout) > 0
