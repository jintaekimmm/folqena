from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.dependencies.settings import get_settings
from api.routes.health import router as health_router
from api.web.routes import router as web_router


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """
    실제 배포 설정을 읽지 않도록 테스트 환경변수와 설정 캐시를 격리하고, 합성 화면 빌드 결과를 둔다.

    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :param tmp_path: 합성 index.html·assets를 둘 임시 폴더.
    :return: 테스트 전후에 환경과 설정 캐시를 격리하는 이터레이터.
    """

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setenv("WEB_ROOT", str(tmp_path))

    monkeypatch.setenv("APP_ENV", "PRODUCTION")
    monkeypatch.setenv("DB_HOST", "postgres")
    monkeypatch.setenv("DB_PASSWORD", "long-test-password-for-unit-tests")
    monkeypatch.setenv("ALLOWED_HOSTS", '["testserver","127.0.0.1"]')
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client() -> Iterator[TestClient]:
    """
    DB 연결 없이 사용할 테스트 앱과 HTTP 클라이언트를 준비하고 종료한다.

    :return: 테스트 클라이언트를 yield하고 종료하는 이터레이터.
    """

    from api.main import create_app

    app = create_app()
    app.include_router(health_router)
    app.include_router(web_router)

    with TestClient(app) as test_client:
        yield test_client


