"""
텍스트 줄의 실제 좌표·원래 관찰 참조·선택 문구와 구버전 호환 경계를 검사한다.
"""

import json

import pytest
from pydantic import ValidationError

from domain.common.recognition import RecognitionLine, RecognitionPage, RecognitionResult
from domain.common.system_settings import PDF_MAX_PAGES
from tests.fixtures.recognition import recognition_fixture
from worker.documents import ParsedResultGate
from worker.result_view import add_view_fields


def test_two_lines_empty_cell_and_unlocated_text_are_distinct() -> None:
    """
    여러 줄과 빈 셀·좌표 없는 문구를 혼동하지 않고 본문 참조를 모두 확인한다.

    :return: 없음.
    """

    document, result = recognition_fixture()
    result.validate_document(document)
    assert len(result.selected_lines) == 2
    assert len(result.unlocated) == 1
    assert result.selected_lines[0].polygon[2][1] == 60
    assert result.selected_lines[0].polygon != result.selected_lines[1].polygon


def test_page_limit_matches_the_largest_configurable_pdf() -> None:
    """
    관리자가 설정할 수 있는 최대 쪽수의 마지막 쪽까지 받고 그다음 쪽은 거부한다.

    :return: 없음.
    """

    last_page = PDF_MAX_PAGES.maximum
    _, fixture = recognition_fixture()
    line = fixture.raw_lines[0].model_dump() | {"page_no": last_page}
    pages = [
        RecognitionPage(page_no=number, width=600.0, height=800.0)
        for number in range(1, last_page + 1)
    ]
    result = RecognitionResult(
        pages=pages, raw_lines=[RecognitionLine.model_validate(line)], selected_lines=[]
    )
    assert result.raw_lines[0].page_no == last_page

    with pytest.raises(ValidationError):
        RecognitionLine.model_validate(line | {"page_no": last_page + 1})

    with pytest.raises(ValidationError):
        RecognitionPage(page_no=last_page + 1, width=600.0, height=800.0)


@pytest.mark.parametrize("fault", ["duplicate", "reference", "page", "outside"])
def test_bad_ids_references_and_coordinates_are_rejected(fault: str) -> None:
    """
    원래 관찰의 중복 ID·없는 참조·없는 페이지·페이지 밖 위치를 거부한다.

    :param fault: 합성 결과에 넣을 잘못된 계약.
    :return: 없음.
    """

    _, result = recognition_fixture()
    value = result.model_dump(mode="json")

    if fault == "duplicate":
        value["selected_lines"][0]["id"] = value["raw_lines"][0]["id"]
    elif fault == "reference":
        value["selected_lines"][0]["related_raw_ids"] = ["missing"]
    elif fault == "page":
        value["selected_lines"][0]["page_no"] = 2
    else:
        value["selected_lines"][0]["polygon"][0][0] = 601

    with pytest.raises(ValidationError):
        RecognitionResult.model_validate(value)


@pytest.mark.parametrize(
    "field,value", [("confidence", True), ("confidence", float("nan")), ("page_no", True)]
)
def test_scores_and_page_numbers_do_not_accept_bool_or_nan(field: str, value: object) -> None:
    """
    bool을 숫자로 받아들이거나 유한하지 않은 모델 점수를 숨기지 않는다.

    :param field: 잘못된 값을 넣을 필드.
    :param value: bool 또는 NaN.
    :return: 없음.
    """

    _, result = recognition_fixture()
    line = result.raw_lines[0].model_dump()
    line[field] = value

    with pytest.raises(ValidationError):
        RecognitionLine.model_validate(line)


def test_selected_text_and_native_score_cannot_be_fabricated() -> None:
    """
    실제 본문과 다른 선택 문구 및 내장 텍스트의 OCR 점수 생성을 거부한다.

    :return: 없음.
    """

    document, result = recognition_fixture()
    result.selected_lines[0].text = "WRONG"

    with pytest.raises(ValueError, match="SELECTED_TEXT"):
        result.validate_document(document)

    line = result.raw_lines[0].model_dump()
    line["source"] = "native_text"

    with pytest.raises(ValidationError, match="NATIVE_TEXT"):
        RecognitionLine.model_validate(line)


def test_version_three_is_validated_before_publishing_and_adding_view() -> None:
    """
    게시 검사와 화면용 항목 추가가 새 계약을 똑같이 검사하고 예전 계약도 읽는지 확인한다.

    :return: 없음.
    """

    document, result = recognition_fixture()
    payload = {
        "schema_version": 3,
        "quality": {"status": "needs_review"},
        "document": document.export_to_dict(),
        "recognition": result.model_dump(mode="json"),
    }
    encoded = json.dumps(payload).encode()
    assert ParsedResultGate.model_validate_json(encoded).schema_version == 3
    add_view_fields(encoded)
    add_view_fields(b'{"schema_version":2}')
    del payload["recognition"]

    with pytest.raises(ValidationError):
        ParsedResultGate.model_validate(payload)

    with pytest.raises(ValueError):
        add_view_fields(json.dumps(payload).encode())
