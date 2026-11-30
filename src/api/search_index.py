"""
현재 세대의 검색 chunk 인덱스와 검색 alias를 준비하는 명시적 배포 명령이다.

API 시작 시 자동 실행하지 않는다.
`folqena-search-client` 인증서(TLS 상호 인증)로 OpenSearch에 접속해
다음을 순서대로 한다.

1. 세대 인덱스가 없으면 정의대로 만든다. 있으면 `_meta`와 필드 목록이 정의와 같은지 확인한다.
2. 검색 alias가 없으면 세대 인덱스에 연결한다. 다른 세대를 가리키고 있으면 옮기지 않고 그대로 둔다
   (세대 전환은 새 인덱스를 모두 채운 뒤 색인 작업이 한다).
3. 한국어·영어 분석기가 실제 토큰을 만드는지 고정 문구로 확인한다.

인덱스나 문서를 삭제하지 않는다. 정의가 다르거나 요청이 실패하면 오류 코드만 출력하고 종료 코드 1로
끝난다. 응답 본문·인증서 경로는 출력하지 않는다.
"""

import ssl
import sys
from pathlib import Path
from typing import Any

import httpx
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from domain.search.chunk_index import (
    CHUNK_INDEX_ALIAS,
    KOREAN_ENGLISH_ANALYZER,
    chunk_index_definition,
    chunk_index_name,
)

REQUEST_TIMEOUT_SECONDS = 30
# 분석기 확인 문구. 한국어 명사 분리와 영어 소문자 변환을 함께 본다.
ANALYSIS_SAMPLE = "지방세 징수 실적 Annual Revenue"
EXPECTED_ANALYSIS_TOKENS = frozenset({"지방세", "징수", "실적", "annual", "revenue"})


class SearchIndexError(RuntimeError):
    """
    인덱스 준비 실패를 안정적인 오류 코드로 알린다.
    """


class SearchIndexSettings(BaseSettings):
    """
    인덱스 준비 명령이 프로세스 환경변수에서 읽는 OpenSearch 접속 설정이다.

    인증서 디렉터리에는 ca.pem, client.pem, client-key.pem이 있어야 한다.
    """

    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)
    opensearch_host: str = Field(min_length=1, max_length=253, pattern=r"^[a-zA-Z0-9.-]+$")
    opensearch_port: int = Field(default=9200, ge=1, le=65535)
    opensearch_client_certs_dir: Path = Path("/run/search-client")


