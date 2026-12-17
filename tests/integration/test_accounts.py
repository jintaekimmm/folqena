"""
문서 테스트 스택의 실제 API·PostgreSQL로 로그인·세션·CSRF·역할·프로젝트 격리·계정 관리를 검사한다.
"""

import os
import secrets
from uuid import uuid4

import httpx
import pytest

from tests.fixtures.accounts import (
    admin_client,
    api_client,
    create_member,
    create_project,
    login,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


@pytest.mark.asyncio
async def test_login_session_csrf_and_logout() -> None:
    """
    로그인하면 HttpOnly 쿠키와 CSRF 토큰을 받고, CSRF 헤더 없는 변경은 403, 로그아웃 뒤에는 401인지
    확인한다. JSON이 아닌 로그인 본문은 거부한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin)
        login_id, password = await create_member(admin, project_id, "viewer")

    async with api_client() as anonymous:
        assert (await anonymous.get("/api/auth/me")).status_code == 401
        wrong = await anonymous.post(
            "/api/auth/login", json={"login": login_id, "password": "wrong-password-123"}
        )
        assert wrong.status_code == 401
        assert wrong.json()["detail"]["code"] == "INVALID_CREDENTIALS"
        form = await anonymous.post(
            "/api/auth/login", data={"login": login_id, "password": password}
        )
        assert form.status_code == 422

        response = await anonymous.post(
            "/api/auth/login", json={"login": login_id.upper(), "password": password}
        )
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie
        csrf = response.json()["csrf_token"]

        me = await anonymous.get("/api/auth/me")
        assert me.status_code == 200 and me.json()["user"]["login"] == login_id
        assert (await anonymous.post("/api/auth/logout")).status_code == 403
        logout = await anonymous.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
        assert logout.status_code == 204
        anonymous.cookies.clear()
        assert (await anonymous.get("/api/auth/me")).status_code == 401


async def upload_fake(api: httpx.AsyncClient, project_id: str) -> httpx.Response:
    """
    형식을 위장한 작은 파일을 프로젝트에 올려 본다(역할 확인 뒤 형식 검사에서 거부된다).

    :param api: 로그인한 클라이언트.
    :param project_id: 대상 프로젝트.
    :return: 업로드 응답.
    """

    return await api.post(
        f"/api/projects/{project_id}/documents",
        params={"filename": "a.docx"},
        headers={"Idempotency-Key": str(uuid4())},
        content=b"not a ZIP",
    )


@pytest.mark.asyncio
async def test_roles_and_project_isolation() -> None:
    """
    viewer는 열람만, member는 업로드까지, admin만 구성원·삭제를 할 수 있고, 다른 프로젝트는 존재를
    숨기는(404) 지 확인한다. 시스템 관리자가 아니면 프로젝트·계정을 만들 수 없다.

    :return: 없음.
    """

    async with admin_client() as admin:
        first = await create_project(admin)
        second = await create_project(admin)
        viewer = await create_member(admin, first, "viewer")
        member = await create_member(admin, first, "member")

    async with login(*viewer) as api:
        assert (await api.get(f"/api/projects/{first}/documents")).status_code == 200
        denied = await upload_fake(api, first)
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "PROJECT_ROLE_REQUIRED"
        hidden = await api.get(f"/api/projects/{second}/documents")
        assert hidden.status_code == 404
        assert hidden.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
        assert (await api.get(f"/api/projects/{first}/members")).status_code == 403
        assert [project["id"] for project in (await api.get("/api/projects")).json()] == [first]
        assert (await api.post("/api/projects", json={"name": "x"})).status_code == 403
        assert (await api.get("/api/admin/users")).status_code == 403

    async with login(*member) as api:
        # 형식 위장 파일이라 저장 전에 415로 거부되지만, 역할 확인은 통과했다.
        assert (await upload_fake(api, first)).status_code == 415
        missing = await api.delete(f"/api/projects/{first}/documents/{uuid4()}")
        assert missing.status_code == 403


@pytest.mark.asyncio
async def test_member_management_keeps_one_admin() -> None:
    """
    구성원 추가·역할 변경·제거와, 마지막 admin 구성원을 낮추거나 뺄 수 없는 규칙을 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin)
        members = (await admin.get(f"/api/projects/{project_id}/members")).json()
        assert [member["role"] for member in members] == ["admin"]
        creator = members[0]["user_id"]

        demote = await admin.patch(
            f"/api/projects/{project_id}/members/{creator}", json={"role": "viewer"}
        )
        assert demote.status_code == 409
        assert demote.json()["detail"]["code"] == "LAST_PROJECT_ADMIN"

        login_id, _password = await create_member(admin, project_id, "viewer")
        duplicate = await admin.post(
            f"/api/projects/{project_id}/members", json={"login": login_id, "role": "member"}
        )
        assert duplicate.status_code == 409
        added = next(
            member
            for member in (await admin.get(f"/api/projects/{project_id}/members")).json()
            if member["login"] == login_id
        )
        promoted = await admin.patch(
            f"/api/projects/{project_id}/members/{added['user_id']}", json={"role": "admin"}
        )
        assert promoted.status_code == 200 and promoted.json()["role"] == "admin"
        removed = await admin.delete(f"/api/projects/{project_id}/members/{creator}")
        assert removed.status_code == 204
        unknown = await admin.post(
            f"/api/projects/{project_id}/members", json={"login": "no-such-user", "role": "viewer"}
        )
        assert unknown.status_code == 404


