"""
MCP 읽기 도구의 입력 모델과 문서 목록·문서 읽기 동작이다.
검색은 api.routes.search.run_search를 쓴다.

모든 동작은 인증한 API 키의 프로젝트 안에서만 하고 내용을 바꾸지 않는다.
문서 읽기는 분석 결과(Garage)의 읽기 블록을 순서대로 일부씩 돌려준다.
표 블록은 셀 글자를 행마다 ` | `로 이어 붙인다.
한 번에 최대 60블록·20,000자이며 다음 위치(next_start)를 알려 준다.
"""

import asyncio
import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.documents import find_document
from domain.common.storage import ObjectStorage
from domain.models.document import Document

READ_MAX_CHARACTERS = 20_000
READABLE_STATUSES = ("succeeded", "needs_review")


class McpToolError(Exception):
    """
    도구 실행 실패를 고정 코드로 알린다(MCP 결과의 isError로 돌려준다).
    """

    def __init__(self, code: str) -> None:
        """
        오류 코드를 보관한다.

        :param code: 고정 오류 코드.
        :return: 없음.
        """

        super().__init__(code)
        self.code = code


class SearchArgs(BaseModel):
    """
    search_documents 입력: 질의·결과 수·검색 방식.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500, description="찾을 내용(한국어·영어)")
    size: int = Field(default=8, ge=1, le=20, description="돌려줄 결과 수")
    mode: Literal["hybrid", "keyword", "vector"] = Field(
        default="hybrid", description="hybrid(기본)·keyword·vector"
    )


class ListArgs(BaseModel):
    """
    list_documents 입력: 파일 이름 검색어와 쪽 넘김.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    filename: str | None = Field(default=None, min_length=1, max_length=100)
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=10_000)


class ReadArgs(BaseModel):
    """
    read_document 입력: 문서 ID와 읽기 시작 블록·블록 수·쪽(선택).
    """

    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    start: int = Field(default=0, ge=0, le=100_000, description="읽기 시작 블록 번호")
    max_blocks: int = Field(default=30, ge=1, le=60)
    page: int | None = Field(default=None, ge=1, le=10_000, description="이 쪽 블록만")


async def list_documents(session: AsyncSession, project_id: UUID, args: ListArgs) -> dict[str, Any]:
    """
    삭제하지 않은 문서를 최근 올린 순으로 돌려준다.

    :param session: 요청별 DB 세션.
    :param project_id: API 키의 프로젝트.
    :param args: 검증한 입력.
    :return: 전체 수와 문서 목록(ID·이름·상태·올린 시각).
    """

    conditions = [Document.project_id == project_id, Document.deleted_at.is_(None)]
    if args.filename:
        escaped = args.filename.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions.append(Document.filename.ilike(f"%{escaped}%", escape="\\"))

    total = await session.scalar(select(func.count()).select_from(Document).where(*conditions))
    documents = await session.scalars(
        select(Document)
        .where(*conditions)
        .order_by(Document.created_at.desc(), Document.id)
        .offset(args.offset)
        .limit(args.limit)
    )

    return {
        "total": total or 0,
        "documents": [
            {
                "document_id": str(document.id),
                "filename": document.filename,
                "status": document.status,
                "readable": document.status in READABLE_STATUSES,
                "uploaded_at": isoformat(document.created_at),
            }
            for document in documents
        ],
    }


def isoformat(value: datetime) -> str:
    """
    시각을 ISO 8601 문자열로 바꾼다.

    :param value: 시각.
    :return: ISO 문자열.
    """

    return value.isoformat()


def table_text(table: dict[str, Any]) -> str:
    """
    Docling 표의 셀 글자를 행 순서로 모아 행마다 ` | `로 잇는다.

    :param table: 결과 JSON의 표 항목.
    :return: 표 글자(행은 줄바꿈).
    """

    rows: dict[int, list[tuple[int, str]]] = {}
    for cell in table["data"]["table_cells"]:
        rows.setdefault(cell["start_row_offset_idx"], []).append(
            (cell["start_col_offset_idx"], cell.get("text", ""))
        )

    lines = []
    for row in sorted(rows):
        cells = [text for _, text in sorted(rows[row])]
        lines.append(" | ".join(cells))

    return "\n".join(lines)


def reading_blocks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """
    결과 JSON의 읽기 블록을 순서대로 (종류·쪽·글자)로 만든다. 표 블록은 셀 글자를 채운다.

    :param payload: 저장된 분석 결과 JSON.
    :return: 블록 목록.
    """

    tables = {table["self_ref"]: table for table in payload["document"].get("tables", [])}
    blocks = []

    for block in payload["reading"]["blocks"]:
        text = block["text"]
        if block["kind"] == "table" and block["source_refs"]:
            table = tables.get(block["source_refs"][0])
            text = table_text(table) if table else text

        blocks.append({"kind": block["kind"], "page_nos": block["page_nos"], "text": text})

    return blocks


async def read_document(
    session: AsyncSession, storage: ObjectStorage, project_id: UUID, args: ReadArgs
) -> dict[str, Any]:
    """
    분석을 마친 문서의 읽기 블록을 start부터 최대 max_blocks개(20,000자 안)만 돌려준다.

    :param session: 요청별 DB 세션.
    :param storage: 객체 저장소 접근 도구.
    :param project_id: API 키의 프로젝트.
    :param args: 검증한 입력.
    :return: 문서 이름·전체 블록 수·블록·다음 시작 위치(끝이면 None).
    :raises McpToolError: 다른 프로젝트·없는 문서(DOCUMENT_NOT_FOUND), 분석 전(RESULT_NOT_READY),
        결과를 읽을 수 없음(RESULT_UNAVAILABLE).
    """

    try:
        document = await find_document(session, project_id, args.document_id)
    except HTTPException as error:
        if error.status_code == 404:
            raise McpToolError("DOCUMENT_NOT_FOUND") from None

        raise

    if document.status not in READABLE_STATUSES or document.result_key is None:
        raise McpToolError("RESULT_NOT_READY")

    try:
        content = await storage.request("GET", document.result_key)
        payload = await asyncio.to_thread(json.loads, content)
    except (httpx.HTTPError, ValueError):
        raise McpToolError("RESULT_UNAVAILABLE") from None

    if "reading" not in payload:
        raise McpToolError("RESULT_UNAVAILABLE")

    blocks = reading_blocks(payload)
    if args.page is not None:
        indexed = [
            (index, block) for index, block in enumerate(blocks) if args.page in block["page_nos"]
        ]
    else:
        indexed = list(enumerate(blocks))

    selected: list[dict[str, Any]] = []
    used = 0
    next_start: int | None = None

    for position, (index, block) in enumerate(indexed):
        if index < args.start:
            continue

        if len(selected) >= args.max_blocks or (
            selected and used + len(block["text"]) > READ_MAX_CHARACTERS
        ):
            next_start = index
            break

        selected.append({"index": index, **block})
        used += len(block["text"])
        if position == len(indexed) - 1:
            next_start = None

    return {
        "document_id": str(document.id),
        "filename": document.filename,
        "total_blocks": len(blocks),
        "blocks": selected,
        "next_start": next_start,
    }
