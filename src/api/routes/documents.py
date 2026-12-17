"""
인증된 프로젝트의 DOCX/PPTX/XLSX/PDF/PNG/JPEG 업로드·작업 조회/취소·원본/구조화 결과 다운로드를
제공한다.
"""

import asyncio
import hashlib
import logging
from datetime import datetime
from pathlib import PurePath
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi import Path as PathParameter
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies.auth import (
    ProjectAdminWritable,
    ProjectMemberAccess,
    ProjectMemberWritable,
    ProjectMemberWritableOrKey,
    ProjectViewer,
    ProjectViewerOrKey,
)
from api.dependencies.database import get_session
from api.dependencies.documents import get_preview_limiter, get_storage
from api.routes.paging import LIKE_ESCAPE, Offset, Page, SearchText, like_pattern
from api.services.documents import (
    delete_document,
    find_document,
    find_same_file_documents,
    restore_document,
    upload_document,
)
from api.services.previews import render_page
from domain.common.logging import log_event
from domain.common.storage import ObjectStorage
from domain.common.system_settings import load_system_settings
from domain.models import Document

router = APIRouter(prefix="/api/projects/{project_id}", tags=["documents"])
logger = logging.getLogger("folqena.api.documents")
Session = Annotated[AsyncSession, Depends(get_session)]
Storage = Annotated[ObjectStorage, Depends(get_storage)]


class DocumentStatus(BaseModel):
    """
    객체 키나 DB 오류 없이 문서와 단일 파싱 작업의 상태만 반환한다.
    """

    model_config = ConfigDict(from_attributes=True, extra="forbid")
    id: UUID
    job_id: UUID
    filename: str
    checksum: str
    size_bytes: int
    status: Literal[
        "uploading", "queued", "running", "succeeded", "needs_review", "failed", "cancelled"
    ]
    attempts: int
    error_code: str | None
    created_at: datetime
    deleted_at: datetime | None
    search_data_removed: bool | None
    # 분석 중인 PDF의 글자 인식을 마친 쪽 수와 전체 쪽수. 분석 중이 아니거나 모르면 None이다.
    parse_pages_done: int | None
    parse_pages_total: int | None

    @model_validator(mode="after")
    def hide_stale_progress(self) -> "DocumentStatus":
        """
        분석 중(running)이 아닌 문서의 진행 쪽수를 지운다(끝난 시도의 값이 DB에 남아 있을 수 있다).

        :return: 진행 쪽수를 정리한 같은 모델.
        """

        if self.status != "running":
            self.parse_pages_done = None
            self.parse_pages_total = None

        return self


StateGroup = Literal["done", "processing", "problem"]
STATE_GROUPS: dict[str, tuple[str, ...]] = {
    "done": ("succeeded", "needs_review"),
    "processing": ("uploading", "queued", "running"),
    "problem": ("failed", "cancelled"),
}
DEFAULT_DOCUMENT_PAGE = 20
MAX_DOCUMENT_PAGE = 100


class StateCounts(BaseModel):
    """
    상태 묶음별 문서 수다. 완료에는 검토 필요(needs_review)도 들어간다.
    """

    total: int
    done: int
    processing: int
    problem: int


class DocumentPage(Page[DocumentStatus]):
    """
    문서 목록 한 쪽과 같은 삭제 여부 문서 전체의 상태별 수,
    시스템 설정의 업로드 최대 크기·PDF 최대 쪽수다.

    화면은 max_upload_bytes로 업로드 전에 크기를 확인하고, 두 값으로 안내 문구를 만든다.
    """

    counts: StateCounts
    max_upload_bytes: int
    max_pdf_pages: int


class UploadAccepted(DocumentStatus):
    """
    업로드 결과 상태에 같은 프로젝트의 같은 내용(SHA256) 문서 목록을 더한다.

    같은 파일이 있어도 업로드는 받는다. 화면이나 호출자가 사용자에게 알리는 데 쓴다.
    """

    same_file_document_ids: list[UUID]


