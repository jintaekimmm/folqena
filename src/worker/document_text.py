"""
구조화 결과(DoclingDocument)를 검색·평가용 문서 텍스트 하나로 직렬화한다.

본문은 Markdown으로, 표는 rowspan/colspan과 머리글 셀(th)을 보존한 HTML로 쓴다. Markdown 파이프 표는
병합 셀 문구를 덮인 칸마다 반복하고 첫 행/열만 머리글로 보기 때문에 실제 행·열 이웃 관계를 잃는다.
구조화 JSON이 원본이며 이 텍스트는 그로부터 다시 만들 수 있는 파생 결과다.
"""

from docling_core.transforms.serializer.html import HTMLTableSerializer
from docling_core.transforms.serializer.markdown import MarkdownDocSerializer
from docling_core.types.doc.document import DoclingDocument


def serialize_document_text(document: DoclingDocument) -> str:
    """
    본문 Markdown과 HTML 표로 이루어진 문서 텍스트를 만든다.

    같은 문서에서는 항상 같은 문자열을 반환하며 문서 객체를 바꾸지 않는다.

    :param document: 검증된 구조화 결과 문서.
    :return: 표를 HTML로 직렬화한 Markdown 문자열.
    """

    serializer = MarkdownDocSerializer(doc=document, table_serializer=HTMLTableSerializer())
    return serializer.serialize().text
