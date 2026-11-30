"""
외부 파일·폰트 다운로드 없이 한영 텍스트·빈 페이지·이미지가 있는 합성 PDF를 생성한다.
"""


def make_pdf(pages: int = 2, empty_last: bool = False, image: bool = False) -> bytes:
    """
    PDF 기본 한글 CID 폰트와 영어 폰트로 페이지 번호가 구분되는 테스트 파일을 만든다.

    :param pages: 생성할 페이지 수.
    :param empty_last: 마지막 페이지의 텍스트를 비워 OCR 필요 경로를 검사한다.
    :param image: 첫 페이지에 작은 회색 이미지를 추가한다.
    :return: 올바른 xref와 페이지 트리가 있는 합성 PDF bytes.
    """

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type0 /BaseFont /HYGoThic-Medium "
        b"/Encoding /UniKS-UCS2-H /DescendantFonts [5 0 R] >>",
        b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /HYGoThic-Medium "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Korea1) /Supplement 1 >> >>",
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream",
    ]
    kids = []

    for index in range(pages):
        page_id = len(objects) + 1
        kids.append(f"{page_id} 0 R")
        stream = b""

        if not (empty_last and index == pages - 1):
            korean = "한글 문서".encode("utf-16-be").hex()
            stream = (
                f"BT /F1 16 Tf 50 750 Td (PDF page {index + 1} value 0) Tj ET\n"
                f"BT /F2 16 Tf 50 700 Td <{korean}> Tj ET\n"
            ).encode()

        if image and index == 0:
            stream += b"q 10 0 0 10 50 500 cm /Im1 Do Q\n"

        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> "
            f"/XObject << /Im1 6 0 R >> >> /Contents {page_id + 1} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream")

    objects[1] = f"<< /Type /Pages /Count {pages} /Kids [{' '.join(kids)}] >>".encode()

    return serialize_pdf(objects)


def serialize_pdf(objects: list[bytes]) -> bytes:
    """
    합성 PDF 객체의 실제 offset으로 xref를 만들어 손상 복구에 의존하지 않는다.

    :param objects: 번호순 PDF 객체 bytes.
    :return: 정상 xref가 있는 PDF bytes.
    """

    output = bytearray(b"%PDF-1.7\n")
    offsets = [0]

    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")

    xref = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())

    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())

    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )

    return bytes(output)


def make_ocr_pdf(mixed: bool = False, searchable_scan: bool = False) -> bytes:
    """
    공개 한글 폰트의 픽셀 이미지와 합성 PDF로 스캔·혼합·검색 가능한 스캔을 생성한다.

    :param mixed: 기존 텍스트 페이지 아래 별도 영어 이미지 영역을 추가한다.
    :param searchable_scan: 원본 텍스트와 같은 위치에 렌더 이미지를 겹쳐 중복 제거를 검사한다.
    :return: OCR로 읽어야 하는 실제 이미지 객체가 포함된 PDF bytes.
    """

    from contextlib import closing
    from io import BytesIO

    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw, ImageFont

    with pdfium.PdfDocument(make_pdf(pages=1)) as original:
        with closing(original[0]) as source:
            if mixed and not searchable_scan:
                image = Image.new("RGB", (1000, 180), "white")
                ImageDraw.Draw(image).text(
                    (25, 50),
                    "SCANNED DOCUMENT 2026",
                    fill="black",
                    font=ImageFont.load_default(size=50),
                )
                matrix = pdfium.PdfMatrix(a=500, d=90, e=50, f=400)
            elif not searchable_scan:
                image = Image.new("RGB", (1224, 1584), "white")
                drawing = ImageDraw.Draw(image)
                font = ImageFont.truetype("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", 48)
                drawing.text((100, 80), "PDF page 1 value 0", fill="black", font=font)
                drawing.text((100, 180), "한글 문서", fill="black", font=font)
                matrix = pdfium.PdfMatrix(a=612, d=792)
            else:
                with closing(source.render(scale=2)) as rendered:
                    image = rendered.to_pil().copy()

                matrix = pdfium.PdfMatrix(a=612, d=792)

    try:
        document = (
            pdfium.PdfDocument(make_pdf(pages=1))
            if mixed or searchable_scan
            else pdfium.PdfDocument.new()
        )

        with document:
            page = document[0] if mixed or searchable_scan else document.new_page(612, 792)

            with closing(page), closing(pdfium.PdfBitmap.from_pil(image)) as bitmap:
                obj = pdfium.PdfImage.new(document)
                obj.set_bitmap(bitmap)
                obj.set_matrix(matrix)
                page.insert_obj(obj)
                page.gen_content()
                output = BytesIO()
                document.save(output)
                return output.getvalue()
    finally:
        image.close()


def make_form_pdf(image: bool = False) -> bytes:
    """
    두 단계 Form XObject의 텍스트와 선택 이미지를 변환 행렬과 함께 만든다.

    :param image: 내부 이미지 객체를 넣어 페이지 좌표 합성을 검사할지 여부.
    :return: 실제 업무 문서가 아닌 합성 PDF.
    """

    outer = b"/Inner Do"
    inner = b"BT /H 12 Tf 10 250 Td (FORM EVIDENCE) Tj ET"

    if image:
        inner += b" q 40 0 0 20 10 150 cm /Img Do Q"

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] "
            b"/Resources << /XObject << /Outer 4 0 R >> >> /Contents 8 0 R >>"
        ),
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 300 300] "
        b"/Matrix [1 0 0 1 50 100] "
        b"/Resources << /XObject << /Inner 5 0 R >> >> /Length "
        + str(len(outer)).encode()
        + b" >>\nstream\n"
        + outer
        + b"\nendstream",
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 300 300] "
        b"/Matrix [1 0 0 1 10 20] /Resources << /Font << /H 6 0 R >> "
        b"/XObject << /Img 7 0 R >> >> /Length "
        + str(len(inner)).encode()
        + b" >>\nstream\n"
        + inner
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
            b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"
        ),
        b"<< /Length 9 >>\nstream\n/Outer Do\nendstream",
    ]

    return serialize_pdf(objects)
