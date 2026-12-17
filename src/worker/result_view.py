"""
파싱 결과에 분석 결과 화면이 쓰는 항목을 더해 저장한다.

화면용 항목은 읽기 본문(reading, 없을 때만 만든다), 읽기 본문의 출처(reading_source),
위치를 찾지 못한 문구의 대조 결과(unlocated_review)다. API는 저장한 JSON을 그대로 내려준다.

새 문서는 결과를 게시하기 전에 더한다. 이 기능이 생기기 전에 분석한 문서는 run_result_views가
저장된 결과를 읽어 같은 객체에 항목만 더하고 documents.result_view_version에 기록한다.
OCR과 구조 분석은 다시 하지 않고 문서·인식 결과·품질 상태도 바꾸지 않는다.
"""

import asyncio
import json
import logging
from uuid import UUID

import httpx
from docling_core.types.doc.document import DoclingDocument
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from domain.common.config import Settings
from domain.common.logging import log_event
from domain.common.reading import ReadingResult, build_reading_result
from domain.common.recognition import RecognitionResult
from domain.common.storage import ObjectStorage
from domain.models import Document, Project
from worker.loop_guard import TRANSIENT_ERRORS
from worker.unlocated_review import build_unlocated_review

logger = logging.getLogger("folqena.worker.result_view")

# 화면용 항목의 형식이나 대조 규칙을 바꾸면 올린다. 낮은 버전의 결과는 worker가 다시 만든다.
RESULT_VIEW_VERSION = 1
# 저장된 결과가 잘못됐거나 없어서 화면용 항목을 만들 수 없는 문서. 다시 시도하지 않는다.
RESULT_VIEW_INVALID = 0
VIEW_INTERVAL_SECONDS = 60
VIEW_BATCH_SIZE = 500


