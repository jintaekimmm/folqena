"""
실제 API·PostgreSQL로 프로젝트 답변 모델·방식 선택과 카탈로그 삭제 시 시스템 기본 복귀를 검사한다.

Gateway에 접속하지 않는다. 카탈로그 행은 DB에 직접 만든다(Gateway 등록은 LOCAL에서 확인한다).
"""

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from domain.common.config import load_settings
from domain.common.database import create_database_engine
from domain.models import CatalogModel
from tests.fixtures.accounts import admin_client, check_target, create_member, create_project, login

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


@pytest.mark.asyncio
async def test_project_choice_falls_back_to_system_default() -> None:
    """
    admin만 바꿀 수 있고, 고른 카탈로그 모델·방식이 적용되며, 카탈로그 항목이 지워지면 시스템
    기본으로 돌아가는지 확인한다.

    :return: 없음.
    """

    check_target()
    engine = create_database_engine(load_settings())
    model_id = uuid4()

    async with AsyncSession(engine) as session:
        session.add(
            CatalogModel(
                id=model_id,
                display_name="합성 모델",
                gateway_name="catalog-" + model_id.hex[:12],
                kind="openai_compatible",
                scope="internal",
                endpoint="http://llm.internal:8000/v1",
                model="synthetic",
                has_api_key=False,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()

    try:
        async with admin_client() as admin:
            project_id = await create_project(admin)
            viewer = await create_member(admin, project_id, "viewer")
            path = f"/api/projects/{project_id}/settings"

            initial = (await admin.get(path)).json()
            assert initial["model_id"] is None and initial["answer_mode"] is None
            assert initial["effective_model"] == initial["system_model"]
            assert any(option["id"] == str(model_id) for option in initial["options"])

            missing = await admin.put(path, json={"model_id": str(uuid4()), "answer_mode": None})
            assert missing.status_code == 404
            chosen = await admin.put(
                path, json={"model_id": str(model_id), "answer_mode": "agentic"}
            )
            assert chosen.status_code == 200
            assert chosen.json()["effective_model"] == "합성 모델"
            assert chosen.json()["effective_answer_mode"] == "agentic"

            async with login(*viewer) as reader:
                seen = (await reader.get(path)).json()
                assert seen["effective_answer_mode"] == "agentic" and not seen["can_edit"]
                refused = await reader.put(path, json={"model_id": None, "answer_mode": "rag"})
                assert refused.status_code == 403

            async with AsyncSession(engine) as session:
                await session.execute(delete(CatalogModel).where(CatalogModel.id == model_id))
                await session.commit()

            after = (await admin.get(path)).json()
            assert after["model_id"] is None
            assert after["effective_model"] == after["system_model"]
            assert after["effective_answer_mode"] == "agentic"
    finally:
        async with AsyncSession(engine) as session:
            await session.execute(delete(CatalogModel).where(CatalogModel.id == model_id))
            await session.commit()

        await engine.dispose()


@pytest.mark.asyncio
async def test_synonyms_are_saved_cleaned_and_loadable_by_members() -> None:
    """
    관리자가 저장한 동의어 사전이 정리되어 저장되고, 조회자는 읽기만(불러오기용) 할 수 있으며,
    검색어 확장 설정이 저장되는지 확인한다.

    :return: 없음.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin)
        viewer = await create_member(admin, project_id, "viewer")
        path = f"/api/projects/{project_id}/synonyms"

        saved = await admin.put(path, json={"groups": [[" 월급", "급여", "월급"], ["혼자"]]})
        assert saved.status_code == 200 and saved.json() == {"groups": [["월급", "급여"]]}
        too_long = await admin.put(path, json={"groups": [["가" * 51, "나"]]})
        assert too_long.status_code == 422

        settings_path = f"/api/projects/{project_id}/settings"
        changed = await admin.put(
            settings_path, json={"model_id": None, "answer_mode": None, "query_expansion": True}
        )
        assert changed.status_code == 200 and changed.json()["query_expansion"] is True

        async with login(*viewer) as reader:
            assert (await reader.get(path)).json() == {"groups": [["월급", "급여"]]}
            assert (await reader.put(path, json={"groups": []})).status_code == 403
