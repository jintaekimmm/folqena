"""
실제 PNG 렌더의 크기/형식과 없는 페이지·렌더 동시성 거부를 검사한다.
"""

import asyncio
from io import BytesIO

import pytest
from fastapi import HTTPException
from PIL import Image

from api.services.previews import render_page
from tests.fixtures.pdf import make_pdf


@pytest.mark.asyncio
async def test_preview_renders_only_requested_page_as_bounded_png() -> None:
    """
    실제 subprocess가 PDF의 두 번째 페이지를 PNG 상한 안에서 렌더하는지 확인한다.

    :return: 없음.
    """

    png = await render_page(make_pdf(), 2, asyncio.Semaphore(1))

    with Image.open(BytesIO(png)) as image:
        assert image.format == "PNG"
        assert max(image.size) <= 1600
        assert image.width > 0 and image.height > 0


@pytest.mark.asyncio
async def test_preview_rejects_missing_page_and_busy_renderer() -> None:
    """
    존재하지 않는 페이지는 실패하고 렌더 슬롯이 차 있으면 대기를 제한하는지 확인한다.

    :return: 없음.
    """

    limiter = asyncio.Semaphore(1)

    with pytest.raises(HTTPException) as error:
        await render_page(make_pdf(), 3, limiter)

    assert error.value.status_code == 422

    with pytest.raises(HTTPException) as busy:
        await render_page(make_pdf(), 1, asyncio.Semaphore(0))

    assert busy.value.status_code == 429
    assert not limiter.locked()
