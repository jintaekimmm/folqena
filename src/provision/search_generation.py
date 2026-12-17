"""
검색 chunk 인덱스의 세대를 바꾸는(새 임베딩 모델로 전체 재색인 후 alias 전환) 명시적 배포 명령이다.

API 시작 시 자동 실행하지 않는다.
대상 세대는 `domain.search.chunk_index.CHUNK_INDEX_GENERATION`이다.
OpenSearch는 모델 등록과 같은 관리자 인증서로, PostgreSQL은 앱 설정으로 접속한다.

하위 명령:

- `status`: 세대별 색인 작업 상태 수와 alias가 가리키는 인덱스를 출력한다. 아무것도 바꾸지 않는다.
- `enqueue`: 대상 세대의 임베딩 pipeline이 인덱스에 연결돼 있는지 확인한 뒤, 파싱 결과가 있는 모든
  문서의 대상 세대 색인 작업을 만든다. 이미 있는 작업은 실패했거나 결과 위치가 바뀐 경우에만 다시
  대기시킨다. 같은 명령을 다시 실행해도 중복 작업이 생기지 않는다.
- `switch`: 파싱 결과가 있는 모든 문서의 대상 세대 작업이 현재 결과로 성공했고, 작업의 chunk 수 합이
  대상 인덱스 문서 수와 같을 때만 alias를 대상 인덱스로 한 번에 옮긴다. 이어서 이전 세대 색인 작업
  행을 지우고(이전 인덱스는 더 갱신하지 않는다), 이전 세대 pipeline이 쓰던 모델이 새 모델과 다르면
  배포를 해제한다. 이전 인덱스·모델 등록·pipeline은 지우지 않는다.

실패하면 오류 코드만 출력하고 종료 코드 1로 끝난다.
문서 내용·인증서 경로·응답 본문은 출력하지 않는다.
"""

import argparse
import asyncio
import ssl
import sys
from typing import Any

import httpx
from sqlalchemy import delete, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import Document, SearchIndexJob
from domain.search.chunk_index import (
    CHUNK_INDEX_ALIAS,
    CHUNK_INDEX_GENERATION,
    chunk_index_name,
    embedding_pipeline_name,
)
from provision.search_index import SearchIndexError, request_json
from provision.search_model import SearchModelSettings, create_admin_client

# 0004 migration이 첫 세대 작업을 만든 조건과 같다. 파싱 결과가 있는 문서만 색인 대상이다.
INDEXABLE_DOCUMENT_STATUSES = ("succeeded", "needs_review")


def indexable_documents() -> Any:
    """
    파싱 결과가 있는(색인 대상) 문서의 ID와 결과 위치를 고르는 질의를 만든다.

    삭제한 문서도 포함한다.
    worker가 삭제 상태(검색 데이터 삭제 또는 삭제 표시)를 새 세대에 반영한다.

    :return: (id, result_key)를 고르는 SQLAlchemy select.
    """

    return select(Document.id, Document.result_key).where(
        Document.status.in_(INDEXABLE_DOCUMENT_STATUSES),
        Document.result_key.is_not(None),
    )


def pipeline_model_id(client: httpx.Client, pipeline: str) -> str | None:
    """
    임베딩 ingest pipeline이 쓰는 모델 ID를 읽는다.

    :param client: 관리자 OpenSearch 클라이언트.
    :param pipeline: pipeline 이름.
    :return: text_embedding 처리 단계의 model_id. pipeline이 없으면 None.
    """

    status, result = request_json(client, "GET", f"/_ingest/pipeline/{pipeline}")
    if status == 404 or pipeline not in result:
        return None

    for processor in result[pipeline].get("processors", []):
        if "text_embedding" in processor:
            model_id: str = processor["text_embedding"]["model_id"]
            return model_id

    return None


def index_default_pipeline(client: httpx.Client, index: str) -> str | None:
    """
    인덱스의 기본 ingest pipeline 이름을 읽는다.

    :param client: 관리자 OpenSearch 클라이언트.
    :param index: 세대 인덱스 이름.
    :return: index.default_pipeline 값. 인덱스나 설정이 없으면 None.
    """

    status, result = request_json(client, "GET", f"/{index}/_settings")
    if status == 404 or index not in result:
        return None

    pipeline: str | None = result[index]["settings"]["index"].get("default_pipeline")

    return pipeline


def alias_indexes(client: httpx.Client, alias: str) -> set[str]:
    """
    alias가 가리키는 세대 인덱스들을 `<alias>-*` 패턴 안에서 읽는다.

    :param client: OpenSearch 클라이언트.
    :param alias: alias 이름(운영은 CHUNK_INDEX_ALIAS).
    :return: 인덱스 이름 집합. alias가 없으면 빈 집합.
    """

    status, result = request_json(client, "GET", f"/{alias}-*/_alias/{alias}")
    if status == 404:
        return set()

    return set(result)


