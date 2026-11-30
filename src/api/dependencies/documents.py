"""
문서 API의 S3 접근 도구와 미리보기 렌더 동시 실행 제한을 제공한다.
"""

import asyncio
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPBearer

from api.config import Settings
from api.dependencies.settings import get_settings
from domain.common.storage import ObjectStorage

bearer = HTTPBearer(auto_error=False)


def get_storage(settings: Annotated[Settings, Depends(get_settings)]) -> ObjectStorage:
    """
    요청별 객체 접근 도구를 제공한다. 관리자 토큰은 사용하지 않는다.

    :param settings: bucket과 제한된 S3 키를 포함한 설정.
    :return: 비동기 객체 저장소 도구.
    """

    return ObjectStorage(settings)


@lru_cache
def get_preview_limiter() -> asyncio.Semaphore:
    """
    API 프로세스당 PDF 미리보기 렌더를 한 개로 제한한다.

    :return: 요청 취소/오류 시에도 호출자가 해제해야 하는 세마포어.
    """

    return asyncio.Semaphore(1)
