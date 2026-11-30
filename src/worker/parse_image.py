"""
PNG/JPEG 한 장의 전체 픽셀을 OCR하고 원본 픽셀 좌표로 Docling 출처를 저장한다.
"""

import time
from math import sqrt

from docling_core.types.doc.base import Size
from docling_core.types.doc.document import DoclingDocument
from PIL import Image

from domain.common.images import MAX_IMAGE_PIXELS, open_document_image
from domain.common.ooxml import InvalidDocument
from worker.ocr import PDFOCR
from worker.parse_pdf import add_ocr_region
from worker.progress import ParserProgress, report_progress


def parse_image(content: bytes, ocr: PDFOCR | None) -> DoclingDocument:
    """
    작은 이미지의 글씨를 확대하고 겹친 타일 OCR을 원본 크기/좌표로 결합한다.

    :param content: PNG/JPEG 원본 bytes.
    :param ocr: RapidOCR adapter. 비활성화이면 원문을 빈 결과로 바꾸지 않는다.
    :return: 이미지 한 장을 한 페이지로 표현한 Docling 문서.
    :raises InvalidDocument: 이미지 거부 또는 OCR 비활성화인 경우.
    """

    if ocr is None:
        raise InvalidDocument("IMAGE_OCR_REQUIRED")

    started = time.monotonic()
    report_progress(ParserProgress(event="PAGE_STARTED", page_no=1, total_pages=1))

    with open_document_image(content) as original:
        width, height = original.size
        scale = min(3, max(1, 1600 / min(width, height)), sqrt(MAX_IMAGE_PIXELS / (width * height)))
        target = (round(width * scale), round(height * scale))
        document = DoclingDocument(name="Image document")
        document.add_page(page_no=1, size=Size(width=width, height=height))

        with original.resize(target, Image.Resampling.LANCZOS) as image:
            add_ocr_region(
                document,
                1,
                image,
                (0, 0, image.width, image.height),
                [],
                ocr,
                scale=image.width / width,
                page_height=height,
            )

        ocr.pages.append(
            {
                "page_no": 1,
                "native_characters": 0,
                "ocr_lines": len(ocr.items),
                "source_pixels": [width, height],
                "image_scale": scale,
            }
        )
        report_progress(
            ParserProgress(
                event="PAGE_FINISHED",
                page_no=1,
                total_pages=1,
                completed=1,
                lines=len(ocr.items),
                elapsed_ms=round((time.monotonic() - started) * 1000, 2),
            )
        )
        return document
