"""
Docker healthcheck에서 이 컨테이너의 worker가 최근에 heartbeat를 남겼는지 검사한다.

현재 컨테이너의 호스트명으로 등록된 기록이 HEARTBEAT_MAX_AGE_SECONDS 안에 있으면 종료 코드 0,
없거나 DB를 읽지 못하면 1로 종료한다. 예외 메시지와 스택 트레이스는 출력하지 않는다.
"""

import asyncio
import socket

from sqlalchemy import text

from domain.common.config import load_settings
from domain.common.database import create_database_engine


async def worker_healthy() -> bool:
    """
    현재 컨테이너의 heartbeat가 만료되지 않았는지 DB에서 확인한 뒤 연결 풀을 정리한다.

    :return: 현재 호스트명의 마지막 기록이 HEARTBEAT_MAX_AGE_SECONDS 이내이면 True.
    """

    settings = load_settings()
    engine = create_database_engine(settings)

    try:
        async with engine.connect() as connection:
            result = await connection.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM worker_heartbeats WHERE worker_id = :worker_id "
                    "AND last_seen_at > clock_timestamp() - make_interval(secs => :max_age))"
                ),
                {"worker_id": socket.gethostname(), "max_age": settings.heartbeat_max_age_seconds},
            )

            return bool(result)
    finally:
        await engine.dispose()


def main() -> None:
    """
    heartbeat를 검사해 종료 코드로 결과를 알린다.

    :return: 없음.
    :raises SystemExit: 최근 heartbeat가 있으면 0, 없거나 검사에 실패하면 1.
    """

    try:
        healthy = asyncio.run(worker_healthy())
    except Exception:
        healthy = False

    raise SystemExit(0 if healthy else 1)


if __name__ == "__main__":
    main()
