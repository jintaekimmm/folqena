"""
요청 UUID 격리·로그 원문 제외·검증된 파서 진행 전달과 잘못된 진행 스트림 거부를 검사한다.
"""

import asyncio
import json
import logging
import sys
import threading
from collections.abc import Iterator
from io import StringIO
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from api.request_logging import RequestLoggingMiddleware
from domain.common.logging import EventFormatter, log_event
from domain.models import Document
from tests.fixtures.pdf import make_pdf
from worker.documents import PageProgress, ProcessingFailure, read_parser_progress
from worker.parse_pdf import parse_pdf
from worker.progress import PREFIX, ParserProgress, report_progress


@pytest.fixture
def events() -> Iterator[StringIO]:
    """
    folqena 이벤트를 메모리 스트림에 수집하고 원래 로그 레벨을 복원한다.

    :return: 테스트 전용 JSON 로그 스트림을 산출하고 핸들러를 정리하는 이터레이터.
    """

    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(EventFormatter())
    logger = logging.getLogger("folqena")
    original_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    try:
        yield stream
    finally:
        logger.removeHandler(handler)
        logger.setLevel(original_level)
        handler.close()


async def accepted_request(request: Request) -> dict[str, bool]:
    """
    요청 본문을 처리하지 않는 테스트 응답을 반환한다.

    :param request: 프레임워크가 전달하며 이 테스트에서는 읽지 않는 요청.
    :return: 처리 수락 여부.
    """

    return {"accepted": True}


def logging_app() -> FastAPI:
    """
    DB 없이 요청 로그 미들웨어를 검사할 HTTP 앱을 만든다.

    :return: 합성 라우트와 요청 로그만 있는 앱.
    """

    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)
    app.add_api_route("/inspect/{item_id}", accepted_request, methods=["POST"])

    return app


def test_request_id_and_route_logs_exclude_private_inputs(events: StringIO) -> None:
    """
    검증한 UUID만 재사용하고 파일명·쿼리·헤더·본문·알 수 없는 URL을 로그에서 제외한다.

    :param events: 수집한 JSON 이벤트.
    :return: 없음.
    """

    request_id = uuid4()
    with TestClient(logging_app()) as client:
        response = client.post(
            "/inspect/secret-file?filename=secret-name",
            headers={"X-Request-ID": str(request_id), "Authorization": "Bearer secret-token"},
            content=b"secret-document-body",
        )
        assert response.status_code == 200
        assert response.headers["x-request-id"] == str(request_id)
        unknown = client.post("/secret-missing", headers={"X-Request-ID": "secret-invalid"})
        assert unknown.status_code == 404
        UUID(unknown.headers["x-request-id"])

    assert "secret" not in events.getvalue()
    records = [json.loads(line) for line in events.getvalue().splitlines()]
    finished = [record for record in records if record["event"] == "HTTP_REQUEST_FINISHED"]
    assert finished[0]["request_id"] == str(request_id)
    assert finished[0]["route"] == "/inspect/{item_id}"
    assert finished[1]["route"] == "unmatched"
    assert all(record["elapsed_ms"] >= 0 for record in finished)


async def test_concurrent_request_ids_are_isolated(events: StringIO) -> None:
    """
    동시 HTTP 요청의 시작·종료 이벤트가 각자의 요청 UUID를 유지하는지 확인한다.

    :param events: 수집한 JSON 이벤트.
    :return: 없음.
    """

    ids = [uuid4(), uuid4()]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=logging_app()), base_url="http://testserver"
    ) as client:
        responses = await asyncio.gather(
            *(
                client.post("/inspect/item", headers={"X-Request-ID": str(request_id)})
                for request_id in ids
            )
        )

    assert [response.headers["x-request-id"] for response in responses] == list(map(str, ids))
    records = [json.loads(line) for line in events.getvalue().splitlines()]

    for request_id in ids:
        own = [record["event"] for record in records if record["request_id"] == str(request_id)]
        assert own == ["HTTP_REQUEST_STARTED", "HTTP_REQUEST_FINISHED"]


