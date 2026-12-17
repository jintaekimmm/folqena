"""
Python과 Go 서버가 같은 OpenSearch 검색 요청을 보내는지 고정 파일로 확인한다.

고정 파일은 tests/fixtures/search_bodies.json이다.
Go 쪽 검사는 server/internal/search/query_test.go다.
요청을 바꾸면 파일과 두 구현을 함께 바꾼다.
"""

import json
from pathlib import Path
from uuid import UUID

from api.services.search import build_search_body

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "search_bodies.json"


def test_search_bodies_match_the_shared_fixture() -> None:
    """
    검색 방식·동의어·질문 벡터 유무별 요청 본문이 고정 파일과 같은지 확인한다.

    :return: 없음.
    """

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    project_id = UUID(fixture["project_id"])

    assert len(fixture["cases"]) == 12
    for case in fixture["cases"]:
        body = build_search_body(
            case["query"], case["mode"], project_id, case["extra_terms"], case["query_vector"]
        )
        assert body == case["body"]
