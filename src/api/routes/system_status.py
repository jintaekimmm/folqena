"""
시스템 관리자가 관리 화면에서 시스템 상태를 보는 API를 제공한다.

- `GET /api/admin/system-status`: 응답 중인 worker, 문서 분석·검색 색인 작업의 상태별 개수·대기·
  멈춘 작업·최근 실패, 검색 엔진 데이터 디스크 사용률과 항목별·전체 판정(ok·warn·fail).

값을 읽기만 하며 문서 이름·본문은 돌려주지 않는다. 시스템 관리자 로그인이 필요하다.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.dependencies.auth import require_system_admin
from api.dependencies.database import get_session
from api.dependencies.search import get_optional_search_client
from api.dependencies.settings import get_settings
from api.services.system_status import SystemStatusView, system_status
from domain.search.client import SearchClient

router = APIRouter(
    prefix="/api/admin", tags=["system-status"], dependencies=[Depends(require_system_admin)]
)

Session = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]
OptionalSearch = Annotated[SearchClient | None, Depends(get_optional_search_client)]


@router.get("/system-status")
async def read_system_status(
    session: Session, settings: AppSettings, client: OptionalSearch
) -> SystemStatusView:
    """
    시스템 상태를 모아 돌려준다.

    :param session: 요청 DB 세션.
    :param settings: worker heartbeat 기준 나이가 든 API 설정.
    :param client: OpenSearch 클라이언트. 검색이 꺼진 설치면 None.
    :return: 항목별·전체 판정이 붙은 시스템 상태.
    """

    return await system_status(session, client, settings.heartbeat_max_age_seconds)
