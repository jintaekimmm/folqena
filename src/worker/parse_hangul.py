"""
파서 자식 프로세스에서 HWP·HWPX를 Docling 문서로 변환하고, 읽지 않은 부분을 검토 사유로 남긴다.

그림은 자리와 이미지만 넣는다. 그림 속 글자는 다른 Office 형식과 같은 그림 OCR이 읽는다.
"""

from pathlib import Path

from worker.converted_document import ConvertedDocument, not_read_issues, quality_of
from worker.hangul_document import build_document
from worker.parse_hwp import read_hwp
from worker.parse_hwpx import read_hwpx

HANGUL_SUFFIXES = (".hwp", ".hwpx")
HANGUL_PARSER_VERSION = "1"


def parse_hangul(input_path: Path, content: bytes) -> ConvertedDocument:
    """
    확장자에 따라 HWP 또는 HWPX를 변환한다.

    :param input_path: 원본 경로(.hwp 또는 .hwpx).
    :param content: 원본 bytes.
    :return: 변환 결과.
    :raises InvalidDocument: 암호·배포용 문서이거나 구조·상한 검사에 실패한 경우.
    """

    is_hwpx = input_path.suffix.lower() == ".hwpx"
    paragraphs, embedded_objects = read_hwpx(content) if is_hwpx else read_hwp(content)
    document = build_document(paragraphs)
    code = "HWPX" if is_hwpx else "HWP"
    issues = not_read_issues(code, len(document.pictures), embedded_objects)

    return ConvertedDocument(
        code=code,
        document=document,
        parser={"name": "folqena-hangul", "version": HANGUL_PARSER_VERSION},
        quality=quality_of(issues),
    )