def add_view_fields(content: bytes) -> bytes:
    """
    저장할 줄/본문 계약을 검사하고 화면용 항목을 더한다.

    이미 항목을 더한 결과를 다시 넣으면 읽기 본문의 출처를 유지하고 대조 결과만 새로 만든다.

    :param content: 파서가 만들었거나 객체 저장소에서 읽은 결과 JSON.
    :return: 화면용 항목을 더한 결과. 구조 문서가 없는 예전 형식은 받은 그대로 돌려준다.
    :raises ValueError: 계약 또는 JSON이 잘못된 경우.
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
        payload.setdefault("reading_source", "stored")
    else:
        payload["reading"] = build_reading_result(document, recognition).model_dump(mode="json")
        payload["reading_source"] = "derived"

    if recognition is not None:
        payload["unlocated_review"] = build_unlocated_review(document, recognition).model_dump(
            mode="json"
        )

    return json.dumps(payload, ensure_ascii=False).encode()


async def results_without_view(engine: AsyncEngine) -> list[tuple[UUID, str]]:
    """
    화면용 항목이 없거나 예전 버전인 분석 결과를 고른다.

    삭제한 문서도 복원할 수 있으므로 포함하고, 삭제한 프로젝트의 문서는 곧 지워지므로 뺀다.

    :param engine: DB 엔진.
    :return: 문서 ID와 결과 객체 키. 최근 문서부터 최대 VIEW_BATCH_SIZE건.
    """

    async with engine.connect() as connection:
        rows = await connection.execute(
            select(Document.id, Document.result_key)
            .join(Project, Project.id == Document.project_id)
            .where(
                Project.deleted_at.is_(None),
                Document.status.in_(("succeeded", "needs_review")),
                Document.result_key.is_not(None),
                or_(
                    Document.result_view_version.is_(None),
                    Document.result_view_version.not_in((RESULT_VIEW_INVALID, RESULT_VIEW_VERSION)),
                ),
            )
            .order_by(Document.created_at.desc(), Document.id)
            .limit(VIEW_BATCH_SIZE)
        )

        return [(document_id, result_key) for document_id, result_key in rows if result_key]


async def save_view_version(
    engine: AsyncEngine, document_id: UUID, result_key: str, version: int
) -> bool:
    """
    문서가 아직 같은 결과를 가리킬 때만 화면용 항목 버전을 기록한다.

    :param engine: DB 엔진.
    :param document_id: 문서 ID.
    :param result_key: 항목을 더한 결과 객체 키.
    :param version: RESULT_VIEW_VERSION 또는 RESULT_VIEW_INVALID.
    :return: 기록했으면 True, 그사이 다시 분석됐거나 지워졌으면 False.
    """

    async with engine.begin() as connection:
        result = await connection.execute(
            update(Document)
            .where(Document.id == document_id, Document.result_key == result_key)
            .values(result_view_version=version)
            .returning(Document.id)
        )

        return result.scalar_one_or_none() is not None


async def add_stored_view(
    engine: AsyncEngine, storage: ObjectStorage, document_id: UUID, result_key: str
) -> None:
    """
    저장된 결과 하나에 화면용 항목을 더해 같은 객체에 다시 쓴다.

    같은 입력은 항상 같은 결과가 되므로 여러 worker가 같은 문서를 처리해도 안전하다.
    객체가 없거나 내용이 잘못됐으면 RESULT_VIEW_INVALID로 기록해 다시 시도하지 않는다.

    :param engine: DB 엔진.
    :param storage: 결과 bucket 접근 도구.
    :param document_id: 문서 ID.
    :param result_key: 결과 객체 키.
    :return: 없음.
    :raises httpx.HTTPError: 저장소가 객체 없음(404)이 아닌 오류를 낸 경우.
    :raises SQLAlchemyError: 버전을 기록하지 못한 경우.
    """

    version = RESULT_VIEW_VERSION

    try:
        content = await storage.request("GET", result_key)
        view = await asyncio.to_thread(add_view_fields, content)
        if len(view) > storage.max_object_bytes:
            raise ValueError("RESULT_VIEW_SIZE_LIMIT")

        if view != content:
            await storage.request("PUT", result_key, view)
    except httpx.HTTPStatusError as error:
        if error.response.status_code != httpx.codes.NOT_FOUND:
            raise

        version = RESULT_VIEW_INVALID
    except ValueError:
        version = RESULT_VIEW_INVALID

    saved = await save_view_version(engine, document_id, result_key, version)
    if not saved:
        return

    if version == RESULT_VIEW_INVALID:
        log_event(
            logger,
            "RESULT_VIEW_INVALID",
            level=logging.ERROR,
            document_id=document_id,
            error_code="RESULT_INVALID",
        )
    else:
        log_event(logger, "RESULT_VIEW_ADDED", document_id=document_id)


async def run_result_views(engine: AsyncEngine, settings: Settings, stop: asyncio.Event) -> None:
    """
    화면용 항목이 없는 결과를 찾아 하나씩 채우고, 없으면 VIEW_INTERVAL_SECONDS마다 다시 본다.

    DB·저장소의 일시 오류는 예외 종류만 로그에 남기고 다음 주기에 다시 한다. 문서 분석과 색인을
    막지 않도록 이 오류로 worker를 멈추지 않는다.

    :param engine: DB 엔진.
    :param settings: 저장소 설정.
    :param stop: 프로세스 종료 신호.
    :return: 없음.
    """

    storage = ObjectStorage(settings)

    while not stop.is_set():
        try:
            for document_id, result_key in await results_without_view(engine):
                if stop.is_set():
                    return

                await add_stored_view(engine, storage, document_id, result_key)
        except TRANSIENT_ERRORS as error:
            log_event(
                logger,
                "RESULT_VIEW_RETRY",
                level=logging.WARNING,
                error_code=type(error).__name__,
                retry_seconds=VIEW_INTERVAL_SECONDS,
            )

        try:
            await asyncio.wait_for(stop.wait(), timeout=VIEW_INTERVAL_SECONDS)
        except TimeoutError:
            pass
