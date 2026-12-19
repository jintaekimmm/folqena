"""
PDFium으로 텍스트 PDF를 읽고 Docling 스키마에 페이지별 본문과 출처를 기록한다.

레이아웃 모델·표 구조 추정은 실행하지 않는다. OCR adapter가 있을 때만 이미지 영역을 인식한다.
"""

import time
import unicodedata
from contextlib import closing
from math import ceil, sqrt

import pypdfium2 as pdfium
from docling_core.types.doc.base import BoundingBox, CoordOrigin, Size
from docling_core.types.doc.common.reference import ProvenanceItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.labels import DocItemLabel
from PIL.Image import Image

from domain.common.ooxml import InvalidDocument
from domain.common.system_settings import PDF_MAX_PAGES
from worker.ocr import PDFOCR, OCRItem
from worker.progress import ParserProgress, report_progress

MAX_PAGE_OBJECTS = 10000
MAX_TEXT_CHARACTERS = 1000000
RENDER_SCALE = 300 / 72
# 문서 하나에서 OCR로 읽는 픽셀 상한의 최솟값. 실제 상한은 ocr_pixel_budget이 쪽수로 정한다.
MAX_OCR_PIXELS = 80000000
MAX_OCR_PAGE_PIXELS = 24000000
# 300dpi로 MAX_OCR_PAGE_PIXELS를 넘는 대형 페이지(A2·A0 등)는 상한에 맞춰 해상도를 낮춘다.
# 100dpi 미만이 필요한 페이지는 글자가 읽히지 않을 수 있어 자원 상한 오류로 거부한다.
MIN_RENDER_SCALE = 100 / 72
RENDER_SCALE_STEP = 0.995


def ocr_pixel_budget(pages: int) -> int:
    """
    문서 하나에서 OCR로 읽을 수 있는 전체 픽셀 수를 쪽수로 정한다.

    모든 쪽이 전체 스캔이어도 한 쪽 상한까지는 읽는다. 오래 걸리는 문서는 쪽수를 반영한
    분석 제한 시간이 멈춘다.

    :param pages: PDF 쪽수.
    :return: 문서당 OCR 픽셀 상한.
    """

    return max(MAX_OCR_PIXELS, pages * MAX_OCR_PAGE_PIXELS)


def page_render_scale(width: float, height: float) -> float:
    """
    한 페이지를 OCR 렌더할 배율을 정한다.

    300dpi 렌더 픽셀(가로·세로 각각 올림 여유 1px)이 MAX_OCR_PAGE_PIXELS 이하면 300dpi를 쓴다.
    넘으면 상한 이하가 될 때까지 배율을 낮춘다. 같은 페이지 크기에는 항상 같은 값을 반환한다.

    :param width: 페이지 너비(pt).
    :param height: 페이지 높이(pt).
    :return: PDF pt당 픽셀 배율. RENDER_SCALE 이하 MIN_RENDER_SCALE 이상이다.
    :raises InvalidDocument: 상한을 맞추려면 100dpi 미만이 필요한 경우(PDF_OCR_RESOURCE_LIMIT).
    """

    scale = min(RENDER_SCALE, sqrt(MAX_OCR_PAGE_PIXELS / max(1.0, width * height)))
    while int(width * scale + 1) * int(height * scale + 1) > MAX_OCR_PAGE_PIXELS:
        scale *= RENDER_SCALE_STEP

    if scale < MIN_RENDER_SCALE:
        raise InvalidDocument("PDF_OCR_RESOURCE_LIMIT")

    return scale


