"""
별도 DB/버킷의 실제 HTTPS·Chromium으로 Office 출처 표시, 프로젝트 API 키 카드,
채팅 답변 상태별 화면을 검사한다.

- Office 출처: 실제 worker가 처리한 합성 PPTX·XLSX의 분석 화면에서 페이지 선택지가
  슬라이드·시트 이름으로 보이는지 본다.
- 여러 파일 업로드: 한 번에 고른 파일을 차례로 올리고, 크기를 넘는 파일은 이유와 함께 목록에 남긴다.
- ZIP: 안의 파일이 하나씩 목록에 들어가고 건너뛴 파일의 이유가 보이며, 한글 문서의 본문과 표가
  분석 화면에 보이는지 본다.
- 문서 비교: 고른 두 파일의 바뀐 곳과 강조된 낱말이 보이고, 출처를 누르면 문서 서랍이 열리는지 본다.
- 태그와 검색 범위: 파일에 붙인 태그로 목록을 거르고, 채팅에서 고른 파일·태그·날짜가 질문과 함께
  전송되고 답에 표시되는지 본다.
- 검색 확인: 방식별 순위·의미 검색 실패 안내·문서별 문단을 보이고, 문단을 누르면 원문이 열리는지
  본다(검색 엔진이 없는 환경이라 두 API는 고정 응답이다).
- 답변 평가: 좋음·나쁨을 남기고 지우며, 관리자가 평가받은 질문을 검색 확인으로 넘기는지 본다.
- 분석 진행: 목록 응답의 분석 중 문서 진행 쪽수를 "3/12쪽"·"마무리 중"으로 보인다(목록 응답만 바꿈).
- API 키 카드: 화면에서 만든 키를 Bearer 헤더로 실제 API에 쓰고, 폐기 뒤 401이 되는지 본다.
- 시스템 설정: 시스템 관리자가 사이드바의 시스템 설정 화면에서 문서 분석(제한 시간·자동 재시도)과
  로그인·보안(실패 잠금 횟수)을 구역별로 저장하면 저장 응답과 화면 값이 바뀌는지 본다
  (검사 뒤 기본값으로 되돌림).
- 시스템 상태: 시스템 관리자가 사이드바의 시스템 상태 화면에서 worker·문서 분석·검색 색인·
  검색 엔진 카드를 보고, 새로 고침이 상태 API를 다시 부르는지 본다.
- 답변 모델 안내: 답변 기능이 꺼진 스택의 채팅 화면 안내와 닫기(이 탭)·다시 보지 않기(이 브라우저).
- 채팅 대화 옮기기: 느린 답을 기다리는 동안 다른 대화로 옮겨도 그 화면에 답이 붙지 않고, 원래 대화로
  돌아가면 답이 보이는지 본다. 여러 줄 질문에서 입력창 높이가 늘어나는지도 본다.
- 채팅 답변 도구: Markdown 목록·굵게 표시(태그는 글자 그대로), 본문 [S1]로 출처 서랍 열기, 복사,
  마지막 답변 다시 묻기, 느린 답 멈추기(질문이 입력창으로 돌아오고 답은 붙지 않음).
- 채팅: 이 검사 환경에는 검색·답변 모델이 없으므로 대화 API(`…/conversations…`)만 브라우저
  안에서 고정 응답으로 바꾼다(SSE 형식 포함). 서버의 판정·스트리밍 규칙은 단위 검사가 맡고,
  여기서는 상태별 화면 표시만 확인한다.
"""

import asyncio
import json
import os
import re
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from io import BytesIO
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from playwright.async_api import (
    FilePayload,
    Page,
    Request,
    Route,
    async_playwright,
    expect,
)

from domain.common.system_settings import DEFAULT_SYSTEM_SETTINGS
from tests.e2e.test_documents_browser import (
    FINISHED_LABEL,
    WEB,
    browser_login,
    document_row,
    isolated_browser_target,
    open_project,
    upload_in_browser,
)
from tests.fixtures.accounts import ADMIN_LOGIN, admin_client, ensure_admin
from tests.fixtures.documents import make_rules_docx
from tests.fixtures.hangul import make_hwpx
from tests.fixtures.office import make_pptx, make_xlsx

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_BROWSER") != "1", reason="isolated Docker browser required"
    ),
]

# 다른 모듈의 autouse fixture를 이 모듈에도 적용한다(별도 DB/버킷이 아니면 검사 거부).
__all__ = ["isolated_browser_target"]

# 채팅 고정 응답에 쓰는 질문.
ANSWERED_QUESTION = "분기 계획 제출 기한과 예산을 알려 줘"
GREETING_QUESTION = "안녕하세요"
SOURCES_ONLY_QUESTION = "장비 예산은?"
FAILING_QUESTION = "모델이 꺼졌을 때 질문"
# 고정 응답이 늦게 오는 질문(받는 중에 다른 대화로 옮기는 검사용)과 그 지연 시간(초).
SLOW_QUESTION = "천천히 답하는 질문"
SLOW_ANSWER_SECONDS = 3
# 멈춤 API 가짜 응답이 "아직 정리 중"이라고 답하기 전에 기다리는 초
# (화면의 멈추는 중 표시를 확인할 시간).
STOP_CLEANUP_SECONDS = 1.5
# 답변 본문에 넣은 HTML이 태그로 해석되지 않고 글자로 보이는지 확인한다.
INJECTED_HTML = "<img src=x onerror=alert(1)>"
# Markdown 목록·굵게·출처 표시가 섞인 답을 돌려주는 질문.
MARKDOWN_QUESTION = "목록으로 정리해 줘"
MARKDOWN_ANSWER = (
    f"**요약**\n- 제출 기한은 다음 달 말입니다 [S1]\n- 예산은 1200입니다 {INJECTED_HTML}"
)


def api_client() -> httpx.AsyncClient:
    """
    시험 CA를 믿는 쿠키 없는 HTTP 클라이언트를 만든다.

    닫기는 호출자가 async with로 책임진다.

    :return: 새 비동기 HTTP 클라이언트.
    """

    return httpx.AsyncClient(
        verify=ssl.create_default_context(cafile="/run/test-ca.crt"), trust_env=False
    )


