"""
삭제한 프로젝트의 원본·결과 파일, 검색 chunk, 문서·색인 작업 행을 지운다.

API가 프로젝트를 삭제하면(projects.deleted_at) 접근은 바로 막히고, 이 루프가 유예 시간
(PROJECT_PURGE_DELAY_SECONDS, 기본 900초) 뒤 정리한다. 유예 시간이 지나도 아직 lease가 남은
분석 중(running) 문서가 있으면 그 문서가 끝나거나 lease가 끝날 때까지 정리를 미룬다.
늦게 끝나는 분석이 정리 뒤에 파일을 다시 쓰지 않게 하기 위해서다.
색인 작업 lease(300초)는 유예 시간 기본값보다 짧다.

프로젝트 하나의 정리 순서:
1. 행 잠금(SKIP LOCKED)으로 한 worker만 맡는다.
2. 검색 색인이 켜져 있으면 모든 세대 chunk 인덱스에서 project_id로 chunk를 지운다.
3. Garage의 `projects/{id}/` 아래 객체를 모두 지운다(다시 처리로 남은 이전 결과 포함).
4. 문서 행을 지운다(색인 작업 행은 CASCADE로 함께 지워진다).
5. purged_at을 기록한다. 프로젝트 행과 사용량 기록은 남긴다.

어느 단계든 실패하면 purged_at을 쓰지 않고 다음 주기에 처음부터 다시 한다(각 단계는 다시 해도 같다).
"""

import asyncio
import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from domain.common.config import Settings
from domain.common.logging import log_event
from domain.common.storage import ObjectStorage
from domain.models import Document, Project
from domain.search.chunk_index import CHUNK_INDEX_ALIAS
from domain.search.client import SearchClient, SearchRejected
from worker.loop_guard import TRANSIENT_ERRORS, TransientFailures

logger = logging.getLogger("folqena.worker.project_purge")
PURGE_INTERVAL_SECONDS = 60
# 모든 세대 chunk 인덱스(folqena-chunks-g0001, …). alias만 지우면 전환 전 세대에 chunk가 남는다.
ALL_CHUNK_INDEXES = f"{CHUNK_INDEX_ALIAS}-g*"

# 프로젝트 하나를 정리하다 실패하면 기록하고 다음 주기에 다시 하는 오류
# (일시 장애·검색 거부·응답 해석 실패).
PURGE_ERRORS: tuple[type[BaseException], ...] = (*TRANSIENT_ERRORS, SearchRejected, ValueError)


async def next_project_to_purge(engine: AsyncEngine, delay_seconds: int) -> UUID | None:
    """
    유예 시간이 지났고 아직 정리하지 않은 삭제 프로젝트 하나를 고른다.

    lease가 남은 분석 중 문서가 있는 프로젝트는 고르지 않는다(다음 주기에 다시 본다).

    :param engine: DB 엔진.
    :param delay_seconds: 삭제 뒤 기다릴 시간.
    :return: 프로젝트 ID, 없으면 None.
    """

    async with engine.connect() as connection:
        due = func.clock_timestamp() - timedelta(seconds=delay_seconds)
        return await connection.scalar(
            select(Project.id)
            .where(
                Project.deleted_at.is_not(None),
                Project.purged_at.is_(None),
                Project.deleted_at < due,
                ~select(Document.id)
                .where(
                    Document.project_id == Project.id,
                    Document.status == "running",
                    Document.lease_until > func.clock_timestamp(),
                )
                .exists(),
            )
            .order_by(Project.deleted_at)
            .limit(1)
        )


async def delete_objects(storage: ObjectStorage, project_id: UUID) -> int:
    """
    프로젝트 접두어 아래 객체를 모두 지운다.

    :param storage: 지정 bucket 접근 도구.
    :param project_id: 정리할 프로젝트.
    :return: 지운 객체 수.
    :raises httpx.HTTPError: 목록·삭제 요청이 실패한 경우.
    :raises ValueError: 목록 응답이 잘못된 경우.
    """

    keys = await storage.list_keys(f"projects/{project_id}/")
    for key in keys:
        await storage.request("DELETE", key)

    return len(keys)


