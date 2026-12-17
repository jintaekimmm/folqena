"""
검색 임베딩 모델(KURE-v1)을 OpenSearch ML Commons에 등록·배포하고 현재 세대의 색인·검색 pipeline을
연결하는 명시적 배포 명령이다.

API 시작 시 자동 실행하지 않는다. 모델 등록·배포·pipeline 생성은 클러스터 관리 권한이 필요하므로
보안 초기화와 같은 관리자 인증서로 접속한다. `docker/prepare-search-models`가 만든 manifest.json과
등록 zip을 읽기 전용으로 받아 다음을 순서대로 한다.

1. ML Commons 클러스터 설정을 넣는다(데이터 노드 실행, 파일 chunk 등록 허용, 힙 차단기 한도).
2. 같은 zip SHA256으로 등록한 모델이 없으면 메타데이터를 등록하고 zip을 8MiB chunk로 올린다.
   chunk는 UPLOAD_PARALLEL_REQUESTS개씩 동시에 올린다.
3. 모델을 배포하고, 기준 문장(512토큰을 넘는 문장 포함)의 임베딩이
   manifest 기준값과 같은지 확인한다.
4. 현재 세대의 임베딩 ingest pipeline을 만들고 현재 세대 chunk 인덱스의 기본 pipeline으로 연결한다.
5. 현재 세대의 검색 pipeline(neural 질의 기본 모델 지정, 키워드·벡터 점수 정규화 가중 결합)을 만들고
   같은 인덱스의 기본 검색 pipeline으로 연결한다. 앱은 모델 ID를 몰라도 neural 검색을 할 수 있다.

pipeline 이름은 세대마다 다르므로 alias가 가리키는 이전 세대의 pipeline·모델은 바꾸지 않는다.
이전 세대 모델의 배포 해제는 세대 전환 명령(provision.search_generation switch)이 한다.

같은 zip으로 다시 실행하면 등록을 건너뛰고 배포·확인·연결만 다시 한다.
모델·인덱스를 삭제하지 않는다.
실패하면 오류 코드(접속·파일 오류는 예외 종류 이름 포함)만 출력하고 종료 코드 1로 끝난다.
"""

import json
import math
import ssl
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from domain.search.chunk_index import (
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL,
    EMBEDDING_REVISION,
    chunk_index_name,
    embedding_pipeline_name,
    search_pipeline_name,
)
from provision.search_index import SearchIndexError, request_json

MODEL_NAME = "kure-v1"
# hybrid 결합: min-max 정규화 후 가중 산술 평균.
# 가중치 순서는 API hybrid 질의의 [키워드, 벡터]와 같다.
# 검색 평가(개발 질문으로 선택, 보류 질문으로 확인)에서 RRF·벡터 단독보다 좋았다.
HYBRID_WEIGHTS = (0.3, 0.7)
# ML Commons는 chunk가 10MB 미만이어야 받는다(정확히 10MiB는 거부).
UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
TASK_POLL_SECONDS = 2
TASK_TIMEOUT_SECONDS = 1800
REQUEST_TIMEOUT_SECONDS = 300
# 같은 ONNX를 같은 토크나이저로 계산했으므로 실제로는 1.0이다. 부동소수 오차만 허용한다.
MIN_REFERENCE_SIMILARITY = 0.9999
INGEST_BATCH_SIZE = 16
# 업로드 중 힙이 차면 ML Commons 메모리 차단기가 429를 돌려준다.
# GC가 힙을 비울 시간을 두고 같은 조각을 다시 보낸다(대기 = 시도 번호 × UPLOAD_RETRY_SECONDS).
# 다른 오류는 바로 실패한다.
UPLOAD_MAX_ATTEMPTS = 10
# 배포 중 OpenSearch가 조각을 모아 해시를 다시 확인하는 단계가 디스크·메모리 부하에서
# 한 번 어긋날 수 있다(같은 조각으로 다시 배포하면 성공함을 확인).
# 배포가 실패해도 다른 배포(OpenSearch 자동 재배포)가 진행 중이면 다시 요청하지 않고
# 그 결과를 기다린다(wait_model_deployed). 자동 재배포 중에는 모델 상태가 DEPLOYING으로 보이지 않고
# 새 요청만 "Duplicate deploy model task"로 실패할 때가 있어, 대기를 늘려 가며
# (대기 = 시도 번호 × DEPLOY_RETRY_SECONDS, 합계 약 4분) 최대 6번 시도한다.
DEPLOY_MAX_ATTEMPTS = 6
DEPLOY_RETRY_SECONDS = 15
UPLOAD_RETRY_SECONDS = 2
# chunk 동시 업로드 수. OpenSearch 쪽 chunk 저장이 병목이라 늘려도 효과가 작다.
# 운영 기본 자원(힙 2g·메모리 6g·CPU 4)에서 2.2GB zip이 순차 327초, 4개 306초, 8개 239초였고
# 429는 없었다. 올리는 순서는 배포 때 해시 확인에 영향이 없다(조각 번호로 다시 모은다).
UPLOAD_PARALLEL_REQUESTS = 8
CLUSTER_SETTINGS = {
    # 단일 노드라 전용 ML 노드가 없다.
    "plugins.ml_commons.only_run_on_ml_node": False,
    # URL 대신 REST chunk 업로드로 등록한다. URL 등록은 허용하지 않는다.
    "plugins.ml_commons.allow_registering_model_via_local_file": True,
    "plugins.ml_commons.allow_registering_model_via_url": False,
    # 기본 85%에서는 bulk 색인 중 GC 전 힙 사용률 때문에 임베딩 요청이 429로 계속 거부됐다.
    "plugins.ml_commons.jvm_heap_memory_threshold": 95,
}
MODEL_CONFIG = {
    "model_type": "xlm-roberta",
    "embedding_dimension": EMBEDDING_DIMENSION,
    "framework_type": "huggingface_transformers",
    "pooling_mode": "cls",
    "normalize_result": True,
}


