"""
프로젝트별 문서 업로드를 예약하고 원본 저장 뒤 비동기 작업을 공개한다. 문서 삭제·복원도 처리한다.

원본 저장과 DB 사이의 실패는 uploading 상태로 추적해 worker가 복구한다.
삭제는 원본·파싱 결과를 보존하고 DB 상태로 즉시 숨기며, 검색 데이터 반영은 색인 작업이 한다.
"""

import asyncio
import hashlib
import logging
from pathlib import PurePath
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from domain.common.logging import log_event
from domain.common.ooxml import PROFILES, InvalidDocument, validate_ooxml
from domain.common.storage import ObjectStorage
from domain.models import Document, SearchIndexJob

logger = logging.getLogger("folqena.api.documents")
# 업로드를 받는 확장자. Office 형식은 실제 OOXML 구조를, 나머지는 파일 서명을 확인한다.
SUPPORTED_EXTENSIONS = (".docx", ".pptx", ".xlsx", ".pdf", ".png", ".jpg", ".jpeg")


async def find_document(
    session: AsyncSession, project_id: UUID, document_id: UUID, include_deleted: bool = False
) -> Document:
    """
    인증된 프로젝트 안에서만 문서를 조회한다. 다른 프로젝트의 존재 여부는 노출하지 않는다.

    삭제한 문서는 include_deleted가 True일 때만 돌려준다(상태 조회·복원용).

    :param session: 요청별 DB 세션.
    :param project_id: 인증 dependency가 반환한 프로젝트.
    :param document_id: 조회할 문서 식별자.
    :param include_deleted: 삭제한 문서도 찾으려면 True.
    :return: 프로젝트가 소유한 문서.
    :raises HTTPException: 해당 프로젝트에서 찾지 못했거나 삭제한 문서인 경우 404.
    """

    query = select(Document).where(Document.id == document_id, Document.project_id == project_id)
    if not include_deleted:
        query = query.where(Document.deleted_at.is_(None))

    document = await session.scalar(query)

    if document is None:
        raise HTTPException(404, detail={"code": "DOCUMENT_NOT_FOUND"})

    return document


SAME_FILE_NOTICE_LIMIT = 10
# 삭제할 때 아직 끝나지 않은 파싱은 취소해 늦은 결과가 게시되지 않게 한다.
UNFINISHED_STATUSES = ("uploading", "queued", "running")


async def requeue_search_jobs(session: AsyncSession, document_id: UUID) -> None:
    """
    문서의 모든 세대 색인 작업을 다시 대기시킨다. worker가 삭제·복원 상태를 색인에 반영한다.

    진행 중이던 시도는 token을 잃어 완료를 기록하지 못한다.
    색인 작업이 없는 문서(결과 없음)는 그대로다.

    :param session: 요청별 DB 세션. commit은 호출자가 한다.
    :param document_id: 문서 ID.
    :return: 없음.
    """

    await session.execute(
        update(SearchIndexJob)
        .where(SearchIndexJob.document_id == document_id)
        .values(
            status="queued",
            attempts=0,
            error_code=None,
            claim_token=None,
            lease_until=None,
            next_attempt_at=func.clock_timestamp(),
            updated_at=func.clock_timestamp(),
        )
    )


