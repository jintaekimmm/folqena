"""
페이지 사전/파일 생성 순서와 무관하게 복원 본문·참조·줄·읽기·JSON 순서가 같은지 검사한다.
"""

import json
from itertools import permutations
from pathlib import Path

import pytest

# 복원 경로가 표선 검출(cv2)을 쓴다. 전체 검사는 structure-checks 이미지에서 실행한다.
pytest.importorskip("cv2", reason="structure-checks image required")

from docling_core.types.doc.base import CoordOrigin, Size
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.page import BoundingRectangle, TextCell

from domain.common.reading import ReadingResult
from domain.common.recognition import RecognitionResult
from tests.fixtures.pdf import make_pdf
from worker.structure_result import build_structure_payload, restore_unassigned_cells


def observation(text: str, index: int, top: float) -> TextCell:
    """
    원래 인덱스와 세로 위치가 다른 합성 내장 관찰을 생성한다.

    :param text: 검사에만 사용하는 공개 문구.
    :param index: 정렬에 사용하면 안 되는 원래 관찰 인덱스.
    :param top: 기존 입력의 실제 세로 위치.
    :return: 좌상단 원점의 합성 관찰. 실제 모델 추론 결과가 아니다.
    """

    return TextCell(
        index=index,
        text=text,
        orig=text,
        confidence=1.0,
        from_ocr=False,
        rect=BoundingRectangle(
            r_x0=50,
            r_y0=top,
            r_x1=200,
            r_y1=top,
            r_x2=200,
            r_y2=top + 10,
            r_x3=50,
            r_y3=top + 10,
            coord_origin=CoordOrigin.TOPLEFT,
        ),
    )


def document_and_pages() -> tuple[DoclingDocument, dict[int, list[TextCell]]]:
    """
    숫자/문자열 정렬 차이와 페이지 내 관찰 순서·중복/빈 관찰을 검사할 문서를 생성한다.

    :return: 열 페이지의 빈 구조 문서와 1/2/10페이지 원래 관찰.
    """

    document = DoclingDocument(name="public restoration ordering")
    for page in range(1, 11):
        document.add_page(page_no=page, size=Size(width=612, height=792))

    pages = {}
    for page in (1, 2, 10):
        pages[page] = [
            observation(f"PAGE {page} Z FIRST", 9, 100),
            observation(f"PAGE {page} A SECOND", 1, 60),
            observation("DUPLICATE AREA", 0, 100),
            observation(" ", 2, 150),
        ]

    return document, pages


@pytest.mark.parametrize("order", list(permutations((1, 2, 10))))
def test_mapping_order_does_not_change_restored_document(order: tuple[int, ...]) -> None:
    """
    모든 페이지 삽입 순서에서도 정수 페이지·원래 관찰 순서와 문서 참조가 같다.

    :param order: 원래 페이지 사전의 삽입 순서.
    :return: 없음.
    """

    expected_document, expected_pages = document_and_pages()
    expected = restore_unassigned_cells(expected_document, expected_pages).items
    document, pages = document_and_pages()
    original_pages = {page: [cell.model_dump() for cell in cells] for page, cells in pages.items()}
    ordered = {page: pages[page] for page in order}
    restored = restore_unassigned_cells(document, ordered).items

    assert document == expected_document
    assert restored == expected
    assert [item.prov[0].page_no for item in restored] == [1, 1, 2, 2, 10, 10]
    assert [item.text for item in restored] == [
        f"PAGE {page} {suffix}" for page in (1, 2, 10) for suffix in ("Z FIRST", "A SECOND")
    ]
    assert [item.self_ref for item in restored] == [f"#/texts/{index}" for index in range(6)]
    assert restore_unassigned_cells(document, ordered).items == []
    assert original_pages == {
        page: [cell.model_dump() for cell in cells] for page, cells in pages.items()
    }


def test_evidence_file_order_preserves_full_payload(tmp_path: Path) -> None:
    """
    파일 생성 순서를 달리해도 본문/참조·인식·읽기·원래 관찰 JSON 직렬화가 모두 같다.

    원래 관찰은 합성이며 OCR 모델 호출 없이 결과 조립 경계만 검사한다.

    :param tmp_path: Docker 안의 격리 임시 경로.
    :return: 없음.
    """

    payloads = []
    for index, order in enumerate(permutations((1, 2, 10))):
        document, pages = document_and_pages()
        evidence = tmp_path / str(index)
        evidence.mkdir()
        (evidence / "headers.json").write_text("[]")
        for page in order:
            (evidence / f"page-{page}.json").write_text(
                json.dumps([cell.model_dump(mode="json") for cell in pages[page]])
            )

        payload = build_structure_payload(document, make_pdf(pages=10), evidence)
        recognition = RecognitionResult.model_validate(payload["recognition"])
        recognition.validate_document(document)
        ReadingResult.model_validate(payload["reading"]).validate_document(document, recognition)
        payloads.append(json.dumps(payload, ensure_ascii=False))
        structure = payload["structure"]
        assert isinstance(structure, dict)
        assert structure["restored_refs"] == [f"#/texts/{i}" for i in range(6)]
        assert list(structure["raw_ocr_pages"]) == ["1", "2", "10"]

    assert len(set(payloads)) == 1


def test_table_runtime_uses_latest_snapshot(tmp_path: Path) -> None:
    """
    표 기록 파일 이름순과 처리 순서가 달라도 가장 나중(누적 픽셀 수가 가장 큰) OCR 기록을 쓴다.

    표 모델은 기록마다 OCR 누적값을 찍어 둔다. 6쪽 표보다 7쪽 표를 먼저 처리하면
    파일 이름순 마지막 기록이 가장 나중 값이 아니게 된다.

    :param tmp_path: Docker 안의 격리 임시 경로.
    :return: 없음.
    """

    document, pages = document_and_pages()
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "headers.json").write_text("[]")
    for page, cells in pages.items():
        (evidence / f"page-{page}.json").write_text(
            json.dumps([cell.model_dump(mode="json") for cell in cells])
        )

    snapshots = {"table-3-4.json": 0, "table-6-6.json": 900, "table-7-19.json": 300}
    for name, pixels in snapshots.items():
        providers = ["CPUExecutionProvider"] if pixels else []
        record = {
            "page_no": int(name.split("-")[1]),
            "runtime": {"processed_pixels": pixels, "runtime": {"providers": providers}},
            "cells": [],
        }
        (evidence / name).write_text(json.dumps(record))

    payload = build_structure_payload(document, make_pdf(pages=10), evidence)
    runtime = payload["ocr"]
    assert isinstance(runtime, dict)
    assert runtime["processed_pixels"] == 900
