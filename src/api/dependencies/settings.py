"""
FastAPI Depends로 주입하는 API 설정을 프로세스에서 한 번만 읽어 재사용한다.
"""

from functools import lru_cache

from api.config import Settings, load_settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    현재 실행 환경의 설정을 한 번 읽고 프로세스에서 재사용한다.

    :return: 프로세스에서 재사용하는 현재 환경의 설정.
    """

    return load_settings()
