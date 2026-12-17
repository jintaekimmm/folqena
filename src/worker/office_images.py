"""
Office·한글 문서 안의 그림을 OCR로 읽어, 읽은 글자를 그림 바로 뒤의 본문 항목으로 넣는다.

Docling Office 백엔드는 그림을 PictureItem(이미지 데이터 포함)으로 남기고 그림 속 글자는
읽지 않는다.
이 모듈은 그 이미지를 PDF·이미지 OCR과 같은 RapidOCR 엔진(PDFOCR.recognize)으로 읽는다.

처리 원칙:
- 그림마다 OCR 줄을 줄바꿈으로 이어 TextItem 하나로 만들고, 그림 바로 뒤에 넣는다(제목 문맥 유지).
  그림에 쪽·슬라이드·시트 위치(prov)가 있으면 같은 위치를 쓴다.
- 작은 그림(한 변 16px 미만), 이미지 데이터가 없는 그림, 문서당 64개를 넘는 그림은 읽지 않고
  개수만 남긴다.
- 작은 글자를 읽도록 짧은 변이 1600px이 되게 최대 3배 확대하고, 1200만 픽셀을 넘지 않게 줄인다.
- 낮은 신뢰도(0.5 미만) 줄도 버리지 않고 넣되 개수를 검토 사유로 남긴다.
기본 차트(PPTX·XLSX·DOCX의 차트 그림)는 이미지가 없고 Docling이 차트 데이터(`meta.tabular_chart`)를
남긴다. 이 값은 원본 그대로이므로 OCR하지 않고 표로 바꿔 그림 바로 뒤에 넣는다(OCR 설정과 상관없이,
검토 사유 없음). 표는 기존 표 색인(HTML)을 그대로 탄다.
검토 사유: 그림에서 글자를 읽었으면 `{형식}_IMAGE_TEXT_FROM_OCR`, 낮은 신뢰도 줄이 있으면
`{형식}_IMAGE_TEXT_LOW_CONFIDENCE`, 읽지 않은 그림이 있으면 `{형식}_IMAGES_NOT_READ`.
"""

from dataclasses import dataclass, field
from math import sqrt
from typing import Any

from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.picture.picture import PictureItem
from docling_core.types.doc.labels import DocItemLabel
from PIL import Image

from domain.common.images import MAX_IMAGE_PIXELS
from domain.common.system_settings import OFFICE_MAX_IMAGES
from worker.ocr import MIN_OCR_CONFIDENCE, PDFOCR

MIN_IMAGE_SIDE = 16
UPSCALE_SHORT_SIDE = 1600
MAX_UPSCALE = 3.0


@dataclass
class PictureText:
    """
    그림 하나에서 읽은 결과다.

    결과 JSON의 `office_image_ocr.pictures`에 들어간다(본문은 넣지 않는다).
    """

    picture_ref: str
    text_ref: str
    lines: int
    low_confidence_lines: int
    min_confidence: float


@dataclass
class OfficeImageText:
    """
    문서 전체의 그림 OCR 요약이다.
    """

    pictures: list[PictureText] = field(default_factory=list)
    skipped: int = 0
    chart_tables: list[str] = field(default_factory=list)


def add_chart_tables(document: DoclingDocument) -> list[str]:
    """
    차트 데이터가 있는 그림마다 그 데이터를 표로 그림 바로 뒤에 넣는다. 문서를 직접 바꾼다.

    :param document: Office 백엔드가 만든 문서.
    :return: 새로 넣은 표 참조 목록.
    """

    tables: list[str] = []
    for picture in list(document.pictures):
        chart = getattr(picture.meta, "tabular_chart", None) if picture.meta else None
        data = getattr(chart, "chart_data", None)
        if data is None or not any(cell.text.strip() for cell in data.table_cells):
            continue

        prov = picture.prov[0] if picture.prov else None
        table = document.insert_table(
            sibling=picture, data=data.model_copy(deep=True), prov=prov, after=True
        )
        tables.append(table.self_ref)

    return tables


def is_chart(picture: PictureItem) -> bool:
    """
    그림이 차트 데이터를 가진 기본 차트인지 확인한다.

    :param picture: 그림 항목.
    :return: 차트 데이터가 있으면 True.
    """

    chart = getattr(picture.meta, "tabular_chart", None) if picture.meta else None
    return getattr(chart, "chart_data", None) is not None


def ocr_scale(width: int, height: int) -> float:
    """
    OCR 입력 배율을 정한다. 짧은 변을 1600px까지 최대 3배 키우되 1200만 픽셀을 넘지 않게 한다.

    :param width: 원본 너비(px).
    :param height: 원본 높이(px).
    :return: 배율(1보다 작을 수 있다).
    """

    enlarge = min(MAX_UPSCALE, max(1.0, UPSCALE_SHORT_SIDE / min(width, height)))
    return min(enlarge, sqrt(MAX_IMAGE_PIXELS / (width * height)))


