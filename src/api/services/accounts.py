"""
비밀번호 해시·로그인 확인·잠금·로그인 세션·사용자 계정 변경·감사 기록을 처리한다.

- 비밀번호: 표준 라이브러리 scrypt(N=2^15, r=8, p=1, 솔트 16바이트). 해시 계산은 CPU를 쓰므로
  스레드에서 실행해 API 이벤트 루프를 막지 않는다. 길이 12~128자.
- 잠금: 연속 5회 실패하면 15분 동안 같은 계정 로그인을 거부한다. 없는 계정도 같은 시간이
  걸리도록 고정 해시와 비교한다.
- 세션: 쿠키 토큰(32바이트 난수)은 SHA-256 해시만 저장한다. 마지막 사용 뒤 8시간, 로그인 뒤 7일이
  지나면 만료된다. 마지막 사용 시각은 1분에 한 번만 갱신한다.
- 감사 기록 detail에는 비밀번호·토큰을 넣지 않는다.
"""

import asyncio
import base64
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.common.system_settings import SecuritySettings, load_system_settings
from domain.models import AuditEvent, User, UserSession

SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
SCRYPT_KEY_BYTES = 32
SALT_BYTES = 16

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
LOGIN_PATTERN = re.compile(r"^[a-z0-9._-]{3,64}$")

# 로그인 실패 잠금 횟수·잠금 시간·유휴 로그아웃·최대 로그인 유지는
# 관리 화면의 시스템 설정(보안)에서 읽는다(current_security).
LAST_SEEN_UPDATE_INTERVAL = timedelta(minutes=1)


class AccountError(Exception):
    """
    계정 변경을 거부한 이유(고정 오류 코드)를 담는다.
    """

    def __init__(self, code: str) -> None:
        """
        거부 코드를 저장한다.

        :param code: 고정 오류 코드(예: LOGIN_TAKEN).
        :return: 없음.
        """

        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class NewSession:
    """
    새로 만든 로그인 세션의 쿠키 토큰 원문·CSRF 토큰·만료 시각이다.
    토큰 원문은 응답 쿠키로만 보낸다.
    """

    token: str
    csrf_token: str
    expires_at: datetime


def hash_password(password: str) -> str:
    """
    비밀번호를 scrypt로 해시해 `scrypt$N$r$p$솔트$해시`(base64) 문자열로 만든다.

    :param password: 원문 비밀번호.
    :return: 저장할 해시 문자열.
    """

    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_KEY_BYTES,
    )
    salt_text = base64.b64encode(salt).decode()
    digest_text = base64.b64encode(digest).decode()

    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_text}${digest_text}"


def verify_password(password: str, stored: str) -> bool:
    """
    비밀번호가 저장된 해시와 같은지 상수 시간 비교로 확인한다. 형식이 틀린 해시는 거짓이다.

    :param password: 원문 비밀번호.
    :param stored: hash_password가 만든 문자열.
    :return: 일치하면 참.
    """

    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False

    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4], validate=True)
        expected = base64.b64decode(parts[5], validate=True)
    except ValueError:
        return False

    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=len(expected)
    )

    return secrets.compare_digest(digest, expected)


@lru_cache(maxsize=1)
def dummy_hash() -> str:
    """
    없는 계정 로그인에도 같은 계산 시간을 쓰기 위한 고정 해시를 한 번 만든다.

    :return: 임의 비밀번호의 해시.
    """

    return hash_password(secrets.token_urlsafe(16))


async def hash_password_in_thread(password: str) -> str:
    """
    비밀번호 해시를 스레드에서 계산한다(hashlib.scrypt는 계산 중 GIL을 놓는다).

    :param password: 원문 비밀번호.
    :return: 저장할 해시 문자열.
    """

    return await asyncio.to_thread(hash_password, password)


async def verify_password_in_thread(password: str, stored: str) -> bool:
    """
    비밀번호 확인을 스레드에서 계산한다.

    :param password: 원문 비밀번호.
    :param stored: 저장된 해시.
    :return: 일치하면 참.
    """

    return await asyncio.to_thread(verify_password, password, stored)