@router.post("/documents", response_model=UploadAccepted, status_code=202)
async def upload(
    request: Request,
    session: Session,
    access: ProjectMemberWritableOrKey,
    storage: Storage,
    filename: Annotated[str, Query(min_length=1, max_length=255)],
    idempotency_key: Annotated[UUID, Header()],
) -> UploadAccepted:
    """
    raw body를 제한 크기까지 읽고 검증/저장한 뒤 HTTP 202와 작업 ID를 반환한다.

    같은 프로젝트에 내용이 같은 문서가 있으면 그 ID들을 함께 알려 준다(업로드는 거부하지 않는다).

    :param request: 스트리밍 body를 읽을 HTTP 요청. request.app은 사용하지 않는다.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param storage: 제한된 S3 접근 도구.
    :param filename: 표시용 DOCX/PPTX/XLSX/PDF/PNG/JPEG 파일명.
    :param idempotency_key: 재시도에도 동일하게 보낼 UUID 헤더.
    :return: 원본 저장과 비동기 파싱 상태, 같은 내용인 기존 문서 ID.
    :raises HTTPException: 크기·파일·저장소·인증 검증 실패.
    """

    project = access.project_id
    system, _ = await load_system_settings(session)
    max_upload_bytes = system.documents.max_upload_bytes
    content = bytearray()

    async for chunk in request.stream():
        content.extend(chunk)

        if len(content) > max_upload_bytes:
            raise HTTPException(413, detail={"code": "UPLOAD_SIZE_LIMIT"})

    document = await upload_document(
        session,
        storage,
        max_upload_bytes,
        project,
        idempotency_key,
        filename,
        bytes(content),
        request_id=UUID(request.headers["x-request-id"]),
    )
    same_file = await find_same_file_documents(session, project, document.checksum, document.id)
    status = DocumentStatus.model_validate(document)

    return UploadAccepted(**status.model_dump(), same_file_document_ids=same_file)


@router.get("/documents", response_model=DocumentPage)
async def list_documents(
    session: Session,
    access: ProjectViewerOrKey,
    deleted: Annotated[bool, Query()] = False,
    offset: Offset = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_DOCUMENT_PAGE)] = DEFAULT_DOCUMENT_PAGE,
    q: SearchText = None,
    state: Annotated[StateGroup | None, Query()] = None,
) -> DocumentPage:
    """
    인증 프로젝트의 문서를 최근 올린 순으로 한 쪽씩 반환한다.

    q는 파일 이름에 들어 있는 글자(대소문자 무시), state는 상태 묶음(완료·처리 중·실패/취소)이다.
    counts는 q·state와 상관없이 같은 삭제 여부 문서 전체의 상태별 수다.

    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param deleted: True면 삭제한 문서만, False면 삭제하지 않은 문서만 반환한다.
    :param offset: 건너뛸 문서 수.
    :param limit: 이번 쪽 최대 문서 수(1~100).
    :param q: 파일 이름 검색어(1~100자).
    :param state: 상태 묶음(done·processing·problem).
    :return: 문서 상태 한 쪽과 전체 수·상태별 수·업로드 크기 한도.
    """

    project = access.project_id
    deletion = Document.deleted_at.is_not(None) if deleted else Document.deleted_at.is_(None)
    conditions = [Document.project_id == project, deletion]

    if q is not None and q.strip():
        conditions.append(Document.filename.ilike(like_pattern(q), escape=LIKE_ESCAPE))

    if state is not None:
        conditions.append(Document.status.in_(STATE_GROUPS[state]))

    total = await session.scalar(select(func.count()).select_from(Document).where(*conditions))
    documents = await session.scalars(
        select(Document)
        .where(*conditions)
        .order_by(Document.created_at.desc(), Document.id)
        .offset(offset)
        .limit(limit)
    )
    counts = await document_counts(session, project, deletion)
    system, _ = await load_system_settings(session)

    return DocumentPage(
        items=[DocumentStatus.model_validate(document) for document in documents],
        total=total or 0,
        offset=offset,
        limit=limit,
        counts=counts,
        max_upload_bytes=system.documents.max_upload_bytes,
        max_pdf_pages=system.documents.pdf_max_pages,
    )


