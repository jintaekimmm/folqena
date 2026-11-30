"""
목록 API 공통 검색어 처리(LIKE 패턴)를 검사한다.
"""

from api.routes.paging import like_pattern


def test_like_pattern_escapes_wildcards_and_trims() -> None:
    """
    %·_·\\가 글자 그대로 찾도록 escape되고 앞뒤 공백이 지워지는지 확인한다.

    :return: 없음.
    """

    assert like_pattern("  계약서 ") == "%계약서%"
    assert like_pattern("100%") == "%100\\%%"
    assert like_pattern("a_b") == "%a\\_b%"
    assert like_pattern("c:\\x") == "%c:\\\\x%"
