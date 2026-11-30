"""
비밀번호 해시·로그인 ID·비밀번호 정책·세션 만료·프로젝트 역할 비교 규칙을 검사한다.

DB에 접속하지 않는다. 로그인·잠금·역할 API는 문서 테스트 스택 통합 테스트에서 확인한다.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from api.services.accounts import (
    AccountError,
    check_password_policy,
    hash_password,
    normalize_login,
    session_expired,
    token_digest,
    verify_password,
)
from api.services.projects import as_role, role_allows
from domain.models import UserSession


def test_password_hash_round_trip_and_rejects_tampering() -> None:
    """
    같은 비밀번호는 매번 다른 솔트로 해시되고, 맞는 비밀번호만 통과하며, 형식이 틀린 해시는 거짓인지
    확인한다.

    :return: 없음.
    """

    first = hash_password("correct horse battery")
    second = hash_password("correct horse battery")

    assert first != second and first.startswith("scrypt$32768$8$1$")
    assert verify_password("correct horse battery", first)
    assert not verify_password("correct horse batterY", first)
    assert not verify_password("correct horse battery", "plain-text")
    assert not verify_password("correct horse battery", "scrypt$1$1$1$!!$!!")


def test_login_and_password_policy() -> None:
    """
    로그인 ID는 소문자로 정규화하고 허용 문자·길이만 받으며, 비밀번호는 12~128자인지 확인한다.

    :return: 없음.
    """

    assert normalize_login("  Kim.Admin_01 ") == "kim.admin_01"
    for invalid in ("ab", "한글아이디", "a b c", "x" * 65, "admin@example"):
        with pytest.raises(AccountError) as error:
            normalize_login(invalid)

        assert error.value.code == "INVALID_LOGIN"

    check_password_policy("x" * 12)
    for invalid in ("x" * 11, "x" * 129):
        with pytest.raises(AccountError):
            check_password_policy(invalid)


def test_session_idle_and_absolute_expiry() -> None:
    """
    마지막 사용 뒤 8시간 또는 절대 만료 시각에 닿으면 만료인지 확인한다.

    :return: 없음.
    """

    now = datetime(2026, 11, 24, 12, tzinfo=UTC)
    record = UserSession(
        id=UUID(int=1),
        token_hash=token_digest("token"),
        csrf_token="c",
        user_id=UUID(int=2),
        created_at=now - timedelta(days=1),
        last_seen_at=now - timedelta(hours=1),
        expires_at=now + timedelta(days=6),
    )

    idle_timeout = timedelta(hours=8)
    assert not session_expired(record, now, idle_timeout)
    record.last_seen_at = now - idle_timeout
    assert session_expired(record, now, idle_timeout)
    assert not session_expired(record, now, timedelta(hours=9))
    record.last_seen_at = now
    record.expires_at = now
    assert session_expired(record, now, idle_timeout)
    assert len(token_digest("token")) == 64 and token_digest("token") != "token"


def test_project_role_order() -> None:
    """
    viewer < member < admin 순서로 허용하고 정의 밖 역할은 거부하는지 확인한다.

    :return: 없음.
    """

    assert role_allows("admin", "member") and role_allows("member", "member")
    assert not role_allows("viewer", "member") and not role_allows("member", "admin")
    assert as_role("viewer") == "viewer"

    with pytest.raises(ValueError):
        as_role("owner")