def create_client(settings: SearchIndexSettings) -> httpx.Client:
    """
    CA 검증과 클라이언트 인증서를 적용한 HTTPS 클라이언트를 만든다. close는 호출자가 한다.

    :param settings: OpenSearch 접속 설정.
    :return: OpenSearch 주소를 기본 URL로 쓰는 HTTP 클라이언트.
    """

    certs = settings.opensearch_client_certs_dir
    context = ssl.create_default_context(cafile=certs / "ca.pem")
    context.load_cert_chain(certs / "client.pem", certs / "client-key.pem")

    return httpx.Client(
        base_url=f"https://{settings.opensearch_host}:{settings.opensearch_port}",
        verify=context,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


def request_json(
    client: httpx.Client, method: str, path: str, body: dict[str, Any] | None = None
) -> tuple[int, dict[str, Any]]:
    """
    JSON 요청을 보내고 상태 코드와 응답 JSON을 반환한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param method: HTTP 메서드.
    :param path: 요청 경로.
    :param body: JSON 본문. 없으면 본문 없이 보낸다.
    :return: 상태 코드와 응답 JSON(본문이 없으면 빈 dict).
    :raises SearchIndexError: 2xx·404가 아닌 응답(SEARCH_REQUEST_FAILED_<상태>).
    """

    response = client.request(method, path, json=body)
    if response.status_code >= 300 and response.status_code != 404:
        raise SearchIndexError(f"SEARCH_REQUEST_FAILED_{response.status_code}")

    payload: dict[str, Any] = response.json() if response.content else {}

    return response.status_code, payload


def ensure_index(client: httpx.Client, name: str, definition: dict[str, Any]) -> str:
    """
    세대 인덱스를 만들거나, 이미 있으면 정의와 같은지 확인한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param name: 세대 인덱스 이름.
    :param definition: 인덱스 생성 요청 본문.
    :return: "created" 또는 "preserved".
    :raises SearchIndexError: 기존 인덱스의 _meta·필드 목록이 정의와 다른 경우
        (SEARCH_INDEX_DEFINITION_MISMATCH).
    """

    status, existing = request_json(client, "GET", f"/{name}/_mapping")
    if status == 404:
        request_json(client, "PUT", f"/{name}", definition)
        return "created"

    mapping = existing[name]["mappings"]
    expected = definition["mappings"]
    same_meta = mapping.get("_meta") == expected["_meta"]
    same_fields = set(mapping.get("properties", {})) == set(expected["properties"])

    if not (same_meta and same_fields):
        raise SearchIndexError("SEARCH_INDEX_DEFINITION_MISMATCH")

    return "preserved"


def ensure_alias(client: httpx.Client, name: str) -> str:
    """
    검색 alias가 없으면 세대 인덱스에 연결한다. 이미 있으면 바꾸지 않는다.

    :param client: OpenSearch HTTP 클라이언트.
    :param name: 세대 인덱스 이름.
    :return: "created", "preserved", 또는 다른 세대를 가리킬 때 "points_to_other_generation".
    """

    # 앱 인증서는 folqena-* 인덱스 권한만 있다.
    # 전체 인덱스가 아닌 세대 인덱스 패턴에서만 찾는다.
    path = f"/{CHUNK_INDEX_ALIAS}-*/_alias/{CHUNK_INDEX_ALIAS}"
    status, existing = request_json(client, "GET", path)

    if status == 404:
        actions = {"actions": [{"add": {"index": name, "alias": CHUNK_INDEX_ALIAS}}]}
        request_json(client, "POST", "/_aliases", actions)
        return "created"

    if name in existing:
        return "preserved"

    return "points_to_other_generation"


def verify_analysis(client: httpx.Client, name: str) -> None:
    """
    인덱스의 한국어·영어 분석기가 고정 문구에서 기대한 토큰을 만드는지 확인한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param name: 세대 인덱스 이름.
    :return: 없음.
    :raises SearchIndexError: 기대한 토큰이 빠진 경우(SEARCH_ANALYSIS_UNEXPECTED).
    """

    _, result = request_json(
        client,
        "POST",
        f"/{name}/_analyze",
        {"analyzer": KOREAN_ENGLISH_ANALYZER, "text": ANALYSIS_SAMPLE},
    )
    tokens = {token["token"] for token in result.get("tokens", [])}

    if not EXPECTED_ANALYSIS_TOKENS <= tokens:
        raise SearchIndexError("SEARCH_ANALYSIS_UNEXPECTED")


def main() -> None:
    """
    인덱스·alias를 준비하고 분석기를 확인한 뒤 결과를 출력한다.

    :return: 없음.
    :raises SystemExit: 준비에 실패하면 오류 코드를 출력하고 종료 코드 1로 끝난다.
    """

    try:
        settings = SearchIndexSettings()
        name = chunk_index_name()
        with create_client(settings) as client:
            index_state = ensure_index(client, name, chunk_index_definition())
            alias_state = ensure_alias(client, name)
            verify_analysis(client, name)
    except SearchIndexError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (httpx.HTTPError, ssl.SSLError, OSError, ValueError):
        print("SEARCH_INDEX_SETUP_FAILED", file=sys.stderr)
        sys.exit(1)

    print(f"index {name} {index_state}; alias {CHUNK_INDEX_ALIAS} {alias_state}; analysis ok")


if __name__ == "__main__":
    main()