def normalize_login(raw: str) -> str:
    """
    로그인 ID를 앞뒤 공백 제거·소문자로 바꾼다.

    :param raw: 입력한 로그인 ID.
    :return: 정규화한 로그인 ID.
    :raises AccountError: 3~64자의 영문 소문자·숫자·`.`·`_`·`-`가 아닌 경우(INVALID_LOGIN).
    """

    login = raw.strip().lower()
    if not LOGIN_PATTERN.fullmatch(login):
        raise AccountError("INVALID_LOGIN")

    return login


def check_password_policy(password: str) -> None:
    """
    비밀번호 길이 정책(12~128자)을 확인한다.

    :param password: 새 비밀번호.
    :return: 없음.
    :raises AccountError: 길이가 범위 밖인 경우(WEAK_PASSWORD).
    """

    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise AccountError("WEAK_PASSWORD")


def token_digest(token: str) -> str:
    """
    세션 토큰을 저장·조회용 SHA-256 16진 문자열로 바꾼다.

    :param token: 쿠키 토큰 원문.
    :return: 64자 16진 해시.
    """

    return hashlib.sha256(token.encode()).hexdigest()


def add_audit(
    session: AsyncSession,
    actor_user_id: UUID | None,
    action: str,
    project_id: UUID | None = None,
    target_user_id: UUID | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """
    감사 기록 한 건을 세션에 더한다. commit은 호출자가 한다.

    :param session: 요청별 DB 세션.
    :param actor_user_id: 변경한 사용자(없으면 관리 명령·로그인 실패 등).
    :param action: 고정 동작 이름(예: user.created).
    :param project_id: 관련 프로젝트.
    :param target_user_id: 대상 사용자.
    :param detail: 비밀이 아닌 추가 정보(역할·이름 등).
    :return: 없음.
    """

    session.add(
        AuditEvent(
            id=uuid4(),
            actor_user_id=actor_user_id,
            action=action,
            project_id=project_id,
            target_user_id=target_user_id,
            detail=detail or {},
            created_at=datetime.now(UTC),
        )
    )


async def authenticate(session: AsyncSession, raw_login: str, password: str) -> User:
    """
    로그인 ID·비밀번호를 확인하고 실패 횟수·잠금을 갱신한다. 결과는 감사 기록에 남기고 commit한다.

    :param session: 요청별 DB 세션.
    :param raw_login: 입력한 로그인 ID.
    :param password: 입력한 비밀번호.
    :return: 확인된 활성 사용자.
    :raises AccountError: 잠긴 계정(ACCOUNT_LOCKED), 그 밖의 실패(INVALID_CREDENTIALS). 없는
        계정·비활성 계정·틀린 비밀번호는 같은 코드다.
    """

    now = datetime.now(UTC)
    security = await current_security(session)
    login = raw_login.strip().lower()
    user = await session.scalar(select(User).where(User.login == login).with_for_update())

    if user is None:
        await verify_password_in_thread(password, dummy_hash())
        add_audit(session, None, "login.failed", detail={"reason": "unknown_login"})
        await session.commit()
        raise AccountError("INVALID_CREDENTIALS")

    if user.locked_until is not None and user.locked_until > now:
        add_audit(
            session, None, "login.failed", target_user_id=user.id, detail={"reason": "locked"}
        )
        await session.commit()
        raise AccountError("ACCOUNT_LOCKED")

    matched = await verify_password_in_thread(password, user.password_hash)
    if matched and not user.is_active:
        add_audit(
            session, None, "login.failed", target_user_id=user.id, detail={"reason": "inactive"}
        )
        await session.commit()
        raise AccountError("INVALID_CREDENTIALS")

    if not matched:
        user.failed_logins += 1
        reason = "wrong_password"
        if user.failed_logins >= security.login_max_failures:
            user.locked_until = now + timedelta(minutes=security.login_lock_minutes)
            user.failed_logins = 0
            reason = "locked_now"

        add_audit(session, None, "login.failed", target_user_id=user.id, detail={"reason": reason})
        await session.commit()
        raise AccountError("INVALID_CREDENTIALS")

    user.failed_logins = 0
    user.locked_until = None
    add_audit(session, user.id, "login.succeeded", target_user_id=user.id)
    await session.commit()

    return user


async def current_security(session: AsyncSession) -> SecuritySettings:
    """
    관리 화면의 로그인 보안 설정(실패 잠금·세션 유지)을 읽는다.

    :param session: 요청별 DB 세션(읽기만 한다).
    :return: 현재 보안 설정. 설정 행이 없으면 기본값(5번·15분·8시간·7일).
    """

    values, _ = await load_system_settings(session)

    return values.security


async def create_session(session: AsyncSession, user_id: UUID) -> NewSession:
    """
    로그인 세션을 만들고 commit한다. 토큰 원문은 저장하지 않는다.

    절대 만료 시각은 지금 보안 설정의 최대 로그인 유지 기간으로 정하고 세션에 저장한다.

    :param session: 요청별 DB 세션.
    :param user_id: 로그인한 사용자.
    :return: 쿠키 토큰·CSRF 토큰·절대 만료 시각.
    """

    now = datetime.now(UTC)
    security = await current_security(session)
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    expires_at = now + timedelta(days=security.session_max_days)
    session.add(
        UserSession(
            id=uuid4(),
            token_hash=token_digest(token),
            csrf_token=csrf_token,
            user_id=user_id,
            created_at=now,
            last_seen_at=now,
            expires_at=expires_at,
        )
    )
    await session.commit()

    return NewSession(token=token, csrf_token=csrf_token, expires_at=expires_at)


def session_expired(record: UserSession, now: datetime, idle_timeout: timedelta) -> bool:
    """
    세션이 절대 만료(로그인 때 정한 expires_at) 또는 유휴 만료에 닿았는지 판단한다.

    :param record: 저장된 세션.
    :param now: 현재 시각.
    :param idle_timeout: 활동이 없으면 로그아웃하는 시간(보안 설정의 유휴 로그아웃).
    :return: 만료면 참.
    """

    return record.expires_at <= now or record.last_seen_at + idle_timeout <= now


async def find_session(session: AsyncSession, token: str) -> tuple[UserSession, User] | None:
    """
    쿠키 토큰으로 유효한 세션과 활성 사용자를 찾는다. 만료된 세션은 지우고, 마지막 사용 시각은
    1분이 지났을 때만 갱신해 commit한다.

    :param session: 요청별 DB 세션.
    :param token: 쿠키 토큰 원문.
    :return: (세션, 사용자). 없거나 만료·비활성이면 None.
    """

    now = datetime.now(UTC)
    row = (
        await session.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.token_hash == token_digest(token))
        )
    ).first()

    if row is None:
        return None

    record, user = row.tuple()
    security = await current_security(session)
    if session_expired(record, now, timedelta(hours=security.session_idle_hours)):
        await session.delete(record)
        await session.commit()
        return None

    if not user.is_active:
        return None

    if now - record.last_seen_at >= LAST_SEEN_UPDATE_INTERVAL:
        record.last_seen_at = now
        await session.commit()

    return record, user


