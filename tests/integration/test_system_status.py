"""
실제 API·PostgreSQL·worker로 관리 화면의 시스템 상태 API를 검사한다.

- 시스템 관리자만 볼 수 있는지(로그인 없음 401, 프로젝트 관리자 403)
- 실행 중인 worker를 응답 중으로 보여 주는지, 검색이 꺼진 설치에서 검색·색인 항목이 꺼짐(정상)인지
- 최근 실패한 문서가 문서 작업의 실패 수·오류 코드·판정(warn)에 들어가는지

DB에 직접 넣은 실패 문서 10건은 검사 뒤 지운다. 격리 문서 스택에서만 실행한다.
"""

import os
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, insert

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import Document
from tests.fixtures.accounts import (
    API_ROOT,
    admin_client,
    create_member,
    create_project,
    insert_project,
    login,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]

STATUS_PATH = "/api/admin/system-status"
FAILURE_CODE = "STATUS_TEST_FAILURE"
# 다른 검사가 남긴 실패보다 많게 넣어 오류 코드 상위 목록에 반드시 들도록 한다.
FAILED_DOCUMENTS = 10


@pytest.mark.asyncio
async def test_only_system_admin_can_read_status() -> None:
    """
    로그인하지 않으면 401, 프로젝트 관리자는 403인지 확인한다.

    :return: 없음.
    """

    async with httpx.AsyncClient(base_url=API_ROOT) as anonymous:
        assert (await anonymous.get(STATUS_PATH)).status_code == 401

    async with admin_client() as admin:
        project_id = await create_project(admin)
        member = await create_member(admin, project_id, "admin")

        async with login(*member) as project_admin:
            assert (await project_admin.get(STATUS_PATH)).status_code == 403


@pytest.mark.asyncio
async def test_status_reports_worker_search_and_recent_failure() -> None:
    """
    worker 응답·검색 꺼짐·최근 실패 문서가 상태에 반영되는지 확인한다.

    :return: 없음.
    """

    settings = load_settings()
    engine = create_database_engine(settings)
    project_id = await insert_project(engine)
    document_ids = [uuid4() for _ in range(FAILED_DOCUMENTS)]
    now = datetime.now(UTC)

    try:
        async with engine.begin() as connection:
            for document_id in document_ids:
                await connection.execute(
                    insert(Document).values(
                        id=document_id,
                        job_id=uuid4(),
                        project_id=project_id,
                        idempotency_key=uuid4(),
                        filename="status.docx",
                        checksum="0" * 64,
                        size_bytes=1,
                        object_key=f"projects/{project_id}/documents/{document_id}/original.docx",
                        status="failed",
                        error_code=FAILURE_CODE,
                        attempts=1,
                        created_at=now,
                        updated_at=now,
                    )
                )

        async with admin_client() as admin:
            response = await admin.get(STATUS_PATH)

        assert response.status_code == 200
        status = response.json()

        assert status["workers"]["level"] == "ok"
        assert status["workers"]["responding"]

        assert status["search"] == {
            "level": "ok",
            "enabled": False,
            "available": False,
            "disk_used_percent": None,
            "disk_free_bytes": None,
            "disk_total_bytes": None,
        }

        assert status["search_index"]["enabled"] is False
        assert status["search_index"]["level"] == "ok"

        documents = status["documents"]
        assert documents["enabled"] is True
        assert documents["level"] == "warn"
        assert documents["counts"]["failed"] >= FAILED_DOCUMENTS
        assert documents["recent_failed"] >= FAILED_DOCUMENTS
        assert documents["failure_rate"] is not None and documents["failure_rate"] > 0
        assert FAILURE_CODE in {error["code"] for error in documents["recent_errors"]}
        assert status["level"] in {"warn", "fail"}
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete(Document).where(Document.id.in_(document_ids)))

        await engine.dispose()
