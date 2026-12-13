"""
API와 worker가 함께 쓰는 비동기 DB 엔진 생성과, 코드가 기대하는 schema revision 이름.
"""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from domain.common.config import Settings

SCHEMA_REVISION = "0003_document_parse_progress"


def create_database_engine(settings: Settings, pool_size: int | None = None) -> AsyncEngine:
    """
    연결 수와 대기 시간을 제한하고 SQL 오류에서 매개변수 값을 숨기는 DB 엔진을 생성한다.

    엔진의 종료 시 dispose는 호출자가 책임진다.

    :param settings: 현재 실행 환경의 검증된 설정.
    :param pool_size: 연결 풀 크기. None이면 설정의 db_pool_size를 쓴다.
    :return: 연결 수와 제한 시간을 적용한 새 비동기 DB 엔진.
    """

    return create_async_engine(
        settings.database_url(),
        pool_pre_ping=True,
        pool_size=pool_size if pool_size is not None else settings.db_pool_size,
        max_overflow=0,
        pool_timeout=settings.db_timeout_seconds,
        hide_parameters=True,
        connect_args={
            "timeout": settings.db_timeout_seconds,
            "command_timeout": settings.db_timeout_seconds,
            "server_settings": {"application_name": "folqena"},
        },
    )
