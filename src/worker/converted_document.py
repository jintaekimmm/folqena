"""
PDF·이미지가 아닌 형식(Office·글자 파일·한글)의 변환기가 함께 쓰는 결과 타입과 품질 정보다.
"""

import importlib.metadata
from dataclasses import dataclass
from typing import Any

from docling_core.types.doc.document import DoclingDocument

from domain.common.ooxml import OoxmlFeatures


@dataclass
class ConvertedDocument:
    """
    변환한 Docling 문서와 결과 JSON에 넣을 파서 정보·품질이다.

    code는 검토 사유 코드의 접두어(DOCX·TXT 등)다. summary는 화면이 쓰는 형식별 요약이며
    PPTX(슬라이드 수)와 XLSX(시트 목록)에만 있다.
    """

    code: str
    document: DoclingDocument
    parser: dict[str, str]
    quality: dict[str, Any]
    summary: dict[str, Any] | None = None


def feature_issues(features: OoxmlFeatures, code: str) -> list[dict[str, Any]]:
    """
    파서가 읽지 않는 이미지·포함 개체·외부 연결을 문서 단위 검토 사유로 만든다.

    :param features: 검증에서 센 개수.
    :param code: 형식 코드(DOCX·PPTX·XLSX).
    :return: 개수가 있는 항목만 담은 사유 목록.
    """

    counts = {
        f"{code}_IMAGES_NOT_READ": features.media_parts,
        f"{code}_EMBEDDED_OBJECTS_NOT_READ": features.embedded_objects,
        f"{code}_EXTERNAL_LINKS_NOT_REFRESHED": features.external_links,
    }
    return [
        {"id": issue_code.lower(), "category": "document", "code": issue_code, "count": count}
        for issue_code, count in counts.items()
        if count
    ]


def not_read_issues(code: str, pictures: int, embedded_objects: int) -> list[dict[str, Any]]:
    """
    읽지 않은 그림과 포함 개체 수를 문서 단위 검토 사유로 만든다.

    :param code: 형식 코드.
    :param pictures: 그림 수.
    :param embedded_objects: 차트·OLE 같은 포함 개체 수.
    :return: 개수가 있는 항목만 담은 사유 목록.
    """

    return feature_issues(OoxmlFeatures(pictures, embedded_objects, 0), code)


def quality_of(issues: list[dict[str, Any]]) -> dict[str, Any]:
    """
    검토 사유로 품질 정보를 만든다.

    :param issues: 검토 사유.
    :return: 사유가 있으면 needs_review, 없으면 passed인 품질 정보.
    """

    return {
        "status": "needs_review" if issues else "passed",
        "issues": issues,
        "low_confidence_lines": 0,
        "pages": [],
    }


def parser_info() -> dict[str, str]:
    """
    결과에 기록할 파서 이름·버전을 만든다.

    :return: docling-slim 이름·버전.
    """

    return {"name": "docling-slim", "version": importlib.metadata.version("docling-slim")}
