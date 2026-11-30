"""
검색이 실제로 응답할 수 있는지 확인하는 운영 명령이다.

`docker/doctor`가 API 컨테이너 안에서 실행한다. 검색 API와 같은 방식으로 의미(벡터) 검색 요청을
한 번 보낸다. 대상은 존재하지 않는 임의 프로젝트라 결과는 항상 0건이지만, 질의를 임베딩하려면
OpenSearch에 임베딩 모델이 배포돼 있어야 한다. 그래서 OpenSearch가 막 시작해 모델을 다시 올리는
중이면 실패한다.

출력과 종료 코드: 검색이 꺼져 있으면 `disabled`·0, 응답하면 `ready`·0,
실패하면 고정 오류 코드(`SEARCH_UNAVAILABLE` 또는 `SEARCH_REJECTED`)·1.
문서 내용은 읽거나 출력하지 않는다.
"""

import asyncio
import sys
from uuid import uuid4

from api.config import load_settings
from api.services.search import build_search_body
from domain.search.chunk_index import CHUNK_INDEX_ALIAS
from domain.search.client import SearchClient, SearchRejected, SearchUnavailable

PROBE_QUERY = "readiness probe"


async def probe() -> str:
    """
    임의 프로젝트로 벡터 검색을 한 번 보내 결과 상태를 돌려준다.

    :return: `disabled`, `ready`, `SEARCH_UNAVAILABLE`, `SEARCH_REJECTED` 중 하나.
    """

    settings = load_settings()
    if not settings.search_enabled:
        return "disabled"

    client = SearchClient(settings)
    try:
        await client.search(CHUNK_INDEX_ALIAS, build_search_body(PROBE_QUERY, "vector", uuid4()))
    except SearchUnavailable:
        return "SEARCH_UNAVAILABLE"
    except SearchRejected:
        return "SEARCH_REJECTED"
    finally:
        await client.close()

    return "ready"


def main() -> int:
    """
    검사를 실행하고 결과를 한 줄로 출력한다.

    :return: 종료 코드(준비됨·꺼짐 0, 실패 1).
    """

    result = asyncio.run(probe())
    print(result)

    return 0 if result in ("ready", "disabled") else 1


if __name__ == "__main__":
    sys.exit(main())
