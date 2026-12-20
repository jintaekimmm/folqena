"""
HWP·HWPX 변환을 검사한다: 제목·자동 번호·표·각주·그림 구조, 거부하는 파일, 상한, 검색 chunk 생성.

합성 파일만 쓰고 DB·Garage·OpenSearch·네트워크에 접속하지 않는다.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from domain.common.ooxml import InvalidDocument
from tests.fixtures.hangul import (
    hwp_cell,
    hwp_paragraph,
    hwp_table,
    make_hwp,
    make_hwpx,
)
from worker.documents import ParsedResultGate
from worker.hangul_document import Numberer, NumberLevel, format_number
from worker.parse_document import parse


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


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.hwp", make_hwp()),
        ("a.hwpx", make_hwpx()),
    ],
)
def test_structure_is_read_in_order(tmp_path: Path, name: str, content: bytes) -> None:
    """
    두 형식이 같은 본문 순서와 구조로 읽히는지 확인한다.

    자동 번호를 붙이고, 각주가 문장을 나누지 않으며, 칸 하나짜리 표는 본문이 되고,
    메모는 빠져야 한다.

    :param tmp_path: 임시 디렉터리.
    :param name: 파일 이름.
    :param content: 같은 내용의 합성 파일.
    :return: 없음.
    """

    payload = parse_file(tmp_path, name, content)
    blocks = [(block["kind"], block["text"]) for block in payload["reading"]["blocks"]]

    assert [block for block in blocks if block[0] not in ("table", "picture")] == [
        ("page_header", "대외비"),
        ("section_header", "제1장 여비"),
        ("text", "가. 숙박비"),
        ("text", "나. 교통비"),
        ("text", "신청은 3일 전까지 한다."),
        ("footnote", "1) 공휴일 제외"),
        ("text", "알림 상자"),
    ]
    assert [kind for kind, _ in blocks].index("table") == 6
    assert "메모 내용" not in json.dumps(payload, ensure_ascii=False)

    table = payload["document"]["tables"][0]["data"]
    assert (table["num_rows"], table["num_cols"]) == (2, 2)
    assert [
        (cell["text"], cell.get("col_span", 1), cell.get("column_header", False))
        for cell in table["table_cells"]
    ] == [("구분", 2, True), ("숙박", 1, False), ("80000", 1, False)]

    # 그림은 자리만 남고 이미지 데이터는 결과에 저장하지 않는다.
    assert len(payload["document"]["pictures"]) == 1
    assert payload["document"]["pictures"][0].get("image") is None
    code = name.rsplit(".", 1)[1].upper()
    assert [issue["code"] for issue in payload["quality"]["issues"]] == [f"{code}_IMAGES_NOT_READ"]


def test_number_levels_restart_and_skip() -> None:
    """
    상위 번호가 오르면 하위 번호가 다시 시작하고, 건너뛴 상위 수준은 1로 세는지 확인한다.

    :return: 없음.
    """

    numberer = Numberer(
        {
            "1": [
                NumberLevel("DIGIT", "^1."),
                NumberLevel("HANGUL_SYLLABLE", "^2)"),
                NumberLevel("DIGIT", "^N"),
            ]
        }
    )
    levels = [0, 1, 1, 0, 1, 2, 2]

    assert [numberer.next("1", level) for level in levels] == [
        "1.",
        "가)",
        "나)",
        "2.",
        "가)",
        "2.가.1",
        "2.가.2",
    ]
    assert numberer.next("1", 3) == ""
    assert numberer.next("없음", 0) == ""

    skipped = Numberer({"1": [NumberLevel("DIGIT", "^1."), NumberLevel("DIGIT", "^1.^2.")]})
    assert [skipped.next("1", 1), skipped.next("1", 0)] == ["1.1.", "2."]


@pytest.mark.parametrize(
    ("style", "number", "expected"),
    [
        ("DIGIT", 12, "12"),
        ("CIRCLED_DIGIT", 3, "③"),
        ("CIRCLED_DIGIT", 21, "21"),
        ("HANGUL_SYLLABLE", 14, "하"),
        ("HANGUL_SYLLABLE", 15, "15"),
        ("ROMAN_CAPITAL", 14, "XIV"),
        ("ROMAN_SMALL", 9, "ix"),
        ("LATIN_CAPITAL", 2, "B"),
    ],
)
def test_number_styles(style: str, number: int, expected: str) -> None:
    """
    번호 모양별 글자와, 나타낼 수 없는 수를 숫자로 쓰는지 확인한다.

    :param style: 번호 모양.
    :param number: 번호.
    :param expected: 기대하는 글자.
    :return: 없음.
    """

    assert format_number(number, style) == expected


ENCRYPTED_MANIFEST = b"<manifest><file-entry><encryption-data/></file-entry></manifest>"


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("a.hwp", make_hwp(flags=3), "HWP_ENCRYPTED"),
        ("a.hwp", make_hwp(flags=5), "HWP_DISTRIBUTION_NOT_SUPPORTED"),
        ("a.hwp", make_hwp(section=b"\x42\x00\x00\x10"), "INVALID_HWP_STRUCTURE"),
        ("a.hwp", make_hwp(section=bytes(65 * 1024 * 1024)), "HWP_SIZE_LIMIT"),
        ("a.hwp", b"HWP Document File V3.00", "UNSUPPORTED_FILE_TYPE"),
        (
            "a.hwp",
            make_hwp(
                section=hwp_paragraph(
                    0,
                    "",
                    controls=hwp_table(2, 1, hwp_cell(0, 0, "a") + hwp_cell(60000, 60000, "b")),
                )
            ),
            "HWP_CELL_LIMIT",
        ),
        (
            "a.hwpx",
            make_hwpx({"META-INF/manifest.xml": ENCRYPTED_MANIFEST}),
            "HWPX_ENCRYPTED",
        ),
        ("a.hwpx", make_hwpx({"mimetype": b"application/zip"}), "UNSUPPORTED_FILE_TYPE"),
        ("a.hwpx", make_hwpx({"Contents/section0.xml": b"<a>"}), "INVALID_HWPX_STRUCTURE"),
        (
            "a.hwpx",
            make_hwpx(
                body="<hp:p><hp:run>"
                + "<hp:rect>" * 3000
                + "</hp:rect>" * 3000
                + "</hp:run></hp:p>"
            ),
            "INVALID_HWPX_STRUCTURE",
        ),
        ("a.hwpx", make_hwp(), "UNSUPPORTED_FILE_TYPE"),
    ],
)
def test_unreadable_files_are_rejected(
    tmp_path: Path, name: str, content: bytes, code: str
) -> None:
    """
    암호·배포용·손상·상한을 넘는 파일이 고정 오류 코드로 실패하는지 확인한다.

    :param tmp_path: 임시 디렉터리.
    :param name: 파일 이름.
    :param content: 읽을 수 없는 합성 파일.
    :param code: 기대하는 오류 코드.
    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match=f"^{code}$"):
        parse_file(tmp_path, name, content)
