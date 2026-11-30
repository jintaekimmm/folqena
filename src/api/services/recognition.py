"""
버전 3 저장 결과의 줄 좌표와 문서 참조를 검증하고 기존 결과 버전은 그대로 허용한다.
"""

import json

from docling_core.types.doc.document import DoclingDocument

from api.services.unlocated_review import build_unlocated_review
from domain.common.reading import ReadingResult, build_reading_result
from domain.common.recognition import RecognitionResult


def prepare_result(content: bytes) -> bytes:
    """
    저장된 줄/본문 계약을 검사하고 예전 결과의 읽기 본문은 응답에서만 조립한다.

    :param content: 권한 확인 뒤 객체 저장소에서 읽은 결과 JSON.
    :return: 검증된 결과. 읽기 정보가 없으면 원본 저장 객체를 바꾸지 않고 응답에 추가한다.
    :raises ValueError: 새 계약 또는 JSON이 잘못된 경우.
    """

    payload = json.loads(content)
    if not isinstance(payload, dict):
        raise ValueError("RESULT_OBJECT_REQUIRED")

    version = payload.get("schema_version")
    if version not in (2, 3) or "document" not in payload:
        if version == 3:
            raise ValueError("RECOGNITION_RESULT_REQUIRED")

        return content

    recognition = None
    document = DoclingDocument.model_validate(payload["document"])

    if version == 3:
        if "recognition" not in payload:
            raise ValueError("RECOGNITION_RESULT_REQUIRED")

        recognition = RecognitionResult.model_validate(payload["recognition"])
        recognition.validate_document(document)

    if "reading" in payload:
        ReadingResult.model_validate(payload["reading"]).validate_document(document, recognition)
        payload["reading_source"] = "stored"
    else:
        payload["reading"] = build_reading_result(document, recognition).model_dump(mode="json")
        payload["reading_source"] = "derived"

    if recognition is not None:
        payload["unlocated_review"] = build_unlocated_review(document, recognition).model_dump(
            mode="json"
        )

    return json.dumps(payload, ensure_ascii=False).encode()
