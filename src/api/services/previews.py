"""
PDF 페이지 또는 PNG/JPEG 렌더 프로세스를 제한된 동시성/시간 안에 실행하고 임시 파일·자식을 정리한다.
"""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

MAX_PREVIEW_BYTES = 5 * 1024 * 1024


async def render_page(content: bytes, page_no: int, limiter: asyncio.Semaphore) -> bytes:
    """
    프로세스당 한 렌더만 허용하고 대기 100ms/실행 5초 상한으로 PNG를 반환한다.

    :param content: 권한과 checksum을 확인한 PDF/PNG/JPEG 원본.
    :param page_no: 1부터 시작하는 페이지 번호.
    :param limiter: 프로세스별 렌더 동시성 제한.
    :return: 크기를 검증한 PNG bytes.
    :raises HTTPException: 렌더 중이면 429, 시간 초과 504, 렌더 실패 422.
    """

    try:
        await asyncio.wait_for(limiter.acquire(), timeout=0.1)
    except TimeoutError:
        raise HTTPException(429, detail={"code": "PREVIEW_BUSY"}) from None

    try:
        with TemporaryDirectory(prefix="folqena-preview-") as directory:
            source = Path(directory) / "original.pdf"
            output = Path(directory) / "page.png"
            await asyncio.to_thread(source.write_bytes, content)
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "api.render_preview",
                str(source),
                str(output),
                str(page_no),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env={"LANG": "C.UTF-8", "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
            )

            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                raise HTTPException(504, detail={"code": "PREVIEW_TIMEOUT"}) from None
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

            if process.returncode != 0 or not output.is_file():
                raise HTTPException(422, detail={"code": "PREVIEW_UNAVAILABLE"})

            if output.stat().st_size > MAX_PREVIEW_BYTES:
                raise HTTPException(422, detail={"code": "PREVIEW_SIZE_LIMIT"})

            return await asyncio.to_thread(output.read_bytes)
    finally:
        limiter.release()