async def test_parser_progress_is_validated_and_connected_to_job(events: StringIO) -> None:
    """
    라이브러리 원문을 버리고 유효한 페이지·타일 이벤트에 문서/작업 ID를 붙인다.

    :param events: 수집한 JSON 이벤트.
    :return: 없음.
    """

    document = Document(id=uuid4(), job_id=uuid4(), attempts=2)
    stream = asyncio.StreamReader(limit=8192)
    page = ParserProgress(event="PAGE_STARTED", page_no=2, total_pages=3)
    tile = ParserProgress(event="OCR_TILE_FINISHED", completed=1, total=4, lines=7)
    stream.feed_data(b"secret-library-output\n")
    stream.feed_data(PREFIX + page.model_dump_json(exclude_none=True).encode() + b"\n")
    stream.feed_data(PREFIX + tile.model_dump_json(exclude_none=True).encode() + b"\n")
    stream.feed_eof()
    pages_counted: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    await read_parser_progress(stream, document, pages_counted, 50, PageProgress())

    assert not pages_counted.done()
    assert "secret" not in events.getvalue()
    records = [json.loads(line) for line in events.getvalue().splitlines()]
    assert records[1]["job_id"] == str(document.job_id)
    assert records[1]["page_no"] == 2
    assert records[1]["attempt"] == 2
    assert records[1]["completed"] == 1


@pytest.mark.parametrize(
    "line",
    [
        PREFIX + b'{"event":"PAGE_STARTED","filename":"secret"}\n',
        PREFIX + b'{"event":"PAGE_STARTED","page_no":true}\n',
        b"x" * 9000 + b"\n",
    ],
)
async def test_invalid_progress_stream_is_rejected(line: bytes) -> None:
    """
    본문 필드·잘못된 숫자·과도한 길이의 자식 출력은 고정 오류로 거부한다.

    :param line: 허용한 진행 계약을 위반한 합성 한 줄.
    :return: 없음.
    """

    stream = asyncio.StreamReader(limit=8192)
    stream.feed_data(line)
    stream.feed_eof()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)
    pages_counted: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    with pytest.raises(ProcessingFailure, match="PARSE_PROGRESS_INVALID"):
        await read_parser_progress(stream, document, pages_counted, 50, PageProgress())


async def test_pdf_page_count_is_passed_to_parent() -> None:
    """
    PDF_PAGES_COUNTED 이벤트의 쪽수를 Future로 넘기는지 확인한다.

    :return: 없음.
    """

    stream = asyncio.StreamReader(limit=8192)
    counted = ParserProgress(event="PDF_PAGES_COUNTED", total_pages=12)
    stream.feed_data(PREFIX + counted.model_dump_json(exclude_none=True).encode() + b"\n")
    stream.feed_eof()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)
    pages_counted: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    await read_parser_progress(stream, document, pages_counted, 50, PageProgress())

    assert pages_counted.result() == 12


@pytest.mark.parametrize(
    "lines",
    [
        [
            b'{"event":"PDF_PAGES_COUNTED","total_pages":2}',
            b'{"event":"PDF_PAGES_COUNTED","total_pages":3}',
        ],
        [b'{"event":"PDF_PAGES_COUNTED","total_pages":51}'],
        [b'{"event":"PDF_PAGES_COUNTED","total_pages":0}'],
        [b'{"event":"PDF_PAGES_COUNTED"}'],
    ],
)
async def test_invalid_pdf_page_count_is_rejected(lines: list[bytes]) -> None:
    """
    쪽수 보고가 두 번이거나, 최대 쪽수를 넘거나, 0이거나, 쪽수가 없으면 고정 오류로 거부한다.

    :param lines: 접두사를 뺀 진행 JSON 줄들.
    :return: 없음.
    """

    stream = asyncio.StreamReader(limit=8192)
    for line in lines:
        stream.feed_data(PREFIX + line + b"\n")
    stream.feed_eof()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)
    pages_counted: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    with pytest.raises(ProcessingFailure, match="PARSE_PROGRESS_INVALID"):
        await read_parser_progress(stream, document, pages_counted, 50, PageProgress())


