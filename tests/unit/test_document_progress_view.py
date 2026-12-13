"""
문서 상태 응답이 분석 중(running)인 문서에만 진행 쪽수를 내보내는지 검사한다.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from api.routes.documents import DocumentStatus


def status_payload(status: str) -> dict[str, object]:
    """
    진행 쪽수가 남아 있는 문서 상태 응답 입력을 만든다.

    :param status: 문서 상태.
    :return: DocumentStatus 검증에 넘길 사전.
    """

    return {
        "id": uuid4(),
        "job_id": uuid4(),
        "filename": "pages.pdf",
        "checksum": "0" * 64,
        "size_bytes": 1,
        "status": status,
        "attempts": 1,
        "error_code": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "deleted_at": None,
        "search_data_removed": None,
        "parse_pages_done": 3,
        "parse_pages_total": 12,
    }


def test_running_document_shows_page_progress() -> None:
    """
    분석 중인 문서는 진행 쪽수를 그대로 내보낸다.

    :return: 없음.
    """

    view = DocumentStatus.model_validate(status_payload("running"))

    assert (view.parse_pages_done, view.parse_pages_total) == (3, 12)


@pytest.mark.parametrize("status", ["queued", "succeeded", "needs_review", "failed", "cancelled"])
def test_finished_or_waiting_document_hides_stale_progress(status: str) -> None:
    """
    분석 중이 아닌 문서는 DB에 남은 이전 시도의 진행 쪽수를 내보내지 않는다.

    :param status: 분석 중이 아닌 문서 상태.
    :return: 없음.
    """

    view = DocumentStatus.model_validate(status_payload(status))

    assert view.parse_pages_done is None
    assert view.parse_pages_total is None