@pytest.mark.asyncio
async def test_project_appearance_and_pins() -> None:
    """
    프로젝트 설명·아이콘·색 저장과 부분 변경, 허용 목록 밖 값 거부(422), 사용자별 즐겨찾기
    고정·해제와 조회자의 정보 변경 거부(403), 본인 표시 이름 변경과 추가 필드 거부(422)를
    확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        created = await admin.post(
            "/api/projects",
            json={
                "name": f"look-{uuid4().hex[:8]}",
                "description": "  계약서 모음  ",
                "icon": "scale",
                "color": "teal",
            },
        )
        assert created.status_code == 201
        project = created.json()
        assert project["description"] == "계약서 모음"
        assert (project["icon"], project["color"]) == ("scale", "teal")
        assert (project["pinned"], project["document_count"], project["member_count"]) == (
            False,
            0,
            1,
        )
        project_id = project["id"]

        bad_icon = await admin.patch(f"/api/projects/{project_id}", json={"icon": "skull"})
        assert bad_icon.status_code == 422
        bad_field = await admin.patch(f"/api/projects/{project_id}", json={"emoji": "x"})
        assert bad_field.status_code == 422

        changed = await admin.patch(f"/api/projects/{project_id}", json={"color": "rose"})
        assert changed.status_code == 200
        assert (changed.json()["icon"], changed.json()["color"]) == ("scale", "rose")
        assert changed.json()["description"] == "계약서 모음"

        assert (await admin.put(f"/api/projects/{project_id}/pin")).status_code == 204
        assert (await admin.put(f"/api/projects/{project_id}/pin")).status_code == 204
        listed = {item["id"]: item for item in (await admin.get("/api/projects")).json()}
        assert listed[project_id]["pinned"] is True

        login_id, password = await create_member(admin, project_id, "viewer")

    async with login(login_id, password) as viewer:
        mine = (await viewer.get(f"/api/projects/{project_id}")).json()
        assert mine["pinned"] is False and mine["member_count"] == 2
        assert (await viewer.put(f"/api/projects/{project_id}/pin")).status_code == 204
        assert (await viewer.get(f"/api/projects/{project_id}")).json()["pinned"] is True
        assert (await viewer.delete(f"/api/projects/{project_id}/pin")).status_code == 204
        assert (await viewer.get(f"/api/projects/{project_id}")).json()["pinned"] is False
        denied = await viewer.patch(f"/api/projects/{project_id}", json={"color": "blue"})
        assert denied.status_code == 403

        renamed = await viewer.patch("/api/auth/me", json={"display_name": "  새 이름  "})
        assert renamed.status_code == 200
        assert renamed.json()["user"]["display_name"] == "새 이름"
        assert (await viewer.get("/api/auth/me")).json()["user"]["display_name"] == "새 이름"
        assert (await viewer.patch("/api/auth/me", json={"display_name": "  "})).status_code == 422
        escalate = await viewer.patch(
            "/api/auth/me", json={"display_name": "x", "is_system_admin": True}
        )
        assert escalate.status_code == 422


@pytest.mark.asyncio
async def test_user_admin_password_and_lockout() -> None:
    """
    계정 생성 정책·중복, 5회 실패 잠금과 관리자 재설정 해제, 비활성화·본인 비밀번호 변경 뒤 세션
    무효화를 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        weak = await admin.post(
            "/api/admin/users",
            json={"login": f"weak-{uuid4().hex[:6]}", "display_name": "약함", "password": "short"},
        )
        assert weak.status_code == 422 and weak.json()["detail"]["code"] == "WEAK_PASSWORD"

        project_id = await create_project(admin)
        login_id, password = await create_member(admin, project_id, "member")
        users = (await admin.get("/api/admin/users")).json()
        user_id = next(user["id"] for user in users if user["login"] == login_id)
        taken = await admin.post(
            "/api/admin/users",
            json={"login": login_id, "display_name": "중복", "password": password},
        )
        assert taken.status_code == 409

        async with api_client() as anonymous:
            for _ in range(5):
                await anonymous.post(
                    "/api/auth/login", json={"login": login_id, "password": "wrong-password-1"}
                )

            locked = await anonymous.post(
                "/api/auth/login", json={"login": login_id, "password": password}
            )
            assert locked.status_code == 423

        new_password = secrets.token_urlsafe(18)
        reset = await admin.post(
            f"/api/admin/users/{user_id}/password", json={"password": new_password}
        )
        assert reset.status_code == 204

        async with login(login_id, new_password) as user:
            changed_password = secrets.token_urlsafe(18)
            changed = await user.post(
                "/api/auth/password",
                json={"current_password": new_password, "new_password": changed_password},
            )
            assert changed.status_code == 204
            assert (await user.get("/api/auth/me")).status_code == 200

            deactivated = await admin.patch(
                f"/api/admin/users/{user_id}", json={"is_active": False}
            )
            assert deactivated.status_code == 200 and not deactivated.json()["is_active"]
            assert (await user.get("/api/auth/me")).status_code == 401

        me = (await admin.get("/api/auth/me")).json()["user"]["id"]
        self_off = await admin.patch(f"/api/admin/users/{me}", json={"is_active": False})
        assert self_off.status_code == 409

        actions = [
            event["action"] for event in (await admin.get("/api/admin/audit")).json()["items"]
        ]
        assert "password.reset" in actions and "login.failed" in actions


