"""
PDF 검토 사유를 실제 본문·셀 참조에 연결하고, 사유가 있을 때만 검토 필요로 판정한다.
"""

import hashlib
from collections import Counter
from dataclasses import dataclass

from docling_core.types.doc.base import BoundingBox
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell

REVIEW_CONFIDENCE_THRESHOLD = 0.9


def has_overlapping_cell_ranges(cells: list[TableCell]) -> bool:
    """
    서로 다른 셀이 같은 논리 행열 영역을 차지하는지 검사한다.

    병합 셀 자체는 허용하며 병합 범위 안에 다른 셀이 들어오는 경우를 찾는다.

    :param cells: 물리 좌표와 행열 범위를 가진 표 셀 목록.
    :return: 두 셀의 행 범위와 열 범위가 모두 겹치면 True.
    """

    for index, cell in enumerate(cells):
        for previous in cells[:index]:
            rows_overlap = (
                cell.start_row_offset_idx < previous.end_row_offset_idx
                and previous.start_row_offset_idx < cell.end_row_offset_idx
            )
            columns_overlap = (
                cell.start_col_offset_idx < previous.end_col_offset_idx
                and previous.start_col_offset_idx < cell.end_col_offset_idx
            )
            if rows_overlap and columns_overlap:
                return True

    return False


@dataclass(frozen=True)
class ReviewTarget:
    """
    검토 항목을 원본 페이지와 구조화 본문 또는 표 셀에 연결한다.
    """

    ref: str
    text: str
    page_no: int
    bbox: BoundingBox


def review_targets(document: DoclingDocument) -> list[ReviewTarget]:
    """
    페이지 출처가 있는 본문과 개별 표 셀을 같은 좌표계로 열거한다.

    :param document: OCR 근거와 구조 미배정 영역을 보존한 문서.
    :return: 좌상단 좌표를 사용하는 검토 대상 목록.
    """

    targets = []
    for text in document.texts:
        for prov in text.prov:
            height = document.pages[prov.page_no].size.height
            targets.append(
                ReviewTarget(
                    text.self_ref,
                    text.text,
                    prov.page_no,
                    prov.bbox.to_top_left_origin(page_height=height),
                )
            )

    for table in document.tables:
        if len(table.prov) != 1:
            continue

        page_no = table.prov[0].page_no
        height = document.pages[page_no].size.height
        for index, cell in enumerate(table.data.table_cells):
            if cell.bbox is not None:
                targets.append(
                    ReviewTarget(
                        f"{table.self_ref}/data/table_cells/{index}",
                        cell.text,
                        page_no,
                        cell.bbox.to_top_left_origin(page_height=height),
                    )
                )

    return targets


def has_unbalanced_brackets(text: str) -> bool:
    """
    인식 문구의 서로 맞지 않는 괄호를 찾되 문자를 임의로 교정하지 않는다.

    수식이나 목록의 의도된 괄호도 검토 대상으로 표시될 수 있다.

    :param text: 셀 또는 본문 한 항목의 인식 문구.
    :return: 여닫는 괄호의 종류·순서·개수가 맞지 않으면 True.
    """

    stack: list[str] = []
    pairs = {")": "(", "]": "[", "}": "{"}

    for character in text:
        if character in "([{":
            stack.append(character)
        elif character in pairs:
            if not stack or stack.pop() != pairs[character]:
                return True

    return bool(stack)