async def test_page_progress_counts_finished_pages_within_the_page_count() -> None:
    """
    전체 쪽수를 받은 뒤의 PAGE_FINISHED만 세고, 같은 쪽 반복·범위 밖 쪽 번호는 세지 않는다.

    :return: 없음.
    """

    lines = [
        b'{"event":"PAGE_FINISHED","page_no":1}',
        b'{"event":"PDF_PAGES_COUNTED","total_pages":3}',
        b'{"event":"PAGE_STARTED","page_no":1}',
        b'{"event":"PAGE_FINISHED","page_no":1}',
        b'{"event":"PAGE_FINISHED","page_no":1}',
        b'{"event":"PAGE_FINISHED","page_no":3}',
        b'{"event":"PAGE_FINISHED","page_no":4}',
    ]
    stream = asyncio.StreamReader(limit=8192)
    for line in lines:
        stream.feed_data(PREFIX + line + b"\n")
    stream.feed_eof()
    document = Document(id=uuid4(), job_id=uuid4(), attempts=1)
    pages_counted: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    page_progress = PageProgress()

    await read_parser_progress(stream, document, pages_counted, 50, page_progress)

    assert page_progress.total == 3
    assert page_progress.finished_pages == {1, 3}
    assert page_progress.done == 2


def test_formatter_drops_unknown_fields_and_exception_text(events: StringIO) -> None:
    """
    허용하지 않은 필드와 예외 메시지가 구조화 로그에 섞이지 않는지 확인한다.

    :param events: 수집한 JSON 이벤트.
    :return: 없음.
    """

    logger = logging.getLogger("folqena.tests")
    log_event(logger, "DOCUMENT_STARTED", document_id=uuid4(), filename="secret-file")

    try:
        raise ValueError("secret-exception")
    except ValueError:
        logger.exception("DOCUMENT_FAILED")

    assert "secret" not in events.getvalue()


def test_pdf_emits_page_progress_without_document_text(capsys: pytest.CaptureFixture[str]) -> None:
    """
    실제 합성 PDF 파싱이 본문 대신 쪽수와 페이지 시작·완료 수치만 내보내는지 확인한다.

    :param capsys: 파서 표준 출력을 수집하는 pytest fixture.
    :return: 없음.
    """

    document = parse_pdf(make_pdf())
    lines = capsys.readouterr().out.splitlines()
    events = [ParserProgress.model_validate_json(line[len(PREFIX) :]) for line in lines]
    pages = len(document.pages)
    assert [event.event for event in events] == ["PDF_PAGES_COUNTED"] + [
        "PAGE_STARTED",
        "PAGE_FINISHED",
    ] * pages
    assert events[0].total_pages == pages
    assert events[-1].completed == len(document.pages)


class RecordingStdout:
    """
    write 호출 하나하나를 따로 기록하는 표준 출력 대역이다.
    """

    def __init__(self) -> None:
        """
        빈 write 기록 목록을 준비한다.

        :return: 없음.
        """

        self.writes: list[str] = []

    def write(self, text: str) -> int:
        """
        write 한 번에 받은 문자열을 그대로 기록한다.

        :param text: 진행 출력이 넘긴 문자열.
        :return: 기록한 글자 수.
        """

        self.writes.append(text)
        return len(text)

    def flush(self) -> None:
        """
        기록만 하는 대역이라 할 일이 없다.

        :return: 없음.
        """


def test_concurrent_progress_lines_are_written_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    여러 스레드가 동시에 진행을 보내도 write 한 번이 줄바꿈을 포함한 완전한 한 줄이다.

    Docling은 OCR·표 단계를 다른 스레드에서 돌린다. 본문과 줄바꿈을 따로 쓰면
    두 진행 줄이 한 줄로 섞여 부모가 PARSE_PROGRESS_INVALID로 실패시킨다.

    :param monkeypatch: sys.stdout을 기록 대역으로 바꾸는 pytest fixture.
    :return: 없음.
    """

    stdout = RecordingStdout()
    monkeypatch.setattr(sys, "stdout", stdout)

    def send_progress(page_no: int) -> None:
        """
        한 스레드에서 같은 쪽의 표 진행을 여러 번 보낸다.

        :param page_no: 이 스레드가 보낼 쪽 번호.
        :return: 없음.
        """

        for completed in range(200):
            report_progress(
                ParserProgress(
                    event="TABLE_PROGRESS", page_no=page_no, completed=completed, total=200
                )
            )

    threads = [threading.Thread(target=send_progress, args=(page,)) for page in range(1, 5)]
    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert len(stdout.writes) == 800
    for text in stdout.writes:
        assert text.startswith(PREFIX.decode())
        assert text.endswith("\n")
        assert text.count("\n") == 1
        ParserProgress.model_validate_json(text[len(PREFIX) : -1])
