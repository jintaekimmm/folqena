"""
worker가 문서 분석에 쓰는 파서 자식(python -m worker.parse_document --standby)을 띄우고 넘긴다.

파서 자식은 문서마다 새로 띄운다(한 프로세스가 문서 하나만 처리한다). 새 프로세스는 import와
모듈 준비에 1쪽 문서 기준 몇 초가 걸리므로, worker가 기다리는 동안 다음 문서용 자식을 하나
미리 띄워 둔다(ParserStandby.prepare). 미리 띄운 자식은 모듈만 불러 두고 stdin에서 경로 한 줄을
기다린다. 문서를 처리하는 동안에는 미리 띄우지 않아 두 자식의 메모리가 겹치지 않는다.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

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


async def spawn_parser() -> asyncio.subprocess.Process:
    """
    대기 모드 파서 자식을 띄운다. 자식은 모듈을 불러 둔 뒤 stdin의 작업 한 줄을 기다린다.

    :return: stdin·stdout이 파이프로 연결된 자식 프로세스. stderr 원문은 버린다.
    """

    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "worker.parse_document",
        "--standby",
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
    worker 하나가 소유하는 미리 띄운 파서 자식 하나를 관리한다.

    worker는 문서를 한 번에 하나만 처리하므로 동시에 부르지 않는다.
    """

    def __init__(self) -> None:
        """
        미리 띄운 자식이 없는 상태로 시작한다.

        :return: 없음.
        """

        self.process: asyncio.subprocess.Process | None = None
        self.spawned_at: float | None = None

    async def prepare(self) -> None:
        """
        미리 띄운 자식이 없으면 새로 띄운다. worker가 기다리는 동안에만 부른다.

        미리 띄운 자식이 문서를 받기 전에 끝났으면 회수하고, 마지막으로 띄운 뒤
        PARSER_RESPAWN_SECONDS가 지났을 때만 다시 띄운다.

        :return: 없음.
        """

        if self.process is not None and self.process.returncode is None:
            return

        if self.process is not None:
            await self.process.wait()
            self.process = None

        recently_spawned = (
            self.spawned_at is not None
            and time.monotonic() - self.spawned_at < PARSER_RESPAWN_SECONDS
        )
        if recently_spawned:
            return

        self.process = await spawn_parser()
        self.spawned_at = time.monotonic()

    async def start(self, request: ParserRequest) -> asyncio.subprocess.Process:
        """
        미리 띄운 자식(없거나 끝났으면 새 자식)에 작업 경로를 보내 분석을 시작시킨다.

        넘긴 자식은 더 이상 이 객체가 소유하지 않는다. 호출자가 기다리고 정리한다.

        :param request: 이번 문서의 원본·결과·limits.json 경로.
        :return: 분석을 시작한 자식 프로세스.
        """

        process = self.process
        self.process = None

        if process is None or process.returncode is not None:
            if process is not None:
                await process.wait()

            process = await spawn_parser()

        try:
            await send_request(process, request)
        except (BrokenPipeError, ConnectionResetError):
            # 확인한 직후 자식이 끝난 경우다. 새 자식으로 한 번만 다시 보낸다.
            await stop_parser(process)
            process = await spawn_parser()
            await send_request(process, request)

        return process

    async def close(self) -> None:
        """
        미리 띄운 자식이 있으면 끝내고 회수한다. worker가 종료할 때 부른다.

        :return: 없음.
        """

        process = self.process
        self.process = None

        if process is not None:
            await stop_parser(process)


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
