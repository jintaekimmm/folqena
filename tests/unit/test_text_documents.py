"""
TXT·Markdown·CSV·HTML 변환을 검사한다: 인코딩, 줄·표·제목 구조, 외부 자원 차단, 상한,
검색 chunk 생성까지.

합성 글자만 pytest 임시 디렉터리에서 쓰고 DB·Garage·OpenSearch·네트워크에 접속하지 않는다.
"""

import json
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from domain.common.ooxml import InvalidDocument
from domain.models import Document
from worker.documents import ParsedResultGate
from worker.indexing import build_index_documents
from worker.parse_document import parse
from worker.parse_text import MAX_CSV_COLUMNS, choose_delimiter, decode_text

DOCUMENT = Document(
    id=UUID("6f1c2a9e-0b7d-4e3a-8c55-2d9f1e4b7a11"),
    project_id=UUID("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"),
)
INDEXED_AT = datetime(2026, 12, 18, tzinfo=UTC)


def parse_file(directory: Path, name: str, content: bytes) -> dict[str, Any]:
    """
    파일 하나를 운영 파서 함수로 변환하고, 게시 전 검증까지 통과한 결과를 읽는다.

    :param directory: 임시 디렉터리.
    :param name: 원본 파일 이름.
    :param content: 원본 bytes.
    :return: 결과 JSON.
    """

    source = directory / name
    source.write_bytes(content)
    output = directory / "result.json"
    parse(source, output)
    ParsedResultGate.model_validate_json(output.read_bytes())
    payload = json.loads(output.read_bytes())
    assert isinstance(payload, dict)

    return payload


def block_texts(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """
    읽기 결과의 블록 종류와 글자를 순서대로 모은다.

    :param payload: 결과 JSON.
    :return: (종류, 글자) 목록.
    """

    return [(block["kind"], block["text"]) for block in payload["reading"]["blocks"]]


@pytest.mark.parametrize(
    "content",
    [
        "휴가 규정\n연차는 15일".encode(),
        "휴가 규정\n연차는 15일".encode("utf-8-sig"),
        "휴가 규정\n연차는 15일".encode("cp949"),
        "휴가 규정\n연차는 15일".encode("utf-16"),
        b"\xfe\xff" + "휴가 규정\n연차는 15일".encode("utf-16-be"),
    ],
)
def test_korean_text_is_read_in_each_supported_encoding(content: bytes) -> None:
    """
    UTF-8·CP949·UTF-16 파일이 같은 글자로 읽히는지 확인한다.

    :param content: 같은 글자를 다른 인코딩으로 쓴 bytes.
    :return: 없음.
    """

    assert decode_text(content) == "휴가 규정\n연차는 15일"


def test_unknown_encoding_and_binary_are_rejected() -> None:
    """
    읽을 수 없는 인코딩과 글자가 아닌 파일을 추측해 읽지 않고 거부하는지 확인한다.

    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="TEXT_ENCODING_NOT_SUPPORTED"):
        decode_text(b"\xff\xff\x80\x80")

    with pytest.raises(InvalidDocument, match="UNSUPPORTED_FILE_TYPE"):
        decode_text(b"abc\x00def")


def test_plain_text_keeps_each_line(tmp_path: Path) -> None:
    """
    TXT의 줄 순서를 지키고 빈 줄을 빼며 페이지 출처를 만들지 않는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    payload = parse_file(tmp_path, "memo.txt", "첫 줄\r\n\r\n  둘째 줄\r\n".encode())

    assert block_texts(payload) == [("text", "첫 줄"), ("text", "둘째 줄")]
    assert all(block["page_nos"] == [] for block in payload["reading"]["blocks"])
    assert payload["quality"]["status"] == "passed"


def test_markdown_keeps_headings_tables_and_counts_images(tmp_path: Path) -> None:
    """
    Markdown의 제목·표를 구조로 읽고, 읽지 않은 그림은 검토 사유로 남기는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    text = (
        "# 여비 규정\n\n출장비는 실비로 준다.\n\n"
        "| 항목 | 금액 |\n| --- | --- |\n| 숙박 | 80000 |\n\n"
        "![도면](http://example.invalid/a.png)\n"
    )
    payload = parse_file(tmp_path, "rule.md", text.encode())
    kinds = [kind for kind, _ in block_texts(payload)]

    assert "table" in kinds
    assert "여비 규정" in [text for kind, text in block_texts(payload) if kind != "text"]
    assert [issue["code"] for issue in payload["quality"]["issues"]] == ["MARKDOWN_IMAGES_NOT_READ"]


def test_html_ignores_scripts_and_never_opens_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    HTML의 스크립트·스타일을 본문으로 읽지 않고, 외부 주소·로컬 파일 자원을 열지 않는지 확인한다.

    charset 선언이 실제 인코딩과 달라도 확인한 인코딩으로 읽는다.

    :param tmp_path: 임시 디렉터리.
    :param monkeypatch: 네트워크 연결 시도를 실패로 바꾸는 pytest 도구.
    :return: 없음.
    """

    def refuse(*args: object, **kwargs: object) -> None:
        """
        연결 시도를 검사 실패로 바꾼다.

        :param args: 쓰지 않는 연결 인자.
        :param kwargs: 쓰지 않는 연결 인자.
        :return: 없음.
        """

        raise AssertionError("NETWORK_USED")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"secret")
    text = (
        '<html><head><meta charset="euc-kr"><style>.a{color:red}</style>'
        "<script>alert('실행')</script></head><body><h1>보안 지침</h1>"
        f'<p>비밀번호는 12자 이상</p><img src="http://example.invalid/a.png"><img src="{secret}">'
        "<table><tr><th>구분</th><th>기간</th></tr><tr><td>변경</td><td>90일</td></tr></table>"
        "</body></html>"
    )
    payload = parse_file(tmp_path, "guide.html", text.encode())
    everything = json.dumps(payload, ensure_ascii=False)

    assert "비밀번호는 12자 이상" in everything
    assert "90일" in everything
    assert "alert" not in everything
    assert "color:red" not in everything
    assert payload["quality"]["issues"][0]["code"] == "HTML_IMAGES_NOT_READ"