def parse_pdf(
    content: bytes, ocr: PDFOCR | None = None, max_pages: int = PDF_MAX_PAGES.default
) -> DoclingDocument:
    """
    페이지·객체·문자 상한을 검사하고 실제 텍스트 사각형과 페이지 번호를 보존한다.

    쪽수 상한을 통과하면 PDF_PAGES_COUNTED 진행 이벤트로 쪽수를 부모 worker에 알린다.

    PDFium 객체는 성공/실패 모두 닫는다. OCR이 꺼져 있으면 이미지/빈 페이지를 OCR 필요로 거부한다.

    :param ocr: 설정한 실행 장치의 RapidOCR adapter. None이면 OCR 필요 파일을 거부한다.
    :param content: 파일 크기 상한과 PDF 시그니처를 검사한 원본.
    :param max_pages: 분석할 수 있는 최대 쪽수(관리 화면의 문서 분석 설정). 넘으면 PDF_PAGE_LIMIT.
    :return: 페이지별 텍스트가 있는 Docling 문서. 표는 일반 텍스트로만 보존한다.
    :raises InvalidDocument: 손상/암호화·페이지/객체/문자 상한·OCR 필요 문서.
    """

    try:
        with pdfium.PdfDocument(content) as source:
            if not 0 < len(source) <= max_pages:
                raise InvalidDocument("PDF_PAGE_LIMIT")

            # 부모 worker는 이 쪽수로 분석 제한 시간과 lease를 늘린다.
            report_progress(ParserProgress(event="PDF_PAGES_COUNTED", total_pages=len(source)))

            document = DoclingDocument(name="PDF document")
            total_characters = 0
            total_pixels = 0

            for index in range(len(source)):
                started = time.monotonic()
                report_progress(
                    ParserProgress(
                        event="PAGE_STARTED",
                        page_no=index + 1,
                        total_pages=len(source),
                    )
                )
                with closing(source[index]) as page:
                    image_regions = []
                    transforms = [pdfium.PdfMatrix() for _ in range(9)]
                    path_regions = []
                    path_count = 0
                    for count, obj in enumerate(page.get_objects(max_depth=8), start=1):
                        if count > MAX_PAGE_OBJECTS:
                            raise InvalidDocument("PDF_OBJECT_LIMIT")

                        if obj.type == pdfium.raw.FPDF_PAGEOBJ_FORM and obj.level >= 7:
                            raise InvalidDocument("PDF_FORM_DEPTH_LIMIT")

                        if obj.type == pdfium.raw.FPDF_PAGEOBJ_FORM:
                            transforms[obj.level + 1] = obj.get_matrix().multiply(
                                transforms[obj.level]
                            )

                        if obj.type == pdfium.raw.FPDF_PAGEOBJ_PATH:
                            path_count += 1
                            left, bottom, right, top = transforms[obj.level].on_rect(
                                *obj.get_bounds()
                            )
                            if 0.4 < right - left < 40 and 1 < top - bottom < 40:
                                path_regions.append((left - 2, bottom - 2, right + 2, top + 2))

                        if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                            image_regions.append(transforms[obj.level].on_rect(*obj.get_bounds()))

                    with closing(page.get_textpage()) as textpage:
                        characters = textpage.count_chars()
                        total_characters += characters

                        if total_characters > MAX_TEXT_CHARACTERS:
                            raise InvalidDocument("PDF_TEXT_LIMIT")

                        text = textpage.get_text_bounded()

                        rectangles = [
                            textpage.get_rect(number) for number in range(textpage.count_rects())
                        ]
                        width, height = page.get_size()
                        document.add_page(page_no=index + 1, size=Size(width=width, height=height))
                        native_boxes = [
                            BoundingBox(
                                l=left,
                                b=bottom,
                                r=right,
                                t=top,
                                coord_origin=CoordOrigin.BOTTOMLEFT,
                            )
                            for left, bottom, right, top in rectangles
                        ]

                        native_sources = [
                            (
                                box,
                                textpage.get_text_bounded(
                                    left=box.l, bottom=box.b - 2, right=box.r, top=box.t + 2
                                ),
                            )
                            for box in native_boxes
                        ]

                        if not native_text_is_usable(text):
                            text = ""
                            native_sources = []
                            image_regions = [(0, 0, width, height)]
                            if ocr is not None:
                                ocr.issues.append(
                                    {"code": "PDF_NATIVE_TEXT_UNRELIABLE", "page_no": index + 1}
                                )

                        if text.strip():
                            if not native_boxes:
                                raise InvalidDocument("PDF_TEXT_GEOMETRY_MISSING")

                            bbox = BoundingBox(
                                l=min(box.l for box in native_boxes),
                                b=min(box.b for box in native_boxes),
                                r=max(box.r for box in native_boxes),
                                t=max(box.t for box in native_boxes),
                                coord_origin=CoordOrigin.BOTTOMLEFT,
                            )
                            document.add_text(
                                label=DocItemLabel.TEXT,
                                text=text,
                                prov=ProvenanceItem(
                                    page_no=index + 1, bbox=bbox, charspan=(0, len(text))
                                ),
                            )

                        letters = sum(char.isalpha() for char in text)
                        outlined_body = path_count >= 100 and letters < len(text.strip()) * 0.1
                        if outlined_body:
                            image_regions = [(0, 0, width, height)]
                        elif len(path_regions) >= 10:
                            image_regions.extend(path_regions)

                        if outlined_body or len(path_regions) >= 10:
                            if ocr is not None:
                                ocr.issues.append(
                                    {"code": "PDF_VECTOR_TEXT_REVIEW", "page_no": index + 1}
                                )

                        if not text.strip() and not image_regions:
                            image_regions = [(0, 0, width, height)]

                        initial_items = len(ocr.items) if ocr is not None else 0

                        if image_regions:
                            if ocr is None:
                                raise InvalidDocument("PDF_OCR_REQUIRED")

                            scale = page_render_scale(width, height)
                            if scale < RENDER_SCALE:
                                ocr.issues.append(
                                    {
                                        "code": "PDF_OCR_REDUCED_RESOLUTION",
                                        "page_no": index + 1,
                                        "dpi": round(scale * 72),
                                    }
                                )

                            if page.get_rotation() != 0:
                                raise InvalidDocument("PDF_OCR_ROTATION_NOT_SUPPORTED")

                            regions = merge_regions(image_regions, width, height, scale=scale)

                            if len(regions) > 64:
                                regions = [(0, 0, ceil(width * scale), ceil(height * scale))]

                            total_pixels += sum(
                                (right - left) * (bottom - top)
                                for left, top, right, bottom in regions
                            )
                            if total_pixels > ocr_pixel_budget(len(source)):
                                raise InvalidDocument("PDF_OCR_RESOURCE_LIMIT")

                            with closing(page.render(scale=scale)) as bitmap:
                                image = bitmap.to_pil()

                                try:
                                    for region in regions:
                                        add_ocr_region(
                                            document,
                                            index + 1,
                                            image,
                                            region,
                                            native_sources,
                                            ocr,
                                            scale=scale,
                                            page_height=height,
                                        )
                                finally:
                                    image.close()

                        if ocr is not None:
                            ocr.pages.append(
                                {
                                    "page_no": index + 1,
                                    "native_characters": len(text.strip()),
                                    "ocr_lines": len(ocr.items) - initial_items,
                                    "image_regions": len(image_regions),
                                }
                            )

                        report_progress(
                            ParserProgress(
                                event="PAGE_FINISHED",
                                page_no=index + 1,
                                total_pages=len(source),
                                completed=index + 1,
                                lines=len(ocr.items) - initial_items if ocr else 0,
                                elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                            )
                        )

            if sum(len(item.text) for item in document.texts) > MAX_TEXT_CHARACTERS:
                raise InvalidDocument("PDF_TEXT_LIMIT")

            return document
    except pdfium.PdfiumError as error:
        code = (
            "PDF_ENCRYPTED"
            if error.err_code == pdfium.raw.FPDF_ERR_PASSWORD
            else "PDF_INVALID_STRUCTURE"
        )
        raise InvalidDocument(code) from None


