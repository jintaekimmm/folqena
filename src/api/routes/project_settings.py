"""
프로젝트의 답변 모델·답변 방식 설정 API를 제공한다.

- `GET /api/projects/{project_id}/settings`(viewer): 현재 쓰는 값, 프로젝트 선택, 고를 수 있는
  카탈로그 모델(이름·위치만)과 시스템 기본값.
- `PUT /api/projects/{project_id}/settings`(admin): 카탈로그 모델·답변 방식 선택.
  null은 시스템 기본.

모델 등록·삭제는 시스템 관리자 API(`/api/admin/models`)에서 한다.
"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.auth import ProjectAccess, ProjectAdminWritable, ProjectViewer
from api.dependencies.database import get_session
from api.dependencies.settings import get_settings
from api.services.answer_model import (
    CUSTOM_MODEL_NAME,
    AnswerMode,
    AnswerModelError,
    active_answer_mode,
    active_model_name,
    current_setting,
)
from api.services.model_catalog import (
    list_catalog,
    project_choice,
    save_project_setting,
    save_synonyms,
)
from api.services.synonyms import (
    MAX_GROUPS,
    MAX_TERM_CHARACTERS,
    MAX_TERMS_PER_GROUP,
    project_synonyms,
)

router = APIRouter(prefix="/api/projects/{project_id}", tags=["project-settings"])
Session = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


class ModelOption(BaseModel):
    """
    프로젝트가 고를 수 있는 카탈로그 모델이다(접속 주소·키 없음).
    """

    id: UUID
    display_name: str
    scope: Literal["internal", "external"]


class ProjectSettingsView(BaseModel):
    """
    프로젝트 설정 화면에 필요한 값이다.

    model_id·answer_mode가 null이면 시스템 기본을 쓴다. effective_*는 실제로 쓰는 값이다.
    """

    model_id: UUID | None
    answer_mode: AnswerMode | None
    # 답변 모델이 없으면 None.
    effective_model: str | None
    effective_answer_mode: AnswerMode
    system_model: str | None
    system_answer_mode: AnswerMode
    options: list[ModelOption]
    can_edit: bool
    query_expansion: bool


class ProjectSettingsRequest(BaseModel):
    """
    프로젝트 설정 변경 요청이다. null은 시스템 기본이다.
    """

    model_config = ConfigDict(extra="forbid")
    model_id: UUID | None
    answer_mode: AnswerMode | None
    query_expansion: bool = False


class SynonymsBody(BaseModel):
    """
    동의어 사전(묶음 목록)이다. 묶음마다 2~20개 단어, 단어는 1~50자, 묶음은 최대 500개다.
    저장할 때 앞뒤 공백을 지우고 같은 묶음 안 중복과 단어가 2개 미만인 묶음을 뺀다.
    """

    model_config = ConfigDict(extra="forbid")
    groups: list[list[Annotated[str, Field(max_length=MAX_TERM_CHARACTERS)]]] = Field(
        max_length=MAX_GROUPS
    )


def clean_groups(groups: list[list[str]]) -> list[list[str]]:
    """
    묶음의 단어 공백을 정리하고 묶음 안 중복을 빼며, 단어가 2개 미만인 묶음은 버린다.

    :param groups: 입력 묶음 목록.
    :return: 정리한 묶음 목록.
    """

    cleaned: list[list[str]] = []
    for group in groups:
        terms = list(dict.fromkeys(" ".join(term.split()) for term in group if term.strip()))
        if len(terms) >= 2:
            cleaned.append(terms[:MAX_TERMS_PER_GROUP])

    return cleaned


def option_scope(value: str) -> Literal["internal", "external"]:
    """
    저장된 위치 값을 읽는다(검증을 거쳐 internal·external만 저장된다).

    :param value: 저장된 값.
    :return: internal 또는 external.
    """

    if value == "external":
        return "external"

    return "internal"


async def settings_view(
    session: AsyncSession, settings: Settings, access: ProjectAccess
) -> ProjectSettingsView:
    """
    프로젝트 설정 응답을 만든다. Gateway 별칭 대신 사람이 읽는 이름을 보여 준다.

    카탈로그 모델은 표시 이름, 관리자가 고른 시스템 기본(custom-chat)은 그 모델 이름이다.

    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :param access: 경로 프로젝트에서 확인한 역할.
    :return: 설정 응답.
    """

    choice = await project_choice(session, settings, access.project_id)
    catalog = await list_catalog(session)
    names = {entry.gateway_name: entry.display_name for entry in catalog}
    setting = await current_setting(session)

    if setting is not None and setting.source == "custom" and setting.model:
        names[CUSTOM_MODEL_NAME] = setting.model

    system_alias = await active_model_name(session, settings)
    system_model = names.get(system_alias, system_alias) if system_alias else None

    return ProjectSettingsView(
        model_id=choice.catalog_model_id,
        answer_mode=choice.chosen_answer_mode,
        effective_model=(
            names.get(choice.model_name, choice.model_name) if choice.model_name else None
        ),
        effective_answer_mode=choice.answer_mode,
        system_model=system_model,
        system_answer_mode=await active_answer_mode(session, settings),
        options=[
            ModelOption(
                id=entry.id, display_name=entry.display_name, scope=option_scope(entry.scope)
            )
            for entry in catalog
        ],
        can_edit=access.role == "admin",
        query_expansion=choice.query_expansion,
    )


@router.get("/settings", response_model=ProjectSettingsView)
async def project_settings(
    access: ProjectViewer, session: Session, settings: AppSettings
) -> ProjectSettingsView:
    """
    프로젝트 설정을 돌려준다.

    :param access: 경로 프로젝트에서 확인한 역할.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 설정 응답.
    """

    return await settings_view(session, settings, access)


@router.put("/settings", response_model=ProjectSettingsView)
async def change_project_settings(
    payload: ProjectSettingsRequest,
    access: ProjectAdminWritable,
    session: Session,
    settings: AppSettings,
) -> ProjectSettingsView:
    """
    프로젝트의 답변 모델·답변 방식을 바꾼다.

    :param payload: 고른 카탈로그 모델·답변 방식(null은 시스템 기본).
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :param settings: API 설정.
    :return: 바뀐 설정.
    :raises HTTPException: 없는 카탈로그 모델(404 MODEL_NOT_FOUND).
    """

    try:
        await save_project_setting(
            session,
            access.project_id,
            payload.model_id,
            payload.answer_mode,
            access.user_id,
            payload.query_expansion,
        )
    except AnswerModelError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    return await settings_view(session, settings, access)


@router.get("/synonyms", response_model=SynonymsBody)
async def get_synonyms(access: ProjectViewer, session: Session) -> SynonymsBody:
    """
    프로젝트 동의어 사전을 돌려준다(다른 프로젝트에서 불러오기에도 쓴다).

    :param access: 경로 프로젝트에서 확인한 역할(조회자 이상).
    :param session: 요청별 DB 세션.
    :return: 동의어 묶음 목록.
    """

    return SynonymsBody(groups=await project_synonyms(session, access.project_id))


@router.put("/synonyms", response_model=SynonymsBody)
async def put_synonyms(
    payload: SynonymsBody, access: ProjectAdminWritable, session: Session
) -> SynonymsBody:
    """
    프로젝트 동의어 사전을 통째로 바꾼다(관리자).

    :param payload: 새 동의어 묶음 목록.
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 정리해 저장한 묶음 목록.
    """

    groups = clean_groups(payload.groups)
    await save_synonyms(session, access.project_id, groups, access.user_id)

    return SynonymsBody(groups=groups)