@pytest.mark.asyncio
async def test_rejected_requests_use_fixed_codes() -> None:
    """
    잘못된 입력은 원문 없이 422 INVALID_REQUEST, 로그인·권한 실패는 고정 코드로 답하고,
    감사 기록을 쪽·분류·검색어로 나눠 읽을 수 있는지 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin, "codes_100%")
        login_id, password = await create_member(admin, project_id, "viewer")
        invalid = (
            await admin.patch(f"/api/projects/{project_id}", json={"name": None, "secret": "원문"}),
            await admin.patch(f"/api/projects/{project_id}", json={"name": "  "}),
            await admin.patch(f"/api/projects/{project_id}", json=["원문"]),
            await admin.post("/api/projects", json={"name": "x", "description": None}),
            await admin.post("/api/projects", json={"name": "가" * 101}),
            await admin.get("/api/projects/not-a-uuid"),
            await admin.delete(f"/api/projects/{project_id}/members/not-a-uuid"),
            await admin.get("/api/admin/audit", params={"limit": 101}),
            await admin.get("/api/admin/audit", params={"category": "unknown"}),
            await admin.get("/api/admin/audit", params={"q": ""}),
        )
        for response in invalid:
            assert response.status_code == 422, response.url
            assert response.json() == {"error": {"code": "INVALID_REQUEST"}}

        unchanged = await admin.patch(f"/api/projects/{project_id}", json={"name": None})
        assert unchanged.status_code == 200
        for path in (f"/api/projects/{uuid4()}", f"/api/projects/{uuid4()}/members"):
            missing = await admin.get(path)
            assert missing.status_code == 404
            assert missing.json() == {"detail": {"code": "PROJECT_NOT_FOUND"}}

        params: dict[str, str | int] = {"q": "CODES_100%", "category": "project", "limit": 1}
        newest = (await admin.get("/api/admin/audit", params=params)).json()
        assert newest["total"] >= 2 and newest["items"][0]["action"] == "project.updated"
        assert newest["items"][0]["detail"]["fields"] == []
        oldest = (await admin.get("/api/admin/audit", params={**params, "offset": 1})).json()
        assert oldest["items"][0]["action"] == "project.created"
        nothing = await admin.get("/api/admin/audit", params={"q": "codes%100"})
        assert nothing.json() == {"items": [], "total": 0, "offset": 0, "limit": 50}

    async with login(login_id, password) as viewer:
        assert (await viewer.delete(f"/api/projects/{project_id}/members/{uuid4()}")).json() == {
            "detail": {"code": "PROJECT_ROLE_REQUIRED"}
        }
        viewer.headers["X-CSRF-Token"] = "wrong"
        denied = await viewer.put(f"/api/projects/{project_id}/pin")
        assert denied.status_code == 403
        assert denied.json() == {"detail": {"code": "CSRF_TOKEN_INVALID"}}
        viewer.cookies.clear()
        signed_out = await viewer.get("/api/projects")
        assert signed_out.status_code == 401
        assert signed_out.json() == {"detail": {"code": "AUTHENTICATION_REQUIRED"}}