def test_liveness_and_status_page_do_not_need_database(client: TestClient) -> None:
    """
    DB 없이 상태 화면·liveness가 동작하고 운영 API 문서가 닫혀 있는지 검증한다.

    :param client: 실제 서버 접속 없이 요청을 실행할 테스트 클라이언트.
    :return: 없음.
    """

    health = client.get("/health")

    assert health.status_code == 200
    assert health.headers["content-type"] == "application/json"
    assert health.json() == {"status": "ok"}
    response = client.get("/")

    assert response.status_code == 200
    assert "id=root" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_local_serves_openapi_spec_without_swagger_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    LOCAL 환경은 OpenAPI 명세만 열고, CSP 때문에 빈 화면이 되는 Swagger 화면은 두지 않는지 검증한다.

    :param monkeypatch: 실행 환경을 LOCAL로 바꿀 pytest fixture.
    :return: 없음.
    """

    from api.main import create_app

    monkeypatch.setenv("APP_ENV", "LOCAL")
    get_settings.cache_clear()
    app = create_app()
    app.include_router(web_router)

    with TestClient(app) as local_client:
        assert local_client.get("/openapi.json").status_code == 200
        assert local_client.get("/docs").status_code == 404


def test_unknown_host_is_rejected(client: TestClient) -> None:
    """
    허용하지 않은 Host 헤더의 요청이 거부되는지 검증한다.

    :param client: 실제 서버 접속 없이 요청을 실행할 테스트 클라이언트.
    :return: 없음.
    """

    assert client.get("/health", headers={"host": "attacker.test"}).status_code == 400


@pytest.mark.parametrize("path", ["/health/ready", "/health/live"])
def test_diagnostic_health_routes_are_not_exposed(client: TestClient, path: str) -> None:
    """
    삭제된 상세 상태 API와 이전 health 경로가 노출되지 않는지 검증한다.

    :param client: 실제 서버 접속 없이 요청을 실행할 테스트 클라이언트.
    :param path: 외부에 노출하지 않을 이전 health 경로.
    :return: 없음.
    """

    assert client.get(path).status_code == 404


def test_deployment_entrypoint_registers_routers() -> None:
    """
    실제 배포 진입점에 상태 API와 웹 라우터가 등록됐는지 검증한다.

    :return: 없음.
    """

    from api.main import app

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 200


def test_engine_is_shared_and_disposed_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    공유 엔진과 사용량 기록 전용 엔진이 앱 종료 시 정리되고
    운영용 override 없이 동작하는지 검증한다.

    사용량 엔진은 요청 엔진과 다른 객체(다른 연결 풀)여야 한다.

    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    from sqlalchemy.ext.asyncio import AsyncEngine
    from sqlalchemy.pool import AsyncAdaptedQueuePool

    from api.dependencies.database import USAGE_POOL_SIZE, get_engine, get_usage_engine
    from api.main import create_app

    app = create_app()

    assert not app.dependency_overrides
    engine = get_engine()
    usage_engine = get_usage_engine()
    assert usage_engine is not engine
    assert isinstance(usage_engine.pool, AsyncAdaptedQueuePool)
    assert usage_engine.pool.size() == USAGE_POOL_SIZE
    disposed: list[AsyncEngine] = []
    original_dispose = AsyncEngine.dispose

    async def track_dispose(resource: AsyncEngine, close: bool = True) -> None:
        """
        실제 엔진 정리를 수행하면서 정리된 엔진을 기록한다.

        :param resource: 정리 여부를 추적할 비동기 DB 엔진.
        :param close: True이면 엔진의 유휴 연결도 닫는다.
        :return: 없음.
        """

        disposed.append(resource)
        await original_dispose(resource, close=close)

    monkeypatch.setattr(AsyncEngine, "dispose", track_dispose)

    with TestClient(app):
        assert get_engine() is engine
        assert get_usage_engine() is usage_engine

    assert disposed == [engine, usage_engine]
    assert get_engine.cache_info().currsize == 0
    assert get_usage_engine.cache_info().currsize == 0


@pytest.mark.parametrize("fail_request", [False, True])
def test_session_dependency_is_per_request_and_closes_on_success_or_error(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    fail_request: bool,
) -> None:
    """
    요청별 세션 격리와 성공·예외 경로의 세션 정리를 검증한다.

    :param client: 실제 서버 접속 없이 요청을 실행할 테스트 클라이언트.
    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :param fail_request: True이면 테스트 라우트에서 HTTP 예외를 발생시킨다.
    :return: 없음.
    """

    from typing import Annotated

    from fastapi import Depends, FastAPI, HTTPException
    from sqlalchemy.ext.asyncio import AsyncSession

    from api.dependencies.database import get_session

    application = client.app

    assert isinstance(application, FastAPI)
    sessions: list[AsyncSession] = []
    closed_sessions: list[AsyncSession] = []
    original_close = AsyncSession.close

    async def track_close(session: AsyncSession) -> None:
        """
        실제 세션을 닫으면서 정리된 세션을 기록한다.

        :param session: 현재 요청에서만 사용하는 비동기 DB 세션.
        :return: 없음.
        """

        closed_sessions.append(session)
        await original_close(session)

    monkeypatch.setattr(AsyncSession, "close", track_close)

    @application.get("/session-probe")
    async def probe(
        session: Annotated[AsyncSession, Depends(get_session)],
        repeated: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, bool]:
        """
        한 요청의 중복 의존성이 같은 세션을 받는지 확인하고 성공 또는 예외를 반환한다.

        :param session: 현재 요청에서만 사용하는 비동기 DB 세션.
        :param repeated: 같은 요청에서 동일한 dependency를 다시 주입받은 세션.
        :return: 성공 시 ok가 True인 응답.
        :raises HTTPException: 예외 경로 검사에서 HTTP 409를 발생시키는 경우.
        """

        assert session is repeated
        assert session not in closed_sessions
        sessions.append(session)

        if fail_request:
            raise HTTPException(status_code=409, detail="TEST_FAILURE")

        return {"ok": True}

    # 화면 경로(catch-all)보다 먼저 맞도록 방금 더한 시험 경로를 맨 앞으로 옮긴다.
    application.router.routes.insert(0, application.router.routes.pop())

    for _ in range(2):
        response = client.get("/session-probe")

        assert response.status_code == (409 if fail_request else 200)

    assert len(sessions) == 2
    assert sessions[0] is not sessions[1]
    assert closed_sessions == sessions


def test_spa_routes_serve_index_and_only_named_assets(client: TestClient, tmp_path: Path) -> None:
    """
    화면 경로는 index.html을, 해시 이름 파일은 오래 캐시해 돌려주고, 경로 탈출·허용 밖 확장자·
    없는 API 경로는 404, 빌드 결과가 없으면 503인지 확인한다.

    :param client: 테스트 클라이언트.
    :param tmp_path: 합성 화면 빌드 결과 폴더.
    :return: 없음.
    """

    assert "id=root" in client.get("/projects/x/chat/y").text
    script = client.get("/assets/index-abc123.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    assert "immutable" in script.headers["cache-control"]

    for path in ("/assets/x%2Fy.js", "/assets/index.html", "/assets/missing.js", "/docs"):
        assert client.get(path).status_code == 404

    assert client.get("/api/no-such-route").status_code == 404

    (tmp_path / "index.html").unlink()
    assert client.get("/projects").status_code == 503


def test_health_check_host_replaces_wildcard() -> None:
    """
    상태 검사 Host 헤더는 허용 호스트의 첫 주소를 쓰고, `*`이면 localhost를 쓰는지 확인한다.

    :return: 없음.
    """

    from api.healthcheck import health_host

    assert health_host(["kb.example", "localhost"]) == "kb.example"
    assert health_host(["*"]) == "localhost"
