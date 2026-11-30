"""
한영 문단·표·빈 값·0이 있는 작은 DOCX를 메모리에서 생성한다.
"""

from io import BytesIO

from docx import Document


def make_docx(paragraphs: int = 1) -> bytes:
    """
    원본 파일을 커밋하지 않고 재배포 가능한 합성 DOCX를 만든다.

    :param paragraphs: 생성할 합성 문단 수.
    :return: 텍스트와 표가 포함된 DOCX bytes.
    """

    document = Document()
    document.add_heading("한영 합성 문서 / Synthetic document", 0)

    for number in range(paragraphs):
        document.add_paragraph(f"합성 문단 {number}. Source references preserve document evidence.")

    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "항목"
    table.cell(0, 1).text = "값"
    table.cell(1, 0).text = "count"
    table.cell(1, 1).text = "0"
    table.cell(2, 0).text = "empty"
    table.cell(2, 1).text = ""
    output = BytesIO()
    document.save(output)

    return output.getvalue()
