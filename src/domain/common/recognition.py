"""
OCR 인식 결과의 페이지별 텍스트 줄·실제 위치·재인식 출처 계약을 검증한다.
"""

from typing import Literal, Self

from docling_core.types.doc.document import DoclingDocument
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, model_validator

from domain.common.system_settings import PDF_MAX_PAGES


class RecognitionPage(BaseModel):
    """
    좌상단 원점의 PDF 포인트 좌표를 검증할 페이지 크기를 보존한다.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    page_no: int = Field(strict=True, ge=1, le=PDF_MAX_PAGES.maximum)
    width: float = Field(strict=True, gt=0)
    height: float = Field(strict=True, gt=0)
    unit: Literal["pt", "px"] = "pt"


class RecognitionLine(BaseModel):
    """
    원래 또는 선택된 한 줄의 문구·좌표 출처·관련 원래 관찰을 보존한다.

    related_raw_ids는 비교할 원래 관찰이며 새 문구가 그 문자열에서 파생됐다는 뜻은 아니다.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=1, max_length=160)
    page_no: int = Field(strict=True, ge=1, le=PDF_MAX_PAGES.maximum)
    text: str = Field(min_length=1, max_length=10000)
    polygon: list[tuple[StrictFloat, StrictFloat]] = Field(min_length=4, max_length=4)
    confidence: float | None = Field(default=None, strict=True, ge=0, le=1)
    source: Literal["page_ocr", "native_text", "cell_ocr", "header_ocr"]
    geometry_source: Literal[
        "ocr_detector", "legacy_bbox", "native_text", "ink_projection", "recognition_crop"
    ]
    item_ref: str | None = Field(default=None, max_length=200)
    related_raw_ids: list[str] = Field(default_factory=list, max_length=2000)
    selection_reason: Literal[
        "page_result",
        "native_text",
        "exact_raw_match",
        "cell_input",
        "compact_consensus",
        "header_consensus",
        "independent_spacing_consensus",
    ]
    original_text: str | None = Field(default=None, max_length=10000)
    original_confidence: float | None = Field(default=None, strict=True, ge=0, le=1)
    text_joiner: Literal[" ", "\n", ""] = "\n"

    @model_validator(mode="after")
    def validate_text_and_source(self) -> Self:
        """
        빈 문구와 내장 텍스트의 가짜 OCR 점수·다각형 퇴화를 거부한다.

        :return: 검증한 줄 객체 자신.
        :raises ValueError: 문구·점수 또는 위치 영역이 잘못된 경우.
        """

        if not self.text.strip():
            raise ValueError("RECOGNITION_EMPTY_LINE")

        if self.source == "native_text" and self.confidence is not None:
            raise ValueError("NATIVE_TEXT_HAS_OCR_SCORE")

        if self.source != "native_text" and self.confidence is None:
            raise ValueError("RECOGNITION_SCORE_REQUIRED")

        xs = [point[0] for point in self.polygon]
        ys = [point[1] for point in self.polygon]

        if max(xs) <= min(xs) or max(ys) <= min(ys):
            raise ValueError("RECOGNITION_EMPTY_REGION")

        return self


class UnlocatedText(BaseModel):
    """
    선택된 내용은 있으나 그 내용에 해당하는 줄 위치를 확인하지 못한 항목을 표시한다.
    """

    model_config = ConfigDict(extra="forbid")
    item_ref: str = Field(min_length=1, max_length=200)
    reason: Literal["no_line_geometry", "raw_text_differs"]


class RecognitionResult(BaseModel):
    """
    원래 관찰과 선택 줄을 분리하고 위치·식별자·비교 참조의 일관성을 검사한다.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: Literal[1] = 1
    coordinate_system: Literal["page_top_left"] = "page_top_left"
    pages: list[RecognitionPage] = Field(max_length=PDF_MAX_PAGES.maximum)
    raw_lines: list[RecognitionLine] = Field(max_length=100000)
    selected_lines: list[RecognitionLine] = Field(max_length=100000)
    unlocated: list[UnlocatedText] = Field(default_factory=list, max_length=100000)

    @model_validator(mode="after")
    def validate_positions_and_references(self) -> Self:
        """
        존재하는 페이지 안의 좌표와 유일한 줄 ID·같은 페이지의 원래 참조를 확인한다.

        :return: 검증한 전체 인식 결과 자신.
        :raises ValueError: 중복 ID·없는 페이지/참조 또는 페이지 밖 좌표인 경우.
        """

        pages = {page.page_no: page for page in self.pages}
        if len(pages) != len(self.pages):
            raise ValueError("RECOGNITION_DUPLICATE_PAGE")

        lines = self.raw_lines + self.selected_lines
        if len({line.id for line in lines}) != len(lines):
            raise ValueError("RECOGNITION_DUPLICATE_ID")

        raw = {line.id: line for line in self.raw_lines}
        for line in lines:
            page = pages.get(line.page_no)
            if page is None or any(
                not 0 <= x <= page.width or not 0 <= y <= page.height for x, y in line.polygon
            ):
                raise ValueError("RECOGNITION_OUTSIDE_PAGE")

            if any(
                ref not in raw or raw[ref].page_no != line.page_no for ref in line.related_raw_ids
            ):
                raise ValueError("RECOGNITION_INVALID_RAW_REFERENCE")

        return self

    def validate_document(self, document: DoclingDocument) -> None:
        """
        선택 줄과 위치 없음 목록이 실제 본문·셀을 누락 없이 정확한 문구로 참조하는지 확인한다.

        :param document: 같은 결과에 저장된 Docling 문서.
        :return: 없음.
        :raises ValueError: 페이지 크기·참조·문구가 다르거나 항목이 누락된 경우.
        """

        expected = {item.self_ref: item.text for item in document.texts if item.text.strip()}
        for table in document.tables:
            for index, cell in enumerate(table.data.table_cells):
                if cell.text.strip():
                    expected[f"{table.self_ref}/data/table_cells/{index}"] = cell.text

        pages = {page.page_no: (page.width, page.height) for page in self.pages}
        if pages != {n: (p.size.width, p.size.height) for n, p in document.pages.items()}:
            raise ValueError("RECOGNITION_DOCUMENT_PAGES_DIFFER")

        grouped: dict[str, list[RecognitionLine]] = {}
        for line in self.selected_lines:
            if line.item_ref not in expected or line.item_ref is None:
                raise ValueError("RECOGNITION_ITEM_REF_INVALID")

            grouped.setdefault(line.item_ref, []).append(line)

        for ref, lines in grouped.items():
            joiner = lines[0].text_joiner
            if (
                any(line.text_joiner != joiner for line in lines)
                or joiner.join(line.text for line in lines) != expected[ref]
            ):
                raise ValueError("RECOGNITION_SELECTED_TEXT_DIFFERS")

        unlocated = {item.item_ref for item in self.unlocated}
        if len(unlocated) != len(self.unlocated) or unlocated & grouped.keys():
            raise ValueError("RECOGNITION_LOCATION_STATE_CONFLICT")

        if unlocated | grouped.keys() != expected.keys():
            raise ValueError("RECOGNITION_ITEMS_MISSING")
