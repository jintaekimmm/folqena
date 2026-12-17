"""
문서 테스트 스택에서 시스템 관리자·사용자·프로젝트를 만들고 세션 쿠키로 로그인한 HTTP 클라이언트를
준비한다.

시스템 관리자(`test-admin`)는 테스트 DB에 직접 만들고(이미 있으면 그대로 쓴다) 비밀번호는
TEST_ADMIN_PASSWORD를 쓴다. 나머지 사용자·프로젝트는 API로 만든다. 문서 테스트 DB가 아니면 거부한다.
"""

import base64
import hashlib
import os
import secrets
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import Project, User

ADMIN_LOGIN = "test-admin"
API_ROOT = os.environ.get("TEST_API_ROOT", "https://proxy-test:8443")


def api_client(
    base_url: str | httpx.URL = API_ROOT, headers: dict[str, str] | None = None
) -> httpx.AsyncClient:
    """
    검사할 API의 HTTP 클라이언트를 만든다. TEST_API_CA_FILE이 있으면 그 CA로 HTTPS를 확인한다.

    :param base_url: 클라이언트 기준 주소.
    :param headers: 모든 요청에 넣을 헤더.
    :return: 로그인하지 않은 클라이언트(호출자가 닫는다).
    """

    ca_file = os.environ.get("TEST_API_CA_FILE")
    verify: bool | ssl.SSLContext = True
    if ca_file:
        verify = ssl.create_default_context(cafile=ca_file)

    return httpx.AsyncClient(
        base_url=base_url, headers=headers, timeout=30, trust_env=False, verify=verify
    )


def check_target() -> None:
    """
    문서 테스트 전용 DB·bucket인지 확인한다.

    :return: 없음.
    :raises RuntimeError: 테스트 대상이 아닌 경우.
    """

    if (
        os.environ.get("DB_NAME") != "folqena_documents_test"
        or os.environ.get("S3_BUCKET") != "folqena-documents-test"
    ):
        raise RuntimeError("DOCUMENT_TEST_TARGET_REFUSED")


def admin_row(password: str) -> User:
    """
    테스트 시스템 관리자 행을 만든다. 비밀번호 해시는 서버와 같은 scrypt 형식이다.

    :param password: 관리자 비밀번호.
    :return: 아직 저장하지 않은 사용자 행.
    """

    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32
    )
    encoded = [base64.b64encode(part).decode() for part in (salt, digest)]
    now = datetime.now(UTC)

    return User(
        id=uuid4(),
        login=ADMIN_LOGIN,
        display_name="테스트 관리자",
        password_hash="$".join(["scrypt", "32768", "8", "1", *encoded]),
        is_active=True,
        is_system_admin=True,
        failed_logins=0,
        created_at=now,
        updated_at=now,
    )


async def ensure_admin() -> str:
    """
    테스트 시스템 관리자가 없으면 DB에 만든다.

    :return: 관리자 비밀번호.
    """

    check_target()
    password = os.environ["TEST_ADMIN_PASSWORD"]
    engine = create_database_engine(load_settings())

    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            existing = await session.scalar(select(User.id).where(User.login == ADMIN_LOGIN))
            if existing is None:
                session.add(admin_row(password))
                await session.commit()
    finally:
        await engine.dispose()

    return password


@asynccontextmanager
async def login(
    login_id: str, password: str, base_url: str = API_ROOT
) -> AsyncIterator[httpx.AsyncClient]:
    """
    로그인해 세션 쿠키와 CSRF 헤더를 가진 클라이언트를 연다.

    :param login_id: 로그인 ID.
    :param password: 비밀번호.
    :param base_url: 클라이언트 기준 주소(프로젝트 API면 `/api/projects/{id}`까지).
    :return: 블록이 끝나면 닫히는 클라이언트를 yield한다.
    :raises AssertionError: 로그인이 실패한 경우.
    """

    async with api_client(base_url) as client:
        response = await client.post(
            f"{API_ROOT}/api/auth/login", json={"login": login_id, "password": password}
        )
        assert response.status_code == 200, response.status_code
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield client


@asynccontextmanager
async def admin_client() -> AsyncIterator[httpx.AsyncClient]:
    """
    테스트 시스템 관리자로 로그인한 클라이언트를 연다.

    :return: 블록이 끝나면 닫히는 API 루트 기준 클라이언트를 yield한다.
    """

    password = await ensure_admin()
    async with login(ADMIN_LOGIN, password) as client:
        yield client


async def create_project(admin: httpx.AsyncClient, prefix: str = "test") -> str:
    """
    API로 이름이 겹치지 않는 프로젝트를 만든다.

    :param admin: 시스템 관리자 클라이언트.
    :param prefix: 이름 앞부분.
    :return: 프로젝트 ID 문자열.
    """

    response = await admin.post("/api/projects", json={"name": f"{prefix}-{uuid4().hex[:8]}"})
    assert response.status_code == 201, response.status_code
    project_id = response.json()["id"]
    assert isinstance(project_id, str)

    return project_id


async def create_member(admin: httpx.AsyncClient, project_id: str, role: str) -> tuple[str, str]:
    """
    API로 새 사용자를 만들고 프로젝트 구성원으로 더한다.

    :param admin: 시스템 관리자 클라이언트.
    :param project_id: 더할 프로젝트.
    :param role: 역할(admin·member·viewer).
    :return: (로그인 ID, 비밀번호).
    """

    login_id = f"user-{uuid4().hex[:10]}"
    password = secrets.token_urlsafe(18)
    created = await admin.post(
        "/api/admin/users",
        json={"login": login_id, "display_name": "테스트 사용자", "password": password},
    )
    assert created.status_code == 201, created.status_code
    added = await admin.post(
        f"/api/projects/{project_id}/members", json={"login": login_id, "role": role}
    )
    assert added.status_code == 201, added.status_code

    return login_id, password


@asynccontextmanager
async def project_client(role: str = "member") -> AsyncIterator[httpx.AsyncClient]:
    """
    새 프로젝트를 만들고, 그 프로젝트의 역할을 가진 새 사용자로 로그인한 클라이언트를 연다.

    클라이언트 기준 주소는 `/api/projects/{id}`라 `/documents`처럼 상대 경로로 부른다.

    :param role: 사용자 역할.
    :return: 블록이 끝나면 닫히는 클라이언트를 yield한다.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin)
        login_id, password = await create_member(admin, project_id, role)

    async with login(login_id, password, f"{API_ROOT}/api/projects/{project_id}") as client:
        yield client


async def insert_project(engine: AsyncEngine) -> UUID:
    """
    DB에 바로 프로젝트 행을 만든다(문서·사용량 행의 외래 키를 맞추는 DB 직접 검사용).

    :param engine: 테스트 DB 엔진.
    :return: 만든 프로젝트 ID.
    """

    project_id = uuid4()
    now = datetime.now(UTC)

    async with AsyncSession(engine) as session:
        session.add(Project(id=project_id, name="db-test", created_at=now, updated_at=now))
        await session.commit()

    return project_id