async def revoke_session(session: AsyncSession, session_id: UUID) -> None:
    """
    세션 한 개를 지우고 commit한다(로그아웃).

    :param session: 요청별 DB 세션.
    :param session_id: 지울 세션.
    :return: 없음.
    """

    await session.execute(delete(UserSession).where(UserSession.id == session_id))
    await session.commit()


async def revoke_user_sessions(
    session: AsyncSession, user_id: UUID, keep_session_id: UUID | None = None
) -> None:
    """
    사용자의 세션을 지운다(비밀번호 변경·비활성화). commit은 호출자가 한다.

    :param session: 요청별 DB 세션.
    :param user_id: 대상 사용자.
    :param keep_session_id: 남길 세션(본인이 비밀번호를 바꾼 현재 세션). 없으면 모두 지운다.
    :return: 없음.
    """

    statement = delete(UserSession).where(UserSession.user_id == user_id)
    if keep_session_id is not None:
        statement = statement.where(UserSession.id != keep_session_id)

    await session.execute(statement)


async def create_user(
    session: AsyncSession,
    raw_login: str,
    display_name: str,
    password: str,
    is_system_admin: bool,
    actor_user_id: UUID | None,
) -> User:
    """
    새 활성 계정을 만들고 감사 기록과 함께 commit한다.

    :param session: 요청별 DB 세션.
    :param raw_login: 로그인 ID(소문자로 저장).
    :param display_name: 표시 이름.
    :param password: 초기 비밀번호.
    :param is_system_admin: 시스템 관리자 여부.
    :param actor_user_id: 만든 사용자(관리 명령이면 None).
    :return: 만든 사용자.
    :raises AccountError: 로그인 ID 형식(INVALID_LOGIN)·비밀번호 정책(WEAK_PASSWORD)·중복
        (LOGIN_TAKEN).
    """

    login = normalize_login(raw_login)
    check_password_policy(password)
    existing = await session.scalar(select(User.id).where(User.login == login))

    if existing is not None:
        raise AccountError("LOGIN_TAKEN")

    now = datetime.now(UTC)
    user = User(
        id=uuid4(),
        login=login,
        display_name=display_name.strip(),
        password_hash=await hash_password_in_thread(password),
        is_active=True,
        is_system_admin=is_system_admin,
        failed_logins=0,
        locked_until=None,
        created_at=now,
        updated_at=now,
    )
    session.add(user)
    add_audit(
        session,
        actor_user_id,
        "user.created",
        target_user_id=user.id,
        detail={"login": login, "is_system_admin": is_system_admin},
    )
    await session.commit()

    return user


