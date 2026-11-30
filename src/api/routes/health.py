"""
프록시·컨테이너 healthcheck가 부르는 `GET /health`.

DB·worker 상태는 보지 않고 API가 응답하는지만 알린다.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/health", tags=["health"])


@router.get("")
async def healthcheck() -> dict[str, str]:
    """
    내부 구성 정보를 공개하지 않고 API 프로세스의 응답 가능 상태만 반환한다.

    DB·스키마·워커 상태를 조회하거나 응답에 포함하지 않는다.

    :return: status가 ok인 단순 JSON 응답.
    """

    return {"status": "ok"}
