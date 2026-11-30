"""
프로젝트 동의어 사전을 읽고, 질의에 들어 있는 단어의 같은 묶음 단어를 찾는다.

질의에 묶음의 한 단어라도 글자 그대로(영문은 대소문자 무시) 들어 있으면 나머지 단어를 덧붙일 말로
돌려준다. 한국어 조사가 붙어도("월급은") 포함으로 찾는다. 덧붙일 말은 최대 20개다.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.models import ProjectSetting

MAX_GROUPS = 500
MAX_TERMS_PER_GROUP = 20
MAX_TERM_CHARACTERS = 50
MAX_EXTRA_TERMS = 20


def matching_synonyms(query: str, groups: list[list[str]]) -> list[str]:
    """
    질의에 들어 있는 단어의 같은 묶음 단어를 묶음·단어 순서대로 중복 없이 모은다.

    :param query: 사용자 질의.
    :param groups: 동의어 묶음 목록.
    :return: 질의에 없는 같은 묶음 단어(최대 20개).
    """

    text = query.casefold()
    found: list[str] = []

    for group in groups:
        if not any(term.casefold() in text for term in group):
            continue

        for term in group:
            if term.casefold() not in text and term not in found:
                found.append(term)

    return found[:MAX_EXTRA_TERMS]


async def project_synonyms(session: AsyncSession, project_id: UUID) -> list[list[str]]:
    """
    프로젝트 동의어 사전을 읽는다. 설정이 없으면 빈 목록이다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :return: 동의어 묶음 목록.
    """

    groups = await session.scalar(
        select(ProjectSetting.synonyms).where(ProjectSetting.project_id == project_id)
    )
    return [list(group) for group in groups or []]


async def synonym_terms(session: AsyncSession, project_id: UUID, query: str) -> list[str]:
    """
    질의에 맞는 프로젝트 동의어를 찾는다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param query: 사용자 질의.
    :return: 키워드 검색에 덧붙일 말.
    """

    return matching_synonyms(query, await project_synonyms(session, project_id))
