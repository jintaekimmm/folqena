"""
격리 문서 스택의 실제 RapidOCR/ONNX Runtime로 스캔·혼합 PDF와 중복 제거를 검사한다.
"""

import asyncio
import os
from uuid import uuid4

import pytest

from tests.fixtures.pdf import make_ocr_pdf, make_pdf
from tests.integration.test_documents import client, wait_finished

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENT_OCR") != "1", reason="isolated RapidOCR worker required"
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["scan", "mixed", "searchable"])
async def test_actual_pdf_ocr_and_native_text(kind: str) -> None:
    """
    실제 스캔·혼합·검색형 스캔의 OCR와 기존 텍스트·페이지 출처·중복 제거를 확인한다.

    :param kind: 이미지 전용·별도 이미지/텍스트·텍스트와 겹친 이미지 구분.
    :return: 없음.
    """

    content = make_ocr_pdf(mixed=kind == "mixed", searchable_scan=kind == "searchable")

    async with client() as api:
        response = await api.post(
            "/documents",
            params={"filename": f"{kind}.pdf"},
            headers={"Idempotency-Key": str(uuid4())},
            content=content,
        )
        assert response.status_code == 202
        document = response.json()
        finished = await wait_finished(api, document["id"], attempts=660)
        assert finished["status"] == "succeeded", finished
        result = await api.get(f"/documents/{document['id']}/result")
        assert result.status_code == 200
        parsed = result.json()
        texts = parsed["document"]["texts"]
        assert all(item["prov"][0]["page_no"] == 1 for item in texts)
        assert parsed["ocr"]["used"] and parsed["ocr"]["regions"] == 1
        assert parsed["ocr"]["engine"] == "rapidocr"
        assert parsed["ocr"]["detection_model"] == "ppocrv6_small"
        assert parsed["ocr"]["processed_pixels"] > 0
        assert parsed["ocr"]["version"] == "3.10.0"

        if kind == "mixed":
            assert any("PDF page 1 value 0" in item["text"] for item in texts)
            assert any("SCANNED DOCUMENT 2026" in item["text"] for item in texts)
            assert parsed["ocr"]["items"]
        elif kind == "searchable":
            assert len(texts) == 1
            assert "한글 문서" in texts[0]["text"]
            assert not parsed["ocr"]["items"]
        else:
            assert any("PDF page" in item["text"] for item in texts)
            assert "한글문서" in "".join(item["text"].replace(" ", "") for item in texts)
            assert parsed["ocr"]["items"]

        original = await api.get(f"/documents/{document['id']}/original")
        assert original.content == content


@pytest.mark.asyncio
async def test_cancelled_ocr_never_publishes_result() -> None:
    """
    실제 RapidOCR worker가 claim한 OCR 작업을 취소하고 원본은 유지하면서 결과 공개를 막는다.

    :return: 없음.
    """

    async with client() as api:
        response = await api.post(
            "/documents",
            params={"filename": "cancel-scan.pdf"},
            headers={"Idempotency-Key": str(uuid4())},
            content=make_ocr_pdf(),
        )
        assert response.status_code == 202
        document = response.json()

        for _ in range(100):
            status = (await api.get(f"/jobs/{document['job_id']}")).json()

            if status["status"] == "running":
                break

            await asyncio.sleep(0.1)

        assert status["status"] == "running"
        await asyncio.sleep(0.5)
        cancelled = await api.post(f"/jobs/{document['job_id']}/cancel")
        assert cancelled.json()["status"] == "cancelled"
        await asyncio.sleep(3)
        assert (await api.get(f"/jobs/{document['job_id']}")).json()["status"] == "cancelled"
        assert (await api.get(f"/documents/{document['id']}/result")).status_code == 409
        assert (await api.get(f"/documents/{document['id']}/original")).status_code == 200


@pytest.mark.asyncio
async def test_empty_ocr_is_failure_without_partial_result() -> None:
    """
    빈 PDF의 실제 OCR 빈 결과를 성공이나 재시도 루프로 바꾸지 않는지 확인한다.

    :return: 없음.
    """

    async with client() as api:
        response = await api.post(
            "/documents",
            params={"filename": "blank.pdf"},
            headers={"Idempotency-Key": str(uuid4())},
            content=make_pdf(pages=1, empty_last=True),
        )
        assert response.status_code == 202
        document = response.json()
        finished = await wait_finished(api, document["id"], attempts=660)
        assert finished["status"] == "failed"
        assert finished["error_code"] == "OCR_NO_TEXT"
        assert finished["attempts"] == 1
        assert (await api.get(f"/documents/{document['id']}/result")).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
async def test_actual_png_ocr_original_and_preview(mode: str) -> None:
    """
    실제 PNG를 업로드해 투명/불투명 원본의 OCR 텍스트와 정규화 미리보기를 확인한다.

    :param mode: 흰 배경 RGB 또는 투명 배경 RGBA.
    :return: 없음.
    """

    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    output = BytesIO()

    with Image.new(mode, (1000, 180), "white" if mode == "RGB" else (0, 0, 0, 0)) as image:
        ImageDraw.Draw(image).text(
            (25, 50), "PNG DOCUMENT 2026", fill="black", font=ImageFont.load_default(size=50)
        )
        image.save(output, format="PNG")

    content = output.getvalue()
    async with client() as api:
        response = await api.post(
            "/documents",
            params={"filename": "synthetic.PNG"},
            headers={"Idempotency-Key": str(uuid4())},
            content=content,
        )
        assert response.status_code == 202
        document = response.json()
        finished = await wait_finished(api, document["id"], attempts=660)
        assert finished["status"] == "succeeded", finished
        result = (await api.get(f"/documents/{document['id']}/result")).json()
        assert any("PNG DOCUMENT 2026" in text["text"] for text in result["document"]["texts"])
        assert result["quality"]["status"] == "passed"
        original = await api.get(f"/documents/{document['id']}/original")
        assert original.content == content
        assert original.headers["Content-Disposition"].endswith('.png"')
        preview = await api.get(f"/documents/{document['id']}/pages/1/preview")
        assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