def require_target_pipeline(client: httpx.Client) -> str:
    """
    대상 세대 인덱스에 대상 세대 임베딩 pipeline이 연결됐고 그 pipeline에 모델이 있는지 확인한다.

    :param client: 관리자 OpenSearch 클라이언트.
    :return: 대상 세대 pipeline이 쓰는 모델 ID.
    :raises SearchIndexError: 인덱스·pipeline이 준비되지 않은 경우
        (SEARCH_GENERATION_PIPELINE_MISSING).
    """

    pipeline = embedding_pipeline_name()
    model_id = pipeline_model_id(client, pipeline)

    if model_id is None or index_default_pipeline(client, chunk_index_name()) != pipeline:
        raise SearchIndexError("SEARCH_GENERATION_PIPELINE_MISSING")

    return model_id


async def job_counts(engine: AsyncEngine) -> dict[tuple[int, str], int]:
    """
    세대·상태별 색인 작업 수를 센다.

    :param engine: 비동기 DB 엔진.
    :return: (세대, 상태)별 작업 수.
    """

    query = select(SearchIndexJob.generation, SearchIndexJob.status, func.count()).group_by(
        SearchIndexJob.generation, SearchIndexJob.status
    )
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).all()

    return {(generation, status): count for generation, status, count in rows}


async def enqueue_jobs(engine: AsyncEngine) -> int:
    """
    색인 대상 문서마다 대상 세대 작업을 만들거나, 실패·결과 변경 작업만 다시 대기시킨다.

    :param engine: 비동기 DB 엔진.
    :return: 새로 만들거나 다시 대기시킨 작업 수.
    """

    documents = indexable_documents().subquery()
    queued = {
        "status": "queued",
        "attempts": 0,
        "claim_token": None,
        "lease_until": None,
        "next_attempt_at": func.clock_timestamp(),
        "chunk_count": None,
        "error_code": None,
        "updated_at": func.clock_timestamp(),
    }
    statement = insert(SearchIndexJob).from_select(
        ["document_id", "generation", "result_key", "status"],
        select(
            documents.c.id,
            literal(CHUNK_INDEX_GENERATION),
            documents.c.result_key,
            literal("queued"),
        ),
    )
    statement = statement.on_conflict_do_update(
        index_elements=[SearchIndexJob.document_id, SearchIndexJob.generation],
        set_={**queued, "result_key": statement.excluded.result_key},
        where=(SearchIndexJob.status == "failed")
        | (SearchIndexJob.result_key != statement.excluded.result_key),
    )

    async with engine.begin() as connection:
        result = await connection.execute(statement)

    return result.rowcount


async def readiness(engine: AsyncEngine) -> tuple[int, int]:
    """
    대상 세대 색인이 끝나지 않은 색인 대상 문서 수와, 성공한 대상 세대 작업의 chunk 수 합을 구한다.

    작업이 없거나, 성공하지 않았거나, 문서의 현재 결과 위치와 다른 결과로 색인한 문서를
    미완료로 센다.

    :param engine: 비동기 DB 엔진.
    :return: (미완료 문서 수, chunk 수 합).
    """

    documents = indexable_documents().subquery()
    jobs = select(SearchIndexJob).where(SearchIndexJob.generation == CHUNK_INDEX_GENERATION)
    target = jobs.subquery()
    unfinished = (
        select(func.count())
        .select_from(documents)
        .outerjoin(target, target.c.document_id == documents.c.id)
        .where(
            target.c.document_id.is_(None)
            | (target.c.status != "succeeded")
            | (target.c.result_key != documents.c.result_key)
        )
    )
    chunks = select(func.coalesce(func.sum(target.c.chunk_count), 0)).where(
        target.c.status == "succeeded"
    )

    async with engine.connect() as connection:
        unfinished_count: int = (await connection.execute(unfinished)).scalar_one()
        chunk_total: int = (await connection.execute(chunks)).scalar_one()

    return int(unfinished_count), int(chunk_total)


async def retire_old_jobs(engine: AsyncEngine) -> int:
    """
    대상 세대보다 이전 세대의 색인 작업 행을 지운다. 이전 인덱스는 더 갱신하지 않는다.

    :param engine: 비동기 DB 엔진.
    :return: 지운 작업 수.
    """

    statement = delete(SearchIndexJob).where(SearchIndexJob.generation < CHUNK_INDEX_GENERATION)
    async with engine.begin() as connection:
        result = await connection.execute(statement)

    return result.rowcount


def move_alias(client: httpx.Client, alias: str, previous: set[str], target: str) -> None:
    """
    alias를 이전 인덱스들에서 대상 인덱스로 한 요청(원자적 _aliases 동작 목록)에서 옮긴다.

    :param client: OpenSearch 클라이언트.
    :param alias: alias 이름(운영은 CHUNK_INDEX_ALIAS).
    :param previous: alias가 지금 가리키는 인덱스들.
    :param target: alias가 가리킬 인덱스.
    :return: 없음.
    """

    actions: list[dict[str, Any]] = [
        {"remove": {"index": index, "alias": alias}}
        for index in sorted(previous)
        if index != target
    ]
    actions.append({"add": {"index": target, "alias": alias}})
    request_json(client, "POST", "/_aliases", {"actions": actions})


