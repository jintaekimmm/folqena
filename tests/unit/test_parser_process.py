"""
미리 띄운 파서 자식(--standby)이 stdin 한 줄로 받은 경로의 문서를 처리하고, 죽었거나 없을 때는
새 자식을 띄우며, 잘못된 작업 줄은 종료 코드 1로 끝내는지, 자식 작업 폴더를 넘겨받은 쪽이 지우는지
실제 자식 프로세스로 검사한다.

합성 PDF와 기본 파서(pdfium, OCR 끔)만 쓰고 모델·네트워크는 쓰지 않는다.
"""

from pathlib import Path

import pytest

from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from tests.fixtures.pdf import make_pdf
from worker import parser_process
from worker.parse_limits import parse_limits_of
from worker.parser_process import (
    ParserRequest,
    ParserRun,
    ParserStandby,
    spawn_parser,
    stop_parser,
)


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


def removed(directory: Path) -> bool:
    """
    작업 폴더가 지워졌는지 본다(비동기 검사 함수 안에서 파일 시스템을 직접 부르지 않기 위해 분리).

    :param directory: 확인할 폴더.
    :return: 폴더가 없으면 True.
    """

    return not directory.exists()


async def finish(run: ParserRun) -> int:
    """
    자식 stdout을 끝까지 읽고 종료를 기다린 뒤 작업 폴더를 지운다.

    :param run: 분석을 시작한 파서 자식과 작업 폴더.
    :return: 종료 코드.
    """

    assert run.process.stdout is not None
    await run.process.stdout.read()
    code = await run.process.wait()
    run.close()
    return code


async def test_prepared_standby_parses_request(tmp_path: Path) -> None:
    """
    미리 띄운 자식에 경로를 넘기면 그 문서를 처리해 결과를 쓰고, 넘긴 뒤에는 대기 자식이 없다.

    :param tmp_path: 검사용 임시 디렉터리.
    :return: 없음.
    """

    request = prepare_request(tmp_path)
    standby = ParserStandby()
    await standby.prepare()
    prepared = standby.run
    assert prepared is not None
    work_directory = Path(prepared.work_directory.name)

    run = await standby.start(request)

    assert run is prepared
    assert standby.run is None
    assert await finish(run) == 0
    assert request.output_path.is_file()
    assert removed(work_directory)


async def test_dead_standby_is_replaced(tmp_path: Path) -> None:
    """
    미리 띄운 자식이 이미 끝났으면 새 자식을 띄워 처리한다.

    :param tmp_path: 검사용 임시 디렉터리.
    :return: 없음.
    """

    request = prepare_request(tmp_path)
    standby = ParserStandby()
    await standby.prepare()
    dead = standby.run
    assert dead is not None
    dead_directory = Path(dead.work_directory.name)
    await stop_parser(dead.process)

    run = await standby.start(request)

    assert run is not dead
    assert removed(dead_directory)
    assert await finish(run) == 0
    assert request.output_path.is_file()


async def test_start_without_standby_spawns_parser(tmp_path: Path) -> None:
    """
    미리 띄운 자식이 없어도 새 자식을 띄워 같은 방식으로 처리한다.

    :param tmp_path: 검사용 임시 디렉터리.
    :return: 없음.
    """

    request = prepare_request(tmp_path)

    run = await ParserStandby().start(request)

    assert await finish(run) == 0
    assert request.output_path.is_file()


async def test_invalid_request_line_exits_with_failure() -> None:
    """
    형식이 틀린 작업 줄을 받은 자식은 아무것도 처리하지 않고 종료 코드 1로 끝난다.

    :return: 없음.
    """

    run = await spawn_parser()
    assert run.process.stdin is not None
    run.process.stdin.write(b'{"input_path": "/tmp/a.pdf"}\n')
    await run.process.stdin.drain()
    run.process.stdin.close()

    assert await finish(run) == 1


async def test_close_stops_standby() -> None:
    """
    worker가 종료할 때 close를 부르면 대기 중인 자식이 끝나고 회수되며 작업 폴더가 지워진다.

    :return: 없음.
    """

    standby = ParserStandby()
    await standby.prepare()
    prepared = standby.run
    assert prepared is not None
    work_directory = Path(prepared.work_directory.name)

    await standby.close()

    assert prepared.process.returncode is not None
    assert standby.run is None
    assert removed(work_directory)


async def test_dead_standby_is_not_respawned_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    미리 띄운 자식이 곧바로 끝나도 PARSER_RESPAWN_SECONDS 안에는 다시 띄우지 않는다.

    :param monkeypatch: 다시 띄우기까지의 시간을 검사용으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    standby = ParserStandby()
    await standby.prepare()
    first = standby.run
    assert first is not None
    first_directory = Path(first.work_directory.name)
    await stop_parser(first.process)

    await standby.prepare()
    assert standby.run is None
    assert removed(first_directory)

    monkeypatch.setattr(parser_process, "PARSER_RESPAWN_SECONDS", 0)
    await standby.prepare()
    assert standby.run is not None
    await standby.close()


async def test_standby_without_work_directory_exits_with_failure(tmp_path: Path) -> None:
    """
    작업 폴더 인자가 없는 폴더를 가리키면 자식은 작업 줄을 읽지 않고 종료 코드 1로 끝난다.

    :param tmp_path: 검사용 임시 디렉터리(그 안의 없는 경로를 쓴다).
    :return: 없음.
    """

    process = await parser_process.start_parser_process(tmp_path / "missing")
    assert process.stdout is not None
    await process.stdout.read()

    assert await process.wait() == 1