@pytest.mark.asyncio
async def test_browser_office_sources_show_slides_and_sheets() -> None:
    """
    실제 worker로 처리한 PPTX·XLSX 분석 화면에서 페이지 선택지가 "슬라이드 n"·"시트 n · 이름"으로
    보이고 해당 슬라이드·시트의 글이 보이는지 확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        await open_project(page)

        await upload_in_browser(page, f"{uuid4()}.pptx", make_pptx())
        await expect(page.locator("#page-select option")).to_have_text(["슬라이드 1", "슬라이드 2"])
        await expect(page.locator("#extracted-items")).to_contain_text("Quarterly plan")
        await page.locator("#page-select").select_option("2")
        await expect(page.locator("#extracted-items")).to_contain_text("인건비")

        await upload_in_browser(page, f"{uuid4()}.xlsx", make_xlsx())
        await expect(page.locator("#page-select option")).to_have_text(
            ["시트 1 · 예산", "시트 2 · Notes"]
        )
        await expect(page.locator("#extracted-items")).to_contain_text("인건비")
        await page.locator("#page-select").select_option("2")
        await expect(page.locator("#extracted-items")).to_contain_text(
            "Quarterly budget review in March"
        )
        await page.screenshot(path="/artifacts/office-sheet-source.png", full_page=True)
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_uploads_several_files_and_keeps_failures() -> None:
    """
    파일 화면에서 세 파일을 한 번에 골라 올린다. 두 파일은 목록에 들어가고, 업로드 최대 크기
    (기본 5MB)를 넘는 파일은 보내지 않고 이유와 함께 업로드 목록에 남으며 빼기로 지울 수 있다.

    :return: 없음.
    """

    too_large = b"%PDF-1.7\n" + b"0" * (6 * 1024 * 1024)

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        await open_project(page)

        binary = "application/octet-stream"
        files: list[FilePayload] = [
            {"name": "deck.pptx", "mimeType": binary, "buffer": make_pptx()},
            {"name": "sheet.xlsx", "mimeType": binary, "buffer": make_xlsx()},
            {"name": "large.pdf", "mimeType": binary, "buffer": too_large},
        ]
        await page.locator("#document-file").set_input_files(files)
        queue = page.get_by_role("list", name="업로드할 파일")
        await expect(queue.locator("li")).to_have_count(3)

        await page.get_by_role("button", name="업로드", exact=True).click()
        await expect(page.get_by_text("2개를 업로드했습니다.")).to_be_visible()
        await expect(document_row(page, "deck.pptx")).to_have_count(1)
        await expect(document_row(page, "sheet.xlsx")).to_have_count(1)
        await expect(document_row(page, "large.pdf")).to_have_count(0)
        await expect(queue.locator("li")).to_have_count(1)
        await expect(queue).to_contain_text("UPLOAD_SIZE_LIMIT")

        await queue.get_by_role("button", name="large.pdf 빼기").click()
        await expect(queue).to_have_count(0)
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_uploads_archive_and_shows_hangul_document() -> None:
    """
    한글 문서와 지원하지 않는 파일이 든 ZIP을 올린다. 한글 문서만 폴더 이름과 함께 목록에 들어가고,
    건너뛴 파일의 이름과 이유가 안내에 보이며, 분석 화면에 번호 제목과 표가 보이는지 확인한다.

    :return: 없음.
    """

    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("규정/여비.hwpx", make_hwpx())
        archive.writestr("도구.exe", b"MZ")

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        await open_project(page)

        files: list[FilePayload] = [
            {"name": "규정.zip", "mimeType": "application/zip", "buffer": output.getvalue()}
        ]
        await page.locator("#document-file").set_input_files(files)
        await page.get_by_role("button", name="업로드", exact=True).click()
        await expect(page.get_by_text("1개를 업로드했습니다.")).to_contain_text(
            "도구.exe: 지원하지 않는 형식"
        )

        row = document_row(page, "규정 › 여비.hwpx")
        await expect(row).to_have_count(1)
        await expect(row).to_contain_text(FINISHED_LABEL, timeout=60000)
        await row.get_by_role("link", name="분석 결과").click()
        await expect(page.locator("#extracted-items")).to_contain_text("제1장 여비")
        await expect(page.locator("#extracted-items")).to_contain_text("80000")
        await page.screenshot(path="/artifacts/hangul-document.png", full_page=True)
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_compares_two_selected_files() -> None:
    """
    파일 화면에서 두 파일을 골라 비교한다. 먼저 올린 파일이 이전 문서가 되고,
    바뀐 낱말이 강조되며, 앞뒤를 바꾸고, 출처를 누르면 그 문서의 서랍이 열리는지 확인한다.

    :return: 없음.
    """

    rows = [("구분", "한도"), ("사원", "90,000원")]
    before = make_rules_docx(["제1조(신청) 출장 3일 전까지 신청한다."], rows)
    after = make_rules_docx(["제1조(신청) 출장 5일 전까지 신청한다."], rows)

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        await open_project(page)

        for name, content in (("rules-old.docx", before), ("rules-new.docx", after)):
            files: list[FilePayload] = [
                {"name": name, "mimeType": "application/octet-stream", "buffer": content}
            ]
            await page.locator("#document-file").set_input_files(files)
            await page.get_by_role("button", name="업로드", exact=True).click()
            await expect(document_row(page, name)).to_contain_text(FINISHED_LABEL, timeout=60000)

        for name in ("rules-new.docx", "rules-old.docx"):
            await document_row(page, name).get_by_role("checkbox").check()
        await page.get_by_role("link", name="비교", exact=True).click()

        await expect(page.get_by_role("heading", name="바뀐 곳 1개")).to_be_visible()
        await expect(page.get_by_role("region", name="이전 문서")).to_contain_text("rules-old.docx")
        table = page.locator("#comparison")
        await expect(table.locator("tbody tr")).to_have_count(1)
        await expect(table.locator("mark")).to_have_text(["3일", "5일"])
        await page.screenshot(path="/artifacts/document-comparison.png", full_page=True)

        await page.get_by_role("button", name="앞뒤 바꾸기").click()
        await expect(table.locator("mark")).to_have_text(["5일", "3일"])

        await table.get_by_role("button", name="원문 보기").first.click()
        await expect(page.get_by_role("dialog")).to_contain_text("rules-new.docx")
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_tags_files_and_limits_the_chat_scope() -> None:
    """
    파일에 태그를 붙여 목록을 거르고, 채팅에서 파일·태그·올린 날짜로 범위를 좁혀 묻는다.

    질문과 함께 보낸 조건(끝 날짜는 다음 날 0시 전), 답에 적힌 범위, 같은 질문을 다시 물을 때
    그 답의 범위를 다시 쓰는지, 범위를 지우면 전체로 묻는지 확인한다. 대화 API는 고정 응답이다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True, timezone_id="Asia/Seoul")
        page = await context.new_page()
        project_id = await open_project(page)
        for name in ("scope-a.docx", "scope-b.docx"):
            files: list[FilePayload] = [
                {
                    "name": name,
                    "mimeType": "application/octet-stream",
                    "buffer": make_rules_docx(
                        [f"제1조({name}) 범위 확인용 문서이다."], [("구분",)]
                    ),
                }
            ]
            await page.locator("#document-file").set_input_files(files)
            await page.get_by_role("button", name="업로드", exact=True).click()
            await expect(document_row(page, name)).to_contain_text(FINISHED_LABEL, timeout=60000)

        await document_row(page, "scope-a.docx").get_by_role("checkbox").check()
        await page.get_by_role("button", name="태그", exact=True).click()
        dialog = page.get_by_role("dialog")
        await dialog.get_by_label("새 태그").fill("여비, 시행 중")
        await dialog.get_by_role("button", name="추가", exact=True).click()
        await expect(dialog.get_by_role("list", name="붙일 태그")).to_contain_text("시행 중")
        await dialog.get_by_role("button", name="저장").click()
        await expect(dialog).to_have_count(0)

        await page.get_by_role("button", name="#여비").click()
        await expect(document_row(page, "scope-b.docx")).to_have_count(0)
        await expect(document_row(page, "scope-a.docx")).to_be_visible()
        await page.screenshot(path="/artifacts/files-tags.png", full_page=True)
        await page.get_by_role("button", name="태그 여비 거르기 끄기").click()
        await expect(document_row(page, "scope-b.docx")).to_be_visible()

        sent: list[dict[str, Any]] = []
        page.on(
            "request",
            lambda request: (
                sent.append(json.loads(request.post_data or "{}"))
                if request.url.endswith("/messages/stream")
                else None
            ),
        )
        await page.route(
            f"**/api/projects/{project_id}/conversations**", conversation_stub(project_id)
        )
        await page.goto(f"{WEB}/projects/{project_id}/chat")
        await page.get_by_role("button", name="검색 범위: 프로젝트 전체").click()
        dialog = page.get_by_role("dialog")
        await dialog.get_by_label("scope-a.docx").check()
        await dialog.get_by_role("button", name="여비").click()
        await dialog.get_by_label("올린 날짜(까지)").fill("2026-12-31")
        await page.screenshot(path="/artifacts/chat-scope-dialog.png")
        await dialog.get_by_role("button", name="적용").click()
        await expect(page.get_by_role("button", name="검색 범위: scope-a.docx")).to_be_visible()

        await ask(page, ANSWERED_QUESTION)
        answered = page.locator("div.space-y-6").filter(has_text=ANSWERED_QUESTION)
        await expect(answered).to_contain_text("#여비 · 올린 날짜 처음 ~ 2026-12-31")
        await page.screenshot(path="/artifacts/chat-scope-answer.png")

        # 입력창의 범위를 지워도 다시 묻기는 그 답의 범위를 쓴다.
        await page.get_by_role("button", name="검색 범위 지우기").click()
        await page.get_by_role("button", name="같은 질문 다시 묻기").click()
        await expect(answered).to_have_count(2)
        await ask(page, GREETING_QUESTION)
        await expect(page.get_by_text("대화 응답 · 인용 없음")).to_be_visible()

        chosen = sent[0]["scope"]
        assert len(chosen["document_ids"]) == 1
        assert chosen["tags"] == ["여비"]
        assert chosen["uploaded_from"] is None
        assert chosen["uploaded_before"] == "2026-12-31T15:00:00.000Z"
        assert [item["scope"] for item in sent] == [chosen, chosen, None]
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_search_check_shows_ranks_and_chunks() -> None:
    """
    관리자의 검색 확인 화면에서 방식별 순위와 문서별 문단을 확인한다. 검색 API는 고정 응답이다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        name = "check.docx"
        files: list[FilePayload] = [
            {
                "name": name,
                "mimeType": "application/octet-stream",
                "buffer": make_rules_docx(["제1조(기한) 출장비는 5일 안에 신청한다."], [("구분",)]),
            }
        ]
        await page.locator("#document-file").set_input_files(files)
        await page.get_by_role("button", name="업로드", exact=True).click()
        await expect(document_row(page, name)).to_contain_text(FINISHED_LABEL, timeout=60000)
        listed = await page.request.get(f"{WEB}/api/projects/{project_id}/documents")
        document_id = (await listed.json())["items"][0]["id"]

        chunk = {
            "document_id": document_id,
            "filename": name,
            "page_nos": [],
            "kind": "text",
            "heading_path": ["제1조(기한)"],
            "source_refs": ["#/texts/0"],
        }
        first = chunk | {"chunk_index": 0, "body": INJECTED_HTML + " 출장비는 5일 안에 신청한다."}
        second = chunk | {"chunk_index": 1, "body": "긴 문단 " * 100, "kind": "table"}
        inspection = {
            "tokens": ["출장비", "기한"],
            "synonyms": ["여비"],
            "excluded": 2,
            "semantic_error": None,
            "chunks": [
                first
                | {
                    "hybrid": {"rank": 1, "score": 0.91},
                    "keyword": {"rank": 2, "score": 8.5},
                    "vector": {"rank": 1, "score": 0.83},
                },
                second | {"hybrid": None, "keyword": {"rank": 1, "score": 9.25}, "vector": None},
            ],
        }
        chunks = {"items": [first, second], "total": 2, "offset": 0, "limit": 20}
        await page.route("**/search/inspection", lambda route: route.fulfill(json=inspection))
        await page.route(
            f"**/documents/{document_id}/chunks**", lambda route: route.fulfill(json=chunks)
        )

        await page.get_by_role("link", name="검색 확인").first.click()
        await page.get_by_label("확인할 질문").fill("출장비 기한은?")
        await page.get_by_role("button", name="확인", exact=True).click()
        rows = page.locator("#inspection tbody tr")
        await expect(rows).to_have_count(2)
        await expect(rows.nth(0)).to_contain_text("8.500")
        await expect(rows.nth(0)).to_contain_text(INJECTED_HTML)
        await expect(rows.nth(1).locator("td").first).to_have_text("—")
        await expect(page.get_by_text("더한 동의어: 여비")).to_be_visible()
        await expect(page.get_by_text("뺀 문단: 2개")).to_be_visible()
        await page.screenshot(path="/artifacts/search-check-question.png", full_page=True)

        await page.get_by_role("tab", name="문서별 문단").click()
        await page.get_by_role("button", name=name, exact=True).click()
        listing = page.get_by_role("list", name="검색용 문단")
        await expect(listing.get_by_role("listitem")).to_have_count(2)
        await page.screenshot(path="/artifacts/search-check-document.png", full_page=True)
        await listing.get_by_title("원문 위치 열기").first.click()
        await expect(page.get_by_role("dialog")).to_contain_text(name)
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_answers_are_rated_and_reviewed() -> None:
    """
    답변을 좋음·나쁨으로 평가하고 지우는 화면과, 관리자가 평가받은 질문을 검색 확인으로 넘기는
    화면을 확인한다. 대화와 평가 목록 API는 고정 응답이다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        await page.route(
            f"**/api/projects/{project_id}/conversations**", conversation_stub(project_id)
        )
        await page.goto(f"{WEB}/projects/{project_id}/chat")
        await ask(page, ANSWERED_QUESTION)

        good = page.get_by_role("button", name="좋은 답변")
        bad = page.get_by_role("button", name="나쁜 답변")
        await good.click()
        await expect(good).to_have_attribute("aria-pressed", "true")
        await bad.click()
        dialog = page.get_by_role("dialog")
        await expect(dialog).to_contain_text("프로젝트 관리자가 볼 수 있습니다")
        await dialog.get_by_label("이유").select_option("source")
        await dialog.get_by_label("의견(선택)").fill("다른 규정이다")
        await page.screenshot(path="/artifacts/chat-rating-dialog.png")
        await dialog.get_by_role("button", name="저장").click()
        await expect(bad).to_have_attribute("aria-pressed", "true")
        await expect(good).to_have_attribute("aria-pressed", "false")
        await page.reload()
        await expect(bad).to_have_attribute("aria-pressed", "true")
        await bad.click()
        await expect(bad).to_have_attribute("aria-pressed", "false")

        rating: dict[str, object] = {
            "value": "bad",
            "reason": "source",
            "comment": INJECTED_HTML,
            "rated_at": datetime.now(UTC).isoformat(),
        }
        message = stub_message(ANSWERED_QUESTION, 0)
        assert message is not None
        reviewed = message | {"rating": rating, "search_question": "분기 계획 제출 기한"}
        rated = {
            "items": [reviewed],
            "total": 1,
            "offset": 0,
            "limit": 20,
            "counts": {"good": 3, "bad": 1},
        }
        await page.route("**/rated-answers**", lambda route: route.fulfill(json=rated))
        await page.goto(f"{WEB}/projects/{project_id}/search")
        await page.get_by_role("tab", name="평가받은 답변").click()
        await expect(page.get_by_text("좋음 3개 · 나쁨 1개")).to_be_visible()
        listing = page.get_by_role("list", name="평가받은 답변")
        await expect(listing).to_contain_text("출처가 맞지 않음")
        await expect(listing).to_contain_text(INJECTED_HTML)
        await page.screenshot(path="/artifacts/rated-answers.png")
        await listing.get_by_role("button", name="검색 확인").click()
        await expect(page.get_by_label("확인할 질문")).to_have_value("분기 계획 제출 기한")
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_agents_are_managed_and_chosen_in_chat() -> None:
    """
    에이전트를 실제 API로 만들고 고치고 지우고, 채팅에서 고른 에이전트가 질문과 답에 붙는지 본다.
    대화 API는 고정 응답이다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        settings = f"{WEB}/projects/{project_id}/settings"
        await page.goto(settings)
        await page.get_by_role("button", name="에이전트 추가").click()
        dialog = page.get_by_role("dialog")
        await dialog.get_by_label("이름", exact=True).fill("여비 도우미")
        await dialog.get_by_label("지시문").fill(f"기한을 먼저 적는다 {INJECTED_HTML}")
        await dialog.get_by_label("앞뒤 문단 읽기").uncheck()
        await dialog.get_by_label("조사할 때 모델 호출 한도").select_option("3")
        await page.screenshot(path="/artifacts/agent-dialog.png")
        await dialog.get_by_role("button", name="저장").click()
        await expect(page.get_by_text(f"기한을 먼저 적는다 {INJECTED_HTML}")).to_be_visible()

        await page.get_by_role("button", name="여비 도우미 수정").click()
        await expect(dialog.get_by_label("앞뒤 문단 읽기")).not_to_be_checked()
        await expect(dialog.get_by_label("조사할 때 모델 호출 한도")).to_have_value("3")
        await dialog.get_by_label("설명(선택)").fill("여비 규정을 찾습니다")
        await dialog.get_by_role("button", name="저장").click()
        await expect(page.get_by_text("여비 규정을 찾습니다")).to_be_visible()
        await page.screenshot(path="/artifacts/agents-card.png", full_page=True)

        sent: list[dict[str, Any]] = []
        page.on(
            "request",
            lambda request: (
                sent.append(json.loads(request.post_data or "{}"))
                if request.url.endswith("/messages/stream")
                else None
            ),
        )
        await page.route(
            f"**/api/projects/{project_id}/conversations**", conversation_stub(project_id)
        )
        await page.goto(f"{WEB}/projects/{project_id}/chat")
        await page.get_by_label("에이전트").select_option("여비 도우미")
        await ask(page, ANSWERED_QUESTION)
        answered = page.locator("div.space-y-6").filter(has_text=ANSWERED_QUESTION)
        await expect(answered).to_contain_text("여비 도우미")
        await page.screenshot(path="/artifacts/chat-agent.png")
        await page.get_by_label("에이전트").select_option("")
        await ask(page, GREETING_QUESTION)
        await expect(page.get_by_text("대화 응답 · 인용 없음")).to_be_visible()
        assert sent[0]["agent_id"] is not None and sent[1]["agent_id"] is None

        await page.goto(settings)
        await page.get_by_role("button", name="여비 도우미 삭제").click()
        await dialog.get_by_role("button", name="삭제").click()
        await expect(page.get_by_text("아직 에이전트가 없습니다.")).to_be_visible()
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_file_list_shows_page_progress() -> None:
    """
    실제 업로드한 문서의 목록 응답을 분석 중·진행 쪽수로 바꿔, 파일 목록에 "3/12쪽"이 보이고
    모든 쪽을 마치면 "마무리 중"으로 바뀌는지 확인한다. 쪽수 계산·저장은 통합 검사가 맡는다.

    :return: 없음.
    """

    progress = {"done": 3}

    async def running_list(route: Route) -> None:
        """
        실제 목록 응답의 첫 문서를 진행 쪽수가 있는 분석 중 문서로 바꿔 돌려준다.

        :param route: 가로챈 문서 목록 요청.
        :return: 없음.
        """

        response = await route.fetch()
        page = await response.json()
        if page["items"]:
            page["items"][0] |= {
                "status": "running",
                "parse_pages_done": progress["done"],
                "parse_pages_total": 12,
            }
        await route.fulfill(response=response, json=page)

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        await page.locator("#document-file").set_input_files(
            {"name": "pages.xlsx", "mimeType": "application/octet-stream", "buffer": make_xlsx()}
        )
        await page.get_by_role("button", name="업로드", exact=True).click()
        await expect(document_row(page, "pages.xlsx")).to_have_count(1)

        await page.route(f"**/api/projects/{project_id}/documents?*", running_list)
        await page.reload()
        row = document_row(page, "pages.xlsx")
        await expect(row).to_contain_text("3/12쪽")

        progress["done"] = 12
        await expect(row).to_contain_text("12쪽 읽음 · 마무리 중", timeout=10000)
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_api_key_card_create_use_and_revoke() -> None:
    """
    프로젝트 설정의 API 키 카드에서 조회 권한 키를 만들고, 원문이 한 번만 보이며 실제 문서 API에
    쓰이고, 대화 API에는 쓸 수 없고, 폐기하면 401 `API_KEY_INVALID`가 되는지 확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        await page.goto(f"{WEB}/projects/{project_id}/settings")

        # 답변 모델이 없으면 페이지 이미지를 켤 수 없고 이유가 보인다.
        answers = page.locator("section").filter(
            has=page.get_by_label("원본 페이지 이미지 함께 보내기")
        )
        await answers.get_by_label("원본 페이지 이미지 함께 보내기").check()
        await page.screenshot(path="/artifacts/project-answer-settings.png", full_page=True)
        await answers.get_by_role("button", name="변경 저장").click()
        await expect(page.get_by_text("답변 모델이 아직 없습니다.").first).to_be_visible()

        card = page.locator("section").filter(has=page.get_by_role("heading", name="API 키"))
        await expect(card.get_by_text("만든 키가 없습니다.")).to_be_visible()
        await card.get_by_label("이름").fill("브라우저 시험 키")
        await card.get_by_label("만료").select_option("30")
        keys_path = f"/api/projects/{project_id}/api-keys"
        # 목록을 다시 읽는 GET도 같은 주소라, 만들기 요청(POST)의 응답만 기다린다.
        async with page.expect_response(
            lambda response: (
                response.request.method == "POST" and httpx.URL(response.url).path == keys_path
            )
        ) as creating:
            await card.get_by_role("button", name="키 만들기").click()

        assert (await creating.value).status == 201
        raw_key = (await card.locator("code").filter(has_text="fq_").first.text_content()) or ""
        assert raw_key.startswith("fq_")
        listed = card.locator("li").filter(has_text="브라우저 시험 키")
        await expect(listed).to_contain_text("사용 중")
        await expect(listed).not_to_contain_text(raw_key)

        documents_url = f"{WEB}/api/projects/{project_id}/documents"
        bearer = {"Authorization": f"Bearer {raw_key}"}
        async with api_client() as api:
            assert (await api.get(documents_url, headers=bearer)).status_code == 200
            conversations = await api.get(
                f"{WEB}/api/projects/{project_id}/conversations", headers=bearer
            )
            assert conversations.status_code == 401

        await card.get_by_role("button", name="닫기").click()
        await expect(page.locator("code").filter(has_text=raw_key)).to_have_count(0)
        await page.reload()
        await expect(page.get_by_text(raw_key)).to_have_count(0)
        await expect(listed).to_contain_text("마지막 사용")

        async with page.expect_response("**/api-keys/*") as revoking:
            await listed.get_by_role("button", name="폐기").click()

        assert (await revoking.value).status == 204
        await expect(listed).to_contain_text("폐기됨")
        async with api_client() as api:
            revoked = await api.get(documents_url, headers=bearer)

        assert revoked.status_code == 401
        assert revoked.json()["detail"]["code"] == "API_KEY_INVALID"
        assert not await page.page_errors()
        await browser.close()


