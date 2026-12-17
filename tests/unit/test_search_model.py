"""
임베딩 모델 등록 명령의 고정 설정이 인덱스 정의·ML Commons 제약과 맞는지 검사한다.

OpenSearch에 접속하지 않는다. 실제 등록·배포는 LOCAL 배포 단계에서 확인한다.
"""

from domain.search.chunk_index import EMBEDDING_DIMENSION
from provision.search_model import (
    CLUSTER_SETTINGS,
    HYBRID_WEIGHTS,
    MODEL_CONFIG,
    UPLOAD_CHUNK_BYTES,
)


def test_model_settings_match_index_and_upload_limits() -> None:
    """
    모델 차원이 인덱스 벡터 차원과 같고, URL 등록을 막고, 업로드 chunk가 10MB 미만이며,
    hybrid 결합 가중치가 키워드·벡터 두 개이고 합이 1인지 확인한다.

    :return: 없음.
    """

    assert MODEL_CONFIG["embedding_dimension"] == EMBEDDING_DIMENSION
    assert MODEL_CONFIG["pooling_mode"] == "cls"
    assert CLUSTER_SETTINGS["plugins.ml_commons.allow_registering_model_via_url"] is False
    assert UPLOAD_CHUNK_BYTES < 10 * 1000 * 1000
    assert len(HYBRID_WEIGHTS) == 2 and abs(sum(HYBRID_WEIGHTS) - 1) < 1e-9
