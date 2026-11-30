"""
API와 워커에서 같은 문서 참조를 사용해 줄·문단·표를 읽을 순서로 조립한다.
"""

from typing import Literal

from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.node import DocItem
from docling_core.types.doc.items.text import SectionHeaderItem, TextItem
from docling_core.types.doc.labels import DocItemLabel
from pydantic import BaseModel, ConfigDict, Field

from domain.common.recognition import RecognitionResult

READING_POLICY: Literal["same_parent_aligned_text_v1"] = "same_parent_aligned_text_v1"


class ReadingBlock(BaseModel):
    """
    원본 문서 항목과 선택 줄을 참조하는 읽기 블록을 보존한다.
    """

    model_config = ConfigDict(extra="forbid")
    id: str
    kind: str
    source_refs: list[str] = Field(min_length=1)
    line_ids: list[str]
    page_nos: list[int]
    text: str
    heading_level: int | None = Field(default=None, ge=1, le=6)
    assembly: Literal["existing_block", "adjacent_text"] = "existing_block"


class ReadingResult(BaseModel):
    """
    원래 문구와 좌표를 유지하면서 생성한 본문 블록과 조립 정책 버전을 저장한다.
    """

    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    policy: Literal["same_parent_aligned_text_v1"] = READING_POLICY
    blocks: list[ReadingBlock]

    def validate_document(
        self, document: DoclingDocument, recognition: RecognitionResult | None
    ) -> None:
        """
        조립 결과의 문구·순서·소속 참조를 고정 정책으로 다시 확인한다.

        :param document: 원래 본문·셀·그림이 있는 문서.
        :param recognition: 실제 선택 줄. 이전 결과이면 None.
        :return: 없음.
        :raises ValueError: 본문·참조·조립 정책 결과가 다른 경우.
        """

        if self != build_reading_result(document, recognition):
            raise ValueError("READING_DOCUMENT_DIFFERS")


def ordered_document_items(document: DoclingDocument) -> list[DocItem]:
    """
    문서 body 순서를 따르고 순회에서 빠진 텍스트·표·그림도 마지막에 보존한다.

    :param document: Docling 구조 문서.
    :return: 중복 없는 실제 문서 항목 목록.
    """

    items: list[DocItem] = []
    seen: set[str] = set()

    for item, _ in document.iterate_items():
        if isinstance(item, DocItem) and item.self_ref not in seen:
            items.append(item)
            seen.add(item.self_ref)

    for item in [*document.texts, *document.tables, *document.pictures]:
        if item.self_ref not in seen:
            items.append(item)
            seen.add(item.self_ref)

    return items


def adjacent_paragraph_lines(first: DocItem, second: DocItem, document: DoclingDocument) -> bool:
    """
    같은 부모·페이지의 정렬된 인접 본문만 연결하고 표·제목·다른 단은 분리한다.

    최대 줄 간격은 작은 높이의 0.8배, 왼쪽 정렬 오차는 0.5배다.
    실제 문단 의미를 보장하는 모델이 아니라 보수적인 좌표 조립 규칙이다.

    :param first: 바로 앞의 원래 문서 항목.
    :param second: 다음 원래 문서 항목.
    :param document: 좌표 원점 변환에 사용할 페이지 크기.
    :return: 두 본문 항목을 같은 문단으로 연결할 수 있는지 여부.
    """

    if not isinstance(first, TextItem) or not isinstance(second, TextItem):
        return False

    if first.label != DocItemLabel.TEXT or second.label != DocItemLabel.TEXT:
        return False

    if first.parent != second.parent or not first.text.strip() or not second.text.strip():
        return False

    if len(first.prov) != 1 or len(second.prov) != 1:
        return False

    a, b = first.prov[0], second.prov[0]
    if a.page_no != b.page_no:
        return False

    height = document.pages[a.page_no].size.height
    left = a.bbox.to_top_left_origin(page_height=height)
    right = b.bbox.to_top_left_origin(page_height=height)
    small = min(left.b - left.t, right.b - right.t)
    large = max(left.b - left.t, right.b - right.t)

    if small <= 0 or large > small * 1.5:
        return False

    gap = right.t - left.b
    aligned = abs(left.l - right.l) <= small * 0.5

    return aligned and -small * 0.1 <= gap <= small * 0.8


def paragraph_text(text: str) -> str:
    """
    원래 항목 내부 줄바꿈을 표시용 공백으로 바꾸고 원래 문자는 수정하지 않는다.

    :param text: 원래 문서 항목의 문구.
    :return: 줄바꿈 경계에 공백을 삽입한 표시용 문구.
    """

    return " ".join(text.splitlines())


def build_reading_result(
    document: DoclingDocument, recognition: RecognitionResult | None = None
) -> ReadingResult:
    """
    기존 본문과 실제 줄 참조를 묶고 같은 부모의 인접 본문만 문단으로 조립한다.

    표는 하나의 구조 블록으로 유지하며 셀 텍스트를 다른 문단과 합치지 않는다.
    새 문구나 OCR 좌표를 생성하지 않고 표시용 줄바꿈/공백만 조립한다.

    :param document: 원래 Docling 문서.
    :param recognition: 선택 줄과 원래 좌표. 없으면 문서 구조만 사용한다.
    :return: 버전과 조립 정책을 명시한 읽기 결과.
    """

    blocks: list[ReadingBlock] = []
    previous: DocItem | None = None
    by_ref: dict[str, list[str]] = {}

    if recognition is not None:
        for line in recognition.selected_lines:
            if line.item_ref is not None:
                owner = line.item_ref.split("/data/table_cells/")[0]
                by_ref.setdefault(owner, []).append(line.id)

    for item in ordered_document_items(document):
        text = paragraph_text(item.text) if isinstance(item, TextItem) else ""
        if previous is not None and adjacent_paragraph_lines(previous, item, document):
            block = blocks[-1]
            block.source_refs.append(item.self_ref)
            block.line_ids.extend(by_ref.get(item.self_ref, []))
            block.text += " " + text
            block.assembly = "adjacent_text"
        else:
            blocks.append(
                ReadingBlock(
                    id=f"reading:{len(blocks)}",
                    kind=str(item.label),
                    source_refs=[item.self_ref],
                    line_ids=by_ref.get(item.self_ref, []),
                    page_nos=sorted({prov.page_no for prov in item.prov}),
                    text=text,
                    heading_level=min(item.level, 6)
                    if isinstance(item, SectionHeaderItem)
                    else (1 if item.label == DocItemLabel.TITLE else None),
                )
            )

        previous = item

    return ReadingResult(blocks=blocks)