def source(filename: str, page_no: int, excerpt: str | None = None) -> dict[str, object]:
    """
    채팅 고정 응답에 넣을 출처 한 개를 만든다.

    :param filename: 출처 파일 이름(확장자로 쪽·슬라이드·시트 표시가 정해진다).
    :param page_no: 쪽(슬라이드·시트) 번호.
    :param excerpt: 근거 문단 모드의 발췌. 모델 답변 인용이면 None.
    :return: 화면의 SourceView 형식 사전.
    """

    return {
        "source_id": "S1",
        "document_id": str(uuid4()),
        "filename": filename,
        "document_status": "succeeded",
        "chunk_index": 0,
        "neighbor_chunk_indexes": [],
        "heading_path": ["예산 요약"],
        "page_nos": [page_no],
        "source_refs": ["#/texts/0"],
        "excerpt": excerpt,
    }


def stub_message(question: str, position: int) -> dict[str, object] | None:
    """
    질문에 맞는 고정 최종 메시지를 만든다. 오류를 돌려줄 질문이면 None.

    :param question: 화면에서 보낸 질문.
    :param position: 대화 안의 순번.
    :return: 화면의 Message 형식 사전 또는 None.
    """

    now = datetime.now(UTC).isoformat()
    message: dict[str, object] = {
        "id": str(uuid4()),
        "position": position,
        "question": question,
        "search_question": None,
        "mode": "rag",
        "source_count": 5,
        "searches": [],
        "expanded_terms": [],
        "created_at": now,
        "scope": None,
        "rating": None,
    }

    if question == MARKDOWN_QUESTION:
        message |= {
            "status": "answered",
            "answer": MARKDOWN_ANSWER,
            "citations": [source("plan.pptx", 2)],
        }
    elif question == SLOW_QUESTION:
        message |= {"status": "answered", "answer": "느린 답변입니다 [S1].", "citations": []}
    elif question == ANSWERED_QUESTION:
        second = source("budget.xlsx", 1) | {"source_id": "S2"}
        message |= {
            "status": "answered",
            "answer": f"제출 기한은 다음 달 말입니다 [S1]. 인건비는 1200입니다 [S2]. "
            f"{INJECTED_HTML}",
            "citations": [source("plan.pptx", 2), second],
        }
    elif question == GREETING_QUESTION:
        message |= {
            "status": "conversation",
            "answer": "안녕하세요. 문서에 대해 궁금한 점을 물어보세요.",
            "citations": [],
            "source_count": 0,
        }
    elif question == SOURCES_ONLY_QUESTION:
        message |= {
            "status": "sources_only",
            "answer": "답변 모델이 설정되지 않아 질문과 관련된 문서 문단만 보여 드립니다.",
            "citations": [source("budget.xlsx", 1, "장비 0")],
        }
    else:
        return None

    return message