async def document_counts(
    session: AsyncSession, project: UUID, deletion: ColumnElement[bool]
) -> StateCounts:
    """
    같은 삭제 여부의 프로젝트 문서를 상태 묶음별로 센다.

    :param session: 요청별 DB 세션.
    :param project: 인증 프로젝트.
    :param deletion: 삭제 여부 조건 식.
    :return: 전체·완료·처리 중·실패/취소 수.
    """

    rows = await session.execute(
        select(Document.status, func.count())
        .where(Document.project_id == project, deletion)
        .group_by(Document.status)
    )
    by_status = {status: count for status, count in rows.tuples()}

    group_totals: dict[str, int] = {}

    for group, statuses in STATE_GROUPS.items():
        group_totals[group] = sum(by_status.get(status, 0) for status in statuses)

    return StateCounts(
        total=sum(by_status.values()),
        done=group_totals["done"],
        processing=group_totals["processing"],
        problem=group_totals["problem"],
    )


@router.get("/documents/{document_id}", response_model=DocumentStatus)
async def document_status(
    document_id: UUID, session: Session, access: ProjectViewerOrKey
) -> DocumentStatus:
    """
    프로젝트 소유권을 확인한 문서의 작업 상태를 반환한다. 삭제한 문서도 삭제 상태와 함께 돌려준다.

    :param document_id: 문서 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :return: 문서와 작업 상태.
    """

    project = access.project_id
    document = await find_document(session, project, document_id, include_deleted=True)

    return DocumentStatus.model_validate(document)


@router.get("/jobs/{job_id}", response_model=DocumentStatus)
async def job_status(job_id: UUID, session: Session, access: ProjectViewerOrKey) -> DocumentStatus:
    """
    작업 ID와 인증 프로젝트로 상태를 조회한다.

    :param job_id: 업로드 응답의 작업 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :return: 작업과 연결된 문서 상태.
    :raises HTTPException: 프로젝트 안에서 작업을 찾을 수 없는 경우.
    """

    project = access.project_id
    document = await session.scalar(
        select(Document).where(Document.job_id == job_id, Document.project_id == project)
    )

    if document is None:
        raise HTTPException(404, detail={"code": "JOB_NOT_FOUND"})

    return DocumentStatus.model_validate(document)


@router.post("/jobs/{job_id}/cancel", response_model=DocumentStatus)
async def cancel_job(
    job_id: UUID, session: Session, access: ProjectMemberAccess, request: Request
) -> DocumentStatus:
    """
    완료 전 작업을 원자적으로 취소하고 이전 worker의 결과 게시를 차단한다.

    원본은 삭제하지 않아 재처리/다운로드할 수 있다. 이미 완료한 상태는 변경하지 않는다.

    :param job_id: 취소할 작업 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param request: 정규화한 요청 UUID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 취소 또는 이미 완료된 문서 상태.
    """

    project = access.project_id
    await session.execute(
        update(Document)
        .where(
            Document.job_id == job_id,
            Document.project_id == project,
            Document.status.in_(["uploading", "queued", "running"]),
        )
        .values(status="cancelled", claim_token=None, lease_until=None)
    )
    await session.commit()
    document = await job_status(job_id, session, access)
    log_event(
        logger,
        "DOCUMENT_CANCEL_REQUESTED",
        request_id=UUID(request.headers["x-request-id"]),
        document_id=document.id,
        job_id=document.job_id,
        status=document.status,
    )

    return document


