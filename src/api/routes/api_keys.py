"""
프로젝트 API 키 관리 API를 제공한다(프로젝트 관리자).

- `GET /api/projects/{project_id}/api-keys`: 키 목록(폐기한 키 포함).
  키 원문·해시는 돌려주지 않는다.
- `POST /api/projects/{project_id}/api-keys`: 새 키. 원문(`key`)은 이 응답에서만 돌려준다.
  보관한 프로젝트에서는 만들 수 없다(409 PROJECT_ARCHIVED).
- `DELETE /api/projects/{project_id}/api-keys/{key_id}`: 폐기. 바로 쓸 수 없게 된다.

키는 `Authorization: Bearer fq_…`로 문서 조회·업로드, 검색, 답변, 연관 키워드 API에 쓴다.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies.auth import ProjectAdmin, ProjectAdminWritable
from api.dependencies.database import get_session
from api.services.api_keys import (
    ApiKeyError,
    ApiKeyRole,
    as_key_role,
    create_api_key,
    list_api_keys,
    revoke_api_key,
)
from domain.models import ProjectApiKey

router = APIRouter(prefix="/api/projects/{project_id}/api-keys", tags=["api-keys"])
Session = Annotated[AsyncSession, Depends(get_session)]


class ApiKeyView(BaseModel):
    """
    키 목록의 한 항목이다. 원문과 해시는 넣지 않고 구분용 앞부분만 넣는다.
    """

    id: UUID
    name: str
    prefix: str
    role: ApiKeyRole
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class CreatedApiKey(ApiKeyView):
    """
    새로 만든 키다. key는 이 응답에서만 돌려주는 원문이다.
    """

    key: str


class ApiKeyRequest(BaseModel):
    """
    새 키 요청이다. 역할은 viewer·member만 되고, 만료는 1~365일 또는 없음이다.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    role: ApiKeyRole
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


def key_view(key: ProjectApiKey) -> ApiKeyView:
    """
    키 행을 응답 형식으로 바꾼다.

    :param key: 키 행.
    :return: 원문·해시가 없는 응답 형식.
    """

    return ApiKeyView(
        id=key.id,
        name=key.name,
        prefix=key.prefix,
        role=as_key_role(key.role),
        created_at=key.created_at,
        expires_at=key.expires_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
    )


@router.get("", response_model=list[ApiKeyView])
async def project_api_keys(access: ProjectAdmin, session: Session) -> list[ApiKeyView]:
    """
    프로젝트의 키를 최근 순으로 돌려준다.

    :param access: 경로 프로젝트의 admin 역할(세션만, 키로는 관리할 수 없다).
    :param session: 요청별 DB 세션.
    :return: 키 목록.
    """

    return [key_view(key) for key in await list_api_keys(session, access.project_id)]


@router.post("", response_model=CreatedApiKey, status_code=201)
async def new_api_key(
    payload: ApiKeyRequest, access: ProjectAdminWritable, session: Session
) -> CreatedApiKey:
    """
    새 키를 만들고 원문을 한 번만 돌려준다.

    :param payload: 이름·역할·만료 일수.
    :param access: 경로 프로젝트의 admin 역할(보관 중 불가).
    :param session: 요청별 DB 세션.
    :return: 만든 키와 원문.
    :raises HTTPException: 활성 키 상한(409 API_KEY_LIMIT).
    """

    try:
        key, raw_key = await create_api_key(
            session,
            access.project_id,
            access.user_id,
            payload.name,
            payload.role,
            payload.expires_in_days,
        )
    except ApiKeyError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    return CreatedApiKey(**key_view(key).model_dump(), key=raw_key)


@router.delete("/{key_id}", status_code=204)
async def remove_api_key(key_id: UUID, access: ProjectAdmin, session: Session) -> Response:
    """
    키를 폐기한다. 이미 폐기했으면 그대로 둔다.

    :param key_id: 폐기할 키.
    :param access: 경로 프로젝트의 admin 역할.
    :param session: 요청별 DB 세션.
    :return: 빈 204 응답.
    :raises HTTPException: 다른 프로젝트이거나 없는 키(404 API_KEY_NOT_FOUND).
    """

    try:
        await revoke_api_key(session, access.project_id, key_id, access.user_id)
    except ApiKeyError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None

    return Response(status_code=204)