def sse(events: list[tuple[str, object]]) -> str:
    """
    이벤트 목록을 SSE 본문으로 만든다.

    :param events: (이벤트 이름, JSON으로 보낼 값) 목록.
    :return: `event:`·`data:` 줄과 빈 줄로 나눈 본문.
    """

    blocks = [
        f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n" for name, data in events
    ]
    return "".join(blocks)


def conversation_stub(
    project_id: str,
) -> Callable[[Route, Request], Awaitable[None]]:
    """
    한 프로젝트의 대화 API(목록·만들기·조회·스트림 질문·멈춤)를 메모리 안의 고정 응답으로 바꾸는
    route 처리기를 만든다. 멈춤은 대화마다 첫 요청에 STOP_CLEANUP_SECONDS 뒤 "정리 중"
    (running true)을, 다음 요청에 "끝남"을 돌려준다.

    :param project_id: 대화 API 경로의 프로젝트 ID.
    :return: page.route에 넘길 비동기 처리기.
    """

    base = f"/api/projects/{project_id}/conversations"
    conversations: dict[str, dict[str, object]] = {}
    messages: dict[str, list[dict[str, object]]] = {}
    stop_requests: dict[str, int] = {}

    async def handle(route: Route, request: Request) -> None:
        """
        요청 방법·경로에 맞는 고정 응답을 돌려준다. 모르는 요청은 404로 끝낸다.

        :param route: 가로챈 요청의 route.
        :param request: 가로챈 요청.
        :return: 없음.
        """

        path = httpx.URL(request.url).path
        now = datetime.now(UTC).isoformat()

        if path == base and request.method == "GET":
            items = list(conversations.values())
            page = {"items": items, "total": len(items), "offset": 0, "limit": 30}
            await route.fulfill(json=page)
        elif path == base and request.method == "POST":
            conversation_id = str(uuid4())
            conversations[conversation_id] = {
                "id": conversation_id,
                "title": "새 대화",
                "created_at": now,
                "updated_at": now,
            }
            messages[conversation_id] = []
            await route.fulfill(status=201, json=conversations[conversation_id])
        elif path.endswith("/messages/stream") and request.method == "POST":
            conversation_id = path.removeprefix(f"{base}/").removesuffix("/messages/stream")
            asked = json.loads(request.post_data or "{}")
            question = asked["question"]
            if question == SLOW_QUESTION:
                await asyncio.sleep(SLOW_ANSWER_SECONDS)
            message = stub_message(question, len(messages[conversation_id]) + 1)
            if message is None:
                error = {"code": "ANSWER_MODEL_UNAVAILABLE", "status": 502}
                body = sse([("error", error)])
            else:
                # 실제 서버처럼 고른 범위를 메시지에 남긴다. 파일 이름은 ID로 대신한다.
                if scope := asked["scope"]:
                    chosen = [{"id": item, "filename": item} for item in scope.pop("document_ids")]
                    message["scope"] = scope | {"documents": chosen}
                if agent_id := asked["agent_id"]:
                    message["agent"] = {"id": agent_id, "name": "여비 도우미"}
                messages[conversation_id].append(message)
                answer = str(message["answer"])
                deltas = [("delta", {"text": answer[:5]}), ("delta", {"text": answer[5:]})]
                body = sse([*deltas, ("done", message)])

            await route.fulfill(
                status=200, headers={"Content-Type": "text/event-stream"}, body=body
            )
        elif path.endswith("/messages/stop") and request.method == "POST":
            conversation_id = path.removeprefix(f"{base}/").removesuffix("/messages/stop")
            stop_requests[conversation_id] = stop_requests.get(conversation_id, 0) + 1
            first_request = stop_requests[conversation_id] == 1
            if first_request:
                await asyncio.sleep(STOP_CLEANUP_SECONDS)

            await route.fulfill(json={"running": first_request})
        elif path.endswith("/rating"):
            rated_message = next(
                item
                for listed in messages.values()
                for item in listed
                if item["id"] == path.split("/")[-2]
            )
            rating = json.loads(request.post_data) if request.post_data else None
            empty: dict[str, object] = {"reason": None, "comment": None, "rated_at": now}
            rated_message["rating"] = empty | rating if rating else None
            await route.fulfill(json=rated_message)
        elif path.startswith(f"{base}/") and request.method == "GET":
            conversation_id = path.removeprefix(f"{base}/")
            detail = {
                "conversation": conversations[conversation_id],
                "messages": messages[conversation_id],
            }
            await route.fulfill(json=detail)
        else:
            await route.fulfill(status=404, json={"detail": {"code": "NOT_FOUND"}})

    return handle


