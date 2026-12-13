"""
미리 띄운 파서 자식(--standby)이 stdin 한 줄로 받은 경로의 문서를 처리하고, 죽었거나 없을 때는
새 자식을 띄우며, 잘못된 작업 줄은 종료 코드 1로 끝내는지 실제 자식 프로세스로 검사한다.

합성 PDF와 기본 파서(pdfium, OCR 끔)만 쓰고 모델·네트워크는 쓰지 않는다.
"""

import asyncio
from pathlib import Path

import pytest

from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from tests.fixtures.pdf import make_pdf
from worker import parser_process
from worker.parse_limits import parse_limits_of
from worker.parser_process import ParserRequest, ParserStandby, spawn_parser, stop_parser


def prepare_request(directory: Path) -> ParserRequest:
    """
    작업 디렉터리에 합성 PDF와 기본 limits.json을 쓰고 작업 경로를 만든다.

    :param directory: 검사용 임시 디렉터리.
    :return: 원본·결과·limits.json 경로.
    """

    input_path = directory / "original.pdf"
    limits_path = directory / "limits.json"
    input_path.write_bytes(make_pdf())
    limits_path.write_text(parse_limits_of(DEFAULT_SYSTEM_SETTINGS.documents).model_dump_json())
    return ParserRequest(
        input_path=input_path,
        output_path=directory / "result.json",
        limits_path=limits_path,
    )


async def finish(process: asyncio.subprocess.Process) -> int:
    """
    자식 stdout을 끝까지 읽고 종료를 기다린다.

    :param process: 분석을 시작한 파서 자식.
    :return: 종료 코드.
    """

    assert process.stdout is not None
    await process.stdout.read()
    return await process.wait()


async def test_prepared_standby_parses_request(tmp_path: Path) -> None:
    """
    미리 띄운 자식에 경로를 넘기면 그 문서를 처리해 결과를 쓰고, 넘긴 뒤에는 대기 자식이 없다.

    :param tmp_path: 검사용 임시 디렉터리.
    :return: 없음.
    """

    request = prepare_request(tmp_path)
    standby = ParserStandby()
    await standby.prepare()
    prepared = standby.process

    process = await standby.start(request)

    assert process is prepared
    assert standby.process is None
    assert await finish(process) == 0
    assert request.output_path.is_file()


async def test_dead_standby_is_replaced(tmp_path: Path) -> None:
    """
    미리 띄운 자식이 이미 끝났으면 새 자식을 띄워 처리한다.

    :param tmp_path: 검사용 임시 디렉터리.
    :return: 없음.
    """

    request = prepare_request(tmp_path)
    standby = ParserStandby()
    await standby.prepare()
    dead = standby.process
    assert dead is not None
    await stop_parser(dead)

    process = await standby.start(request)

    assert process is not dead
    assert await finish(process) == 0
    assert request.output_path.is_file()


async def test_start_without_standby_spawns_parser(tmp_path: Path) -> None:
    """
    미리 띄운 자식이 없어도 새 자식을 띄워 같은 방식으로 처리한다.

    :param tmp_path: 검사용 임시 디렉터리.
    :return: 없음.
    """

    request = prepare_request(tmp_path)

    process = await ParserStandby().start(request)

    assert await finish(process) == 0
    assert request.output_path.is_file()


async def test_invalid_request_line_exits_with_failure() -> None:
    """
    형식이 틀린 작업 줄을 받은 자식은 아무것도 처리하지 않고 종료 코드 1로 끝난다.

    :return: 없음.
    """

    process = await spawn_parser()
    assert process.stdin is not None
    process.stdin.write(b'{"input_path": "/tmp/a.pdf"}\n')
    await process.stdin.drain()
    process.stdin.close()

    assert await finish(process) == 1


async def test_close_stops_standby() -> None:
    """
    worker가 종료할 때 close를 부르면 대기 중인 자식이 끝나고 회수된다.

    :return: 없음.
    """

    standby = ParserStandby()
    await standby.prepare()
    prepared = standby.process
    assert prepared is not None

    await standby.close()

    assert prepared.returncode is not None
    assert standby.process is None


async def test_dead_standby_is_not_respawned_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    미리 띄운 자식이 곧바로 끝나도 PARSER_RESPAWN_SECONDS 안에는 다시 띄우지 않는다.

    :param monkeypatch: 다시 띄우기까지의 시간을 검사용으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    standby = ParserStandby()
    await standby.prepare()
    first = standby.process
    assert first is not None
    await stop_parser(first)

    await standby.prepare()
    assert standby.process is None

    monkeypatch.setattr(parser_process, "PARSER_RESPAWN_SECONDS", 0)
    await standby.prepare()
    assert standby.process is not None
    await standby.close()
