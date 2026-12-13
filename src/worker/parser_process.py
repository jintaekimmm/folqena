"""
worker가 문서 분석에 쓰는 파서 자식(python -m worker.parse_document --standby)을 띄우고 넘긴다.

파서 자식은 문서마다 새로 띄운다(한 프로세스가 문서 하나만 처리한다). 새 프로세스는 import와
모델 준비에 1쪽 문서 기준 몇 초가 걸리므로, worker가 기다리는 동안 다음 문서용 자식을 하나
미리 띄워 둔다(ParserStandby.prepare). 미리 띄운 자식은 모듈(구조 분석 설치는 모델까지)을 준비해
두고 stdin에서 경로 한 줄을 기다린다. 문서를 처리하는 동안에는 미리 띄우지 않아 두 자식의
메모리가 겹치지 않는다.

자식마다 worker가 전용 작업 폴더(임시 디렉터리)를 만들어 명령 인자로 준다. 구조 분석 자식은
모델을 준비할 때 그 폴더를 OCR·표 근거 경로로 정한다. 폴더는 자식과 함께 넘기고, 넘겨받은
쪽(ParserRun을 받은 호출자, 넘기기 전에는 ParserStandby)이 지운다.
"""

import asyncio
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict

from worker.parse_limits import PARSER_CPU_THREADS

# 자식 stdout 한 줄의 최대 길이(진행 이벤트 한 줄). 넘으면 읽기에서 ValueError가 난다.
PARSER_STDOUT_LINE_LIMIT = 8192
# 자식을 끝낼 때 terminate 뒤 kill까지 기다리는 시간(초).
PARSER_TERMINATE_SECONDS = 2
# 미리 띄운 자식이 문서를 받기 전에 끝났을 때 다시 띄우기까지 기다리는 시간(초).
# 설치가 깨져 자식이 곧바로 끝나는 경우 worker가 1초마다 import를 반복하지 않게 한다.
PARSER_RESPAWN_SECONDS = 60