async def ask(page: Page, question: str) -> None:
    """
    채팅 입력창에 질문을 쓰고 보낸다.

    :param page: 채팅 화면을 연 페이지.
    :param question: 보낼 질문.
    :return: 없음.
    """

    await page.get_by_label("질문", exact=True).fill(question)
    await page.get_by_role("button", name="보내기").click()


@pytest.mark.asyncio
async def test_browser_chat_shows_each_answer_status() -> None:
    """
    대화 API를 고정 응답으로 바꾼 채팅 화면에서 상태별 표시를 확인한다: 인용 답변(슬라이드·시트
    출처, HTML은 글자로), 대화(출처 없음·"대화 응답 · 인용 없음"), 근거 문단 모드(발췌·모델 없음
    안내), 스트림 오류(안내 문구와 질문 되살리기).

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        await page.route(
            f"**/api/projects/{project_id}/conversations**", conversation_stub(project_id)
        )
        await page.goto(f"{WEB}/projects/{project_id}/chat")

        await ask(page, ANSWERED_QUESTION)
        await expect(page).to_have_url(re.compile(rf"/projects/{project_id}/chat/[0-9a-f-]{{36}}$"))
        answered = page.locator("div.space-y-6").filter(has_text=ANSWERED_QUESTION)
        await expect(answered).to_contain_text("제출 기한은 다음 달 말입니다")
        await expect(answered).to_contain_text(INJECTED_HTML)
        assert await page.locator("img[src=x]").count() == 0
        await expect(answered).to_contain_text("plan.pptx")
        await expect(answered).to_contain_text("슬라이드 2")
        await expect(answered).to_contain_text("시트 1")
        await expect(answered).to_contain_text("인용 2개")
        await expect(answered).not_to_contain_text("검색 결과")

        await ask(page, GREETING_QUESTION)
        greeting = page.locator("div.space-y-6").filter(has_text=GREETING_QUESTION)
        await expect(greeting).to_contain_text("문서에 대해 궁금한 점을 물어보세요")
        await expect(greeting).to_contain_text("대화 응답 · 인용 없음")
        # 대화 응답에는 인용 출처 버튼이 없다(복사·다시 묻기 버튼만 있다).
        await expect(greeting.locator("li button")).to_have_count(0)

        await ask(page, SOURCES_ONLY_QUESTION)
        sources_only = page.locator("div.space-y-6").filter(has_text=SOURCES_ONLY_QUESTION)
        await expect(sources_only).to_contain_text("답변 모델 없음 · 관련 문단 1개")
        await expect(sources_only).to_contain_text("장비 0")

        await ask(page, FAILING_QUESTION)
        await expect(page.get_by_text("답변 모델에 연결하지 못했습니다")).to_be_visible()
        await expect(page.get_by_label("질문", exact=True)).to_have_value(FAILING_QUESTION)
        await page.screenshot(path="/artifacts/chat-statuses.png", full_page=True)

        # 새로 고쳐도 저장된(고정 응답) 메시지 세 개가 같은 상태로 다시 보인다.
        await page.reload()
        await expect(page.get_by_text("대화 응답 · 인용 없음")).to_be_visible()
        await expect(page.get_by_text("인용 2개", exact=True)).to_be_visible()
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_chat_answer_stays_in_its_conversation() -> None:
    """
    느린 답을 기다리는 동안 다른 대화로 옮기면 그 대화에는 답·받는 중 표시가 보이지 않고
    안내 한 줄만 보이며, 원래 대화로 돌아가면 저장된 답이 보이는지 확인한다.
    여러 줄 질문의 입력창 높이도 본다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page)
        await page.route(
            f"**/api/projects/{project_id}/conversations**", conversation_stub(project_id)
        )
        await page.goto(f"{WEB}/projects/{project_id}/chat")

        question_box = page.get_by_label("질문", exact=True)
        single_line_height = await question_box.evaluate("element => element.offsetHeight")
        await question_box.fill("첫째 줄\n둘째 줄\n셋째 줄")
        multi_line_height = await question_box.evaluate("element => element.offsetHeight")
        assert multi_line_height > single_line_height

        # 넓은 화면의 왼쪽 대화 목록. 대화 사이 이동은 화면 안 링크로 한다
        # (페이지를 새로 읽으면 받는 중인 답이 끊긴다).
        conversation_list = (
            page.locator("aside").filter(has=page.locator('ul[aria-label="내 대화"]')).first
        )
        chat_path = f"/projects/{project_id}/chat"

        await ask(page, GREETING_QUESTION)
        await expect(page).to_have_url(re.compile(rf"{chat_path}/[0-9a-f-]{{36}}$"))
        await expect(page.get_by_text("대화 응답 · 인용 없음")).to_be_visible()
        first_path = httpx.URL(page.url).path

        await conversation_list.locator(f'a[href="{chat_path}"]').click()
        await ask(page, GREETING_QUESTION)
        await expect(page).to_have_url(re.compile(rf"{chat_path}/[0-9a-f-]{{36}}$"))
        await expect(page).not_to_have_url(re.compile(f"{first_path}$"))
        await expect(page.get_by_text("대화 응답 · 인용 없음")).to_be_visible()
        second_path = httpx.URL(page.url).path

        await ask(page, SLOW_QUESTION)
        await expect(page.get_by_text(SLOW_QUESTION)).to_be_visible()
        await conversation_list.locator(f'a[href="{first_path}"]').click()
        await expect(page).to_have_url(re.compile(f"{first_path}$"))
        await expect(page.get_by_text("다른 대화에서 답변을 받는 중입니다")).to_be_visible()
        await page.wait_for_timeout((SLOW_ANSWER_SECONDS + 1) * 1000)
        await expect(page.get_by_text("다른 대화에서 답변을 받는 중입니다")).to_have_count(0)
        await expect(page.get_by_text(SLOW_QUESTION)).to_have_count(0)
        await expect(page.get_by_text("느린 답변입니다")).to_have_count(0)
        await expect(page).to_have_url(re.compile(f"{first_path}$"))

        await conversation_list.locator(f'a[href="{second_path}"]').click()
        await expect(page.get_by_text("느린 답변입니다")).to_be_visible()
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_chat_answer_tools() -> None:
    """
    답변 Markdown 표시와 출처 표시 누르기, 복사, 다시 묻기, 답변 멈추기를 확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        await context.grant_permissions(["clipboard-read", "clipboard-write"], origin=WEB)
        page = await context.new_page()
        project_id = await open_project(page)
        await page.route(
            f"**/api/projects/{project_id}/conversations**", conversation_stub(project_id)
        )
        await page.goto(f"{WEB}/projects/{project_id}/chat")

        await ask(page, MARKDOWN_QUESTION)
        turn = page.locator("div.space-y-6").filter(has_text=MARKDOWN_QUESTION)
        await expect(turn.locator("strong")).to_have_text("요약")
        await expect(turn.locator("ul.list-disc > li")).to_have_count(2)
        await expect(turn.locator("ul.list-disc > li").nth(1)).to_contain_text(INJECTED_HTML)
        assert await page.locator("img[src=x]").count() == 0

        await turn.get_by_role("button", name="S1", exact=True).click()
        drawer = page.get_by_role("dialog")
        await expect(drawer).to_contain_text("plan.pptx")
        await drawer.get_by_role("button", name="패널 닫기").last.click()
        await expect(drawer).to_have_count(0)

        await turn.get_by_role("button", name="답변 복사").click()
        copied = await page.evaluate("navigator.clipboard.readText()")
        assert copied == MARKDOWN_ANSWER

        await turn.get_by_role("button", name="같은 질문 다시 묻기").click()
        same_question = page.locator("div.space-y-6").filter(has_text=MARKDOWN_QUESTION)
        await expect(same_question).to_have_count(2)
        # 다시 묻기는 마지막 답변에만 있다.
        await expect(page.get_by_role("button", name="같은 질문 다시 묻기")).to_have_count(1)

        await ask(page, SLOW_QUESTION)
        await page.get_by_role("button", name="답변 멈추기").click()
        # 서버 정리가 끝날 때까지 보내기·다시 묻기를 막고 멈추는 중이라고 알린다.
        await expect(page.get_by_text("답변을 멈추는 중입니다")).to_be_visible()
        await expect(page.get_by_label("질문", exact=True)).to_have_value(SLOW_QUESTION)
        await expect(page.get_by_role("button", name="보내기")).to_be_disabled()
        await expect(page.get_by_role("button", name="같은 질문 다시 묻기")).to_have_count(0)
        await page.get_by_label("질문", exact=True).press("Enter")
        await expect(page.locator("div.space-y-6").filter(has_text=SLOW_QUESTION)).to_have_count(0)

        await expect(page.get_by_text("답변 받기를 멈췄습니다.")).to_be_visible()
        await expect(page.get_by_text("답변을 멈추는 중입니다")).to_have_count(0)
        await expect(page.get_by_role("button", name="보내기")).to_be_enabled()
        await expect(page.get_by_role("button", name="같은 질문 다시 묻기")).to_have_count(1)
        await page.wait_for_timeout((SLOW_ANSWER_SECONDS + 1) * 1000)
        await expect(page.get_by_text("느린 답변입니다")).to_have_count(0)
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_system_settings_change_document_policy() -> None:
    """
    시스템 관리자가 사이드바의 시스템 설정 화면에서 자동 재시도가 꺼진 기본 상태를 보고,
    분석 제한 시간 10분·자동 재시도 사용으로 저장하면 서버가 600초·true로 저장하고 화면 값이
    바뀌는지 확인한다. 끝나면 기본값으로 되돌린다.

    :return: 없음.
    """

    try:
        async with async_playwright() as browser_tool:
            browser = await browser_tool.chromium.launch()
            context = await browser.new_context(ignore_https_errors=True)
            page = await context.new_page()
            await page.goto(f"{WEB}/")
            await browser_login(page, ADMIN_LOGIN, await ensure_admin())
            await page.get_by_role("link", name="시스템 설정").click()

            card = page.locator("section").filter(has=page.get_by_role("heading", name="문서 분석"))
            await expect(card).to_be_visible()
            await page.set_viewport_size({"width": 1440, "height": 900})
            await page.screenshot(path="/artifacts/system-settings-desktop.png", full_page=True)
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.screenshot(path="/artifacts/system-settings-mobile.png", full_page=True)
            await page.set_viewport_size({"width": 1280, "height": 720})
            retry_box = card.get_by_role("checkbox", name=re.compile("실패한 문서 자동 재시도"))
            await expect(retry_box).not_to_be_checked()
            await card.get_by_label("분석 제한 시간(분)").fill("10")
            await retry_box.check()
            async with page.expect_response("**/api/admin/system-settings/documents") as saving:
                await card.get_by_role("button", name="저장").click()

            reply = await saving.value
            assert reply.request.method == "PUT" and reply.status == 200
            saved = (await reply.json())["current"]["documents"]
            assert saved["parse_timeout_seconds"] == 600
            assert saved["auto_retry"] is True
            assert saved["pdf_max_pages"] == DEFAULT_SYSTEM_SETTINGS.documents.pdf_max_pages
            await expect(card.get_by_label("분석 제한 시간(분)")).to_have_value("10")
            await expect(retry_box).to_be_checked()
            await expect(card.get_by_role("button", name="저장")).to_be_disabled()

            # 로그인·보안 구역은 따로 저장한다(문서 분석 값은 그대로).
            security = page.locator("section").filter(
                has=page.get_by_role("heading", name="로그인·보안")
            )
            await security.get_by_label("잠금까지 실패 횟수(번)").fill("4")
            async with page.expect_response("**/api/admin/system-settings/security") as saving:
                await security.get_by_role("button", name="저장").click()

            reply = await saving.value
            assert reply.status == 200
            body = await reply.json()
            assert body["current"]["security"]["login_max_failures"] == 4
            assert body["current"]["documents"]["parse_timeout_seconds"] == 600
            await expect(security.get_by_label("잠금까지 실패 횟수(번)")).to_have_value("4")
            await expect(security.get_by_role("button", name="저장")).to_be_disabled()
            await browser.close()
    finally:
        async with admin_client() as admin:
            for section, values in (
                ("documents", DEFAULT_SYSTEM_SETTINGS.documents.model_dump()),
                ("security", DEFAULT_SYSTEM_SETTINGS.security.model_dump()),
            ):
                restored = await admin.put(f"/api/admin/system-settings/{section}", json=values)
                assert restored.status_code == 200


@pytest.mark.asyncio
async def test_browser_system_status_shows_cards_and_refreshes() -> None:
    """
    시스템 관리자가 사이드바의 시스템 상태 화면에서 네 카드(worker·검색 엔진 디스크·문서 분석·
    검색 색인)와 worker 정상 표시를 보고, 새로 고침 버튼이 상태 API를 다시 불러 200을 받는지
    확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        await page.goto(f"{WEB}/")
        await browser_login(page, ADMIN_LOGIN, await ensure_admin())

        async with page.expect_response("**/api/admin/system-status") as loading:
            await page.get_by_role("link", name="시스템 상태").click()

        assert (await loading.value).status == 200

        for title in ("문서 처리 worker", "검색 엔진 디스크", "문서 분석", "검색 색인"):
            heading = page.get_by_role("heading", name=title, exact=True)
            await expect(heading).to_be_visible()

        workers = page.locator("section").filter(
            has=page.get_by_role("heading", name="문서 처리 worker")
        )
        await expect(workers.get_by_text("정상", exact=True)).to_be_visible()
        search = page.locator("section").filter(
            has=page.get_by_role("heading", name="검색 엔진 디스크")
        )
        await expect(search.get_by_text("이 설치는 검색을 쓰지 않습니다.")).to_be_visible()
        indexing = page.locator("section").filter(
            has=page.get_by_role("heading", name="검색 색인", exact=True)
        )
        await expect(indexing.get_by_text("이 설치는 이 작업을 처리하지 않습니다.")).to_be_visible()

        await page.set_viewport_size({"width": 1440, "height": 900})
        await page.screenshot(path="/artifacts/system-status-desktop.png", full_page=True)
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path="/artifacts/system-status-mobile.png", full_page=True)
        await page.set_viewport_size({"width": 1280, "height": 720})

        async with page.expect_response("**/api/admin/system-status") as refreshing:
            await page.get_by_role("button", name="새로 고침").click()

        assert (await refreshing.value).status == 200
        await browser.close()