def undeploy_previous_models(
    client: httpx.Client, previous: set[str], current_model: str
) -> list[str]:
    """
    이전 세대 인덱스의 기본 pipeline이 쓰던 모델 중 새 모델과 다른 것의 배포를 해제한다.

    모델 등록과 pipeline은 지우지 않는다.

    :param client: 관리자 OpenSearch 클라이언트.
    :param previous: 이전 세대 인덱스들.
    :param current_model: 대상 세대 모델 ID.
    :return: 배포를 해제한 모델 ID 목록.
    """

    undeployed: list[str] = []
    for index in sorted(previous):
        pipeline = index_default_pipeline(client, index)
        model_id = pipeline_model_id(client, pipeline) if pipeline else None
        if model_id is None or model_id == current_model or model_id in undeployed:
            continue

        request_json(client, "POST", f"/_plugins/_ml/models/{model_id}/_undeploy")
        undeployed.append(model_id)

    return undeployed


async def run_status(engine: AsyncEngine, client: httpx.Client) -> str:
    """
    세대별 작업 상태 수와 alias 대상을 요약한다.

    :param engine: 비동기 DB 엔진.
    :param client: 관리자 OpenSearch 클라이언트.
    :return: 출력할 요약 문장.
    """

    counts = await job_counts(engine)
    parts = [
        f"g{generation} {status} {count}" for (generation, status), count in sorted(counts.items())
    ]
    unfinished, chunks = await readiness(engine)
    target = f"target {chunk_index_name()} unfinished {unfinished} chunks {chunks}"
    aliased = sorted(alias_indexes(client, CHUNK_INDEX_ALIAS))

    return f"jobs: {', '.join(parts) or 'none'}; {target}; alias -> {aliased}"


async def run_enqueue(engine: AsyncEngine, client: httpx.Client) -> str:
    """
    대상 세대 pipeline을 확인하고 색인 작업을 대기시킨다.

    :param engine: 비동기 DB 엔진.
    :param client: 관리자 OpenSearch 클라이언트.
    :return: 출력할 요약 문장.
    """

    require_target_pipeline(client)
    changed = await enqueue_jobs(engine)

    return f"generation {CHUNK_INDEX_GENERATION}: queued {changed} jobs"


async def run_switch(engine: AsyncEngine, client: httpx.Client) -> str:
    """
    대상 세대 색인 완료를 확인하고 alias 전환·이전 작업 정리·이전 모델 배포 해제를 한다.

    :param engine: 비동기 DB 엔진.
    :param client: 관리자 OpenSearch 클라이언트.
    :return: 출력할 요약 문장.
    :raises SearchIndexError: 색인이 끝나지 않은 경우(SEARCH_GENERATION_NOT_READY), 인덱스 문서 수가
        작업 기록과 다른 경우(SEARCH_GENERATION_COUNT_MISMATCH), pipeline이 없는 경우.
    """

    current_model = require_target_pipeline(client)
    unfinished, chunks = await readiness(engine)

    if unfinished:
        raise SearchIndexError("SEARCH_GENERATION_NOT_READY")

    target = chunk_index_name()
    request_json(client, "POST", f"/{target}/_refresh")
    _, counted = request_json(client, "GET", f"/{target}/_count")

    if counted.get("count") != chunks:
        raise SearchIndexError("SEARCH_GENERATION_COUNT_MISMATCH")

    current = alias_indexes(client, CHUNK_INDEX_ALIAS)
    previous = current - {target}

    if previous or target not in current:
        move_alias(client, CHUNK_INDEX_ALIAS, previous, target)

    retired = await retire_old_jobs(engine)
    undeployed = undeploy_previous_models(client, previous, current_model)

    return (
        f"alias {CHUNK_INDEX_ALIAS} -> {target} ({chunks} chunks); "
        f"retired {retired} old jobs; undeployed models {undeployed or 'none'}"
    )


async def run(command: str) -> str:
    """
    하위 명령을 실행하고 DB 엔진·HTTP 클라이언트를 정리한다.

    :param command: status, enqueue, switch 중 하나.
    :return: 출력할 요약 문장.
    """

    engine = create_database_engine(load_settings())
    try:
        with create_admin_client(SearchModelSettings()) as client:
            if command == "enqueue":
                return await run_enqueue(engine, client)

            if command == "switch":
                return await run_switch(engine, client)

            return await run_status(engine, client)
    finally:
        await engine.dispose()


def main() -> None:
    """
    인자를 읽어 하위 명령을 실행하고 결과를 출력한다.

    :return: 없음.
    :raises SystemExit: 실패하면 오류 코드를 출력하고 종료 코드 1로 끝난다.
    """

    parser = argparse.ArgumentParser(prog="provision.search_generation")
    parser.add_argument("command", choices=("status", "enqueue", "switch"))
    arguments = parser.parse_args()

    try:
        summary = asyncio.run(run(arguments.command))
    except SearchIndexError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (httpx.HTTPError, ssl.SSLError, OSError, ValueError, KeyError, SQLAlchemyError):
        print("SEARCH_GENERATION_FAILED", file=sys.stderr)
        sys.exit(1)

    print(summary)


if __name__ == "__main__":
    main()
