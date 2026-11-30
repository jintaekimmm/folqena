"""
실제 API·PostgreSQL로 관리 화면의 시스템 설정(문서 분석·사용량 기록·로그인 보안)을 검사한다.

- 시스템 관리자만 보고 바꿀 수 있는지
- 구역마다 범위 밖·형식 다름·빠진 항목·정의하지 않은 항목을 422로 거부하는지
- 바꾼 값을 worker 조회·업로드 크기 검사·로그인 잠금·감사 기록이 그대로 쓰는지

검사 뒤 세 구역을 기본값으로 되돌린다. 격리 문서 스택에서만 실행한다.
"""

import os
from uuid import uuid4

import httpx
import pytest

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS, MEGABYTE, load_system_settings
from tests.fixtures.accounts import API_ROOT, admin_client, create_member, create_project, login
from worker.documents import load_document_policy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]

SETTINGS_PATH = "/api/admin/system-settings"
DOCUMENTS = DEFAULT_SYSTEM_SETTINGS.documents.model_dump()
USAGE = DEFAULT_SYSTEM_SETTINGS.usage.model_dump()
SECURITY = DEFAULT_SYSTEM_SETTINGS.security.model_dump()
CHANGED_DOCUMENTS = {
    **DOCUMENTS,
    "parse_timeout_seconds": 600,
    "auto_retry": True,
    "max_upload_bytes": 1 * MEGABYTE,
    "pdf_max_pages": 120,
}


async def restore_defaults() -> None:
    """
    세 구역을 기본값으로 되돌린다.

    :return: 없음.
    """

    async with admin_client() as admin:
        for section, values in (("documents", DOCUMENTS), ("usage", USAGE), ("security", SECURITY)):
            restored = await admin.put(f"{SETTINGS_PATH}/{section}", json=values)
            assert restored.status_code == 200


@pytest.mark.asyncio
async def test_only_system_admin_and_valid_values_are_accepted() -> None:
    """
    프로젝트 관리자는 403이고, 구역마다 잘못된 값은 422로 거부되며,
    기본값·범위를 돌려주는지 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin)
        member = await create_member(admin, project_id, "admin")

        async with login(*member) as project_admin:
            assert (await project_admin.get(SETTINGS_PATH)).status_code == 403
            denied = await project_admin.put(f"{SETTINGS_PATH}/documents", json=CHANGED_DOCUMENTS)
            assert denied.status_code == 403

        view = (await admin.get(SETTINGS_PATH)).json()
        assert view["defaults"] == DEFAULT_SYSTEM_SETTINGS.model_dump()
        assert view["ranges"]["documents"]["pdf_max_pages"] == {"minimum": 1, "maximum": 300}
        assert view["ranges"]["security"]["login_max_failures"] == {"minimum": 3, "maximum": 20}
        assert view["document_max_attempts"] == 3

        invalid: tuple[tuple[str, dict[str, object]], ...] = (
            ("documents", {**DOCUMENTS, "parse_timeout_seconds": 59}),
            ("documents", {**DOCUMENTS, "max_upload_bytes": 11 * MEGABYTE}),
            ("documents", {**DOCUMENTS, "pdf_max_pages": "50"}),
            ("documents", {**DOCUMENTS, "auto_retry": "true"}),
            ("documents", {**DOCUMENTS, "lease_seconds": 1}),
            ("documents", {"parse_timeout_seconds": 300}),
            ("usage", {"retention_days": -1}),
            ("usage", {}),
            ("security", {**SECURITY, "login_max_failures": 2}),
            ("security", {**SECURITY, "session_max_days": 31}),
        )
        for section, payload in invalid:
            response = await admin.put(f"{SETTINGS_PATH}/{section}", json=payload)
            assert response.status_code == 422, (section, payload)


@pytest.mark.asyncio
async def test_saved_settings_reach_worker_upload_and_audit() -> None:
    """
    저장한 문서 분석·사용량 값을 worker 조회와 업로드 크기 검사가 쓰고, 감사 기록에 구역별로 남는지
    확인한다.

    :return: 없음.
    """

    engine = create_database_engine(load_settings())

    try:
        async with admin_client() as admin:
            project_id = await create_project(admin)

            changed = await admin.put(f"{SETTINGS_PATH}/documents", json=CHANGED_DOCUMENTS)
            assert changed.status_code == 200
            assert changed.json()["current"]["documents"] == CHANGED_DOCUMENTS
            assert changed.json()["updated_at"] is not None
            policy = await load_document_policy(engine)
            assert policy.model_dump() == CHANGED_DOCUMENTS

            listed = (await admin.get(f"/api/projects/{project_id}/documents")).json()
            assert listed["max_upload_bytes"] == 1 * MEGABYTE
            assert listed["max_pdf_pages"] == 120
            too_large = await admin.post(
                f"/api/projects/{project_id}/documents",
                params={"filename": "large.pdf"},
                headers={"Idempotency-Key": str(uuid4())},
                content=b"%PDF-" + b"0" * MEGABYTE,
            )
            assert too_large.status_code == 413
            assert too_large.json()["detail"]["code"] == "UPLOAD_SIZE_LIMIT"

            usage = await admin.put(f"{SETTINGS_PATH}/usage", json={"retention_days": 30})
            assert usage.status_code == 200
            async with engine.connect() as connection:
                values, _ = await load_system_settings(connection)
            assert values.usage.retention_days == 30

            audit = (await admin.get("/api/admin/audit", params={"category": "system"})).json()
            actions = [event["action"] for event in audit["items"][:2]]
            assert actions == ["system_settings.usage_changed", "system_settings.documents_changed"]
            assert audit["items"][1]["detail"] == CHANGED_DOCUMENTS
    finally:
        await restore_defaults()
        await engine.dispose()


@pytest.mark.asyncio
async def test_security_settings_change_login_lockout() -> None:
    """
    로그인 실패 잠금 횟수를 3으로 줄이면 세 번 틀린 뒤 맞는 비밀번호도 423으로 막히는지 확인한다.

    :return: 없음.
    """

    try:
        async with admin_client() as admin:
            project_id = await create_project(admin)
            login_id, password = await create_member(admin, project_id, "member")
            changed = await admin.put(
                f"{SETTINGS_PATH}/security", json={**SECURITY, "login_max_failures": 3}
            )
            assert changed.status_code == 200

        async with httpx.AsyncClient(base_url=API_ROOT, trust_env=False) as anonymous:
            for _ in range(3):
                wrong = await anonymous.post(
                    "/api/auth/login", json={"login": login_id, "password": "wrong-password-1"}
                )
                assert wrong.status_code == 401

            locked = await anonymous.post(
                "/api/auth/login", json={"login": login_id, "password": password}
            )
            assert locked.status_code == 423
    finally:
        await restore_defaults()