@router.delete("/documents/{document_id}", response_model=DocumentStatus)
async def remove_document(
    document_id: UUID,
    session: Session,
    access: ProjectAdminWritable,
    request: Request,
    remove_search_data: Annotated[bool, Query()],
) -> DocumentStatus:
    """
    문서를 삭제 상태로 바꾼다. 원본·파싱 결과는 보존하고 목록·조회·검색에서 즉시 뺀다.

    검색 데이터 처리는 호출자가 반드시 고른다. True면 worker가 chunk·임베딩을 지우고(복원 시 저장된
    결과로 다시 색인), False면 삭제 표시만 한다(복원 시 표시만 푼다).

    :param document_id: 삭제할 문서 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param request: 정규화한 요청 UUID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :param remove_search_data: 검색 데이터도 지우려면 True.
    :return: 삭제 상태의 문서.
    """

    project = access.project_id
    document = await delete_document(session, project, document_id, remove_search_data)
    log_event(
        logger,
        "DOCUMENT_DELETED",
        request_id=UUID(request.headers["x-request-id"]),
        document_id=document.id,
        status=document.status,
        search_data_removed=document.search_data_removed,
    )

    return DocumentStatus.model_validate(document)


@router.post("/documents/{document_id}/restore", response_model=DocumentStatus)
async def restore_deleted_document(
    document_id: UUID, session: Session, access: ProjectAdminWritable, request: Request
) -> DocumentStatus:
    """
    삭제한 문서를 되살린다. 검색 데이터는 색인 작업이 다시 반영한다.

    :param document_id: 복원할 문서 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param request: 정규화한 요청 UUID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 복원한 문서.
    """

    project = access.project_id
    document = await restore_document(session, project, document_id)
    log_event(
        logger,
        "DOCUMENT_RESTORED",
        request_id=UUID(request.headers["x-request-id"]),
        document_id=document.id,
        status=document.status,
    )

    return DocumentStatus.model_validate(document)


# 같은 문서를 다시 처리할 수 있는 상태. 대기·처리 중인 문서는 바꾸지 않고 현재 상태를 돌려준다.
REPROCESSABLE_STATUSES = ("succeeded", "needs_review", "failed", "cancelled")


@router.post("/documents/{document_id}/reprocess", response_model=DocumentStatus, status_code=202)
async def reprocess_document(
    document_id: UUID, session: Session, access: ProjectMemberWritable, request: Request
) -> DocumentStatus:
    """
    같은 문서를 같은 원본으로 다시 파싱하도록 대기시킨다. 새 문서를 만들지 않는다.

    완료·검토 필요·실패·취소 상태만 바꾼다. 이전 파싱 결과 객체는 보존하며, 새 결과를 게시하면
    문서가 새 결과를 가리키고 색인 작업이 이전 결과의 chunk를 지운다. 다시 처리하는 동안 문서는
    검색에서 빠진다(검색은 완료·검토 필요 상태만 반환). 이미 대기·처리 중이면 아무것도 바꾸지 않아
    같은 요청을 다시 보내도 안전하다.

    :param document_id: 다시 처리할 문서 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param request: 정규화한 요청 UUID를 읽을 요청. 본문과 인증 헤더는 기록하지 않는다.
    :return: 대기 상태(또는 이미 진행 중인 현재 상태)의 문서.
    :raises HTTPException: 다른 프로젝트이거나 없는 문서(404).
    """

    project = access.project_id
    document = await find_document(session, project, document_id)
    result = await session.execute(
        update(Document)
        .where(
            Document.id == document.id,
            Document.project_id == project,
            Document.status.in_(REPROCESSABLE_STATUSES),
        )
        .values(
            status="queued",
            attempts=0,
            error_code=None,
            claim_token=None,
            lease_until=None,
            next_attempt_at=func.clock_timestamp(),
            updated_at=func.clock_timestamp(),
        )
        .returning(Document.id)
    )
    queued = result.scalar_one_or_none() is not None
    await session.commit()
    await session.refresh(document)
    log_event(
        logger,
        "DOCUMENT_REPROCESS_REQUESTED" if queued else "DOCUMENT_REPROCESS_ALREADY_ACTIVE",
        request_id=UUID(request.headers["x-request-id"]),
        document_id=document.id,
        job_id=document.job_id,
        status=document.status,
    )

    return DocumentStatus.model_validate(document)