class ParserRequest(BaseModel):
    """
    worker가 대기 중인 파서 자식에 stdin 한 줄(JSON)로 넘기는 작업 경로다.

    세 경로 모두 worker가 문서마다 만든 임시 디렉터리 안에 있다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_path: Path
    output_path: Path
    limits_path: Path


def parser_environment() -> dict[str, str]:
    """
    파서 자식에 넘길 환경 변수를 worker 환경에서 정해 둔 값만 골라 만든다.

    :return: 자식 프로세스 환경 변수. worker의 다른 환경 변수(비밀 포함)는 넘기지 않는다.
    """

    return {
        "PDF_PARSER": os.environ.get("PDF_PARSER", "pdfium"),
        "STRUCTURE_MODELS_PATH": os.environ.get("STRUCTURE_MODELS_PATH", "/structure-models"),
        "OCR_ENABLED": os.environ.get("OCR_ENABLED", "false"),
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "OCR_DEVICE": os.environ.get("OCR_DEVICE", "cpu"),
        "OCR_MAX_SIDE": os.environ.get("OCR_MAX_SIDE", "3072"),
        "XDG_CACHE_HOME": "/tmp/cache",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": str(PARSER_CPU_THREADS),
        "LOG_EXCEPTION_MESSAGES": os.environ.get("LOG_EXCEPTION_MESSAGES", "false"),
    }


@dataclass
class ParserRun:
    """
    파서 자식 하나와 그 자식 전용 작업 폴더다. 받은 쪽이 자식을 정리하고 close로 폴더를 지운다.
    """

    process: asyncio.subprocess.Process
    work_directory: TemporaryDirectory[str]

    def close(self) -> None:
        """
        작업 폴더를 지운다. 자식은 먼저 stop_parser로 끝내 둔다.

        :return: 없음.
        """

        self.work_directory.cleanup()


async def spawn_parser() -> ParserRun:
    """
    전용 작업 폴더를 만들고 대기 모드 파서 자식을 띄운다.

    자식은 모듈(구조 분석 설치는 그 폴더를 근거 경로로 쓰는 모델까지)을 준비한 뒤 stdin의 작업
    한 줄을 기다린다. 자식을 띄우지 못하면 폴더를 지우고 예외를 그대로 올린다.

    :return: stdin·stdout이 파이프로 연결된 자식(stderr 원문은 버림)과 작업 폴더.
    :raises OSError: 자식 프로세스를 띄우지 못한 경우.
    """

    work_directory = TemporaryDirectory(prefix="folqena-parser-")

    try:
        process = await start_parser_process(Path(work_directory.name))
    except BaseException:
        work_directory.cleanup()
        raise

    return ParserRun(process=process, work_directory=work_directory)


async def start_parser_process(work_directory: Path) -> asyncio.subprocess.Process:
    """
    작업 폴더를 인자로 대기 모드 파서 자식 프로세스를 띄운다.

    :param work_directory: 이 자식 전용 폴더.
    :return: stdin·stdout이 파이프로 연결된 자식 프로세스. stderr 원문은 버린다.
    """

    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "worker.parse_document",
        "--standby",
        str(work_directory),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=parser_environment(),
        limit=PARSER_STDOUT_LINE_LIMIT,
    )


async def stop_parser(process: asyncio.subprocess.Process) -> None:
    """
    자식이 아직 실행 중이면 terminate하고, 정해 둔 시간 안에 끝나지 않으면 kill한 뒤 회수한다.

    :param process: 정리할 파서 자식.
    :return: 없음.
    """

    if process.returncode is None:
        process.terminate()

        try:
            await asyncio.wait_for(process.wait(), timeout=PARSER_TERMINATE_SECONDS)
        except TimeoutError:
            process.kill()

    await process.wait()


class ParserStandby:
    """
    worker 하나가 소유하는 미리 띄운 파서 자식 하나(와 작업 폴더)를 관리한다.

    worker는 문서를 한 번에 하나만 처리하므로 동시에 부르지 않는다.
    """

    def __init__(self) -> None:
        """
        미리 띄운 자식이 없는 상태로 시작한다.

        :return: 없음.
        """

        self.run: ParserRun | None = None
        self.spawned_at: float | None = None

    async def prepare(self) -> None:
        """
        미리 띄운 자식이 없으면 새로 띄운다. worker가 기다리는 동안에만 부른다.

        미리 띄운 자식이 문서를 받기 전에 끝났으면 회수하고 작업 폴더를 지운 뒤, 마지막으로 띄운 뒤
        PARSER_RESPAWN_SECONDS가 지났을 때만 다시 띄운다.

        :return: 없음.
        """

        if self.run is not None and self.run.process.returncode is None:
            return

        if self.run is not None:
            await self.run.process.wait()
            self.run.close()
            self.run = None

        recently_spawned = (
            self.spawned_at is not None
            and time.monotonic() - self.spawned_at < PARSER_RESPAWN_SECONDS
        )
        if recently_spawned:
            return

        self.run = await spawn_parser()
        self.spawned_at = time.monotonic()

    async def start(self, request: ParserRequest) -> ParserRun:
        """
        미리 띄운 자식(없거나 끝났으면 새 자식)에 작업 경로를 보내 분석을 시작시킨다.

        넘긴 자식과 작업 폴더는 더 이상 이 객체가 소유하지 않는다. 호출자가 자식을 stop_parser로
        정리하고 ParserRun.close로 폴더를 지운다.

        :param request: 이번 문서의 원본·결과·limits.json 경로.
        :return: 분석을 시작한 자식과 작업 폴더.
        """

        run = self.run
        self.run = None

        if run is None or run.process.returncode is not None:
            if run is not None:
                await run.process.wait()
                run.close()

            run = await spawn_parser()

        try:
            await send_request(run.process, request)
        except (BrokenPipeError, ConnectionResetError):
            # 확인한 직후 자식이 끝난 경우다. 새 자식으로 한 번만 다시 보낸다.
            await stop_parser(run.process)
            run.close()
            run = await spawn_parser()
            await send_request(run.process, request)

        return run

    async def close(self) -> None:
        """
        미리 띄운 자식이 있으면 끝내고 회수한 뒤 작업 폴더를 지운다. worker가 종료할 때 부른다.

        :return: 없음.
        """

        run = self.run
        self.run = None

        if run is not None:
            await stop_parser(run.process)
            run.close()


async def send_request(process: asyncio.subprocess.Process, request: ParserRequest) -> None:
    """
    작업 경로를 JSON 한 줄로 자식 stdin에 쓰고 stdin을 닫는다.

    :param process: 대기 모드 파서 자식.
    :param request: 보낼 작업 경로.
    :return: 없음.
    :raises BrokenPipeError: 자식이 이미 끝나 쓸 수 없는 경우.
    :raises ConnectionResetError: 쓰는 도중 자식이 끝난 경우.
    """

    assert process.stdin is not None
    process.stdin.write(request.model_dump_json().encode() + b"\n")
    await process.stdin.drain()
    process.stdin.close()
    await process.stdin.wait_closed()
