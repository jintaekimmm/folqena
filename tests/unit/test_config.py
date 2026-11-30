from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from api.config import Settings, load_settings
from domain.common.config import Environment


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    이전 실행 환경의 변수가 설정 파일 선택 검사에 영향을 주지 않도록 제거한다.

    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    import os

    for name in list(os.environ):
        if name.startswith("DB_") or name in {"APP_ENV", "ALLOWED_HOSTS"}:
            monkeypatch.delenv(name)


def write_env(root: Path, name: str, password: str, host: str) -> None:
    """
    설정 선택 검사에 사용할 최소 환경 파일을 임시 경로에 작성한다.

    :param root: 테스트용 환경 파일을 작성할 임시 디렉터리.
    :param name: 작성할 테스트용 환경 파일 이름.
    :param password: 환경 파일에 기록할 테스트 전용 비밀번호.
    :param host: 테스트 환경에서 허용할 HTTP 호스트 이름.
    :return: 없음.
    """

    (root / name).write_text(
        f'DB_HOST=postgres\nDB_PASSWORD={password}\nALLOWED_HOSTS=["{host}"]\n',
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("selector", "filename", "expected"),
    [
        ("LOCAL", ".env.local", Environment.LOCAL),
        ("DEVELOPMENT", ".env.dev", Environment.DEVELOPMENT),
        ("PRODUCTION", ".env", Environment.PRODUCTION),
    ],
)
def test_loads_only_selected_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    selector: str,
    filename: str,
    expected: Environment,
) -> None:
    """
    지정한 환경 파일만 읽으며 비밀번호 특수문자를 보존하는지 검증한다.

    :param tmp_path: pytest가 제공하는 테스트 전용 임시 디렉터리.
    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :param selector: 파일 선택을 검증할 APP_ENV 값.
    :param filename: 선택되어야 하는 환경 파일 이름.
    :param expected: 설정 로딩 후 기대하는 실행 환경.
    :return: 없음.
    """

    secret = "a-password-with-@:/?#-and-unicode-한글"

    for name in (".env.local", ".env.dev", ".env"):
        write_env(tmp_path, name, secret, "selected.test" if name == filename else "wrong.test")

    monkeypatch.setenv("APP_ENV", selector)
    settings = load_settings(tmp_path)

    assert settings.environment == expected
    assert settings.allowed_hosts == ["selected.test"]
    assert settings.database_url().password == secret
    assert "password-with" not in str(settings.database_url())


def test_missing_local_never_falls_back_to_production(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    LOCAL 파일이 없을 때 운영 파일로 대체하지 않고 실패하는지 검증한다.

    :param tmp_path: pytest가 제공하는 테스트 전용 임시 디렉터리.
    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    write_env(tmp_path, ".env", "test-password-longer-than-24-characters", "production.test")
    monkeypatch.setenv("APP_ENV", "LOCAL")

    with pytest.raises(ValidationError):
        load_settings(tmp_path)


def test_default_is_production_and_process_values_win(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    기본 환경이 운영이며 프로세스 환경변수가 파일보다 우선하는지 검증한다.

    :param tmp_path: pytest가 제공하는 테스트 전용 임시 디렉터리.
    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    write_env(tmp_path, ".env", "test-password-longer-than-24-characters", "production.test")
    monkeypatch.setenv("ALLOWED_HOSTS", '["override.test"]')
    settings = load_settings(tmp_path)

    assert settings.environment == Environment.PRODUCTION
    assert settings.allowed_hosts == ["override.test"]


def test_invalid_selector_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    정의되지 않은 실행 환경 이름이 거부되는지 검증한다.

    :param tmp_path: pytest가 제공하는 테스트 전용 임시 디렉터리.
    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    monkeypatch.setenv("APP_ENV", "DEV")

    with pytest.raises(ValueError):
        load_settings(tmp_path)


def test_production_accepts_wildcard_and_rejects_unsafe_heartbeat(tmp_path: Path) -> None:
    """
    운영 환경에서도 허용 호스트 `*`(모든 주소)를 받고,
    안전하지 않은 heartbeat 간격은 거부하는지 검증한다.

    :param tmp_path: pytest가 제공하는 테스트 전용 임시 디렉터리.
    :return: 없음.
    """

    wildcard = Settings(
        db_host="postgres",
        db_password=SecretStr("long-test-password-for-testing"),
        allowed_hosts=["*"],
    )
    assert wildcard.allowed_hosts == ["*"]

    with pytest.raises(ValidationError, match="twice"):
        Settings(
            db_host="postgres",
            db_password=SecretStr("long-test-password-for-testing"),
            allowed_hosts=["example.test"],
            heartbeat_interval_seconds=30,
            heartbeat_max_age_seconds=45,
        )


def test_short_secret_is_rejected_without_echo() -> None:
    """
    짧은 비밀번호를 거부하면서 오류에 비밀번호를 노출하지 않는지 검증한다.

    :return: 없음.
    """

    with pytest.raises(ValidationError) as error:
        Settings(
            db_host="postgres", db_password=SecretStr("sensitive"), allowed_hosts=["example.test"]
        )

    assert "sensitive" not in str(error.value)


def test_worker_can_load_common_settings_without_http_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    워커 공통 설정이 API 전용 허용 호스트 없이도 로딩되는지 검증한다.

    :param tmp_path: 테스트 전용 환경 파일을 작성할 임시 디렉터리.
    :param monkeypatch: 실행 환경변수를 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    from domain.common.config import load_settings as load_common_settings

    monkeypatch.setenv("APP_ENV", "LOCAL")
    (tmp_path / ".env.local").write_text(
        "DB_HOST=postgres\nDB_PASSWORD=long-test-password-for-unit-tests\n",
        encoding="utf-8",
    )
    settings = load_common_settings(tmp_path)

    assert settings.environment == Environment.LOCAL
    assert settings.db_host == "postgres"