def read_picture(picture: PictureItem, document: DoclingDocument, ocr: PDFOCR) -> list[Any] | None:
    """
    그림 한 개를 OCR로 읽는다.

    :param picture: 이미지 데이터가 있는 그림 항목.
    :param document: 그림이 속한 문서.
    :param ocr: 이 작업의 OCR 엔진.
    :return: 읽은 줄 목록(글자가 없으면 빈 목록), 읽을 수 없는 그림이면 None.
    """

    try:
        image = picture.get_image(document)
        if image is None or min(image.size) < MIN_IMAGE_SIDE:
            return None

        converted = image.convert("RGB")
    except (OSError, Image.DecompressionBombError):
        # 손상됐거나 이 환경에서 그릴 수 없는 형식(WMF·EMF)이다.
        return None

    with converted as rgb:
        scale = ocr_scale(rgb.width, rgb.height)
        target = (max(1, round(rgb.width * scale)), max(1, round(rgb.height * scale)))
        with rgb.resize(target, Image.Resampling.LANCZOS) as resized:
            lines = ocr.recognize(resized)

    return [line for line in lines if line.text.strip()]


def add_picture_text(
    document: DoclingDocument, ocr: PDFOCR, max_images: int = OFFICE_MAX_IMAGES.default
) -> OfficeImageText:
    """
    문서의 그림들을 차례로 읽어 글자를 그림 바로 뒤에 넣는다. 문서를 직접 바꾼다.

    :param document: Office 백엔드가 만든 문서.
    :param ocr: 이 작업의 OCR 엔진(모델은 첫 호출 때 불러온다).
    :param max_images: 읽을 최대 그림 수(관리 화면의 문서 분석 설정).
        넘는 그림은 읽지 않은 수로 센다.
    :return: 그림별 읽은 줄 수·낮은 신뢰도 줄 수와 읽지 않은 그림 수.
    :raises InvalidDocument: OCR 모델·실행 환경이 고정값과 다른 경우(PDF OCR과 같다).
    """

    summary = OfficeImageText()
    # 차트는 add_chart_tables가 데이터로 읽으므로 OCR 대상에서 뺀다.
    pictures = [picture for picture in document.pictures if not is_chart(picture)]

    for index, picture in enumerate(pictures):
        if index >= max_images:
            summary.skipped += len(pictures) - index
            break

        lines = read_picture(picture, document, ocr)
        if lines is None:
            summary.skipped += 1
            continue

        if not lines:
            continue

        prov = picture.prov[0] if picture.prov else None
        item = document.insert_text(
            sibling=picture,
            label=DocItemLabel.TEXT,
            text="\n".join(line.text for line in lines),
            prov=prov,
            after=True,
        )
        confidences = [line.confidence for line in lines]
        summary.pictures.append(
            PictureText(
                picture_ref=picture.self_ref,
                text_ref=item.self_ref,
                lines=len(lines),
                low_confidence_lines=sum(value < MIN_OCR_CONFIDENCE for value in confidences),
                min_confidence=round(min(confidences), 4),
            )
        )

    return summary


def image_text_issues(summary: OfficeImageText, code: str) -> list[dict[str, Any]]:
    """
    그림 OCR 요약을 문서 단위 검토 사유로 바꾼다.

    :param summary: add_picture_text 결과.
    :param code: 형식 코드(DOCX·PPTX·XLSX).
    :return: 개수가 있는 사유만 담은 목록.
    """

    counts = {
        f"{code}_IMAGE_TEXT_FROM_OCR": len(summary.pictures),
        f"{code}_IMAGE_TEXT_LOW_CONFIDENCE": sum(
            picture.low_confidence_lines for picture in summary.pictures
        ),
        f"{code}_IMAGES_NOT_READ": summary.skipped,
    }
    return [
        {"id": issue_code.lower(), "category": "document", "code": issue_code, "count": count}
        for issue_code, count in counts.items()
        if count
    ]


def summary_payload(summary: OfficeImageText) -> dict[str, Any]:
    """
    결과 JSON에 넣을 그림 OCR 요약을 만든다(읽은 글자 본문은 넣지 않는다).

    :param summary: add_picture_text 결과.
    :return: 그림별 참조·줄 수·최저 신뢰도와 읽지 않은 그림 수.
    """

    return {
        "pictures": [
            {
                "picture_ref": picture.picture_ref,
                "text_ref": picture.text_ref,
                "lines": picture.lines,
                "low_confidence_lines": picture.low_confidence_lines,
                "min_confidence": picture.min_confidence,
            }
            for picture in summary.pictures
        ],
        "skipped": summary.skipped,
        "chart_tables": summary.chart_tables,
    }