@pytest.mark.asyncio
async def test_browser_chat_answer_model_notice_close_and_never_show() -> None:
    """
    답변 기능이 꺼진 검사 스택의 채팅 화면에 "근거 문단만 보여 준다" 안내가 보이고,
    닫기는 이 탭에서만(새 탭에서는 다시 보임), 다시 보지 않기는 같은 브라우저의 새 탭에서도
    숨는지 확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        project_id = await open_project(page, role="member")
        chat_url = f"{WEB}/projects/{project_id}/chat"
        await page.goto(chat_url)

        notice = page.get_by_role("note", name="답변 모델 안내")
        await expect(notice).to_contain_text("이 서버는 답변 기능이 꺼져 있습니다")
        await expect(notice).to_contain_text("문서 문단을 찾아 그대로 보여 줍니다")
        await expect(notice).to_contain_text("시스템 관리자에게 요청하세요")
        await page.screenshot(path="/artifacts/chat-answer-model-notice.png")

        await notice.get_by_role("button", name="안내 닫기").click()
        await expect(notice).to_have_count(0)
        await page.reload()
        await expect(page.get_by_role("textbox", name="질문")).to_be_visible()
        await expect(notice).to_have_count(0)

        second = await context.new_page()
        await second.goto(chat_url)
        second_notice = second.get_by_role("note", name="답변 모델 안내")
        await expect(second_notice).to_be_visible()
        await second_notice.get_by_role("button", name="다시 보지 않기").click()
        await expect(second_notice).to_have_count(0)

        third = await context.new_page()
        await third.goto(chat_url)
        await expect(third.get_by_role("textbox", name="질문")).to_be_visible()
        await expect(third.get_by_role("note", name="답변 모델 안내")).to_have_count(0)
        await browser.close()
