"""
답변 모델 카탈로그(시스템 관리자가 등록, 프로젝트가 고름)와
프로젝트별 답변 모델·답변 방식을 처리한다.

- 등록: 정책 확인 → Gateway에 `catalog-<ID 앞 12자>`로 등록 → 서비스 호출 키 허용 목록에 더함 →
  시험 호출. 시험이 실패하면 등록과 허용을 되돌리고 저장하지 않는다.
- 삭제: Gateway 등록과 허용을 지우고 행을 지운다.
  이 모델을 고른 프로젝트는 시스템 기본으로 돌아간다.
- 프로젝트 답변 모델·방식: 프로젝트 선택 → 시스템 기본(관리자 선택) → env 순으로 정한다.

접속 키 값은 Gateway에만 넘기고 플랫폼 DB에는 유무만 남긴다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.services.accounts import add_audit
from api.services.answer_model import (
    AnswerMode,
    AnswerModelError,
    CustomModelConfig,
    GatewayAdmin,
    active_answer_mode,
    active_model_name,
    check_policy,
    litellm_params,
    test_model,
)
from api.services.gateway import GatewayClient
from domain.models import CatalogModel, ProjectSetting

CATALOG_PREFIX = "catalog-"


@dataclass(frozen=True)
class ProjectChoice:
    """
    프로젝트가 실제로 쓸 Gateway 모델 이름·답변 방식과, 프로젝트가 직접 고른 값이다.

    model_name이 None이면 프로젝트·시스템 어디에도 답변 모델이 없다(모델을 부르지 않는다).
    """

    model_name: str | None
    answer_mode: AnswerMode
    catalog_model_id: UUID | None
    chosen_answer_mode: AnswerMode | None
    query_expansion: bool = False


def gateway_name_for(model_id: UUID) -> str:
    """
    카탈로그 항목의 Gateway 공개 모델 이름을 만든다.

    :param model_id: 카탈로그 항목 ID.
    :return: `catalog-` + ID 16진 앞 12자.
    """

    return CATALOG_PREFIX + model_id.hex[:12]


def stored_answer_mode(value: str | None) -> AnswerMode | None:
    """
    저장된 답변 방식 문자열을 읽는다(CHECK 제약으로 rag·agentic·NULL만 있다).

    :param value: 저장된 값.
    :return: rag·agentic 또는 None.
    """

    if value == "agentic":
        return "agentic"

    if value == "rag":
        return "rag"

    return None


async def list_catalog(session: AsyncSession) -> list[CatalogModel]:
    """
    카탈로그 항목을 이름순으로 돌려준다.

    :param session: 요청별 DB 세션.
    :return: 카탈로그 항목 목록.
    """

    rows = await session.scalars(select(CatalogModel).order_by(CatalogModel.display_name))
    return list(rows)


async def add_catalog_model(
    session: AsyncSession,
    settings: Settings,
    gateway: GatewayClient,
    display_name: str,
    config: CustomModelConfig,
    actor_user_id: UUID,
    request_id: UUID,
) -> CatalogModel:
    """
    모델을 Gateway에 등록·허용하고 시험 호출이 성공하면 카탈로그에 저장한다.

    :param session: 요청별 DB 세션.
    :param settings: 배포 정책·Gateway 관리자 키가 있는 API 설정.
    :param gateway: 공유 Gateway 클라이언트(시험 호출).
    :param display_name: 화면에 보일 이름.
    :param config: 검증한 접속 설정.
    :param actor_user_id: 등록한 시스템 관리자.
    :param request_id: API 요청 ID.
    :return: 저장한 카탈로그 항목.
    :raises AnswerModelError: 정책 위반(403·422), Gateway 관리 실패(502), 시험 실패(502).
    """

    check_policy(config, settings)
    model_id = uuid4()
    gateway_name = gateway_name_for(model_id)
    admin = GatewayAdmin(settings)

    await admin.replace_model(gateway_name, litellm_params(config))

    try:
        await admin.change_key_models(add=gateway_name, remove=None)
        await test_model(gateway, gateway_name, request_id)
    except AnswerModelError:
        await admin.change_key_models(add=None, remove=gateway_name)
        await admin.replace_model(gateway_name, None)
        raise

    entry = CatalogModel(
        id=model_id,
        display_name=display_name.strip(),
        gateway_name=gateway_name,
        kind=config.kind,
        scope=config.scope,
        endpoint=config.endpoint(),
        model=config.model,
        has_api_key=config.api_key is not None,
        created_at=datetime.now(UTC),
    )
    session.add(entry)
    add_audit(
        session,
        actor_user_id,
        "model.added",
        detail={
            "name": entry.display_name,
            "kind": entry.kind,
            "scope": entry.scope,
            "model": entry.model,
        },
    )
    await session.commit()

    return entry


async def remove_catalog_model(
    session: AsyncSession, settings: Settings, model_id: UUID, actor_user_id: UUID
) -> bool:
    """
    카탈로그 항목의 Gateway 등록·허용을 지우고 행을 지운다.

    :param session: 요청별 DB 세션.
    :param settings: Gateway 관리자 키가 있는 API 설정.
    :param model_id: 지울 항목.
    :param actor_user_id: 지운 시스템 관리자.
    :return: 지웠으면 참, 없는 항목이면 거짓.
    :raises AnswerModelError: Gateway 관리 실패(502). 이때 행은 남긴다.
    """

    entry = await session.get(CatalogModel, model_id)
    if entry is None:
        return False

    admin = GatewayAdmin(settings)
    await admin.change_key_models(add=None, remove=entry.gateway_name)
    await admin.replace_model(entry.gateway_name, None)

    await session.delete(entry)
    add_audit(session, actor_user_id, "model.removed", detail={"name": entry.display_name})
    await session.commit()

    return True


async def project_choice(
    session: AsyncSession, settings: Settings, project_id: UUID
) -> ProjectChoice:
    """
    프로젝트가 쓸 답변 모델 이름과 답변 방식을 정한다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정(env 기본).
    :param project_id: 대상 프로젝트.
    :return: 실제 사용 값과 프로젝트 선택. 답변 모델이 아직 없으면 model_name은 None.
    """

    setting = await session.get(ProjectSetting, project_id)
    chosen_mode = stored_answer_mode(setting.answer_mode) if setting else None
    catalog_id = setting.catalog_model_id if setting else None

    model_name: str | None = None

    if catalog_id is not None:
        model_name = await session.scalar(
            select(CatalogModel.gateway_name).where(CatalogModel.id == catalog_id)
        )

    if model_name is None:
        model_name = await active_model_name(session, settings)

    answer_mode = chosen_mode or await active_answer_mode(session, settings)

    return ProjectChoice(
        model_name=model_name,
        answer_mode=answer_mode,
        catalog_model_id=catalog_id,
        chosen_answer_mode=chosen_mode,
        query_expansion=bool(setting and setting.query_expansion),
    )


async def save_synonyms(
    session: AsyncSession, project_id: UUID, groups: list[list[str]], actor_user_id: UUID
) -> None:
    """
    프로젝트 동의어 사전을 통째로 바꾸고 commit한다. 감사 기록에는 묶음 수만 남긴다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param groups: 정리한 동의어 묶음 목록.
    :param actor_user_id: 바꾼 사용자.
    :return: 없음.
    """

    now = datetime.now(UTC)
    setting = await session.get(ProjectSetting, project_id)

    if setting is None:
        setting = ProjectSetting(project_id=project_id, updated_at=now)
        session.add(setting)

    setting.synonyms = groups
    setting.updated_at = now
    add_audit(
        session,
        actor_user_id,
        "project.synonyms_changed",
        project_id=project_id,
        detail={"groups": len(groups)},
    )
    await session.commit()


async def save_project_setting(
    session: AsyncSession,
    project_id: UUID,
    catalog_model_id: UUID | None,
    answer_mode: AnswerMode | None,
    actor_user_id: UUID,
    query_expansion: bool = False,
) -> None:
    """
    프로젝트의 답변 모델·답변 방식·검색어 확장 선택을 저장하고 commit한다. None은 시스템 기본이다.

    :param session: 요청별 DB 세션.
    :param project_id: 대상 프로젝트.
    :param catalog_model_id: 고른 카탈로그 항목 또는 None.
    :param answer_mode: 고른 답변 방식 또는 None.
    :param actor_user_id: 바꾼 사용자.
    :param query_expansion: 검색 전에 모델로 검색어를 넓힐지 여부.
    :return: 없음.
    :raises AnswerModelError: 없는 카탈로그 항목(404 MODEL_NOT_FOUND).
    """

    if catalog_model_id is not None and await session.get(CatalogModel, catalog_model_id) is None:
        raise AnswerModelError("MODEL_NOT_FOUND", 404)

    now = datetime.now(UTC)
    setting = await session.get(ProjectSetting, project_id)

    if setting is None:
        setting = ProjectSetting(project_id=project_id, updated_at=now)
        session.add(setting)

    setting.catalog_model_id = catalog_model_id
    setting.answer_mode = answer_mode
    setting.query_expansion = query_expansion
    setting.updated_at = now

    add_audit(
        session,
        actor_user_id,
        "project.settings_changed",
        project_id=project_id,
        detail={
            "model_id": str(catalog_model_id) if catalog_model_id else None,
            "answer_mode": answer_mode,
            "query_expansion": query_expansion,
        },
    )
    await session.commit()