def merge_regions(
    regions: list[tuple[float, float, float, float]], width: float, height: float, scale: float = 2
) -> list[tuple[int, int, int, int]]:
    """
    PDF 이미지 영역을 렌더 픽셀로 변환하고 겹친 영역을 합쳐 중복 OCR을 방지한다.

    :param regions: PDF 좌하단 원점의 이미지 사각형.
    :param width: 페이지 너비.
    :param height: 페이지 높이.
    :param scale: PDF point에 대한 렌더 픽셀 배율.
    :return: 이미지에 맞춰 자른 좌상단 원점의 렌더 픽셀 사각형.
    """

    from math import ceil, floor

    merged: list[tuple[int, int, int, int]] = []

    for left, bottom, right, top in regions:
        current = (
            max(0, floor(left * scale)),
            max(0, floor((height - top) * scale)),
            min(ceil(width * scale), ceil(right * scale)),
            min(ceil(height * scale), ceil((height - bottom) * scale)),
        )

        if current[2] <= current[0] or current[3] <= current[1]:
            raise InvalidDocument("PDF_INVALID_IMAGE_REGION")

        remaining = list(merged)
        merged = []

        while remaining:
            other = remaining.pop()

            if (
                current[0] <= other[2]
                and other[0] <= current[2]
                and current[1] <= other[3]
                and other[1] <= current[3]
            ):
                current = (
                    min(current[0], other[0]),
                    min(current[1], other[1]),
                    max(current[2], other[2]),
                    max(current[3], other[3]),
                )
                remaining.extend(merged)
                merged = []
            else:
                merged.append(other)

        merged.append(current)

    return merged


