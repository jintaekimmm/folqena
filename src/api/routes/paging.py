"""
목록 API가 함께 쓰는 쪽 나누기(offset·limit) 입력과 응답 모양, LIKE 검색어 처리를 정한다.

- offset은 0~1,000,000, limit은 1~100이다. 각 라우트가 기본 limit을 정한다.
- 응답은 `items`(이번 쪽 항목), `total`(거르기를 적용한 전체 수), `offset`, `limit`이다.
- 검색어는 LIKE 특수 문자(%, _, \\)를 글자 그대로 찾도록 바꾼 뒤 앞뒤에 %를 붙인다.
"""

from typing import Annotated

from fastapi import Query
from pydantic import BaseModel

MAX_OFFSET = 1_000_000
MAX_LIMIT = 100
LIKE_ESCAPE = "\\"

Offset = Annotated[int, Query(ge=0, le=MAX_OFFSET)]
SearchText = Annotated[str | None, Query(min_length=1, max_length=100)]


class Page[Item](BaseModel):
    """
    목록 한 쪽이다. total은 이번 쪽이 아니라 거르기를 적용한 전체 항목 수다.
    """

    items: list[Item]
    total: int
    offset: int
    limit: int


def like_pattern(text: str) -> str:
    """
    사용자 검색어를 "어디든 들어 있음" LIKE 패턴으로 바꾼다.

    `\\`·`%`·`_`는 앞에 LIKE_ESCAPE를 붙여 글자 그대로 찾게 한다. 호출자는 같은 escape 문자를
    `ilike(pattern, escape=LIKE_ESCAPE)`로 넘긴다.

    :param text: 앞뒤 공백을 지우기 전 검색어.
    :return: 앞뒤에 %를 붙인 LIKE 패턴.
    """

    escaped = text.strip()
    for character in (LIKE_ESCAPE, "%", "_"):
        escaped = escaped.replace(character, LIKE_ESCAPE + character)

    return f"%{escaped}%"