async def delete_document(
    session: AsyncSession, project_id: UUID, document_id: UUID, remove_search_data: bool
) -> Document:
    """
    문서를 삭제 상태로 바꾼다. 원본과 파싱 결과는 Garage에 보존한다.

    삭제 즉시 목록·조회·검색에서 빠진다. 끝나지 않은 파싱은 취소한다. 검색 데이터는 사용자의
    선택에 따라 worker가 chunk를 지우거나(remove_search_data=True) 삭제 표시만 한다. 이미 삭제한
    문서는 바꾸지 않고 그대로 돌려준다(처음 고른 검색 데이터 처리를 유지).

    :param session: 요청별 DB 세션. 이 함수가 commit한다.
    :param project_id: 인증된 프로젝트.
    :param document_id: 삭제할 문서.
    :param remove_search_data: 검색 데이터(chunk·임베딩)도 지우려면 True.
    :return: 삭제 상태의 문서.
    :raises HTTPException: 다른 프로젝트이거나 없는 문서(404).
    """

    document = await find_document(session, project_id, document_id, include_deleted=True)
    if document.deleted_at is None:
        await session.execute(
            update(Document)
            .where(Document.id == document.id, Document.deleted_at.is_(None))
            .values(
                deleted_at=func.clock_timestamp(),
                search_data_removed=remove_search_data,
                status=case(
                    (Document.status.in_(UNFINISHED_STATUSES), "cancelled"),
                    else_=Document.status,
                ),
                claim_token=None,
                lease_until=None,
                updated_at=func.clock_timestamp(),
            )
        )
        await requeue_search_jobs(session, document.id)
        await session.commit()
        await session.refresh(document)

    return document


async def restore_document(session: AsyncSession, project_id: UUID, document_id: UUID) -> Document:
    """
    삭제한 문서를 되살린다. 검색 데이터는 worker가 다시 색인하거나 삭제 표시를 푼다.

    파싱이 삭제로 취소됐던 문서는 취소 상태로 돌아오며 다시 처리로 이어서 파싱할 수 있다.
    삭제하지 않은 문서는 바꾸지 않는다.

    :param session: 요청별 DB 세션. 이 함수가 commit한다.
    :param project_id: 인증된 프로젝트.
    :param document_id: 복원할 문서.
    :return: 복원한 문서.
    :raises HTTPException: 다른 프로젝트이거나 없는 문서(404).
    """

    document = await find_document(session, project_id, document_id, include_deleted=True)
    if document.deleted_at is not None:
        await session.execute(
            update(Document)
            .where(Document.id == document.id)
            .values(deleted_at=None, search_data_removed=None, updated_at=func.clock_timestamp())
        )
        await requeue_search_jobs(session, document.id)
        await session.commit()
        await session.refresh(document)

    return document


async def find_same_file_documents(
    session: AsyncSession, project_id: UUID, checksum: str, exclude_id: UUID
) -> list[UUID]:
    """
    같은 프로젝트에서 내용(SHA256)이 같은, 삭제하지 않은 다른 문서를 오래된 순서로 찾는다.

    업로드를 막는 용도가 아니라 사용자에게 알리는 용도다. 최대 SAME_FILE_NOTICE_LIMIT개만 돌려준다.

    :param session: 요청별 DB 세션.
    :param project_id: 인증된 프로젝트.
    :param checksum: 업로드한 원본의 SHA256.
    :param exclude_id: 방금 만든(또는 멱등 재사용한) 문서 ID.
    :return: 같은 내용인 다른 문서 ID 목록.
    """

    rows = await session.scalars(
        select(Document.id)
        .where(
            Document.project_id == project_id,
            Document.checksum == checksum,
            Document.id != exclude_id,
            Document.deleted_at.is_(None),
        )
        .order_by(Document.created_at)
        .limit(SAME_FILE_NOTICE_LIMIT)
    )
    return list(rows)


