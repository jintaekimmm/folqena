"""
표준 SigV4 서명과 비동기 HTTP로 지정한 Garage bucket의 객체만 읽고 쓰고 삭제하고, `projects/` 아래
접두어의 객체 키 목록을 읽는다(S3 ListObjectsV2).
"""

import hashlib
from urllib.parse import quote, urlencode

import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from defusedxml.ElementTree import fromstring

from domain.common.config import Settings
from domain.common.system_settings import MAX_UPLOAD_BYTES

S3_NAMESPACE = "{http://s3.amazonaws.com/doc/2006-03-01/}"
# 목록 조회 한 번에 받는 최대 키 수와, 한 접두어에서 읽을 최대 쪽 수(무한 반복 방지).
LIST_PAGE_SIZE = 1000
MAX_LIST_PAGES = 1000


def parse_list_page(xml: bytes) -> tuple[list[str], str | None]:
    """
    ListObjectsV2 응답 한 쪽에서 키 목록과 다음 쪽 토큰을 읽는다.

    :param xml: S3 응답 XML.
    :return: 키 목록과, 남은 쪽이 있으면 continuation token(없으면 None).
    :raises ValueError: 응답에 잘림 표시가 있는데 다음 토큰이 없는 경우(OBJECT_LIST_INVALID).
    """

    root = fromstring(xml)
    keys = [node.text or "" for node in root.iter(f"{S3_NAMESPACE}Key")]
    truncated = (root.findtext(f"{S3_NAMESPACE}IsTruncated") or "false") == "true"
    token = root.findtext(f"{S3_NAMESPACE}NextContinuationToken")

    if truncated and not token:
        raise ValueError("OBJECT_LIST_INVALID")

    return keys, token if truncated else None


class ObjectStorage:
    """
    클라이언트 연결을 공유하지 않고 요청마다 제한 시간 안에 S3 작업을 완료한다.
    """

    def __init__(self, settings: Settings) -> None:
        """
        검증한 단일 bucket과 접속 설정을 보관한다.

        :param settings: API·worker가 공유하는 S3 설정.
        :return: 없음.
        """

        self.settings = settings

    @property
    def max_object_bytes(self) -> int:
        """
        한 번에 읽을 수 있는 객체의 최대 크기를 구한다.

        원본 업로드 범위의 최대치와 결과 크기 상한 중 큰 값이다.

        :return: 최대 크기(byte).
        """

        return max(MAX_UPLOAD_BYTES.maximum, self.settings.document_result_max_bytes)

    def signed_headers(self, method: str, url: str, body: bytes) -> dict[str, str]:
        """
        요청 하나에 SigV4 서명 헤더를 만든다.

        :param method: HTTP 메서드.
        :param url: query를 포함한 전체 URL.
        :param body: 요청 본문.
        :return: 서명·본문 해시 헤더.
        """

        signed = AWSRequest(method=method, url=url, data=body)
        signed.headers["X-Amz-Content-SHA256"] = hashlib.sha256(body).hexdigest()
        credentials = Credentials(
            self.settings.s3_access_key_id.get_secret_value(),
            self.settings.s3_secret_access_key.get_secret_value(),
        )
        SigV4Auth(credentials, "s3", self.settings.s3_region).add_auth(signed)

        return dict(signed.headers.items())

    def bucket_url(self) -> str:
        """
        지정 bucket의 기본 URL을 만든다.

        :return: `{scheme}://{host}:{port}/{bucket}`.
        """

        settings = self.settings
        scheme = "https" if settings.s3_use_tls else "http"

        return f"{scheme}://{settings.s3_host}:{settings.s3_port}/{settings.s3_bucket}"

    async def list_keys(self, prefix: str) -> list[str]:
        """
        접두어 아래 객체 키를 모두 읽는다.

        쪽마다 LIST_PAGE_SIZE개씩, 최대 MAX_LIST_PAGES쪽까지 읽는다.

        :param prefix: `projects/`로 시작하고 `/`로 끝나는 접두어(예: `projects/{id}/`).
        :return: 키 목록.
        :raises httpx.HTTPError: 연결·서명·S3 요청이 실패한 경우.
        :raises ValueError: 접두어가 정책 밖이거나(INVALID_OBJECT_OPERATION) 응답이 잘못됐거나
            쪽 수 상한을 넘은 경우(OBJECT_LIST_INVALID·OBJECT_LIST_LIMIT).
        """

        if not prefix.startswith("projects/") or not prefix.endswith("/") or ".." in prefix:
            raise ValueError("INVALID_OBJECT_OPERATION")

        keys: list[str] = []
        token: str | None = None

        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            for _ in range(MAX_LIST_PAGES):
                query = {"list-type": "2", "max-keys": str(LIST_PAGE_SIZE), "prefix": prefix}
                if token:
                    query["continuation-token"] = token

                url = f"{self.bucket_url()}?{urlencode(sorted(query.items()), quote_via=quote)}"
                response = await client.get(url, headers=self.signed_headers("GET", url, b""))
                response.raise_for_status()
                page, token = parse_list_page(response.content)
                keys.extend(page)
                if token is None:
                    return keys

        raise ValueError("OBJECT_LIST_LIMIT")

    async def request(self, method: str, key: str, body: bytes = b"") -> bytes:
        """
        서버가 생성한 객체 경로에 SigV4 요청을 보내고 응답 크기를 제한한다.

        :param method: PUT·GET·DELETE 중 하나.
        :param key: 지정 bucket 안의 객체 키. URL이나 다른 bucket은 받지 않는다.
        :param body: PUT에 저장할 원본/JSON bytes.
        :return: GET 응답 bytes. 나머지 요청은 빈 bytes.
        :raises httpx.HTTPError: 연결·서명·S3 요청이 실패한 경우.
        :raises ValueError: 경로나 응답 크기가 정책을 위반한 경우.
        """

        if method not in ("PUT", "GET", "DELETE") or not key.startswith("projects/"):
            raise ValueError("INVALID_OBJECT_OPERATION")

        url = f"{self.bucket_url()}/{quote(key, safe='/')}"
        headers = self.signed_headers(method, url, body)
        limit = self.max_object_bytes
        result = bytearray()

        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            async with client.stream(method, url, headers=headers, content=body) as response:
                response.raise_for_status()

                async for chunk in response.aiter_bytes():
                    result.extend(chunk)

                    if len(result) > limit:
                        raise ValueError("OBJECT_SIZE_LIMIT")

        return bytes(result)