class SearchModelSettings(BaseSettings):
    """
    모델 등록 명령이 프로세스 환경변수에서 읽는 접속 설정과 준비 파일 위치다.

    관리자 인증서 디렉터리에는 ca.pem, admin.pem, admin-key.pem이 있어야 한다.
    """

    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)
    opensearch_host: str = Field(min_length=1, max_length=253, pattern=r"^[a-zA-Z0-9.-]+$")
    opensearch_port: int = Field(default=9200, ge=1, le=65535)
    opensearch_admin_certs_dir: Path = Path("/run/search-admin")
    search_models_dir: Path = Path("/models")


def create_admin_client(settings: SearchModelSettings) -> httpx.Client:
    """
    CA 검증과 관리자 인증서를 적용한 HTTPS 클라이언트를 만든다. close는 호출자가 한다.

    :param settings: 접속 설정.
    :return: OpenSearch 주소를 기본 URL로 쓰는 HTTP 클라이언트.
    """

    certs = settings.opensearch_admin_certs_dir
    context = ssl.create_default_context(cafile=certs / "ca.pem")
    context.load_cert_chain(certs / "admin.pem", certs / "admin-key.pem")

    return httpx.Client(
        base_url=f"https://{settings.opensearch_host}:{settings.opensearch_port}",
        verify=context,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


def wait_task(client: httpx.Client, task_id: str) -> dict[str, Any]:
    """
    ML Commons 작업이 끝날 때까지 기다린다.

    :param client: OpenSearch HTTP 클라이언트.
    :param task_id: 작업 ID.
    :return: 완료된 작업 정보.
    :raises SearchIndexError: 작업 실패(SEARCH_MODEL_TASK_FAILED) 또는 시간 초과
        (SEARCH_MODEL_TASK_TIMEOUT).
    """

    deadline = time.monotonic() + TASK_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        _, task = request_json(client, "GET", f"/_plugins/_ml/tasks/{task_id}")
        if task.get("state") == "COMPLETED":
            return task

        if task.get("state") in {"FAILED", "COMPLETED_WITH_ERROR"}:
            raise SearchIndexError("SEARCH_MODEL_TASK_FAILED")

        time.sleep(TASK_POLL_SECONDS)

    raise SearchIndexError("SEARCH_MODEL_TASK_TIMEOUT")


def wait_model_deployed(client: httpx.Client, model_id: str) -> bool:
    """
    모델이 이미 배포 중(DEPLOYING)이면 끝날 때까지 기다린다.

    OpenSearch는 다시 시작하면 배포돼 있던 모델을 스스로 다시 배포한다. 그동안 들어온 배포 요청은
    "Duplicate deploy model task"로 실패하므로, 배포 실패 뒤에는 모델의 실제 상태를 확인한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param model_id: 확인할 모델 ID.
    :return: 모델 상태가 DEPLOYED가 되면 True, 배포 중이 아닌 다른 상태면 False.
    :raises SearchIndexError: TASK_TIMEOUT_SECONDS 안에 배포가 끝나지 않은 경우
        (SEARCH_MODEL_TASK_TIMEOUT).
    """

    deadline = time.monotonic() + TASK_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        _, model = request_json(client, "GET", f"/_plugins/_ml/models/{model_id}")
        state = model.get("model_state")
        if state == "DEPLOYED":
            return True

        if state != "DEPLOYING":
            return False

        time.sleep(TASK_POLL_SECONDS)

    raise SearchIndexError("SEARCH_MODEL_TASK_TIMEOUT")


def deploy_model(client: httpx.Client, model_id: str) -> None:
    """
    올린 모델을 배포하고 끝날 때까지 기다린다.

    배포 작업이 실패하면 모델 상태를 확인한다. 다른 배포(다시 시작한 OpenSearch의 자동 재배포)가
    진행 중이면 그 결과를 기다리고, 배포됐으면 끝낸다. 그렇지 않으면
    시도 번호 × DEPLOY_RETRY_SECONDS 뒤 다시 배포한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param model_id: 등록을 마친 모델 ID.
    :return: 없음.
    :raises SearchIndexError: DEPLOY_MAX_ATTEMPTS번 모두 실패(SEARCH_MODEL_TASK_FAILED)했거나
        시간 초과(SEARCH_MODEL_TASK_TIMEOUT)인 경우.
    """

    for attempt in range(1, DEPLOY_MAX_ATTEMPTS + 1):
        _, deploy = request_json(client, "POST", f"/_plugins/_ml/models/{model_id}/_deploy")
        try:
            wait_task(client, deploy["task_id"])
            return
        except SearchIndexError as error:
            if str(error) != "SEARCH_MODEL_TASK_FAILED":
                raise

        if wait_model_deployed(client, model_id):
            return

        if attempt == DEPLOY_MAX_ATTEMPTS:
            raise SearchIndexError("SEARCH_MODEL_TASK_FAILED")

        print(f"SEARCH_MODEL_DEPLOY_RETRY {attempt}", file=sys.stderr)
        time.sleep(attempt * DEPLOY_RETRY_SECONDS)


def find_model(client: httpx.Client, zip_sha256: str) -> tuple[str, str] | None:
    """
    같은 zip SHA256으로 등록한 모델을 찾는다. chunk 문서는 제외한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param zip_sha256: 등록 zip의 SHA256.
    :return: model_id와 model_state. 없으면 None.
    """

    query = {
        "size": 1,
        "query": {
            "bool": {
                "filter": [{"term": {"model_content_hash_value": zip_sha256}}],
                "must_not": [{"exists": {"field": "chunk_number"}}],
            }
        },
    }
    status, result = request_json(client, "POST", "/_plugins/_ml/models/_search", query)
    hits = result.get("hits", {}).get("hits", []) if status != 404 else []

    if not hits:
        return None

    return str(hits[0]["_id"]), str(hits[0]["_source"].get("model_state", ""))


def register_meta(client: httpx.Client, manifest: dict[str, Any]) -> str:
    """
    모델 메타데이터(이름·형식·zip SHA256·크기·chunk 수·모델 설정)를 등록한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param manifest: 준비 manifest의 model 항목.
    :return: 등록한 model_id. 상태는 chunk를 모두 올릴 때까지 REGISTERING이다.
    """

    size = manifest["zip_size_bytes"]
    _, registered = request_json(
        client,
        "POST",
        "/_plugins/_ml/models/_register_meta",
        {
            "name": MODEL_NAME,
            "version": "1",
            "description": f"{EMBEDDING_MODEL}@{EMBEDDING_REVISION}",
            "function_name": "TEXT_EMBEDDING",
            "model_format": "ONNX",
            "model_content_hash_value": manifest["zip_sha256"],
            "model_content_size_in_bytes": size,
            "total_chunks": math.ceil(size / UPLOAD_CHUNK_BYTES),
            "model_config": MODEL_CONFIG,
        },
    )
    model_id: str = registered["model_id"]

    return model_id


def upload_chunk(client: httpx.Client, model_id: str, number: int, content: bytes) -> None:
    """
    조각 하나를 올린다. 429(메모리 차단기)면 기다렸다가 UPLOAD_MAX_ATTEMPTS번까지 다시 보낸다.

    :param client: OpenSearch HTTP 클라이언트.
    :param model_id: 메타데이터를 등록한 모델 ID.
    :param number: 0부터 센 조각 번호.
    :param content: 조각 바이트.
    :return: 없음.
    :raises SearchIndexError: 429가 아닌 오류이거나 429가 상한만큼 이어진 경우
        (SEARCH_MODEL_UPLOAD_FAILED_<상태>).
    """

    for attempt in range(1, UPLOAD_MAX_ATTEMPTS + 1):
        # OpenSearch REST는 JSON 계열 Content-Type만 받는다. 본문은 zip 바이트 그대로 저장된다.
        response = client.post(
            f"/_plugins/_ml/models/{model_id}/upload_chunk/{number}",
            content=content,
            headers={"Content-Type": "application/json"},
        )
        if response.status_code < 300:
            return

        if response.status_code != 429 or attempt == UPLOAD_MAX_ATTEMPTS:
            raise SearchIndexError(f"SEARCH_MODEL_UPLOAD_FAILED_{response.status_code}")

        time.sleep(attempt * UPLOAD_RETRY_SECONDS)


def read_chunk(archive: Path, number: int) -> bytes:
    """
    zip에서 번호에 해당하는 조각을 읽는다.

    :param archive: 등록 zip.
    :param number: 0부터 센 조각 번호.
    :return: 조각 바이트(마지막 조각은 UPLOAD_CHUNK_BYTES보다 짧다).
    """

    with archive.open("rb") as stream:
        stream.seek(number * UPLOAD_CHUNK_BYTES)
        return stream.read(UPLOAD_CHUNK_BYTES)


def upload_archive_chunk(client: httpx.Client, model_id: str, archive: Path, number: int) -> None:
    """
    zip의 조각 하나를 읽어 올린다. 작업 스레드에서 호출한다.

    :param client: 스레드끼리 함께 쓰는 OpenSearch HTTP 클라이언트.
    :param model_id: 메타데이터를 등록한 모델 ID.
    :param archive: 등록 zip.
    :param number: 0부터 센 조각 번호.
    :return: 없음.
    :raises SearchIndexError: 업로드가 실패한 경우(SEARCH_MODEL_UPLOAD_FAILED_<상태>).
    """

    upload_chunk(client, model_id, number, read_chunk(archive, number))


def upload_chunks(client: httpx.Client, model_id: str, archive: Path, size: int) -> None:
    """
    zip의 모든 조각을 UPLOAD_PARALLEL_REQUESTS개씩 동시에 올린다. 같은 번호를 다시 올리면 덮어쓴다.

    한 조각이라도 실패하면 아직 시작하지 않은 조각은 취소하고, 진행 중인 조각이 끝나기를 기다린 뒤
    첫 실패를 그대로 던진다. 모델은 REGISTERING으로 남아 다음 실행에서 처음부터 다시 올린다.
    조각마다 파일을 따로 열어 읽으므로 동시에 메모리에 올라가는 조각은 동시 업로드 수만큼이다.

    :param client: OpenSearch HTTP 클라이언트(httpx.Client는 스레드끼리 함께 쓸 수 있다).
    :param model_id: 메타데이터를 등록한 모델 ID.
    :param archive: 등록 zip.
    :param size: manifest에 기록한 zip 크기.
    :return: 없음.
    :raises SearchIndexError: zip 크기가 manifest와 다른 경우(SEARCH_MODEL_ZIP_CHANGED),
        업로드가 실패한 경우(SEARCH_MODEL_UPLOAD_FAILED_<상태>).
    """

    if archive.stat().st_size != size:
        raise SearchIndexError("SEARCH_MODEL_ZIP_CHANGED")

    chunk_count = math.ceil(size / UPLOAD_CHUNK_BYTES)
    pool = ThreadPoolExecutor(max_workers=UPLOAD_PARALLEL_REQUESTS)
    futures: list[Future[None]] = [
        pool.submit(upload_archive_chunk, client, model_id, archive, number)
        for number in range(chunk_count)
    ]

    try:
        for future in futures:
            future.result()
    finally:
        # 실패하면 남은 조각을 취소하고, 성공하면 이미 모두 끝났으므로 바로 정리된다.
        pool.shutdown(wait=True, cancel_futures=True)


def verify_embeddings(client: httpx.Client, model_id: str, manifest: dict[str, Any]) -> float:
    """
    기준 문장 임베딩을 manifest 기준값과 비교하고 가장 낮은 코사인 유사도를 반환한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param model_id: 배포한 모델 ID.
    :param manifest: 준비 manifest의 model 항목.
    :return: 기준 문장 중 가장 낮은 코사인 유사도.
    :raises SearchIndexError: 기준값과 다른 경우(SEARCH_MODEL_EMBEDDING_MISMATCH).
    """

    texts = list(manifest["reference_texts"])
    _, result = request_json(
        client,
        "POST",
        f"/_plugins/_ml/_predict/text_embedding/{model_id}",
        {"text_docs": texts, "target_response": ["sentence_embedding"]},
    )
    lowest = 1.0

    for item, reference in zip(
        result["inference_results"], manifest["reference_embeddings"], strict=True
    ):
        vector = item["output"][0]["data"]
        lowest = min(lowest, sum(a * b for a, b in zip(vector, reference, strict=True)))

    if lowest < MIN_REFERENCE_SIMILARITY:
        raise SearchIndexError("SEARCH_MODEL_EMBEDDING_MISMATCH")

    return lowest


def connect_pipeline(client: httpx.Client, model_id: str) -> None:
    """
    임베딩 ingest pipeline을 만들거나 갱신하고 현재 세대 인덱스의 기본 pipeline으로 지정한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param model_id: 배포한 모델 ID.
    :return: 없음.
    """

    request_json(
        client,
        "PUT",
        f"/_ingest/pipeline/{embedding_pipeline_name()}",
        {
            "description": f"{EMBEDDING_MODEL}@{EMBEDDING_REVISION} text -> embedding",
            "processors": [
                {
                    "text_embedding": {
                        "model_id": model_id,
                        "field_map": {"text": "embedding"},
                        "batch_size": INGEST_BATCH_SIZE,
                    }
                }
            ],
        },
    )
    request_json(
        client,
        "PUT",
        f"/{chunk_index_name()}/_settings",
        {"index": {"default_pipeline": embedding_pipeline_name()}},
    )


def connect_search_pipeline(client: httpx.Client, model_id: str) -> None:
    """
    검색 pipeline을 만들거나 갱신하고 현재 세대 인덱스의 기본 검색 pipeline으로 지정한다.

    :param client: OpenSearch HTTP 클라이언트.
    :param model_id: neural 질의에 기본으로 쓸 모델 ID.
    :return: 없음.
    """

    request_json(
        client,
        "PUT",
        f"/_search/pipeline/{search_pipeline_name()}",
        {
            "description": "neural 기본 모델 지정과 hybrid 점수 min-max 정규화 가중 결합",
            "request_processors": [{"neural_query_enricher": {"default_model_id": model_id}}],
            "phase_results_processors": [
                {
                    "normalization-processor": {
                        "normalization": {"technique": "min_max"},
                        "combination": {
                            "technique": "arithmetic_mean",
                            "parameters": {"weights": list(HYBRID_WEIGHTS)},
                        },
                    }
                }
            ],
        },
    )
    request_json(
        client,
        "PUT",
        f"/{chunk_index_name()}/_settings",
        {"index": {"search": {"default_pipeline": search_pipeline_name()}}},
    )


def main() -> None:
    """
    클러스터 설정·모델 등록·배포·확인·색인/검색 pipeline 연결을 하고 결과를 출력한다.

    :return: 없음.
    :raises SystemExit: 실패하면 오류 코드를 출력하고 종료 코드 1로 끝난다.
    """

    try:
        settings = SearchModelSettings()
        manifest = json.loads((settings.search_models_dir / "manifest.json").read_text())["model"]
        if manifest["revision"] != EMBEDDING_REVISION:
            raise SearchIndexError("SEARCH_MODEL_REVISION_MISMATCH")

        archive = settings.search_models_dir / MODEL_NAME / manifest["zip"]

        with create_admin_client(settings) as client:
            request_json(client, "PUT", "/_cluster/settings", {"persistent": CLUSTER_SETTINGS})
            found = find_model(client, manifest["zip_sha256"])
            registered = "preserved"
            if found is None:
                model_id = register_meta(client, manifest)
                state = "REGISTERING"
            else:
                model_id, state = found

            # 업로드가 중간에 끊긴 모델은 chunk를 처음부터 다시 올린다.
            if state == "REGISTERING":
                upload_chunks(client, model_id, archive, manifest["zip_size_bytes"])
                registered = "registered"

            deploy_model(client, model_id)
            similarity = verify_embeddings(client, model_id, manifest)
            connect_pipeline(client, model_id)
            connect_search_pipeline(client, model_id)
    except SearchIndexError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (httpx.HTTPError, ssl.SSLError, OSError, ValueError, KeyError) as error:
        # 원인을 찾을 수 있게 예외 종류 이름만 덧붙인다(메시지·경로·응답 본문은 출력하지 않는다).
        print(f"SEARCH_MODEL_SETUP_FAILED {type(error).__name__}", file=sys.stderr)
        sys.exit(1)

    print(
        f"model {model_id} {registered}; deployed; reference similarity {similarity:.6f}; "
        f"pipelines {embedding_pipeline_name()}, {search_pipeline_name()} -> {chunk_index_name()}"
    )


if __name__ == "__main__":
    main()
