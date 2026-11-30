"""
실제 API·PostgreSQL·Garage·worker로 프로젝트 API 키를 검사한다.
원문 한 번만 공개, 역할(viewer·member), 허용 경로와 세션 전용 경로,
다른 프로젝트·폐기·잘못된 키 거부, 보관한 프로젝트에서의 쓰기 거부를 확인한다.
"""

import os
from uuid import uuid4

import httpx
import pytest

from tests.fixtures.accounts import API_ROOT, admin_client, create_project
from tests.fixtures.documents import make_docx

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


def key_client(raw_key: str) -> httpx.AsyncClient:
    """
    쿠키 없이 Bearer 키만 보내는 클라이언트를 만든다.

    :param raw_key: 키 원문.
    :return: API 루트 기준 클라이언트(호출자가 닫는다).
    """

    return httpx.AsyncClient(
        base_url=API_ROOT,
        headers={"Authorization": f"Bearer {raw_key}"},
        timeout=30,
        trust_env=False,
    )


async def upload(client: httpx.AsyncClient, project_id: str) -> httpx.Response:
    """
    합성 DOCX를 올린다.

    :param client: 요청할 클라이언트.
    :param project_id: 대상 프로젝트.
    :return: 업로드 응답.
    """

    return await client.post(
        f"/api/projects/{project_id}/documents",
        params={"filename": "api-key.docx"},
        headers={"Idempotency-Key": str(uuid4())},
        content=make_docx(),
    )


@pytest.mark.asyncio
async def test_api_keys_grant_only_their_project_role_and_routes() -> None:
    """
    viewer 키는 조회만, member 키는 업로드까지 되는지 확인한다.
    세션 전용 경로·다른 프로젝트·폐기한 키·잘못된 키는 거부되며, 목록에는 원문이 없는지 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin, "keys")
        other_project = await create_project(admin, "keys-other")
        base = f"/api/projects/{project_id}/api-keys"
        viewer = (await admin.post(base, json={"name": "읽기", "role": "viewer"})).json()
        member_response = await admin.post(
            base, json={"name": "올리기", "role": "member", "expires_in_days": 30}
        )
        assert member_response.status_code == 201
        member = member_response.json()
        assert viewer["key"].startswith("fq_") and member["expires_at"] is not None
        assert (await admin.post(base, json={"name": "x", "role": "admin"})).status_code == 422

        listed = (await admin.get(base)).json()
        assert {item["id"] for item in listed} == {viewer["id"], member["id"]}
        assert all("key" not in item and "key_hash" not in item for item in listed)

        async with key_client(viewer["key"]) as reader:
            assert (await reader.get(f"/api/projects/{project_id}/documents")).status_code == 200
            assert (await upload(reader, project_id)).status_code == 403
            session_only = await reader.get(f"/api/projects/{project_id}/conversations")
            assert session_only.status_code == 401
            assert (await reader.get(f"/api/projects/{other_project}/documents")).status_code == 404
            assert (await reader.get(base)).status_code == 401

        async with key_client(member["key"]) as writer:
            assert (await upload(writer, project_id)).status_code == 202

        assert (await admin.delete(f"{base}/{viewer['id']}")).status_code == 204
        async with key_client(viewer["key"]) as revoked:
            response = await revoked.get(f"/api/projects/{project_id}/documents")
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "API_KEY_INVALID"

        async with key_client("fq_not-a-real-key") as invalid:
            assert (await invalid.get(f"/api/projects/{project_id}/documents")).status_code == 401

        assert (await admin.post(f"/api/projects/{project_id}/archive")).status_code == 200
        assert (
            await admin.post(base, json={"name": "보관 중", "role": "viewer"})
        ).status_code == 409
        async with key_client(member["key"]) as writer:
            assert (await upload(writer, project_id)).status_code == 409
            assert (await writer.get(f"/api/projects/{project_id}/documents")).status_code == 200
