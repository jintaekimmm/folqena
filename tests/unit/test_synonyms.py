"""
동의어 찾기·동의어 사전 정리·검색어 확장 출력 해석·키워드 검색 덧붙이기 규칙을 검사한다.

DB·검색·모델에 접속하지 않는다.
"""

from uuid import UUID

from api.routes.project_settings import clean_groups
from api.services.answering import parse_expansion
from api.services.search import build_search_body
from api.services.synonyms import matching_synonyms


def test_synonyms_match_inside_words_and_skip_terms_already_asked() -> None:
    """
    조사가 붙은 질의("월급은")에서도 묶음을 찾고, 질의에 이미 있는 단어는 빼는지 확인한다.

    :return: 없음.
    """

    groups = [["월급", "급여", "임금"], ["Salary", "봉급"], ["예산", "사업비"]]

    assert matching_synonyms("내가 받을 월급은?", groups) == ["급여", "임금"]
    assert matching_synonyms("salary 얼마?", groups) == ["봉급"]
    assert matching_synonyms("일정은?", groups) == []


def test_dictionary_is_cleaned() -> None:
    """
    공백 정리·묶음 안 중복 제거·단어 2개 미만 묶음 버리기를 확인한다.

    :return: 없음.
    """

    assert clean_groups([[" 월급 ", "급여", "월급"], ["혼자"], ["  ", "a"]]) == [["월급", "급여"]]


def test_expansion_output_is_parsed_conservatively() -> None:
    """
    모델의 쉼표·줄 목록에서 질문에 없는 2~30자 말만 최대 6개 읽는지 확인한다.

    :return: 없음.
    """

    content = (
        "<think>생각</think>급여, 임금\n- 보수, 월급, 가, "
        + "아" * 40
        + ", 봉급, 연봉, 총급여, 근로소득"
    )

    assert parse_expansion(content, "내가 받을 월급은?") == [
        "급여",
        "임금",
        "보수",
        "봉급",
        "연봉",
        "총급여",
    ]


def test_extra_terms_only_widen_keyword_search() -> None:
    """
    덧붙일 말은 키워드 검색에 "또는" 조건으로만 들어가고 의미 검색은 원래 질의를 쓰는지 확인한다.

    :return: 없음.
    """

    body = build_search_body("월급", "hybrid", UUID(int=1), ["급여"])
    keyword, vector = body["query"]["hybrid"]["queries"]

    assert keyword["bool"]["minimum_should_match"] == 1
    assert keyword["bool"]["should"][1]["match"]["text"]["query"] == "급여"
    assert vector["neural"]["embedding"]["query_text"] == "월급"
    plain = build_search_body("월급", "keyword", UUID(int=1))
    assert len(plain["query"]["bool"]["should"]) == 1
