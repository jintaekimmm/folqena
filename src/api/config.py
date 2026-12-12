"""
API 프로세스 전용 설정(허용 호스트·화면 위치·세션 쿠키·검색·답변·Gateway)을 공통 설정에 더해 읽는다.

값 검증에 실패하면 pydantic.ValidationError로 시작을 멈추며, 비밀 값은 오류 메시지에 넣지 않는다.
"""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator

from domain.common.config import Environment, settings_source
from domain.common.config import Settings as CommonSettings


class Settings(CommonSettings):
    """
    공통 설정에 HTTP 정책·화면·검색·답변·Gateway 설정을 더한 API 설정이다.
    """

    allowed_hosts: list[str] = Field(min_length=1)
    # 빌드한 관리·채팅 화면(index.html·assets/) 위치. runtime 이미지는 /app/web에 복사한다.
    web_root: Path = Path("/app/web")
    # 세션 쿠키 Secure 속성. HTTPS 프록시 뒤에서는 켜 둔다(운영 필수). 내부 HTTP 검사에서만 끈다.
    session_cookie_secure: bool = True
    # 인증된 프로젝트의 chunk 검색 API(/api/search). 켜면 OpenSearch 접속 설정이 필요하다.
    search_enabled: bool = False
    # 같은 질문의 임베딩을 API 프로세스 메모리에 보관하는 개수(벡터 하나 약 4KB). 0이면 끄고
    # OpenSearch가 매번 질문 임베딩을 만든다.
    search_query_cache_size: int = Field(default=1024, ge=0, le=100_000)
    # 검색 결과를 근거로 답하는 API(/api/answers). 켜면 검색과 모델 Gateway 설정이 필요하다.
    answers_enabled: bool = False
    gateway_host: str = Field(default="", max_length=253, pattern=r"^[a-zA-Z0-9.-]*$")
    gateway_port: int = Field(default=4000, ge=1, le=65535)
    gateway_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    # 서버 기본 답변 모델의 Gateway 공개 이름. env로 기본 모델(GATEWAY_UPSTREAM_MODEL)을 정했을 때만
    # compose가 `local-chat`을 넣는다. 비어 있으면 시스템 관리자가 웹에서 모델을 고를 때까지
    # 답변 모델이 없고, 채팅은 근거 문단만 보여 준다.
    gateway_model: str = Field(default="", max_length=64, pattern=r"^[a-zA-Z0-9._-]*$")
    # 시스템 관리자가 고른 답변 모델을 Gateway에 등록할 때만 쓰는 Gateway 관리자 키.
    # 비우면 답변 모델 변경 API가 꺼진다(404).
    gateway_master_key: SecretStr = Field(default=SecretStr(""), repr=False)
    # 배포 정책: 외부 모델 제공자 선택 허용 여부. 웹에서 바꿀 수 없다(Gateway와 같은 값).
    gateway_allow_external_upstream: bool = False
    # 답변 방식 기본값. agentic은 모델이 검색을 반복해 근거를 고른다(관리자가 웹에서 바꿀 수 있다).
    answer_mode: Literal["rag", "agentic"] = "rag"

    @model_validator(mode="after")
    def validate_http_policy(self) -> Self:
        """
        세션 쿠키·문서·검색·답변 API의 필수 설정이 있는지 검증한다.

        허용 호스트는 `*`(모든 주소)도 받는다.
        접속 도메인을 정했으면 그 이름만 적어 Host 헤더를 제한할 수 있다.

        :return: HTTP 정책 검증을 마친 API 설정 객체 자신.
        :raises ValueError: 운영 환경에서 세션 쿠키 Secure가 꺼진 경우,
            검색 API에 문서 API나 OpenSearch 주소가 없는 경우, 답변 API에 검색 API나
            Gateway 주소·호출 키가 없는 경우, 답변 API가 켜졌는데 Gateway 관리자 키가 짧거나
            호출 키와 같은 경우. 답변이 꺼져 있으면 관리자 키는 검사하지 않고 쓰지 않는다.
        """

        if self.environment == Environment.PRODUCTION and not self.session_cookie_secure:
            raise ValueError("SESSION_COOKIE_SECURE_REQUIRED")

        if self.search_enabled and not (self.documents_enabled and self.opensearch_host):
            raise ValueError("SEARCH_API_CONFIGURATION_REQUIRED")

        if self.answers_enabled and not (
            self.search_enabled
            and self.gateway_host
            and len(self.gateway_api_key.get_secret_value()) >= 32
        ):
            raise ValueError("ANSWER_API_CONFIGURATION_REQUIRED")

        # 답변이 꺼져 있으면 Gateway 관리자 키는 쓰지 않는다(답변 모델 관리 API도 꺼진다).
        # 준비 도구가 키를 미리 만들어 두어도 검색 전용 배포가 시작되도록 거부하지 않는다.
        master_key = self.gateway_master_key.get_secret_value()
        if (
            self.answers_enabled
            and master_key
            and (len(master_key) < 32 or master_key == self.gateway_api_key.get_secret_value())
        ):
            raise ValueError("ADMIN_API_CONFIGURATION_REQUIRED")

        return self


def load_settings(directory: Path | None = None) -> Settings:
    """
    공통 환경·DB 설정에 API 전용 HTTP 설정을 함께 적용한다.

    :param directory: 환경 파일을 찾을 디렉터리. None이면 현재 작업 디렉터리를 사용한다.
    :return: 선택된 환경 파일과 프로세스 환경변수를 적용한 API 설정.
    :raises ValueError: APP_ENV가 지원하는 실행 환경 이름이 아닌 경우.
    :raises pydantic.ValidationError: 공통 또는 HTTP 설정 검증에 실패한 경우.
    """

    environment, dotenv = settings_source(directory)

    return Settings(environment=environment, _env_file=dotenv, _env_file_encoding="utf-8")