def build_structure_quality(
    document: DoclingDocument,
    items: list[dict[str, object]],
    issues: list[dict[str, object]],
    page_ocr_lines: dict[int, int],
) -> dict[str, object]:
    """
    검토 사유를 참조·고정 ID로 중복 제거하고 페이지별 사유 개수를 반환한다.

    사유가 하나라도 있으면 needs_review, 없으면 passed다. 신뢰도 0.9는 확인 대상을 찾는
    기준이며 passed가 정확도를 보장하지는 않는다.

    :param document: 구조화 문서와 원본 출처.
    :param items: 실제 OCR 점수·빈 셀 잉크 여부를 기록한 항목별 근거.
    :param issues: 미배정 OCR 영역·풀지 못한 표 구조·낮춘 해상도 등 기존 사유.
    :param page_ocr_lines: 구조 복원 직전 페이지별 OCR 행 개수.
    :return: 품질 상태(passed·needs_review)와 사유·페이지 집계.
    """

    targets = review_targets(document)
    recognition = {item["ref"]: item for item in items}

    for table in document.tables:
        if len(table.prov) == 1 and (
            not table.data.table_cells
            or not any(cell.bbox is not None for cell in table.data.table_cells)
            or has_overlapping_cell_ranges(table.data.table_cells)
        ):
            prov = table.prov[0]
            issues.append(
                {
                    "code": "TABLE_STRUCTURE_UNRESOLVED",
                    "ref": table.self_ref,
                    "page_no": prov.page_no,
                    "bbox": prov.bbox.model_dump(mode="json"),
                }
            )

    for target in targets:
        record = recognition.get(target.ref, {})
        score = record.get("confidence")
        codes = []
        if isinstance(score, (int, float)) and score < REVIEW_CONFIDENCE_THRESHOLD:
            codes.append("OCR_LOW_CONFIDENCE")

        if target.text and has_unbalanced_brackets(target.text):
            codes.append("OCR_PUNCTUATION_UNBALANCED")

        if not target.text.strip() and record.get("ink_detected") is True:
            codes.append("OCR_CELL_TEXT_MISSING")

        for code in codes:
            issues.append(
                {
                    "code": code,
                    "ref": target.ref,
                    "page_no": target.page_no,
                    "bbox": target.bbox.model_dump(mode="json"),
                }
            )

    unique: dict[str, dict[str, object]] = {}
    for issue in issues:
        page_no = issue["page_no"]
        box = issue.get("bbox")
        if isinstance(box, dict):
            height = document.pages[int(str(page_no))].size.height
            bounds = BoundingBox.model_validate(box).to_top_left_origin(page_height=height)
            issue["bbox"] = bounds.model_dump(mode="json")
            if issue["code"] == "TABLE_STRUCTURE_UNRESOLVED" and not issue.get("ref"):
                table_refs = []
                for table in document.tables:
                    if len(table.prov) != 1 or table.prov[0].page_no != page_no:
                        continue

                    table_box = table.prov[0].bbox.to_top_left_origin(page_height=height)
                    if all(
                        abs(a - b) < 0.01
                        for a, b in zip(bounds.as_tuple(), table_box.as_tuple(), strict=True)
                    ):
                        table_refs.append(table.self_ref)

                if len(table_refs) == 1:
                    issue["ref"] = table_refs[0]

            if not issue.get("ref") and issue["code"] != "TABLE_STRUCTURE_UNRESOLVED":
                for target in targets:
                    if target.page_no == page_no and all(
                        abs(a - b) < 0.01
                        for a, b in zip(bounds.as_tuple(), target.bbox.as_tuple(), strict=True)
                    ):
                        issue["ref"] = target.ref
                        break

        # 청킹은 category가 content인 사유만 chunk에 연결한다(예전 결과의 policy 항목은 건너뜀).
        issue["category"] = "content"
        identity = f"{issue['code']}|{issue.get('ref', '')}|{page_no}|{issue.get('bbox', '')}"
        issue_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
        issue["id"] = issue_id
        unique[issue_id] = issue

    result = list(unique.values())
    by_page = Counter(int(str(issue["page_no"])) for issue in result)
    status = "needs_review" if result else "passed"

    return {
        "status": status,
        "policy": "structure_review_v3",
        "review_confidence_threshold": REVIEW_CONFIDENCE_THRESHOLD,
        "issues": result,
        "low_confidence_lines": sum(issue["code"] == "OCR_LOW_CONFIDENCE" for issue in result),
        "summary": {
            "content_issues": len(result),
            "affected_items": len({issue.get("ref", issue["id"]) for issue in result}),
            "by_code": dict(Counter(str(issue["code"]) for issue in result)),
        },
        "pages": [
            {
                "page_no": page_no,
                "content_issues": by_page[page_no],
                "ocr_lines": page_ocr_lines.get(page_no, 0),
            }
            for page_no in document.pages
        ],
    }
