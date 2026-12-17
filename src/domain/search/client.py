"""
worker가 chunk를 색인·정리할 때 쓰는 비동기 OpenSearch 클라이언트다.

`folqena-search-client` 인증서(TLS 상호 인증)로 접속한다. 오류는 다시 시도할 수 있는 경우
(SearchUnavailable: 연결 실패, 429, 5xx, 임베딩 모델 미준비)와 요청 자체가 잘못된 경우
(SearchRejected)로 나눠 고정 오류 코드로 알린다. 응답 본문·문서 내용은 예외에 넣지 않는다.
"""

import json
import ssl
from typing import Any

import httpx

from domain.common.config import Settings

REQUEST_TIMEOUT_SECONDS = 120
# OpenSearch를 재시작한 직후 모델 자동 재배포가 끝나기 전에 임베딩 요청이 받는 오류 문구.
MODEL_NOT_READY_REASON = "Model not ready"


class SearchUnavailable(Exception):
    """
    잠시 뒤 다시 시도하면 성공할 수 있는 OpenSearch 실패를 고정 오류 코드로 알린다.
    """


class SearchRejected(Exception):
    """
    다시 시도해도 같은 결과가 나올 요청 거부를 고정 오류 코드로 알린다.
    """


def is_retryable(status: int, reason: str) -> bool:
    """
    응답 상태와 오류 사유로 다시 시도할 수 있는 실패인지 판단한다.

    :param status: HTTP 또는 bulk 항목 상태 코드.
    :param reason: OpenSearch 오류 사유 문구.
    :return: 429, 5xx, 임베딩 모델 미준비이면 True.
    """

    return status == 429 or status >= 500 or MODEL_NOT_READY_REASON in reason


class SearchClient:
    """
    OpenSearch 연결 하나를 소유한다. close로 연결을 정리한다.
    """

    def __init__(self, settings: Settings) -> None:
        """
        CA 검증과 클라이언트 인증서를 적용한 비동기 HTTPS 클라이언트를 만든다.

        :param settings: OpenSearch 주소·포트·인증서 디렉터리가 있는 공통 설정.
        :return: 없음.
        """

        certs = settings.opensearch_client_certs_dir
        context = ssl.create_default_context(cafile=certs / "ca.pem")
        context.load_cert_chain(certs / "client.pem", certs / "client-key.pem")
        self.client = httpx.AsyncClient(
            base_url=f"https://{settings.opensearch_host}:{settings.opensearch_port}",
            verify=context,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

    async def close(self) -> None:
        """
        HTTP 연결을 닫는다.

        :return: 없음.
        """

        await self.client.aclose()

    async def send(self, method: str, path: str, **options: Any) -> dict[str, Any]:
        """
        요청을 보내고 2xx 응답 JSON을 반환한다.

        :param method: HTTP 메서드.
        :param path: 요청 경로.
        :param options: httpx 요청 인자(json, content, headers).
        :return: 응답 JSON.
        :raises SearchUnavailable: 연결 실패·429·5xx·모델 미준비(SEARCH_UNAVAILABLE).
        :raises SearchRejected: 그 밖의 4xx(SEARCH_REQUEST_REJECTED_<상태>).
        """

        try:
            response = await self.client.request(method, path, **options)
        except httpx.HTTPError:
            raise SearchUnavailable("SEARCH_UNAVAILABLE") from None

        if response.status_code >= 300:
            if is_retryable(response.status_code, response.text):
                raise SearchUnavailable("SEARCH_UNAVAILABLE")

            raise SearchRejected(f"SEARCH_REQUEST_REJECTED_{response.status_code}")

        result: dict[str, Any] = response.json()

        return result

    async def bulk_index(
        self, index: str, pipeline: str, documents: list[tuple[str, dict[str, Any]]]
    ) -> None:
        """
        문서들을 결정적 ID로 색인한다. 지정한 ingest pipeline이 임베딩을 만든다.

        pipeline을 명시하므로 pipeline이 없으면(모델 준비 전) 요청 전체가 거부되고,
        임베딩 없는 chunk가 들어가지 않는다.

        :param index: 대상 세대 인덱스.
        :param pipeline: 대상 세대의 임베딩 ingest pipeline 이름.
        :param documents: (문서 ID, 필드) 목록.
        :return: 없음.
        :raises SearchUnavailable: 요청 또는 항목이 다시 시도할 수 있는 이유로 실패한 경우
            (SEARCH_EMBEDDING_UNAVAILABLE).
        :raises SearchRejected: 항목이 거부된 경우(SEARCH_BULK_REJECTED).
        """

        lines: list[str] = []
        for document_id, source in documents:
            lines.append(json.dumps({"index": {"_index": index, "_id": document_id}}))
            lines.append(json.dumps(source, ensure_ascii=False))

        result = await self.send(
            "POST",
            f"/_bulk?pipeline={pipeline}",
            content="\n".join(lines) + "\n",
            headers={"Content-Type": "application/x-ndjson"},
        )
        if not result.get("errors"):
            return

        failed = [item["index"] for item in result["items"] if item["index"].get("error")]
        if all(
            is_retryable(item["status"], json.dumps(item["error"], ensure_ascii=False))
            for item in failed
        ):
            raise SearchUnavailable("SEARCH_EMBEDDING_UNAVAILABLE")

        raise SearchRejected("SEARCH_BULK_REJECTED")

    async def delete_by_query(self, index: str, query: dict[str, Any]) -> int:
        """
        조건에 맞는 문서를 지우고 반영(refresh)까지 기다린다.

        :param index: 대상 세대 인덱스.
        :param query: 지울 문서 조건.
        :return: 지운 문서 수.
        """

        result = await self.send(
            "POST",
            f"/{index}/_delete_by_query?refresh=true&conflicts=proceed",
            json={"query": query},
        )
        deleted: int = result.get("deleted", 0)

        return deleted

    async def count(self, index: str, query: dict[str, Any]) -> int:
        """
        조건에 맞는 문서 수를 센다.

        :param index: 대상 인덱스.
        :param query: 셀 문서 조건.
        :return: 문서 수.
        """

        result = await self.send("POST", f"/{index}/_count", json={"query": query})
        counted: int = result["count"]

        return counted

    async def set_deleted_flag(self, index: str, query: dict[str, Any], deleted: bool) -> int:
        """
        조건에 맞는 문서의 삭제 표시(deleted)를 바꾸고 반영까지 기다린다.

        인덱스의 기본 ingest pipeline(임베딩 재계산)을 거치지 않도록 pipeline을 끈다.
        저장된 임베딩은 그대로 둔다.

        :param index: 대상 세대 인덱스.
        :param query: 바꿀 문서 조건.
        :param deleted: 새 삭제 표시 값.
        :return: 바꾼 문서 수.
        """

        result = await self.send(
            "POST",
            f"/{index}/_update_by_query?refresh=true&conflicts=proceed&pipeline=_none",
            json={
                "query": query,
                "script": {
                    "source": "ctx._source.deleted = params.deleted",
                    "lang": "painless",
                    "params": {"deleted": deleted},
                },
            },
        )
        updated: int = result.get("updated", 0)

        return updated

    async def refresh(self, index: str) -> None:
        """
        색인한 문서가 검색에 보이도록 인덱스를 refresh한다.

        :param index: 대상 세대 인덱스.
        :return: 없음.
        """

        await self.send("POST", f"/{index}/_refresh")
