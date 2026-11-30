"""
한영 슬라이드·표가 있는 작은 PPTX와, 숫자·0·빈 값·수식이 있는 XLSX를 메모리에서 만든다.

openpyxl은 수식의 계산 결과(캐시 값)를 저장하지 않으므로, 만든 XLSX의 수식 셀은 캐시 값이 없다.
"""

from io import BytesIO

from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches


def make_pptx() -> bytes:
    """
    제목·본문 슬라이드와 표 슬라이드 두 장의 합성 PPTX를 만든다.

    :return: PPTX bytes.
    """

    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[1])
    first.shapes.title.text = "분기 계획 / Quarterly plan"
    first.placeholders[1].text = "제출 기한은 다음 달 말이다. Deadline is the end of next month."

    second = presentation.slides.add_slide(presentation.slide_layouts[5])
    second.shapes.title.text = "예산 요약"
    table = second.shapes.add_table(3, 2, Inches(1), Inches(2), Inches(6), Inches(2)).table

    for row, (label, value) in enumerate((("항목", "금액"), ("인건비", "1200"), ("장비", "0"))):
        table.cell(row, 0).text = label
        table.cell(row, 1).text = value

    output = BytesIO()
    presentation.save(output)

    return output.getvalue()


def make_xlsx() -> bytes:
    """
    예산 시트(숫자·0·빈 값·캐시 값 없는 수식)와 영어 메모 시트로 된 합성 XLSX를 만든다.

    예산 시트: A1:B5. B3은 0, B4는 빈 값, B5는 수식 =B2+B3(캐시 값 없음).

    :return: XLSX bytes.
    """

    workbook = Workbook()
    # 기본으로 생기는 빈 시트를 지우고 이름 있는 시트를 순서대로 만든다.
    workbook.remove(workbook.worksheets[0])
    budget = workbook.create_sheet("예산")
    budget.append(["항목", "금액"])
    budget.append(["인건비", 1200])
    budget.append(["장비", 0])
    budget.append(["예비비", None])
    budget.append(["합계", "=B2+B3"])

    notes = workbook.create_sheet("Notes")
    notes.append(["Topic", "Detail"])
    notes.append(["Review", "Quarterly budget review in March"])

    output = BytesIO()
    workbook.save(output)

    return output.getvalue()
