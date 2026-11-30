"""
APP_ENV로 선택한 환경 파일과 프로세스 환경변수에서 API·워커 공통 설정을 읽는다.

LOCAL은 .env.local, DEVELOPMENT는 .env.dev, PRODUCTION은 .env를 선택한다.
APP_ENV를 지정하지 않으면 PRODUCTION을 사용하며, 다른 환경 파일로 대체하지 않는다.
같은 설정이 파일과 프로세스 환경변수에 모두 있으면 프로세스 환경변수 값을 사용한다.
"""

import os
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Environment(StrEnum):
    """
    실행 환경 이름. 환경마다 다른 env 파일을 읽는다(ENV_FILES).
    """

    LOCAL = "LOCAL"
    DEVELOPMENT = "DEVELOPMENT"
    PRODUCTION = "PRODUCTION"


ENV_FILES = {
    Environment.LOCAL: ".env.local",
    Environment.DEVELOPMENT: ".env.dev",
    Environment.PRODUCTION: ".env",
}


class Settings(BaseSettings):
    """
    API와 worker가 함께 쓰는 설정(DB 연결·시간 제한·heartbeat 등)이다.
    """

    model_config = SettingsConfigDict(
        extra="ignore",
        hide_input_in_errors=True,
    )

    environment: Environment = Environment.PRODUCTION
    db_host: str = Field(min_length=1, max_length=253)
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = Field(default="folqena", pattern=r"^[a-z][a-z0-9_]{0,62}$")
    db_username: str = Field(default="folqena_app", pattern=r"^[a-z][a-z0-9_]{0,62}$")
    db_password: SecretStr = Field(min_length=24, repr=False)
    db_pool_size: int = Field(default=5, ge=1, le=20)
    db_timeout_seconds: int = Field(default=5, ge=1, le=30)
    heartbeat_interval_seconds: int = Field(default=10, ge=1, le=60)
    heartbeat_max_age_seconds: int = Field(default=45, ge=5, le=300)

    documents_enabled: bool = False
    s3_host: str = Field(default="", pattern=r"^[a-zA-Z0-9.-]*$")
    s3_port: int = Field(default=3900, ge=1, le=65535)
    s3_use_tls: bool = False
    s3_region: str = "garage"
    s3_bucket: str = Field(default="", pattern=r"^[a-z0-9-]*$")
    s3_access_key_id: SecretStr = Field(default=SecretStr(""), repr=False)
    s3_secret_access_key: SecretStr = Field(default=SecretStr(""), repr=False)
    document_result_max_bytes: int = Field(default=8 * 1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    # 삭제한 프로젝트의 파일·색인·문서 행을 worker가 지우기 전 기다리는 시간.
    # 지나도 lease가 남은 분석 중 문서가 있으면 worker가 정리를 미룬다(worker.project_purge).
    project_purge_delay_seconds: int = Field(default=900, ge=1, le=7 * 24 * 3600)

    # 파싱 결과를 청킹해 OpenSearch에 색인하는 worker 작업. 켜면 접속·토크나이저 설정이 필요하다.
    search_indexing_enabled: bool = False
    opensearch_host: str = Field(default="", max_length=253, pattern=r"^[a-zA-Z0-9.-]*$")
    opensearch_port: int = Field(default=9200, ge=1, le=65535)
    opensearch_client_certs_dir: Path = Path("/run/search-client")
    search_tokenizer_path: Path = Path("/search-models/bge-m3/tokenizer.json")

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        """
        API와 워커가 공유하는 heartbeat 만료 간격과 문서·색인 작업의 필수 설정을 검증한다.

        :return: 처리 정책 검증을 마친 설정 객체 자신.
        :raises ValueError: heartbeat 만료 시간이 기록 간격에 비해 너무 짧은 경우, 문서 처리에
            저장소 설정이 없는 경우, 색인 작업에 문서 처리나 OpenSearch 주소가 없는 경우.
        """

        if self.heartbeat_max_age_seconds <= self.heartbeat_interval_seconds * 2:
            raise ValueError("heartbeat max age must exceed twice its interval")

        if self.documents_enabled and not all(
            (
                self.s3_host,
                self.s3_bucket,
                self.s3_access_key_id.get_secret_value(),
                self.s3_secret_access_key.get_secret_value(),
            )
        ):
            raise ValueError("DOCUMENT_STORAGE_CONFIGURATION_REQUIRED")

        if self.search_indexing_enabled and not (self.documents_enabled and self.opensearch_host):
            raise ValueError("SEARCH_INDEXING_CONFIGURATION_REQUIRED")

        return self

    def database_url(self) -> URL:
        """
        DB 호스트·포트·계정·비밀번호·DB 이름으로 SQLAlchemy URL 객체를 생성한다.

        :return: 비밀번호를 DSN 문자열에 직접 붙이지 않고 보관하는 SQLAlchemy URL 객체.
        """

        return URL.create(
            "postgresql+asyncpg",
            username=self.db_username,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )


def load_settings(directory: Path | None = None) -> Settings:
    """
    실행 환경에 해당하는 설정 파일 하나만 읽고 환경변수를 우선 적용한다.

    APP_ENV는 프로세스 환경변수로 지정하며 서로 다른 환경 파일을 합치거나 대체하지 않는다.

    :param directory: 환경 파일을 찾을 디렉터리. None이면 현재 작업 디렉터리를 사용한다.
    :return: 선택한 파일과 프로세스 환경변수를 적용한 설정.
    :raises ValueError: APP_ENV가 지원하는 실행 환경 이름이 아닌 경우.
    :raises pydantic.ValidationError: 필수 설정이 없거나 설정값이 정책을 위반한 경우.
    """

    environment, dotenv = settings_source(directory)

    return Settings(environment=environment, _env_file=dotenv, _env_file_encoding="utf-8")


def settings_source(directory: Path | None = None) -> tuple[Environment, Path]:
    """
    실행 환경과 해당 환경에서 사용할 설정 파일 경로를 결정한다.

    :param directory: 환경 파일을 찾을 디렉터리. None이면 현재 작업 디렉터리를 사용한다.
    :return: 실행 환경과 선택된 환경 파일 경로.
    :raises ValueError: APP_ENV가 지원하는 실행 환경 이름이 아닌 경우.
    """

    environment = Environment(os.environ.get("APP_ENV", "PRODUCTION"))
    root = directory if directory is not None else Path.cwd()

    return environment, root / ENV_FILES[environment]