async def upload_document(
    session: AsyncSession,
    storage: ObjectStorage,
    max_upload_bytes: int,
    project_id: UUID,
    idempotency_key: UUID,
    filename: str,
    content: bytes,
    request_id: UUID | None = None,
) -> Document:
    """
    파일을 검증한 뒤 DB에 추적 정보를 먼저 저장하고 S3 성공 시 작업을 queued로 전환한다.

    같은 프로젝트/멱등성 키에 다른 원본을 보내면 충돌이다. 저장 중 중단돼도 DB 행을 남긴다.

    :param session: 요청별 DB 세션. 예약과 공개 시 직접 commit한다.
    :param storage: 제한된 bucket 접근 도구.
    :param max_upload_bytes: 올릴 수 있는 최대 크기(관리 화면의 문서 분석 설정).
    :param project_id: 인증된 프로젝트.
    :param idempotency_key: 중복 등록을 막는 요청 식별자.
    :param filename: 표시용 파일명. 객체 경로에는 사용하지 않는다.
    :param content: 크기 상한 안에서 읽은 원본.
    :param request_id: HTTP 진행 로그와 작업 식별자를 연결할 요청 UUID.
    :return: 새 문서 또는 기존 멱등 요청의 문서.
    :raises HTTPException: 파일 거부·멱등 충돌·저장소 실패.
    """

    if not content or len(content) > max_upload_bytes:
        raise HTTPException(413, detail={"code": "UPLOAD_SIZE_LIMIT"})

    if not filename.lower().endswith(SUPPORTED_EXTENSIONS) or any(
        c in filename for c in ("/", "\\", "\x00")
    ):
        raise HTTPException(415, detail={"code": "UNSUPPORTED_FILE_TYPE"})

    extension = PurePath(filename).suffix.lower()

    try:
        if extension in PROFILES:
            await asyncio.to_thread(validate_ooxml, content, PROFILES[extension])
        else:
            signatures = {
                ".pdf": b"%PDF-",
                ".png": b"\x89PNG\r\n\x1a\n",
                ".jpg": b"\xff\xd8\xff",
                ".jpeg": b"\xff\xd8\xff",
            }
            if not content.startswith(signatures[extension]):
                raise InvalidDocument("UNSUPPORTED_FILE_TYPE")
    except InvalidDocument as error:
        raise HTTPException(415, detail={"code": str(error)}) from None

    checksum = hashlib.sha256(content).hexdigest()
    document_id = uuid4()
    job_id = uuid4()
    key = f"projects/{project_id}/documents/{document_id}/original{extension}"
    result = await session.execute(
        insert(Document)
        .values(
            id=document_id,
            job_id=job_id,
            project_id=project_id,
            idempotency_key=idempotency_key,
            filename=filename,
            checksum=checksum,
            size_bytes=len(content),
            object_key=key,
            status="uploading",
            attempts=0,
        )
        .on_conflict_do_nothing(constraint="uq_documents_project_idempotency")
        .returning(Document.id)
    )
    created = result.scalar_one_or_none()
    await session.commit()

    if created is None:
        existing = await session.scalar(
            select(Document).where(
                Document.project_id == project_id, Document.idempotency_key == idempotency_key
            )
        )
        assert existing is not None

        if existing.checksum != checksum or existing.filename != filename:
            raise HTTPException(409, detail={"code": "IDEMPOTENCY_CONFLICT"})

        log_event(
            logger,
            "DOCUMENT_UPLOAD_REUSED",
            request_id=request_id,
            document_id=existing.id,
            job_id=existing.job_id,
            status=existing.status,
        )
        return existing

    log_event(
        logger,
        "DOCUMENT_UPLOAD_STARTED",
        request_id=request_id,
        document_id=document_id,
        job_id=job_id,
        bytes=len(content),
        stage="upload",
    )

    try:
        await storage.request("PUT", key, content)
    except (httpx.HTTPError, ValueError):
        # PUT 응답이 유실돼도 실제 원본이 저장됐을 수 있으므로 worker의 uploading 복구에 맡긴다.
        log_event(
            logger,
            "DOCUMENT_UPLOAD_INTERRUPTED",
            level=logging.ERROR,
            request_id=request_id,
            document_id=document_id,
            job_id=job_id,
            status="uploading",
            error_code="OBJECT_STORAGE_UNAVAILABLE",
        )
        raise HTTPException(503, detail={"code": "OBJECT_STORAGE_UNAVAILABLE"}) from None

    await session.execute(
        update(Document)
        .where(Document.id == document_id, Document.status == "uploading")
        .values(status="queued")
    )
    await session.commit()

    document = await find_document(session, project_id, document_id)
    log_event(
        logger,
        "DOCUMENT_QUEUED",
        request_id=request_id,
        document_id=document.id,
        job_id=document.job_id,
        status=document.status,
    )

    return document
