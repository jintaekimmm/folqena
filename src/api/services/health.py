"""
DB 연결·schema revision·worker heartbeat로 준비 상태를 판정한다(`api.healthcheck` 명령이 사용).

DB 오류 내용은 결과에 넣지 않고 준비 여부만 돌려준다.
"""

import asyncio
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from domain.common.config import Settings
from domain.common.database import SCHEMA_REVISION


@dataclass(frozen=True)
class Readiness:
    """
    DB 연결·schema revision 일치·최근 worker heartbeat 여부다.
    """

    database: bool
    schema: bool
    worker: bool

    @property
    def ready(self) -> bool:
        """
        DB·스키마·워커가 모두 준비됐는지 판정한다.

        :return: DB·스키마·워커가 모두 준비됐으면 True.
        """

        return self.database and self.schema and self.worker


async def check_readiness(session: AsyncSession, settings: Settings) -> Readiness:
    """
    제한 시간 안에 준비 상태를 조회하고 DB 오류의 상세 내용을 외부에 노출하지 않는다.

    :param session: 현재 요청에서만 사용하는 비동기 DB 세션.
    :param settings: 현재 실행 환경의 검증된 설정.
    :return: 상세 DB 오류를 노출하지 않는 각 구성 요소의 준비 상태.
    """

    database = False
    schema = False

    try:
        async with asyncio.timeout(settings.db_timeout_seconds):
            await session.execute(text("SELECT 1"))
            database = True
            revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
            schema = revision == SCHEMA_REVISION

            if not schema:
                return Readiness(database=True, schema=False, worker=False)

            fresh_worker = await session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM worker_heartbeats "
                    "WHERE last_seen_at > clock_timestamp() - make_interval(secs => :max_age))"
                ),
                {"max_age": settings.heartbeat_max_age_seconds},
            )

            return Readiness(database=True, schema=True, worker=bool(fresh_worker))
    except (SQLAlchemyError, OSError, TimeoutError):
        # SQL이나 인증 정보 대신 외부에 공개해도 되는 상태 값만 반환한다.
        return Readiness(database=database, schema=schema, worker=False)