@router.get("/documents/{document_id}/original")
async def original(
    document_id: UUID, session: Session, access: ProjectViewerOrKey, storage: Storage
) -> Response:
    """
    소유권을 확인한 원본을 attachment로 반환한다. 원본 이름을 HTTP 헤더에 삽입하지 않는다.

    :param document_id: 문서 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param storage: 제한된 S3 접근 도구.
    :return: 저장한 원본 bytes.
    :raises HTTPException: 원본을 읽을 수 없으면 503.
    """

    project = access.project_id
    document = await find_document(session, project, document_id)

    try:
        content = await storage.request("GET", document.object_key)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, detail={"code": "ORIGINAL_UNAVAILABLE"}) from None

    if hashlib.sha256(content).hexdigest() != document.checksum:
        raise HTTPException(503, detail={"code": "ORIGINAL_CHECKSUM_MISMATCH"})

    extension = PurePath(document.filename).suffix.lower()

    return Response(
        content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{document_id}{extension}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/documents/{document_id}/result")
async def parsed_result(
    document_id: UUID, session: Session, access: ProjectViewerOrKey, storage: Storage
) -> Response:
    """
    완료 상태와 소유권을 확인한 Docling 구조화 JSON 파일을 저장된 그대로 반환한다.

    내용 검사와 화면용 항목은 worker가 저장할 때 끝낸다. 이 항목이 생기기 전에 분석한 문서는
    worker가 채울 때까지 RESULT_VIEW_PREPARING으로 응답한다.

    :param document_id: 문서 ID.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param storage: 제한된 S3 접근 도구.
    :return: metadata와 Docling 구조화 결과를 담은 JSON 파일.
    :raises HTTPException: 아직 결과가 없거나 객체를 읽을 수 없는 경우.
    """

    project = access.project_id
    document = await find_document(session, project, document_id)

    if document.status not in ("succeeded", "needs_review") or document.result_key is None:
        raise HTTPException(409, detail={"code": "RESULT_NOT_READY"})

    if document.result_view_version is None:
        raise HTTPException(409, detail={"code": "RESULT_VIEW_PREPARING"})

    if document.result_view_version == 0:
        raise HTTPException(503, detail={"code": "RESULT_INVALID"})

    try:
        content = await storage.request("GET", document.result_key)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, detail={"code": "RESULT_UNAVAILABLE"}) from None

    return Response(
        content,
        media_type="application/json",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@router.get("/documents/{document_id}/pages/{page_no}/preview")
async def page_preview(
    document_id: UUID,
    page_no: Annotated[int, PathParameter(ge=1, le=50)],
    session: Session,
    access: ProjectViewer,
    storage: Storage,
    limiter: Annotated[asyncio.Semaphore, Depends(get_preview_limiter)],
) -> Response:
    """
    완료/검토 필요 문서의 원본 checksum을 확인한 뒤 선택 페이지 PNG만 반환한다.

    :param document_id: 문서 ID.
    :param page_no: 1부터 시작하는 제한된 페이지 번호.
    :param session: 요청별 DB 세션.
    :param access: 경로 프로젝트에서 확인한 사용자 역할.
    :param storage: 제한된 원본 저장소.
    :param limiter: 프로세스별 렌더 동시성 제한.
    :return: 캐시하지 않는 PNG 응답. 원본 PDF를 인라인으로 실행하지 않는다.
    :raises HTTPException: 권한·미완료·미지원 형식·원본·렌더 검사 실패.
    """

    project = access.project_id
    document = await find_document(session, project, document_id)

    if document.status not in ("succeeded", "needs_review"):
        raise HTTPException(409, detail={"code": "RESULT_NOT_READY"})

    if not document.filename.lower().endswith((".pdf", ".png", ".jpg", ".jpeg")):
        raise HTTPException(415, detail={"code": "PREVIEW_UNSUPPORTED_FORMAT"})

    try:
        content = await storage.request("GET", document.object_key)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, detail={"code": "ORIGINAL_UNAVAILABLE"}) from None

    if hashlib.sha256(content).hexdigest() != document.checksum:
        raise HTTPException(503, detail={"code": "ORIGINAL_CHECKSUM_MISMATCH"})

    png = await render_page(content, page_no, limiter)

    return Response(
        png,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