def add_ocr_region(
    document: DoclingDocument,
    page_no: int,
    image: "Image",
    region: tuple[int, int, int, int],
    native_sources: list[tuple[BoundingBox, str]],
    ocr: PDFOCR,
    scale: float = 2,
    page_height: float | None = None,
) -> None:
    """
    이미지 영역만 인식하고 기존 텍스트와 겹친 행을 제외해 실제 페이지 좌표로 추가한다.

    :param document: OCR 행을 추가할 Docling 문서.
    :param page_no: 1부터 시작하는 페이지 번호.
    :param image: 지정 배율로 렌더한 전체 페이지 이미지.
    :param region: 렌더 이미지에서 자를 영역.
    :param native_sources: 같은 페이지의 실제 사각형과 해당 사각형 안의 기존 텍스트.
    :param ocr: 설정한 실행 장치의 RapidOCR adapter.
    :param scale: PDF point에 대한 이미지 픽셀 배율.
    :param page_height: 원본 페이지 높이. 없으면 이미지 높이/배율로 계산한다.
    :return: 없음.
    """

    crop = image.crop(region)
    issue_start = len(ocr.issues)

    try:
        lines = ocr.recognize(crop)
    finally:
        crop.close()

    for issue in ocr.issues[issue_start:]:
        issue.setdefault("page_no", page_no)
        if "pixel_bbox" in issue:
            relative = BoundingBox.model_validate(issue.pop("pixel_bbox"))
            issue["bbox"] = BoundingBox(
                l=(region[0] + relative.l) / scale,
                t=(region[1] + relative.t) / scale,
                r=(region[0] + relative.r) / scale,
                b=(region[1] + relative.b) / scale,
                coord_origin=CoordOrigin.TOPLEFT,
            ).model_dump(mode="json")

    if not lines:
        ocr.issues.append(
            {
                "code": "OCR_REGION_NO_TEXT",
                "page_no": page_no,
                "bbox": {
                    "l": region[0] / scale,
                    "t": region[1] / scale,
                    "r": region[2] / scale,
                    "b": region[3] / scale,
                    "coord_origin": "TOPLEFT",
                },
            }
        )

    for line in lines:
        left = (region[0] + min(x for x, _ in line.polygon)) / scale
        right = (region[0] + max(x for x, _ in line.polygon)) / scale
        top = (region[1] + min(y for _, y in line.polygon)) / scale
        bottom = (region[1] + max(y for _, y in line.polygon)) / scale
        box = BoundingBox(l=left, r=right, t=top, b=bottom, coord_origin=CoordOrigin.TOPLEFT)
        area = (right - left) * (bottom - top)

        if area <= 0:
            raise InvalidDocument("OCR_INVALID_RESULT")

        if not line.text.strip():
            ocr.issues.append(
                {
                    "code": "OCR_TEXT_UNREADABLE",
                    "page_no": page_no,
                    "bbox": box.model_dump(mode="json"),
                }
            )
            continue

        overlaps_native = False

        for native, native_text in native_sources:
            converted = native.to_top_left_origin(
                page_height=page_height if page_height is not None else image.height / scale
            )
            horizontal_overlap = max(0, min(right, converted.r) - max(left, converted.l))
            vertical_overlap = max(0, min(bottom, converted.b) - max(top, converted.t))

            # 폰트 metrics가 없으면 글자 높이가 1pt 미만일 수 있어 같은 행의 기준선을 확인한다.
            baseline = (converted.b + converted.t) / 2

            if converted.b - converted.t < 1 and top <= baseline <= bottom:
                vertical_overlap = bottom - top

            intersection = horizontal_overlap * vertical_overlap

            same_text = (
                "".join(line.text.split()).casefold() in "".join(native_text.split()).casefold()
            )
            if intersection / area >= 0.3 and same_text:
                overlaps_native = True
                break

        if overlaps_native:
            continue

        item = document.add_text(
            label=DocItemLabel.TEXT,
            text=line.text,
            prov=ProvenanceItem(page_no=page_no, bbox=box, charspan=(0, len(line.text))),
        )
        metadata: OCRItem = {"ref": item.self_ref, "confidence": line.confidence}
        ocr.line_geometry[item.self_ref] = [
            ((region[0] + x) / scale, (region[1] + y) / scale) for x, y in line.polygon
        ]
        if line.original_text is not None and line.original_confidence is not None:
            metadata["original_text"] = line.original_text
            metadata["original_confidence"] = line.original_confidence
            if line.original_text != line.text:
                ocr.issues.append(
                    {
                        "code": "OCR_RECOGNITION_CHANGED",
                        "page_no": page_no,
                        "bbox": box.model_dump(mode="json"),
                    }
                )

        ocr.items.append(metadata)


def native_text_is_usable(text: str) -> bool:
    """
    대체 문자·private-use·비정상 제어 문자가 많은 텍스트 레이어를 OCR로 재확인한다.

    :param text: PDFium이 추출한 문자열. 언어/숫자 비중만으로 정상 본문을 거부하지 않는다.
    :return: 잘못된 코드 포인트가 1% 이내이면 True.
    """

    invalid = sum(
        char == "\ufffd"
        or unicodedata.category(char) in ("Co", "Cs")
        or (unicodedata.category(char) == "Cc" and not char.isspace())
        for char in text
    )
    return invalid <= len(text) * 0.01