async def active_admin_count(session: AsyncSession) -> int:
    """
    활성 시스템 관리자 수를 센다.

    :param session: 요청별 DB 세션.
    :return: 활성 시스템 관리자 수.
    """

    count = await session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.is_system_admin.is_(True), User.is_active.is_(True))
    )
    return count or 0


async def update_user(
    session: AsyncSession,
    user: User,
    actor_user_id: UUID,
    display_name: str | None,
    is_active: bool | None,
    is_system_admin: bool | None,
) -> User:
    """
    계정의 표시 이름·활성 여부·시스템 관리자 여부를 바꾸고 commit한다. 비활성화하면 세션을 지운다.

    :param session: 요청별 DB 세션.
    :param user: 대상 사용자.
    :param actor_user_id: 바꾼 시스템 관리자.
    :param display_name: 새 표시 이름(바꾸지 않으면 None).
    :param is_active: 새 활성 여부(바꾸지 않으면 None).
    :param is_system_admin: 새 관리자 여부(바꾸지 않으면 None).
    :return: 바뀐 사용자.
    :raises AccountError: 마지막 활성 시스템 관리자를 비활성화하거나 관리자에서 빼는 경우
        (LAST_SYSTEM_ADMIN).
    """

    removes_admin = (
        user.is_system_admin and user.is_active and (is_active is False or is_system_admin is False)
    )
    if removes_admin and await active_admin_count(session) <= 1:
        raise AccountError("LAST_SYSTEM_ADMIN")

    changes: dict[str, Any] = {}
    if display_name is not None:
        user.display_name = display_name.strip()
        changes["display_name"] = user.display_name

    if is_active is not None:
        user.is_active = is_active
        changes["is_active"] = is_active

    if is_system_admin is not None:
        user.is_system_admin = is_system_admin
        changes["is_system_admin"] = is_system_admin

    user.updated_at = datetime.now(UTC)

    if is_active is False:
        await revoke_user_sessions(session, user.id)

    add_audit(session, actor_user_id, "user.updated", target_user_id=user.id, detail=changes)
    await session.commit()

    return user


async def set_password(
    session: AsyncSession,
    user: User,
    password: str,
    actor_user_id: UUID | None,
    keep_session_id: UUID | None,
) -> None:
    """
    비밀번호를 바꾸고 잠금을 풀며, 남길 세션을 뺀 사용자 세션을 지우고 commit한다.

    :param session: 요청별 DB 세션.
    :param user: 대상 사용자.
    :param password: 새 비밀번호.
    :param actor_user_id: 바꾼 사용자(본인 또는 시스템 관리자).
    :param keep_session_id: 남길 세션(본인 변경이면 현재 세션, 관리자 재설정이면 None).
    :return: 없음.
    :raises AccountError: 비밀번호 정책 위반(WEAK_PASSWORD).
    """

    check_password_policy(password)
    user.password_hash = await hash_password_in_thread(password)
    user.failed_logins = 0
    user.locked_until = None
    user.updated_at = datetime.now(UTC)
    await revoke_user_sessions(session, user.id, keep_session_id)
    action = "password.changed" if actor_user_id == user.id else "password.reset"
    add_audit(session, actor_user_id, action, target_user_id=user.id)
    await session.commit()
