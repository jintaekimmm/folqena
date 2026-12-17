from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from domain.common.config import Environment, Settings, load_settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    이전 실행 환경의 변수가 설정 파일 선택 검사에 영향을 주지 않도록 제거한다.

    :param monkeypatch: 환경변수와 의존성을 테스트 동안 교체하고 복원할 pytest fixture.
    :return: 없음.
    """

    import os

    for name in list(os.environ):
        if name.startswith("DB_") or name == "APP_ENV":
            monkeypatch.delenv(name)


def write_env(root: Path, name: str, password: str, host: str) -> None:
    """
    설정 선택 검사에 사용할 최소 환경 파일을 임시 경로에 작성한다.

    :param root: 테스트용 환경 파일을 작성할 임시 디렉터리.
    :param name: 작성할 테스트용 환경 파일 이름.
    :param password: 환경 파일에 기록할 테스트 전용 비밀번호.
    :param host: 테스트 환경에서 접속할 DB 호스트 이름.
    :return: 없음.
    """

    (root / name).write_text(
        f"DB_HOST={host}\nDB_PASSWORD={password}\n",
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
    assert settings.db_host == "selected.test"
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
    monkeypatch.setenv("DB_HOST", "override.test")
    settings = load_settings(tmp_path)

    assert settings.environment == Environment.PRODUCTION
    assert settings.db_host == "override.test"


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


def test_unsafe_heartbeat_is_rejected() -> None:
    """
    heartbeat 만료 시간이 기록 간격에 비해 짧으면 거부하는지 검증한다.

    :return: 없음.
    """

    with pytest.raises(ValidationError, match="twice"):
        Settings(
            db_host="postgres",
            db_password=SecretStr("long-test-password-for-testing"),
            heartbeat_interval_seconds=30,
            heartbeat_max_age_seconds=45,
        )


def test_short_secret_is_rejected_without_echo() -> None:
    """
    짧은 비밀번호를 거부하면서 오류에 비밀번호를 노출하지 않는지 검증한다.

    :return: 없음.
    """

    with pytest.raises(ValidationError) as error:
        Settings(db_host="postgres", db_password=SecretStr("sensitive"))

    assert "sensitive" not in str(error.value)