async def purge_project(
    engine: AsyncEngine, storage: ObjectStorage, search: SearchClient | None, project_id: UUID
) -> bool:
    """
    프로젝트 하나를 정리한다. 다른 worker가 이미 맡았으면 건너뛴다.

    :param engine: DB 엔진.
    :param storage: 지정 bucket 접근 도구.
    :param search: OpenSearch 클라이언트(검색 색인이 꺼져 있으면 None).
    :param project_id: 정리할 프로젝트.
    :return: 정리를 끝냈으면 True, 다른 worker가 맡았거나 이미 끝났으면 False.
    :raises httpx.HTTPError: 저장소 요청이 실패한 경우.
    :raises SearchUnavailable: 검색 서버에 닿지 못한 경우.
    :raises SearchRejected: chunk 삭제 요청이 거부된 경우.
    :raises ValueError: 저장소 목록 응답이 잘못된 경우.
    """

    async with engine.begin() as connection:
        locked = await connection.scalar(
            select(Project.id)
            .where(Project.id == project_id, Project.purged_at.is_(None))
            .with_for_update(skip_locked=True)
        )
        if locked is None:
            return False

        chunks = 0
        if search is not None:
            chunks = await search.delete_by_query(
                ALL_CHUNK_INDEXES, {"term": {"project_id": str(project_id)}}
            )

        objects = await delete_objects(storage, project_id)
        documents = await connection.execute(
            delete(Document).where(Document.project_id == project_id)
        )
        await connection.execute(
            update(Project).where(Project.id == project_id).values(purged_at=func.clock_timestamp())
        )

    log_event(
        logger,
        "PROJECT_PURGED",
        project_id=project_id,
        chunks=chunks,
        objects=objects,
        documents=documents.rowcount,
    )

    return True


async def run_project_purge(engine: AsyncEngine, settings: Settings, stop: asyncio.Event) -> None:
    """
    주기(PURGE_INTERVAL_SECONDS와 유예 시간 중 짧은 쪽)마다 삭제 프로젝트를 하나씩 정리한다.

    종료 신호를 받으면 멈춘다.

    정리 실패는 고정 코드만 로그에 남기고 다음 주기에 다시 한다(주기마다 한 번이다).
    대상 조회가 DB 일시 오류로 실패하면 loop_guard 규칙으로 다시 시도하고,
    연속 상한을 넘으면 멈춘다.

    :param engine: DB 엔진.
    :param settings: 저장소·검색·유예 시간 설정.
    :param stop: 프로세스 종료 신호.
    :return: 없음.
    :raises RuntimeError: 대상 조회가 연속 상한만큼 실패한 경우(WORKER_DEPENDENCY_UNAVAILABLE).
    """

    storage = ObjectStorage(settings)
    search = SearchClient(settings) if settings.search_indexing_enabled else None
    interval = min(PURGE_INTERVAL_SECONDS, settings.project_purge_delay_seconds)
    failures = TransientFailures("project_purge")

    try:
        while not stop.is_set():
            # 복원·재시작 직후 DB가 잠깐 응답하지 않아도 worker 전체를 멈추지 않는다.
            try:
                project_id = await next_project_to_purge(
                    engine, settings.project_purge_delay_seconds
                )
            except TRANSIENT_ERRORS as error:
                await failures.record_failure(error, stop)
                continue

            failures.record_success()

            if project_id is not None:
                try:
                    await purge_project(engine, storage, search, project_id)
                    continue
                except PURGE_ERRORS as error:
                    log_event(
                        logger,
                        "PROJECT_PURGE_FAILED",
                        project_id=project_id,
                        error_code=type(error).__name__,
                    )

            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except TimeoutError:
                pass
    finally:
        if search is not None:
            await search.close()
