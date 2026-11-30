"""
S3 ListObjectsV2 응답 해석과 목록 접두어 정책을 검사한다. 실제 저장소에 접속하지 않는다.
"""

import pytest

from domain.common.config import Settings
from domain.common.storage import ObjectStorage, parse_list_page

NAMESPACE = "http://s3.amazonaws.com/doc/2006-03-01/"


def page(keys: list[str], token: str | None) -> bytes:
    """
    ListObjectsV2 응답 한 쪽을 만든다.

    :param keys: 담을 키.
    :param token: 다음 쪽 토큰(없으면 마지막 쪽).
    :return: 응답 XML.
    """

    contents = "".join(f"<Contents><Key>{key}</Key></Contents>" for key in keys)
    truncated = "true" if token else "false"
    next_token = f"<NextContinuationToken>{token}</NextContinuationToken>" if token else ""

    return (
        f'<ListBucketResult xmlns="{NAMESPACE}"><IsTruncated>{truncated}</IsTruncated>'
        f"{contents}{next_token}</ListBucketResult>"
    ).encode()


def test_list_page_reads_keys_and_continuation() -> None:
    """
    키와 다음 쪽 토큰을 읽고, 마지막 쪽이면 토큰이 None인지 확인한다.

    :return: 없음.
    """

    assert parse_list_page(page(["projects/p/a", "projects/p/b"], "next")) == (
        ["projects/p/a", "projects/p/b"],
        "next",
    )
    assert parse_list_page(page([], None)) == ([], None)


def test_truncated_page_without_token_is_rejected() -> None:
    """
    잘렸다고 하면서 다음 토큰이 없는 응답은 끝없이 반복하지 않고 거부하는지 확인한다.

    :return: 없음.
    """

    broken = (
        f'<ListBucketResult xmlns="{NAMESPACE}"><IsTruncated>true</IsTruncated></ListBucketResult>'
    )

    with pytest.raises(ValueError, match="OBJECT_LIST_INVALID"):
        parse_list_page(broken.encode())


async def test_list_prefix_must_stay_inside_projects() -> None:
    """
    projects/ 밖이거나 /로 끝나지 않거나 상위 경로가 있는 접두어는 요청 전에 거부하는지 확인한다.

    :return: 없음.
    """

    storage = ObjectStorage(Settings.model_construct())
    for prefix in ("other/", "projects/p", "projects/../x/"):
        with pytest.raises(ValueError, match="INVALID_OBJECT_OPERATION"):
            await storage.list_keys(prefix)
