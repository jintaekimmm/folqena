"""
표 셀 숫자의 천 단위 쉼표 뒤에 인식 모델이 넣은 공백을 제거한다.

RapidOCR 행 인식은 쉼표 뒤 간격이 넓은 글꼴에서 `2, 403.5`처럼 공백을 출력한다. 한국어 문서의 숫자
천 단위 구분에는 공백이 없으므로, 표 셀의 한 줄에 `, `가 정확히 한 번 있고
그것이 `숫자, 세 자리 숫자` 형태일 때만 공백을 지운다.
`128, 130, 131`처럼 `, `가 여러 번 나오는 목록은 바꾸지 않는다.
본문 문단에는 적용하지 않는다. 바꾼 줄은 변경 전 문구를 original_text에 보존한다.
"""

import re

from docling_core.types.doc.document import DoclingDocument

from domain.common.recognition import RecognitionLine, RecognitionResult

NUMBER_SPACING_POLICY = "single_thousands_comma_v1"
SPACED_THOUSANDS = re.compile(r"(\d), (\d{3})(?!\d)")


def join_spaced_thousands(text: str) -> str | None:
    """
    한 줄의 `숫자, 세 자리 숫자` 공백을 지운 문구를 만든다.

    :param text: 선택 줄 문구.
    :return: 바뀐 문구. 대상이 아니면 None.
    """

    if text.count(", ") != 1 or SPACED_THOUSANDS.search(text) is None:
        return None

    return SPACED_THOUSANDS.sub(r"\1,\2", text)


def remove_table_number_spaces(
    document: DoclingDocument, recognition: RecognitionResult
) -> tuple[RecognitionResult, list[str]]:
    """
    표 셀 선택 줄의 숫자 쉼표 공백을 지우고 셀 문구를 선택 줄로 다시 만든다.

    :param document: 조립 중인 구조 문서. 바뀐 셀 문구를 제자리에서 갱신한다.
    :param recognition: 문서와 정확히 일치하는 선택 줄 결과.
    :return: 바뀐 줄을 반영한 인식 결과와 바뀐 셀 참조 목록.
    """

    cell_refs = {}
    for table in document.tables:
        for index, cell in enumerate(table.data.table_cells):
            cell_refs[f"{table.self_ref}/data/table_cells/{index}"] = cell

    selected: list[RecognitionLine] = []
    changed_refs: list[str] = []

    for line in recognition.selected_lines:
        fixed = None
        if line.item_ref in cell_refs:
            fixed = join_spaced_thousands(line.text)

        if fixed is None:
            selected.append(line)
            continue

        original = line.original_text if line.original_text is not None else line.text
        selected.append(line.model_copy(update={"text": fixed, "original_text": original}))
        if line.item_ref is not None and line.item_ref not in changed_refs:
            changed_refs.append(line.item_ref)

    if not changed_refs:
        return recognition, changed_refs

    grouped: dict[str, list[RecognitionLine]] = {}
    for line in selected:
        if line.item_ref in changed_refs:
            grouped.setdefault(line.item_ref, []).append(line)

    for ref, lines in grouped.items():
        cell = cell_refs[ref]
        cell.text = lines[0].text_joiner.join(line.text for line in lines)

    updated = RecognitionResult.model_validate(
        recognition.model_dump() | {"selected_lines": [line.model_dump() for line in selected]}
    )

    return updated, changed_refs
