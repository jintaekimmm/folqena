"""
실제 PostgreSQL에서 답변 모델 설정 저장(한 행 upsert)·변경 이력·현재 모델 선택을 검사한다.

Gateway·OpenSearch에 접속하지 않는다. 별도 문서 테스트 DB만 허용한다.
설정 테이블은 한 행이라 테스트가 끝나면 env 기본값(default)으로 되돌린다. 이력 행은 남는다.
"""

import os

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.services.answer_model import (
    CUSTOM_MODEL_NAME,
    CustomModelConfig,
    active_answer_mode,
    active_model_name,
    save_answer_mode,
    save_setting,
)
from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import AnswerModelChange

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


@pytest.mark.asyncio
async def test_setting_upsert_history_and_active_model() -> None:
    """
    사용자 지정 설정을 저장하면 custom-chat을, 기본값으로 되돌리면 env 기본 모델을 쓰고,
    바꿀 때마다 이력이 한 건씩 늘며 접속 키 값 없이 유무만 남는지 확인한다.

    :return: 없음.
    :raises RuntimeError: 고정된 문서 테스트 대상이 아닌 경우.
    """

    settings = load_settings()
    if settings.db_name != "folqena_documents_test" or settings.db_host != "postgres-test":
        raise RuntimeError("ANSWER_MODEL_TEST_TARGET_REFUSED")

    api_settings = Settings.model_construct(gateway_model="local-chat", answer_mode="rag")
    engine = create_database_engine(settings)
    remote = CustomModelConfig(
        kind="openai_compatible",
        scope="internal",
        model="synthetic-model",
        base_url="http://llm.internal:8000/v1",
        api_key=SecretStr("sk-synthetic"),
    )

    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            before = await session.scalar(select(func.count()).select_from(AnswerModelChange))

            saved = await save_setting(session, remote, has_api_key=True)
            assert (saved.source, saved.endpoint, saved.has_api_key) == (
                "custom",
                "http://llm.internal:8000/v1",
                True,
            )
            assert await active_model_name(session, api_settings) == CUSTOM_MODEL_NAME

            restored = await save_setting(session, None, has_api_key=False)
            assert (restored.source, restored.endpoint, restored.model) == ("default", None, None)
            assert await active_model_name(session, api_settings) == "local-chat"

            after = await session.scalar(select(func.count()).select_from(AnswerModelChange))
            assert after == (before or 0) + 2
            latest = await session.scalars(
                select(AnswerModelChange).order_by(AnswerModelChange.changed_at.desc()).limit(2)
            )
            assert [change.source for change in latest] == ["default", "custom"]

            # 답변 방식은 모델 선택과 따로 저장되고, 비우면 env 기본으로 돌아간다.
            await save_answer_mode(session, "agentic")
            assert await active_answer_mode(session, api_settings) == "agentic"
            assert await active_model_name(session, api_settings) == "local-chat"
            await save_answer_mode(session, None)
            assert await active_answer_mode(session, api_settings) == "rag"
    finally:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await save_setting(session, None, has_api_key=False)
            await save_answer_mode(session, None)

        await engine.dispose()
