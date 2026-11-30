"""
관리 화면의 시스템 설정(system_settings 한 행)을 구역별로 저장한다.

읽기는 domain.common.system_settings.load_system_settings가 한다. 저장 함수는 commit한다.
"""

from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from domain.models.system_setting import SYSTEM_SETTING_ID, SystemSetting


async def save_section(session: AsyncSession, columns: dict[str, object]) -> None:
    """
    한 구역의 열 값을 저장하고 updated_at을 지금으로 바꾼 뒤 commit한다.

    행이 없으면(첫 migration이 만든 기본 행을 누가 지운 경우) 나머지 열은 DB 기본값으로 행을 만든다.
    API·worker는 다음에 설정을 읽을 때부터 새 값을 쓴다.

    :param session: 요청별 DB 세션(같은 트랜잭션에 더한 감사 기록도 함께 commit된다).
    :param columns: 검증을 마친 열 이름 → 값(domain.common.system_settings의 *_COLUMNS 대응).
    :return: 없음.
    """

    values = {**columns, "updated_at": datetime.now(UTC)}
    statement = insert(SystemSetting).values(id=SYSTEM_SETTING_ID, **values)
    statement = statement.on_conflict_do_update(index_elements=[SystemSetting.id], set_=values)
    await session.execute(statement)
    await session.commit()