@pytest.mark.parametrize("delimiter", [",", "\t", ";", "|"])
def test_csv_delimiter_is_detected(delimiter: str) -> None:
    """
    값 안에 다른 구분자가 있어도 실제 구분자를 고르는지 확인한다.

    :param delimiter: 파일의 구분자.
    :return: 없음.
    """

    rows = [["이름", "메모", "금액"], ["홍길동", "가, 나; 다", "0"], ["김", "라", "10"]]
    text = "\n".join(delimiter.join(f'"{value}"' for value in row) for row in rows)

    assert choose_delimiter(text) == delimiter


def test_csv_becomes_one_table_with_header_and_is_indexed(tmp_path: Path) -> None:
    """
    CSV가 머리글 있는 표 하나가 되고, 0·빈 값·수식 모양 글자를 그대로 두며, 나뉜 chunk마다 머리글이
    반복되는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    rows = [f"항목{number},{number}" for number in range(300)]
    text = "\n".join(["이름,값", "합계,=1+1", "없음", "영,0", *rows])
    payload = parse_file(tmp_path, "list.csv", text.encode("cp949"))
    table = payload["document"]["tables"][0]["data"]
    values = {
        (cell["start_row_offset_idx"], cell["start_col_offset_idx"]): cell["text"]
        for cell in table["table_cells"]
    }

    assert (table["num_rows"], table["num_cols"]) == (304, 2)
    assert values[(1, 1)] == "=1+1"
    assert values[(2, 1)] == ""
    assert values[(3, 1)] == "0"

    indexed = build_index_documents(
        (tmp_path / "result.json").read_bytes(), DOCUMENT, "results/r.json", len, INDEXED_AT
    )
    assert len(indexed) > 1
    assert all("이름" in str(fields["text"]) for _, fields in indexed)


def test_csv_limits_and_empty_files_are_rejected(tmp_path: Path) -> None:
    """
    열 수 상한을 넘는 CSV와 값이 없는 파일을 빈 성공으로 처리하지 않는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="CSV_CELL_LIMIT"):
        parse_file(tmp_path, "wide.csv", b",".join([b"1"] * (MAX_CSV_COLUMNS + 1)))

    with pytest.raises(ValueError, match="EMPTY_DOCUMENT"):
        parse_file(tmp_path, "empty.csv", b",,\n,,\n")

    with pytest.raises(ValueError, match="EMPTY_DOCUMENT"):
        parse_file(tmp_path, "empty.txt", b"\n \n")
