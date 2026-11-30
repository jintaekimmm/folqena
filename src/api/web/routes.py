"""
빌드한 관리·채팅 화면(React SPA)의 정적 파일을 제공한다.

- `GET /assets/{name}`: 빌드가 만든 해시 이름 파일(js·css 등)만 돌려준다.
  이름은 영문·숫자·`.`·`_`·`-` 한 단계만 받아 다른 경로를 읽지 않는다.
  내용이 바뀌면 이름이 바뀌므로 오래 캐시한다.
- 그 밖의 GET: 화면 진입 문서 index.html(캐시하지 않음). 화면 경로는 브라우저가 정한다.
  서버 예약 경로(`/api`·`/assets`·`/health`·`/docs`·`/openapi.json` 등)의 없는 경로는 404로
  남긴다(두지 않는 Swagger 화면과 운영에서 닫은 OpenAPI 명세 포함).
  빌드 결과가 없으면 503(WEB_NOT_BUILT)이다.
"""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from api.config import Settings
from api.dependencies.settings import get_settings

router = APIRouter()
ASSET_NAME = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ASSET_MEDIA_TYPES = {
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".woff2": "font/woff2",
}
ASSET_CACHE = "public, max-age=31536000, immutable"
# 화면 경로로 넘기지 않는 서버 경로의 첫 부분.
RESERVED_SEGMENTS = frozenset({"api", "assets", "health", "docs", "redoc", "openapi.json"})


@router.get("/assets/{name}", include_in_schema=False)
async def asset(name: str, settings: Annotated[Settings, Depends(get_settings)]) -> FileResponse:
    """
    빌드 결과 assets 폴더의 파일 한 개를 돌려준다.

    :param name: 파일 이름(경로 구분자 없음).
    :param settings: 화면 빌드 결과 위치가 있는 API 설정.
    :return: 파일 응답.
    :raises HTTPException: 이름 형식·확장자가 허용 밖이거나 파일이 없는 경우(404 NOT_FOUND).
    """

    suffix = name[name.rfind(".") :] if "." in name else ""
    if not ASSET_NAME.fullmatch(name) or suffix not in ASSET_MEDIA_TYPES:
        raise HTTPException(404, detail={"code": "NOT_FOUND"})

    path = settings.web_root / "assets" / name
    if not path.is_file():
        raise HTTPException(404, detail={"code": "NOT_FOUND"})

    return FileResponse(
        path, media_type=ASSET_MEDIA_TYPES[suffix], headers={"Cache-Control": ASSET_CACHE}
    )


@router.get("/{path:path}", include_in_schema=False)
async def app_page(path: str, settings: Annotated[Settings, Depends(get_settings)]) -> FileResponse:
    """
    화면 경로 요청에 진입 문서를 돌려준다. 서버 예약 경로의 없는 경로는 404로 남긴다.

    :param path: 요청 경로(화면 경로는 브라우저 라우터가 해석한다).
    :param settings: 화면 빌드 결과 위치가 있는 API 설정.
    :return: index.html 응답(캐시하지 않음).
    :raises HTTPException: 서버 예약 경로(404 NOT_FOUND), 빌드 결과 없음(503 WEB_NOT_BUILT).
    """

    first_segment = path.split("/", 1)[0]
    if first_segment in RESERVED_SEGMENTS:
        raise HTTPException(404, detail={"code": "NOT_FOUND"})

    index = settings.web_root / "index.html"
    if not index.is_file():
        raise HTTPException(503, detail={"code": "WEB_NOT_BUILT"})

    return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-store"})
