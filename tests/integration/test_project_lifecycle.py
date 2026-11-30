"""
실제 API·PostgreSQL·Garage·worker로 프로젝트 보관(쓰기 막힘·해제)과 삭제(이름 확인·즉시 404·worker의
파일·문서 행 정리)를 검사한다. 격리 문서 스택(PROJECT_PURGE_DELAY_SECONDS=1)에서만 실행한다.
"""

import asyncio
import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.common.storage import ObjectStorage
from domain.models import Document, Project
from tests.fixtures.accounts import admin_client, create_project
from tests.fixtures.documents import make_docx

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


async def upload_docx(admin: httpx.AsyncClient, project_id: str) -> httpx.Response:
    """
    프로젝트에 합성 DOCX를 올린다.

    :param admin: 시스템 관리자 클라이언트.
    :param project_id: 대상 프로젝트.
    :return: 업로드 응답.
    """

    return await admin.post(
        f"/api/projects/{project_id}/documents",
        params={"filename": "lifecycle.docx"},
        headers={"Idempotency-Key": str(uuid4())},
        content=make_docx(),
    )


async def wait_document_finished(
    admin: httpx.AsyncClient, project_id: str, document_id: str
) -> None:
    """
    업로드한 문서가 끝날 때까지(최대 30초) 기다린다.

    :param admin: 시스템 관리자 클라이언트.
    :param project_id: 프로젝트.
    :param document_id: 문서.
    :return: 없음.
    :raises AssertionError: 30초 안에 끝나지 않은 경우.
    """

    for _ in range(60):
        status = (await admin.get(f"/api/projects/{project_id}/documents/{document_id}")).json()
        if status["status"] in ("succeeded", "needs_review", "failed"):
            return

        await asyncio.sleep(0.5)

    raise AssertionError("DOCUMENT_PROCESSING_TIMEOUT")


@pytest.mark.asyncio
async def test_archived_project_is_read_only_until_unarchived() -> None:
    """
    보관하면 업로드·새 대화·정보 변경이 409(PROJECT_ARCHIVED)이고 열람은 되며,
    보관을 풀면 다시 쓸 수 있는지 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin, "archive")
        base = f"/api/projects/{project_id}"

        archived = await admin.post(f"{base}/archive")
        assert archived.status_code == 200 and archived.json()["archived_at"] is not None
        listed = {item["id"]: item for item in (await admin.get("/api/projects")).json()}
        assert listed[project_id]["archived_at"] is not None

        assert (await upload_docx(admin, project_id)).status_code == 409
        blocked = await admin.post(f"{base}/conversations")
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "PROJECT_ARCHIVED"
        assert (await admin.patch(base, json={"name": "renamed"})).status_code == 409
        assert (await admin.get(f"{base}/documents")).status_code == 200

        restored = await admin.post(f"{base}/unarchive")
        assert restored.status_code == 200 and restored.json()["archived_at"] is None
        assert (await upload_docx(admin, project_id)).status_code == 202


@pytest.mark.asyncio
async def test_deleted_project_disappears_and_worker_purges_files_and_documents() -> None:
    """
    이름이 다르면 422로 거부하고, 맞으면 즉시 404가 되며 목록에서 빠지는지 확인한다.
    이어서 worker가 유예 시간 뒤 Garage 객체와 문서 행을 지우고 purged_at을 남기는지 확인한다.

    :return: 없음.
    """

    settings = load_settings()
    engine = create_database_engine(settings)
    storage = ObjectStorage(settings)

    try:
        async with admin_client() as admin:
            project_id = await create_project(admin, "delete")
            base = f"/api/projects/{project_id}"
            uploaded = await upload_docx(admin, project_id)
            assert uploaded.status_code == 202
            await wait_document_finished(admin, project_id, uploaded.json()["id"])
            assert await storage.list_keys(f"projects/{project_id}/")

            mismatch = await admin.request("DELETE", base, json={"confirm_name": "other"})
            assert mismatch.status_code == 422
            name = (await admin.get(base)).json()["name"]
            assert (
                await admin.request("DELETE", base, json={"confirm_name": name})
            ).status_code == 204

            assert (await admin.get(base)).status_code == 404
            assert (await admin.get(f"{base}/documents")).status_code == 404
            assert project_id not in {
                item["id"] for item in (await admin.get("/api/projects")).json()
            }

        purged_at = None
        for _ in range(60):
            async with engine.connect() as connection:
                purged_at = await connection.scalar(
                    select(Project.purged_at).where(Project.id == UUID(project_id))
                )
                documents = await connection.scalar(
                    select(func.count())
                    .select_from(Document)
                    .where(Document.project_id == UUID(project_id))
                )

            if purged_at is not None:
                break

            await asyncio.sleep(1)

        assert purged_at is not None, "PROJECT_PURGE_TIMEOUT"
        assert documents == 0
        assert await storage.list_keys(f"projects/{project_id}/") == []
    finally:
        await engine.dispose()
