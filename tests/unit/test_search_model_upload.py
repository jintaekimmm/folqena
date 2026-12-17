"""
임베딩 모델 조각 업로드가 429(메모리 차단기)에는 기다렸다가 다시 보내고, 다른 오류와 상한 초과에는
실패하는지 검사한다. zip 전체를 병렬로 올릴 때 모든 조각이 번호와 내용대로 한 번씩 올라가는지,
한 조각이 실패하면 그 오류로 끝나는지도 검사한다.
OpenSearch에 접속하지 않고 httpx MockTransport로 응답을 정한다.
"""

import threading
from pathlib import Path

import httpx
import pytest

from provision import search_model
from provision.search_index import SearchIndexError
from provision.search_model import upload_chunk, upload_chunks


class ScriptedResponses:
    """
    정해 둔 상태 코드를 차례로 돌려주는 MockTransport 처리기다.
    """

    def __init__(self, statuses: list[int]) -> None:
        """
        돌려줄 상태 코드 목록을 저장한다.

        :param statuses: 요청마다 차례로 돌려줄 상태 코드.
        :return: 없음.
        """

        self.statuses = list(statuses)
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """
        다음 상태 코드로 응답한다.

        :param request: 쓰지 않는 요청(MockTransport가 넘긴다).
        :return: 정해 둔 상태 코드의 응답.
        """

        self.calls += 1
        return httpx.Response(self.statuses.pop(0))


def client_for(handler: ScriptedResponses) -> httpx.Client:
    """
    정해 둔 응답을 쓰는 HTTP 클라이언트를 만든다.

    :param handler: 응답 처리기.
    :return: 클라이언트(호출자가 닫는다).
    """

    return httpx.Client(base_url="https://search", transport=httpx.MockTransport(handler))


def test_429_is_retried_until_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    429 두 번 뒤 성공하면 오류 없이 끝나고 세 번 보냈는지 확인한다.

    :param monkeypatch: 대기 시간을 0으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(search_model, "UPLOAD_RETRY_SECONDS", 0)
    handler = ScriptedResponses([429, 429, 200])

    with client_for(handler) as client:
        upload_chunk(client, "model", 0, b"chunk")

    assert handler.calls == 3


def test_other_errors_and_persistent_429_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    429가 아닌 오류는 바로, 429가 상한만큼 이어지면 마지막에 실패하는지 확인한다.

    :param monkeypatch: 대기 시간을 0으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(search_model, "UPLOAD_RETRY_SECONDS", 0)
    server_error = ScriptedResponses([500])

    with client_for(server_error) as client, pytest.raises(SearchIndexError, match="_500"):
        upload_chunk(client, "model", 0, b"chunk")

    assert server_error.calls == 1

    busy = ScriptedResponses([429] * search_model.UPLOAD_MAX_ATTEMPTS)

    with client_for(busy) as client, pytest.raises(SearchIndexError, match="_429"):
        upload_chunk(client, "model", 0, b"chunk")

    assert busy.calls == search_model.UPLOAD_MAX_ATTEMPTS


class RecordingUploads:
    """
    올라온 조각 번호와 내용을 기록하고, 정한 번호에는 오류로 응답하는 MockTransport 처리기다.

    업로드가 여러 스레드에서 오므로 기록은 잠금 안에서 한다.
    """

    def __init__(self, failing_number: int | None = None) -> None:
        """
        실패시킬 조각 번호를 저장한다.

        :param failing_number: 500으로 응답할 조각 번호. None이면 모두 성공한다.
        :return: 없음.
        """

        self.failing_number = failing_number
        self.received: dict[int, bytes] = {}
        self.lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """
        경로의 조각 번호로 본문을 기록하고 응답한다.

        :param request: upload_chunk/<번호> 요청.
        :return: 실패시킬 번호면 500, 아니면 200 응답.
        """

        number = int(request.url.path.rsplit("/", 1)[1])
        if number == self.failing_number:
            return httpx.Response(500)

        with self.lock:
            self.received[number] = request.content

        return httpx.Response(200)


def write_archive(path: Path, chunk_bytes: int) -> bytes:
    """
    조각 3개 반(마지막 조각이 짧은) 크기의 시험 zip 대용 파일을 만든다.

    :param path: 만들 파일 경로.
    :param chunk_bytes: 시험에서 쓸 조각 크기.
    :return: 파일에 쓴 바이트.
    """

    content = bytes(range(256)) * (chunk_bytes * 7 // 2 // 256)
    path.write_bytes(content)

    return content


def test_parallel_upload_sends_every_chunk_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """
    병렬 업로드가 모든 조각을 번호에 맞는 내용으로 올리고, 이어 붙이면 원본과 같은지 확인한다.

    :param monkeypatch: 조각 크기를 줄이는 pytest 도구.
    :param tmp_path: 시험 파일을 둘 임시 폴더.
    :return: 없음.
    """

    chunk_bytes = 1024
    monkeypatch.setattr(search_model, "UPLOAD_CHUNK_BYTES", chunk_bytes)
    archive = tmp_path / "model.zip"
    content = write_archive(archive, chunk_bytes)
    handler = RecordingUploads()

    with httpx.Client(base_url="https://search", transport=httpx.MockTransport(handler)) as client:
        upload_chunks(client, "model", archive, len(content))

    assert sorted(handler.received) == [0, 1, 2, 3]
    assert b"".join(handler.received[number] for number in range(4)) == content


def test_parallel_upload_fails_with_first_chunk_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """
    한 조각이 500으로 실패하면 그 오류 코드로 끝나는지, zip 크기가 다르면 올리지 않는지 확인한다.

    :param monkeypatch: 조각 크기를 줄이는 pytest 도구.
    :param tmp_path: 시험 파일을 둘 임시 폴더.
    :return: 없음.
    """

    chunk_bytes = 1024
    monkeypatch.setattr(search_model, "UPLOAD_CHUNK_BYTES", chunk_bytes)
    archive = tmp_path / "model.zip"
    content = write_archive(archive, chunk_bytes)
    failing = RecordingUploads(failing_number=1)

    with (
        httpx.Client(base_url="https://search", transport=httpx.MockTransport(failing)) as client,
        pytest.raises(SearchIndexError, match="SEARCH_MODEL_UPLOAD_FAILED_500"),
    ):
        upload_chunks(client, "model", archive, len(content))

    assert 1 not in failing.received

    untouched = RecordingUploads()

    with (
        httpx.Client(base_url="https://search", transport=httpx.MockTransport(untouched)) as client,
        pytest.raises(SearchIndexError, match="SEARCH_MODEL_ZIP_CHANGED"),
    ):
        upload_chunks(client, "model", archive, len(content) + 1)

    assert untouched.received == {}
