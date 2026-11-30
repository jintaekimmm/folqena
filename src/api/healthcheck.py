"""
Docker healthcheck에서 API 응답 또는 현재 워커의 heartbeat 기록을 검사한다.

api 인자는 http://127.0.0.1:8000/health의 HTTP 200 응답을 확인한다.
worker 인자는 현재 컨테이너의 호스트명으로 등록된 heartbeat가 설정된 만료 시간 안에 있는지 확인한다.
검사를 통과하면 종료 코드 0, 검사 실패·예외·잘못된 인자는 종료 코드 1로 종료한다.
검사 결과나 잡힌 예외의 메시지·스택 트레이스를 출력하는 코드는 없다.
"""

import asyncio
import socket
import sys
import urllib.request

from sqlalchemy import text

from api.config import load_settings
from domain.common.config import load_settings as load_common_settings
from domain.common.database import create_database_engine


def health_host(allowed_hosts: list[str]) -> str:
    """
    상태 검사 요청에 넣을 Host 헤더 값을 고른다.

    허용 호스트의 첫 주소를 쓰되, `*`(모든 주소 허용)이면 실제 주소가 아니므로 localhost를 쓴다.

    :param allowed_hosts: API 설정의 허용 호스트 목록.
    :return: Host 헤더 값.
    """

    first = allowed_hosts[0]
    if first == "*":
        return "localhost"

    return first


async def worker_healthy() -> bool:
    """
    현재 컨테이너의 heartbeat가 만료되지 않았는지 DB에서 확인한 뒤 연결 풀을 정리한다.

    :return: 현재 호스트명의 마지막 기록이 HEARTBEAT_MAX_AGE_SECONDS 이내이면 True.
    """

    settings = load_common_settings()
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
    명령 인자에 따라 API HTTP 응답 또는 워커 heartbeat를 검사해 종료 코드로 결과를 알린다.

    api·worker 외의 인자 또는 검사 중 예외가 발생하면 실패로 처리한다.
    예외 메시지와 스택 트레이스를 출력하지 않는다.

    :return: 없음.
    :raises SystemExit: 검사를 통과하면 0, 실패·예외·잘못된 인자는 1로 종료한다.
    """

    try:
        if sys.argv[1:] == ["worker"]:
            healthy = asyncio.run(worker_healthy())

        elif sys.argv[1:] == ["api"]:
            request = urllib.request.Request(
                "http://127.0.0.1:8000/health",
                headers={"Host": health_host(load_settings().allowed_hosts)},
            )

            with urllib.request.urlopen(request, timeout=3) as result:
                healthy = result.status == 200
        else:
            healthy = False
    except Exception:
        healthy = False

    raise SystemExit(0 if healthy else 1)


if __name__ == "__main__":
    main()
