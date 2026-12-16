"""
별도 DB/버킷의 실제 HTTPS·Chromium·RapidOCR worker로 업로드/페이지/원본/표/오류를 검사한다.

로그인은 테스트 전용 계정으로 한다. 추적·비디오·비밀번호 저장은 하지 않는다. 스크린샷에는 합성
문서만 포함한다.
"""

import asyncio
import hashlib
import json
import os
import re
import ssl
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from playwright.async_api import (
    Error,
    Locator,
    Page,
    Request,
    async_playwright,
    expect,
)

from api.services.recognition import prepare_result
from tests.fixtures.accounts import admin_client, create_member, create_project
from tests.fixtures.documents import make_docx
from tests.fixtures.pdf import make_ocr_pdf, make_pdf
from tests.fixtures.reading import reading_fixture
from tests.fixtures.recognition import recognition_fixture
from tests.unit.test_word_spacing import spacing_document
from worker.spacing_recognition import SpacingChoice, SpacingReport, update_spacing_targets

WEB = "https://proxy-test:8443"
# 처리가 끝난 행의 상태 표시. 검토 사유가 있으면 "검토 필요", 없으면 "완료"다.
FINISHED_LABEL = re.compile("완료|검토 필요")
# 분석 결과 화면의 보기 모듈(루트 요소의 folqenaViewer)에 합성 결과를 넣는 스크립트.
SHOW_PAYLOAD = """payload => {
    const v = document.querySelector('.analysis-viewer').folqenaViewer;
    v.showPreview(v.current().document, payload);
}"""

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_BROWSER") != "1", reason="isolated Docker browser required"
    ),
]


@pytest.mark.asyncio
async def test_word_spacing_displays_previous_text_and_glyph_score() -> None:
    """
    합성 공백 보완의 이전 문구·글자 모델 점수와 동일 실제 줄 박스를 표시한다.

    :return: 없음.
    """

    document, recognition = spacing_document()
    line = recognition.selected_lines[0]
    previous = line.model_copy(deep=True)
    line.text = "한국어 문서 인식 확인"
    line.selection_reason = "independent_spacing_consensus"
    update_spacing_targets(document, recognition)
    report = SpacingReport(
        calls=1,
        model_verified=True,
        choices=[
            SpacingChoice(
                previous_line=previous,
                independent_text=line.text,
                selected_text=line.text,
            )
        ],
    )
    payload = json.loads(
        prepare_result(
            json.dumps(
                {
                    "schema_version": 3,
                    "parser": {"name": "synthetic", "version": "1"},
                    "document": document.export_to_dict(),
                    "recognition": recognition.model_dump(mode="json"),
                    "structure": {"word_spacing": report.model_dump(mode="json")},
                    "quality": {"status": "needs_review", "issues": [], "low_confidence_lines": 0},
                }
            ).encode()
        )
    )

    async with async_playwright() as tool:
        browser = await tool.chromium.launch()
        page = await browser.new_page(ignore_https_errors=True)
        await open_project(page)
        await upload_in_browser(page, f"word-spacing-{uuid4()}.pdf", make_pdf(pages=2))
        async with page.expect_response("**/preview"):
            await page.evaluate(
                SHOW_PAYLOAD,
                payload,
            )

        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        card = page.locator("#extracted-items .text-item")
        await expect(card).to_have_count(1)
        await expect(card).to_contain_text("OCR 신뢰도 93.0% · 공백 별도 확인")
        await expect(card).to_contain_text("공백 보완 전: 한국어문서인식확인")
        await expect(page.locator("#source-overlay polygon")).to_have_count(1)
        await page.locator("#reading-mode").select_option("lines")
        await expect(page.locator("#reading-content")).to_contain_text("한국어 문서 인식 확인")
        await page.locator("#reading-content button.reading-line").click()
        await expect(page.locator("#source-overlay polygon.selected")).to_have_count(1)
        assert not await page.page_errors()
        await page.locator("#preview").screenshot(path="/artifacts/word-spacing-evidence.png")
        await browser.close()


@pytest.fixture(autouse=True)
def isolated_browser_target() -> None:
    """
    브라우저 검사에서도 고정된 별도 DB/bucket만 허용한다.

    :return: 없음.
    :raises RuntimeError: 문서 테스트 전용 대상이 아닌 경우.
    """

    if (
        os.environ.get("DB_NAME") != "folqena_documents_test"
        or os.environ.get("S3_BUCKET") != "folqena-documents-test"
    ):
        raise RuntimeError("BROWSER_TEST_TARGET_REFUSED")


async def browser_login(page: Page, login_id: str, password: str) -> None:
    """
    로그인 화면에서 로그인하고 프로젝트 목록이 보일 때까지 기다린다.
    비밀번호는 실패 로그에 넣지 않는다.

    :param page: 화면을 연 브라우저 페이지.
    :param login_id: 로그인 ID.
    :param password: 비밀번호.
    :return: 없음.
    :raises AssertionError: 로그인 입력 UI를 쓸 수 없는 경우.
    """

    try:
        await page.get_by_label("로그인 ID").fill(login_id)
        await page.get_by_label("비밀번호").fill(password)
    except Error:
        raise AssertionError("BROWSER_LOGIN_INPUT_FAILED") from None

    await page.get_by_role("button", name="로그인").click()
    await expect(page.get_by_role("heading", name="프로젝트", exact=True)).to_be_visible()


async def open_project(page: Page, role: str = "admin") -> str:
    """
    새 프로젝트와 그 역할의 새 사용자를 API로 만들고, 브라우저로 로그인해 파일 화면을 연다.

    :param page: 브라우저 페이지.
    :param role: 사용자 역할.
    :return: 프로젝트 ID.
    """

    async with admin_client() as admin:
        project_id = await create_project(admin, "browser")
        login_id, password = await create_member(admin, project_id, role)

    await page.goto(f"{WEB}/")
    await browser_login(page, login_id, password)
    await page.goto(f"{WEB}/projects/{project_id}/files")
    await expect(page.get_by_role("navigation", name="프로젝트 메뉴")).to_be_visible()

    return project_id


async def upload_in_browser(page: Page, filename: str, content: bytes) -> str:
    """
    파일 화면에서 실제 파일 선택과 업로드 버튼으로 등록하고, 완료되면 분석 결과 화면을 연다.

    :param page: 프로젝트 화면을 연 Chromium 페이지.
    :param filename: 합성 표시 이름.
    :param content: 합성 문서 bytes.
    :return: API가 반환한 문서 식별자.
    """

    await page.get_by_role("link", name="파일", exact=True).click()
    await page.locator("#document-file").set_input_files(
        {"name": filename, "mimeType": "application/octet-stream", "buffer": content}
    )

    async with page.expect_response("**/documents?filename=*") as pending:
        await page.get_by_role("button", name="업로드", exact=True).click()

    response = await pending.value
    assert response.status == 202
    item = await response.json()
    row = document_row(page, filename)
    await expect(row).to_contain_text(FINISHED_LABEL, timeout=150000)
    await row.get_by_role("link", name="분석 결과", exact=True).click()
    await expect(page.locator("#preview")).to_be_visible()
    # 기존 검수 회귀는 접힌 진단 패널을 열어 검사하고 본문 검사는 별도로 수행한다.
    await page.locator("#diagnostics").evaluate("element => element.open = true")

    return str(item["id"])


def document_row(page: Page, filename: str) -> Locator:
    """
    파일 목록에서 그 이름의 행을 찾는다.

    :param page: 파일 화면을 연 페이지.
    :param filename: 파일 이름.
    :return: 행 locator.
    """

    return page.locator("#documents tbody tr").filter(has_text=filename)


@pytest.mark.asyncio
async def test_browser_login_files_analysis_and_download() -> None:
    """
    실제 Chromium에서 로그인 실패·성공, 업로드→분석 결과(페이지·이전/다음·영역·HTML escaping)→
    원본 다운로드→다시 처리→삭제·복원→여러 파일 삭제, 조회자 권한, 모바일 폭,
    로그아웃 뒤 쿠키·저장소 정리를 확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        context = await browser.new_context(ignore_https_errors=True, accept_downloads=True)
        page = await context.new_page()
        async with httpx.AsyncClient(
            verify=ssl.create_default_context(cafile="/run/test-ca.crt"), trust_env=False
        ) as api:
            response = await api.get(f"{WEB}/health")
            assert response.json() == {"status": "ok"}

        await page.goto(f"{WEB}/")
        await page.get_by_label("로그인 ID").fill("no-such-user")
        await page.get_by_label("비밀번호").fill("wrong-password-1")
        await page.get_by_role("button", name="로그인").click()
        await expect(page.get_by_role("alert")).to_contain_text("INVALID_CREDENTIALS")

        project_id = await open_project(page)
        # 사용량: 관리자 역할이면 탭이 보이고 기간 집계를 읽는다.
        async with page.expect_response("**/usage?days=30") as usage_reply:
            await page.get_by_role("link", name="사용량", exact=True).click()

        assert (await usage_reply.value).status == 200
        # 시스템 관리자가 아니면 답변 모델 관리 메뉴가 없다.
        await expect(page.get_by_role("link", name="답변 모델")).to_have_count(0)

        content = make_pdf()
        filename = f"{uuid4()} <img src=x onerror=alert(1)>.pdf"
        document_id = await upload_in_browser(page, filename, content)
        await expect(page.locator("#preview-title")).to_have_text(filename)
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        await expect(page.locator("#extracted-items")).to_contain_text("PDF page 1 value 0")
        assert await page.locator("img[src=x]").count() == 0
        await page.locator("#source-overlay rect").first.click()
        await expect(page.locator("#extracted-items .selected")).to_have_count(1)
        # 이전·다음 버튼으로 쪽을 옮긴다. 첫 쪽에서는 이전, 끝 쪽에서는 다음이 꺼진다.
        await expect(page.get_by_role("button", name="이전 페이지")).to_be_disabled()
        await page.get_by_role("button", name="다음 페이지").click()
        await expect(page.locator("#page-select")).to_have_value("2")
        await expect(page.get_by_role("button", name="다음 페이지")).to_be_disabled()
        await page.get_by_role("button", name="이전 페이지").click()
        await expect(page.locator("#page-select")).to_have_value("1")
        await expect(page.locator("#extracted-items")).to_contain_text("PDF page 1 value 0")
        await page.locator("#page-select").select_option("2")
        await expect(page.locator("#extracted-items")).to_contain_text("PDF page 2 value 0")
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        await expect(page.locator("#page-raster")).to_have_attribute(
            "alt", f"{filename} 원본 2페이지"
        )
        await page.screenshot(path="/artifacts/pdf-desktop.png", full_page=True)

        await page.get_by_role("link", name="파일", exact=True).click()
        row = document_row(page, filename)
        async with page.expect_download() as pending:
            await row.get_by_role("link", name="원본", exact=True).click()

        download = await pending.value
        path = await download.path()
        assert path is not None
        assert (
            hashlib.sha256(await asyncio.to_thread(Path(path).read_bytes)).digest()
            == hashlib.sha256(content).digest()
        )
        assert download.suggested_filename == f"{document_id}.pdf"
        # 다시 처리는 새 문서를 만들지 않고 같은 문서를 다시 대기시킨다.
        async with page.expect_response(f"**/documents/{document_id}/reprocess") as retried:
            await row.get_by_role("button", name="다시 처리", exact=True).click()

        retried_response = await retried.value
        assert retried_response.status == 202
        reprocessed = await retried_response.json()
        assert reprocessed["id"] == document_id
        assert reprocessed["status"] == "queued"
        await expect(row).to_contain_text(FINISHED_LABEL, timeout=150000)

        # 삭제: 확인 대화상자에서 "검색 데이터도 삭제"를 끈 채로 삭제해 검색 데이터를 보존한다.
        await row.get_by_role("button", name="삭제", exact=True).click()
        dialog = page.get_by_role("dialog")
        await expect(dialog).to_contain_text("파일을 삭제할까요?")
        await expect(dialog.get_by_label("검색 데이터도 삭제")).not_to_be_checked()
        removal_url = f"**/documents/{document_id}?remove_search_data=*"
        async with page.expect_response(removal_url) as removal:
            await dialog.get_by_role("button", name="삭제", exact=True).click()

        removed = await removal.value
        assert removed.status == 200
        assert "remove_search_data=false" in removed.url
        assert (await removed.json())["search_data_removed"] is False
        await expect(document_row(page, filename)).to_have_count(0)

        await page.get_by_label("삭제한 파일 보기").check()
        deleted_row = document_row(page, filename)
        await expect(deleted_row).to_contain_text("검색 데이터 보존")
        async with page.expect_response(f"**/documents/{document_id}/restore") as restoring:
            await deleted_row.get_by_role("button", name="복원", exact=True).click()

        assert (await restoring.value).status == 200
        await page.get_by_label("삭제한 파일 보기").uncheck()
        await expect(document_row(page, filename)).to_have_count(1)

        # 여러 파일 삭제: 두 번째 파일을 올리고(분석을 기다리지 않음) 두 행을 골라 한 번에 삭제한다.
        second = f"bulk-{uuid4()}.pdf"
        await page.locator("#document-file").set_input_files(
            {"name": second, "mimeType": "application/octet-stream", "buffer": make_pdf()}
        )
        await page.get_by_role("button", name="업로드", exact=True).click()
        await expect(document_row(page, second)).to_have_count(1)
        await expect(page.get_by_role("button", name="선택 삭제")).to_be_disabled()
        await page.get_by_label(f"{filename} 고르기").check()
        await page.get_by_label(f"{second} 고르기").check()
        await page.get_by_role("button", name="선택 삭제 (2)").click()
        dialog = page.get_by_role("dialog")
        await expect(dialog).to_contain_text("파일 2개를 삭제할까요?")
        await dialog.get_by_role("button", name="삭제", exact=True).click()
        await expect(page.get_by_text("파일 2개를 삭제했습니다.")).to_be_visible()
        await expect(document_row(page, filename)).to_have_count(0)
        await expect(document_row(page, second)).to_have_count(0)
        await page.get_by_label("삭제한 파일 보기").check()
        await expect(document_row(page, filename)).to_have_count(1)
        await expect(document_row(page, second)).to_have_count(1)
        # 삭제한 파일 보기에는 고르기 칸이 없다.
        await expect(page.get_by_label(f"{second} 고르기")).to_have_count(0)
        await page.get_by_label("삭제한 파일 보기").uncheck()
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path="/artifacts/files-mobile.png", full_page=True)
        assert await page.evaluate(
            "() => document.documentElement.scrollWidth <= window.innerWidth"
        )

        # 좁은 화면에서는 위쪽 메뉴 버튼으로 사이드바를 열어 로그아웃한다.
        await page.get_by_role("button", name="메뉴 열기").click()
        await page.get_by_role("button", name="로그아웃").click()
        await expect(page.get_by_role("button", name="로그인")).to_be_visible()
        assert await page.evaluate("() => localStorage.length + sessionStorage.length") == 0
        assert not await context.cookies()
        await page.goto(f"{WEB}/projects/{project_id}/files")
        await expect(page.get_by_role("button", name="로그인")).to_be_visible()
        assert not await page.page_errors()

        # 조회자는 업로드·삭제를 볼 수 없다.
        viewer_page = await context.new_page()
        await open_project(viewer_page, "viewer")
        await expect(viewer_page.get_by_role("heading", name="파일 업로드")).to_have_count(0)
        await expect(viewer_page.get_by_role("link", name="구성원")).to_have_count(0)
        await browser.close()


@pytest.mark.asyncio
async def test_browser_mixed_ocr_and_docx_table() -> None:
    """
    실제 OCR 혼합 PDF의 본문/이미지 영역·신뢰도와 DOCX 표의 0/빈 값·페이지 없음·입력 오류를
    확인한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        page = await browser.new_page(ignore_https_errors=True)
        await open_project(page)
        await upload_in_browser(page, f"mixed-{uuid4()}.pdf", make_ocr_pdf(mixed=True))
        await expect(page.locator("#extracted-items")).to_contain_text("SCANNED DOCUMENT 2026")
        await expect(page.locator("#extracted-items")).to_contain_text("OCR 신뢰도")
        await expect(page.locator("#accuracy-summary")).to_contain_text("평균 OCR 신뢰도")
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        await page.screenshot(path="/artifacts/mixed-ocr.png", full_page=True)
        await upload_in_browser(page, f"table-{uuid4()}.docx", make_docx())
        await expect(page.locator("#page-select")).to_contain_text("페이지 정보 없음")
        # 표는 셀 격자 대신 인식 글자를 행 순서 텍스트로 보여 준다(DOCX는 원본 이미지가 없다).
        table_text = page.locator("#reading-content .table-text")
        await expect(table_text).to_contain_text("count")
        await expect(table_text).to_contain_text("0")
        await expect(page.locator("#reading-content table")).to_have_count(0)
        await expect(page.locator("#reading-content .table-crop")).to_have_count(0)
        await expect(page.locator("#page-image")).to_be_hidden()
        text_box = await page.locator("#extracted-items").bounding_box()
        viewer_box = await page.locator(".viewer").bounding_box()
        assert text_box is not None and viewer_box is not None
        assert text_box["width"] >= viewer_box["width"] - 3
        await page.screenshot(path="/artifacts/docx-table.png", full_page=True)
        await page.get_by_role("link", name="파일", exact=True).click()
        await page.locator("#document-file").set_input_files(
            {"name": "fake.pdf", "mimeType": "application/pdf", "buffer": b"not PDF"}
        )
        await page.get_by_role("button", name="업로드", exact=True).click()
        await expect(page.get_by_role("alert")).to_contain_text("UNSUPPORTED_FILE_TYPE")
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_browser_preview_independent_scroll_and_zoom() -> None:
    """
    실제 Chromium에서 긴 합성 항목 목록의 독립 스크롤·큰 이미지·확대와 모바일 폭,
    문서 참조로 강조하기(채팅 인용)를 검증한다.

    레이아웃용 120항목은 브라우저에서 복제한 합성 데이터로 OCR 정확도 검사와 구분한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        page = await browser.new_page(
            ignore_https_errors=True, viewport={"width": 1600, "height": 1100}
        )
        await open_project(page)
        await upload_in_browser(page, f"layout-{uuid4()}.pdf", make_pdf())
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                const template = payload.document.texts[0];
                payload.document.texts = Array.from({length: 120}, (_, index) => ({
                    ...template, self_ref: `#/texts/${index}`,
                    text: `합성 항목 ${index + 1}: 긴 내용과 숫자 2026을 확인합니다.`,
                }));
                payload.ocr = {items: payload.document.texts.map((entry, index) => ({
                    ref: entry.self_ref, confidence: index % 2 ? 0.987 : 0.432,
                }))};
                v.showPreview(v.current().document, payload);
            }"""
        )
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        await page.locator(".viewer").scroll_into_view_if_needed()
        image_box = await page.locator(".image-pane").bounding_box()
        items_box = await page.locator(".items-pane").bounding_box()
        assert image_box is not None and items_box is not None
        assert image_box["width"] >= 750
        assert items_box["width"] >= 400
        await expect(page.locator(".confidence").first).to_have_text("OCR 신뢰도 43.2%")
        await expect(page.locator(".confidence").nth(1)).to_have_text("OCR 신뢰도 98.7%")
        window_y = await page.evaluate("window.scrollY")
        await page.evaluate(
            "document.querySelector('.analysis-viewer').folqenaViewer.selectSource(110)"
        )
        assert await page.locator("#extracted-items").evaluate("element => element.scrollTop") > 0
        assert await page.evaluate("window.scrollY") == window_y
        assert await page.locator(".image-pane").bounding_box() == image_box
        # 채팅 인용의 문서 참조로 본문 블록·인식 항목을 강조하고 본문 패널만 그 블록으로 스크롤한다.
        await page.locator("#reading-content").evaluate("element => { element.scrollTop = 0; }")
        focused = await page.evaluate(
            "document.querySelector('.analysis-viewer').folqenaViewer"
            ".focusReferences(['#/texts/100'])"
        )
        assert focused is True
        focused_block = page.locator("#reading-content .reading-block.selected")
        await expect(focused_block).to_have_count(1)
        await expect(focused_block).to_contain_text("합성 항목 101")
        await expect(page.locator("#extracted-items .text-item.selected")).to_have_count(1)
        assert await page.locator("#reading-content").evaluate("element => element.scrollTop") > 0
        assert await page.evaluate("window.scrollY") == window_y
        missing = await page.evaluate(
            "document.querySelector('.analysis-viewer').folqenaViewer"
            ".focusReferences(['#/texts/999'])"
        )
        assert missing is False
        await expect(page.locator("#reading-content .reading-block.selected")).to_have_count(0)
        await page.locator("#preview-zoom").select_option("200")
        assert await page.locator("#image-viewport").evaluate(
            "element => element.scrollWidth > element.clientWidth"
        )
        await page.locator("#preview-zoom").select_option("100")
        await page.locator(".viewer").screenshot(path="/artifacts/preview-wide-scroll.png")
        await page.set_viewport_size({"width": 390, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        await page.locator(".viewer").screenshot(path="/artifacts/preview-mobile-scroll.png")
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                payload.document.texts = [payload.document.texts[0]];
                payload.document.texts[0].text = 'PUBLIC TITLE';
                const source = payload.document.texts[0].prov[0];
                payload.quality = {status: 'needs_review', low_confidence_lines: 0,
                    issues: [{code: 'OCR_RECOGNITION_CHANGED',
                        page_no: source.page_no, bbox: source.bbox}]};
                v.showPreview(v.current().document, payload);
            }"""
        )
        await expect(page.locator("#source-overlay rect")).to_have_count(1)
        await page.locator("#source-overlay rect").click()
        await expect(page.locator("#extracted-items .selected")).to_contain_text("PUBLIC TITLE")
        await expect(page.locator("#extracted-items .text-item")).to_have_count(1)
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                const cell = {row_span: 1, col_span: 1,
                    start_row_offset_idx: 0, end_row_offset_idx: 1,
                    start_col_offset_idx: 0, end_col_offset_idx: 1};
                const first = {l: 50, t: 30, r: 150, b: 60, coord_origin: 'TOPLEFT'};
                const second = {...first, l: 150, r: 300};
                payload.document.texts = [];
                payload.document.tables = [{self_ref: '#/tables/0', label: 'table',
                    prov: [{page_no: 1, bbox: {...first, r: 300}}],
                    data: {num_rows: 1, num_cols: 2, table_cells: [
                        {...cell, text: 'FIELD', bbox: first},
                        {...cell, start_col_offset_idx: 1, end_col_offset_idx: 2,
                            text: 'SYNTHETIC-42', bbox: second}]} }];
                payload.quality = {status: 'passed', issues: [], low_confidence_lines: 0};
                payload.ocr = {items: [{ref: '#/tables/0/data/table_cells/0',
                    source: 'native_text', confidence: null}]};
                v.showPreview(v.current().document, payload);
            }"""
        )
        await page.locator("#preview-mode").select_option("table")
        await expect(page.locator("#source-overlay rect")).to_have_count(2)
        await expect(page.locator("#extracted-items .text-item")).to_have_count(2)
        await expect(page.locator("#extracted-items .text-item").nth(0)).to_contain_text("FIELD")
        await expect(page.locator("#extracted-items .text-item").nth(1)).to_contain_text(
            "SYNTHETIC-42"
        )
        await expect(page.locator("#extracted-items .confidence").first).to_have_text(
            "내장 텍스트(OCR 미사용)"
        )
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                const ref = '#/tables/0/data/table_cells/1';
                const bbox = payload.document.tables[0].data.table_cells[1].bbox;
                payload.ocr.items.push({ref, confidence: 0.78, source: 'cell_ocr'});
                payload.quality = {status: 'needs_review', low_confidence_lines: 1,
                    summary: {policy_issues: 1, content_issues: 2, affected_items: 1},
                    pages: [{page_no: 1, content_issues: 2}],
                    issues: [
                        {code: 'DOCUMENT_STRUCTURE_REVIEW', category: 'policy', page_no: 1},
                        {code: 'OCR_LOW_CONFIDENCE', ref, page_no: 1, bbox},
                        {code: 'OCR_PUNCTUATION_UNBALANCED', ref, page_no: 1,
                            bbox: {...bbox, l: bbox.l + 1}},
                    ]};
                v.showPreview(v.current().document, payload);
            }"""
        )
        # 검토 경고·사유·필터는 보이지 않고, 항목에는 OCR 신뢰도만 표시한다.
        await expect(page.locator("#quality-warning")).to_have_count(0)
        await page.locator("#preview-mode").select_option("table")
        await expect(page.locator("#extracted-items .review-note")).to_have_count(0)
        await expect(page.locator("#extracted-items .confidence").nth(1)).to_have_text(
            "OCR 신뢰도 78.0%"
        )
        await expect(page.locator("#extracted-items .text-item")).to_have_count(2)
        await expect(page.locator("#source-overlay rect")).to_have_count(2)
        await page.locator(".viewer").screenshot(path="/artifacts/preview-table-cells.png")
        assert not await page.page_errors()
        # 나뉜 표의 일부 행만 인용하면(셀 참조) 표 전체가 아니라 그 행 줄만 강조한다.
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                delete payload.reading;
                const prov = [{page_no: 1, bbox: {l: 5, t: 5, r: 200, b: 120,
                    coord_origin: 'TOPLEFT'}}];
                const cells = [];
                for (let row = 0; row < 5; row += 1) {
                    for (let col = 0; col < 2; col += 1) {
                        cells.push({text: `합성 셀 ${row}-${col}`, row_span: 1, col_span: 1,
                            start_row_offset_idx: row, end_row_offset_idx: row + 1,
                            start_col_offset_idx: col, end_col_offset_idx: col + 1,
                            bbox: {l: 10 + col * 60, t: 10 + row * 20, r: 60 + col * 60,
                                b: 25 + row * 20, coord_origin: 'TOPLEFT'}});
                    }
                }
                payload.document.texts = [];
                payload.document.tables = [{self_ref: '#/tables/0', label: 'table', prov,
                    data: {num_rows: 5, num_cols: 2, table_cells: cells}}];
                v.showPreview(v.current().document, payload);
                v.focusReferences(['#/tables/0', '#/tables/0/data/table_cells/6',
                    '#/tables/0/data/table_cells/7']);
            }"""
        )
        table_block = page.locator("#reading-content .reading-block.reading-table")
        await expect(table_block).to_have_class(re.compile("selected-part"))
        await expect(table_block).not_to_have_class(re.compile(r"(^|\s)selected(\s|$)"))
        cited_rows = page.locator("#reading-content [data-table-row].selected")
        await expect(cited_rows).to_have_count(1)
        await expect(cited_rows).to_have_text("합성 셀 3-0 · 합성 셀 3-1")
        # 레이아웃 보기는 표가 영역 하나라, 인용한 셀 두 개만 원본 위에 따로 그린다.
        await expect(page.locator("#preview-mode")).to_have_value("layout")
        await expect(page.locator("#source-overlay .cited-cell")).to_have_count(2)
        whole_table_boxes = page.locator("#source-overlay .source-box.selected:not(.cited-cell)")
        await expect(whole_table_boxes).to_have_count(0)

        # 답변 글을 함께 주면 인용한 칸 가운데 답변과 값이 같은 칸만 따로 빨갛게 표시한다.
        # 인용하지 않은 행의 같은 값(9번 칸)과 연도(2023)는 표시하지 않는다.
        answer = "6월 금액은 1,443,510원입니다(2023년 기준). [S1]"
        await page.evaluate(
            """answer => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                const cells = payload.document.tables[0].data.table_cells;
                cells[7].text = '1,443,510';
                cells[9].text = '1,443,510';
                cells[6].text = '2023';
                cells[0].text = '구분';
                cells[1].text = '그랜저 하이브리드';
                v.showPreview(v.current().document, payload);
                v.focusReferences(['#/tables/0', '#/tables/0/data/table_cells/6',
                    '#/tables/0/data/table_cells/7'], answer);
            }""",
            answer,
        )
        answer_cells = page.locator("#source-overlay .answer-cell")
        await expect(answer_cells).to_have_count(1)
        await expect(answer_cells).to_have_attribute("x", "70")
        answer_rows = page.locator("#reading-content [data-table-row].answer-value")
        await expect(answer_rows).to_have_text(["2023 · 1,443,510"])
        await expect(page.locator("#answer-value-note")).to_be_visible()
        # 표 전체를 인용한 출처(셀 참조 없음, 예전 색인)는 표의 모든 칸에서 찾는다.
        await page.evaluate(
            """answer => document.querySelector('.analysis-viewer').folqenaViewer
                .focusReferences(['#/tables/0'], answer)""",
            answer,
        )
        await expect(answer_cells).to_have_count(2)
        # 글자 칸은 칸 글자 전체(공백 무시)가 답변에 그대로 있을 때 맞는다.
        # 4자 미만 칸("구분")은 뺀다.
        await page.evaluate(
            """() => document.querySelector('.analysis-viewer').folqenaViewer
                .focusReferences(['#/tables/0'], '모델은 그랜저하이브리드입니다. 구분 [S1]')"""
        )
        await expect(answer_cells).to_have_count(1)
        await expect(answer_rows).to_have_text(["구분 · 그랜저 하이브리드"])
        # 날짜·전화번호는 전체가 같을 때만 맞고, 금액은 소수점 끝의 0을 빼고 비교한다.
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                const texts = ['2023-12-31', '2023.12.01', '010-1234-5678', '1234',
                    '1,443,510', '5,678', '2023.10', '2023.1', '98.5', '2023'];
                payload.document.tables[0].data.table_cells.forEach((cell, index) => {
                    cell.text = texts[index];
                });
                v.showPreview(v.current().document, payload);
                v.focusReferences(['#/tables/0'],
                    '2023.12.31 기준 1,443,510.00원, 문의 010-1234-5678, 2023.10 시행 [S1]');
            }"""
        )
        await expect(answer_cells).to_have_count(4)
        await expect(answer_rows).to_have_text(
            [
                "2023-12-31 · 2023.12.01",
                "010-1234-5678 · 1234",
                "1,443,510 · 5,678",
                "2023.10 · 2023.1",
            ]
        )
        # 답변 글이 없으면(근거 문단만 보인 답변 등) 표시와 안내가 없다.
        await page.evaluate(
            """() => document.querySelector('.analysis-viewer').folqenaViewer
                .focusReferences(['#/tables/0'])"""
        )
        await expect(answer_cells).to_have_count(0)
        await expect(answer_rows).to_have_count(0)
        await expect(page.locator("#answer-value-note")).to_be_hidden()
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_table_review_never_adds_page_sized_detection_on_three_pages() -> None:
    """
    세 페이지 모두 표 전체 경고를 설명으로 표시하고 실제 셀 두 개의 좌표만 유지한다.

    합성 표 경고는 브라우저에 주입하며 OCR 정확도 검증과 구분한다.

    :return: 없음.
    """

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        page = await browser.new_page(ignore_https_errors=True)
        await open_project(page)
        await upload_in_browser(page, f"table-review-{uuid4()}.pdf", make_pdf(pages=3))
        await page.evaluate(
            """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                payload.document.texts = [];
                payload.document.tables = [1, 2, 3].map(page_no => {
                    const size = payload.document.pages[page_no].size;
                    const bbox = {l: 0, t: 0, r: size.width, b: size.height,
                        coord_origin: 'TOPLEFT'};
                    return {self_ref: `#/tables/${page_no - 1}`, label: 'table',
                        prov: [{page_no, bbox}], data: {num_rows: 1, num_cols: 2,
                            table_cells: [0, 1].map(column => ({text: `FIELD ${column}`,
                                start_row_offset_idx: 0, end_row_offset_idx: 1,
                                start_col_offset_idx: column, end_col_offset_idx: column + 1,
                                bbox: {...bbox, l: 50 + column * 100, r: 150 + column * 100,
                                    t: 30, b: 60}}))}};
                });
                payload.ocr = {items: []};
                payload.quality = {status: 'needs_review', low_confidence_lines: 0,
                    issues: payload.document.tables.map(table => ({
                        code: 'TABLE_STRUCTURE_UNRESOLVED', ref: table.self_ref,
                        ...table.prov[0]}))};
                payload.quality.issues.push(structuredClone(payload.quality.issues[0]));
                v.showPreview(v.current().document, payload);
            }"""
        )
        await page.locator("#preview-mode").select_option("table")
        for number in (1, 2, 3):
            await page.locator("#page-select").select_option(str(number))
            await expect(page.locator("#extracted-items .text-item")).to_have_count(2)
            await expect(page.locator("#source-overlay rect")).to_have_count(2)
            await expect(page.locator("#extracted-items .table-review")).to_have_count(0)
            # 미리보기 렌더는 동시 1개라, 이 페이지 이미지가 뜬 뒤 다음 페이지로 넘긴다.
            await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)

        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        await page.locator(".viewer").screenshot(
            path="/artifacts/preview-table-structure-notice.png"
        )
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_original_lines_and_cells_switch_without_image_request() -> None:
    """
    기존 결과의 실제 줄/내장 텍스트와 셀 경계를 분리하고 보기 전환의 재요청을 막는다.

    :return: 없음.
    """

    requests: list[str] = []

    def record_preview_request(request: Request) -> None:
        """
        합성 문서의 미리보기 요청 경로만 기록하고 인증 헤더는 읽지 않는다.

        :param request: Chromium 요청 객체.
        :return: 없음.
        """

        if request.url.endswith("/preview"):
            requests.append(request.url)

    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        page = await browser.new_page(ignore_https_errors=True)
        page.on("request", record_preview_request)
        await open_project(page)
        await upload_in_browser(page, f"layers-{uuid4()}.pdf", make_pdf(pages=1))
        async with page.expect_response("**/preview"):
            await page.evaluate(
                """() => {
                const v = document.querySelector('.analysis-viewer').folqenaViewer;
                    const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                    payload.document.texts = [];
                    const size = payload.document.pages[1].size;
                    payload.document.tables = [{self_ref: '#/tables/0', label: 'table',
                        prov: [{page_no: 1, bbox: {l: 10, t: 10, r: 500, b: 700,
                            coord_origin: 'TOPLEFT'}}],
                        data: {num_rows: 1, num_cols: 1, table_cells: [{text: 'FINAL CELL',
                            start_row_offset_idx: 0, end_row_offset_idx: 1,
                            start_col_offset_idx: 0, end_col_offset_idx: 1,
                            bbox: {l: 10, t: 10, r: 500, b: 700, coord_origin: 'TOPLEFT'}}]}}];
                    const raw = {index: 0, text: 'RAW OCR LINE', from_ocr: true,
                        confidence: .97, rect: {r_x0: 50, r_y0: 30, r_x1: 150, r_y1: 30,
                            r_x2: 150, r_y2: 60, r_x3: 50, r_y3: 60, coord_origin: 'TOPLEFT'}};
                    const native = {...raw, index: 1, text: 'PDF NATIVE', from_ocr: false,
                        rect: {...raw.rect, r_y0: size.height - 80, r_y1: size.height - 80,
                            r_y2: size.height - 100, r_y3: size.height - 100,
                            coord_origin: 'BOTTOMLEFT'}};
                    payload.structure = {raw_ocr_pages: {1: [raw, native]}};
                    payload.quality = {status: 'passed', issues: []};
                    v.showPreview(v.current().document, payload);
                }"""
            )

        await expect(page.locator("#preview-mode")).to_have_value("original")
        await expect(page.locator("#source-overlay polygon")).to_have_count(2)
        await expect(page.locator("#source-overlay rect")).to_have_count(0)
        await expect(page.locator("#extracted-items")).to_contain_text("RAW OCR LINE")
        await expect(page.locator("#extracted-items")).not_to_contain_text("FINAL CELL")
        await expect(page.locator("#extracted-items")).to_contain_text("OCR 미사용")
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        count = len(requests)
        await page.locator("#preview-zoom").select_option("200")
        await page.locator("#preview-mode").select_option("table")
        await expect(page.locator("#source-overlay rect")).to_have_count(1)
        await expect(page.locator("#extracted-items")).to_contain_text("FINAL CELL")
        await page.locator("#preview-mode").select_option("image")
        await expect(page.locator("#source-overlay .source-box")).to_have_count(0)
        await page.locator("#preview-mode").select_option("original")
        await expect(page.locator("#source-overlay polygon")).to_have_count(2)
        await expect(page.locator("#preview-zoom")).to_have_value("200")
        assert len(requests) == count
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_selected_lines_do_not_use_empty_cell_or_missing_geometry() -> None:
    """
    새 계약의 두 줄·빈 셀·위치 없는 문구를 각각 표시하고 서로의 좌표로 대신 채우지 않는다.

    :return: 없음.
    """

    document, recognition = recognition_fixture()
    async with async_playwright() as browser_tool:
        browser = await browser_tool.chromium.launch()
        page = await browser.new_page(ignore_https_errors=True)
        await open_project(page)
        await upload_in_browser(page, f"selected-{uuid4()}.pdf", make_pdf(pages=1))
        async with page.expect_response("**/preview"):
            await page.evaluate(
                """data => {
                    const v = document.querySelector('.analysis-viewer').folqenaViewer;
                    const payload = structuredClone(v.current().payload);
                    delete payload.reading;
                    payload.schema_version = 3;
                    payload.document = data.document;
                    payload.recognition = data.recognition;
                    payload.quality = {status: 'needs_review', issues: [], low_confidence_lines: 0};
                    v.showPreview(v.current().document, payload);
                }""",
                {
                    "document": document.export_to_dict(),
                    "recognition": recognition.model_dump(mode="json"),
                },
            )

        await expect(page.locator("#preview-mode")).to_have_value("selected")
        await expect(page.locator("#source-overlay polygon")).to_have_count(2)
        await expect(page.locator("#source-overlay rect")).to_have_count(0)
        await expect(page.locator("#extracted-items .text-item")).to_have_count(3)
        await expect(page.locator("#extracted-items")).to_contain_text("UNLOCATED TEXT")
        await expect(page.locator("#extracted-items")).to_contain_text("줄 위치 없음")
        await expect(page.locator("#extracted-items .text-item button").last).to_be_disabled()
        await expect(page.locator("#extracted-items .origin-note")).to_have_count(2)
        # 첫 표시의 원본 이미지(blob URL)가 다 그려진 뒤부터 재요청을 센다.
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        await page.locator("#preview-zoom").select_option("200")
        await page.locator(".related-structure").first.click()
        await expect(page.locator("#preview-mode")).to_have_value("table")
        await expect(page.locator("#extracted-items .text-item.selected")).to_have_count(1)
        await expect(page.locator("#source-overlay rect.selected")).to_have_count(1)
        await page.locator(".related-lines").click()
        await expect(page.locator("#preview-mode")).to_have_value("selected")
        await expect(page.locator("#extracted-items .text-item.selected")).to_have_count(2)
        await expect(page.locator("#source-overlay polygon.selected")).to_have_count(2)
        await expect(page.locator("#preview-zoom")).to_have_value("200")
        # 글꼴 묶음(woff2)은 새 글자가 보일 때 내려받으므로 원본·OCR 재요청 검사에서 뺀다.
        assert not [url for url in requests if not url.endswith(".woff2")]
        await page.locator("#preview-mode").select_option("table")
        await expect(page.locator("#source-overlay rect")).to_have_count(2)
        await expect(page.locator("#extracted-items")).to_contain_text("빈 셀")
        await page.locator("#preview-mode").select_option("selected")
        await expect(page.locator("#source-overlay polygon")).to_have_count(2)
        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        await page.locator(".viewer").screenshot(path="/artifacts/recognition-layers-selected.png")
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_reading_modes_preserve_columns_cells_and_independent_overlay() -> None:
    """
    연속 줄·문단·표/그림 구조와 원본 표시의 독립성·실제 참조 강조를 검사한다.

    합성 구조를 주입하는 화면 검사이며 OCR 정확도 검사가 아니다.

    :return: 없음.
    """

    document, recognition, reading = reading_fixture()
    async with async_playwright() as tool:
        browser = await tool.chromium.launch()
        page = await browser.new_page(
            ignore_https_errors=True, viewport={"width": 1600, "height": 1100}
        )
        await open_project(page)
        await upload_in_browser(page, f"reading-{uuid4()}.pdf", make_pdf(pages=1))
        await expect(page.locator("#reading-content")).to_contain_text("PDF page 1 value 0")
        await page.locator("#diagnostics").evaluate("element => element.open = false")
        async with page.expect_response("**/preview"):
            await page.evaluate(
                """data => {
                    const v = document.querySelector('.analysis-viewer').folqenaViewer;
                    const payload = structuredClone(v.current().payload);
                    payload.schema_version = 3;
                    payload.document = data.document;
                    payload.recognition = data.recognition;
                    payload.reading = data.reading;
                    payload.reading_source = 'stored';
                    payload.quality = {status:'needs_review',issues:[],low_confidence_lines:0};
                    v.showPreview(v.current().document, payload);
                }""",
                {
                    "document": document.export_to_dict(),
                    "recognition": recognition.model_dump(mode="json"),
                    "reading": reading.model_dump(mode="json"),
                },
            )

        await expect(page.locator("#page-raster")).not_to_have_js_property("naturalWidth", 0)
        # 본문 줄 5개 + 표는 줄 대신 행 순서 텍스트(.table-text)로 보인다.
        await expect(page.locator("#reading-content .reading-line")).to_have_count(5)
        await expect(page.locator("#reading-content .table-text")).to_have_count(1)
        await expect(page.locator("#diagnostics")).not_to_have_attribute("open", "")
        # 기본 보기(선택된 텍스트 줄)에서 그림 블록을 누르면 그림 좌표로 영역을 그린다.
        await expect(page.locator("#preview-mode")).to_have_value("selected")
        await page.locator("#reading-content .reading-picture").click()
        picture_box = page.locator("#source-overlay .picture-box")
        await expect(picture_box).to_have_count(1)
        assert await picture_box.evaluate("element => element.getBBox().width > 0")
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        await page.locator("#preview-zoom").select_option("150")
        await page.locator("#reading-mode").select_option("paragraphs")
        paragraph = page.locator("#reading-content .reading-block").filter(
            has_text="FIRST LINE SECOND LINE"
        )
        await expect(paragraph).to_have_count(1)
        await expect(paragraph).not_to_contain_text("RIGHT COLUMN")
        # 표는 셀 격자 없이 행 순서 인식 글자로 보인다.
        await expect(page.locator("#reading-content table")).to_have_count(0)
        await expect(page.locator("#reading-content .table-text")).to_have_count(1)
        # 추출 본문에는 표 이미지를 넣지 않는다(표 모양은 왼쪽 원본에서 본다).
        await expect(
            page.locator("#reading-content img, #reading-content .table-crop")
        ).to_have_count(0)
        await paragraph.click()
        await expect(page.locator("#source-overlay polygon.selected")).to_have_count(2)
        await page.locator("#preview-mode").select_option("layout")
        await expect(page.locator("#reading-mode")).to_have_value("paragraphs")
        await expect(page.locator("#source-overlay rect[data-kind='picture']")).to_have_count(1)
        await expect(page.locator("#source-overlay .layout-label")).to_have_count(6)
        await expect(page.locator("#source-overlay rect[data-kind='paragraph']")).to_have_count(1)
        await paragraph.click()
        await expect(page.locator("#source-overlay rect.selected")).to_have_count(1)
        await expect(page.locator("#reading-content")).to_contain_text(
            "그림 영역(사진·로고·도장 등)"
        )
        # 그림 블록을 누르면 원본에서 위치를 보여 준다. 레이아웃 보기는 기존 그림 영역을 강조하고,
        # 그림 영역이 없는 보기(표·셀 구조)는 그림 좌표로 영역을 따로 그린다.
        picture_block = page.locator("#reading-content .reading-picture")
        await picture_block.click()
        selected_picture = page.locator("#source-overlay rect[data-kind='picture'].selected")
        await expect(selected_picture).to_have_count(1)
        await expect(page.locator("#source-overlay .picture-box")).to_have_count(0)
        await page.locator("#preview-mode").select_option("table")
        await picture_block.click()
        await expect(page.locator("#source-overlay .picture-box")).to_have_count(1)
        await page.locator("#preview-mode").select_option("layout")
        await page.locator("#reading-mode").select_option("structure")
        await expect(page.locator("#reading-content h2")).to_have_text("PUBLIC HEADING")
        await expect(page.locator("#preview-mode")).to_have_value("layout")
        await expect(page.locator("#preview-zoom")).to_have_value("150")
        # 글꼴 묶음(woff2)은 새 글자가 보일 때 내려받으므로 원본·OCR 재요청 검사에서 뺀다.
        assert not [url for url in requests if not url.endswith(".woff2")]
        await page.locator(".viewer").screenshot(path="/artifacts/reading-structure-desktop.png")
        await page.set_viewport_size({"width": 390, "height": 844})
        await expect(page.locator("#reading-content")).to_be_visible()
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await page.locator(".viewer").screenshot(path="/artifacts/reading-structure-mobile.png")
        assert not await page.page_errors()
        await browser.close()


@pytest.mark.asyncio
async def test_table_text_follows_rows_and_columns_without_grid() -> None:
    """
    병합·빈 칸·배열 순서가 섞인 합성 표를 셀 격자 없이 행 순서·열 순서 텍스트로
    보여 주는지 검사한다.

    원본 이미지가 없으면 잘라 보기 영역을 만들지 않는다. 실제 OCR 구조 정확도 검사가 아니다.

    :return: 없음.
    """

    async with async_playwright() as tool:
        browser = await tool.chromium.launch()
        page = await browser.new_page(ignore_https_errors=True)
        project_id = await open_project(page)
        # 없는 문서 경로라도 분석 결과 화면은 보기 모듈을 붙인다(합성 표만 그려 본다).
        await page.goto(f"{WEB}/projects/{project_id}/files/{uuid4()}")
        await expect(page.get_by_role("alert")).to_contain_text("NOT_FOUND")
        await page.evaluate("""() => {
            const v = document.querySelector('.analysis-viewer').folqenaViewer;
            v.preview.hidden = false;
            v.viewer.classList.add('text-only');
            const makeCell = (text, row, column) => ({
                text, start_row_offset_idx: row, start_col_offset_idx: column,
            });
            const table = {self_ref: '#/tables/0', data: {num_rows: 5, num_cols: 4,
                table_cells: [makeCell('RIGHT A', 0, 2), makeCell('MERGED LABEL', 0, 0),
                    makeCell('', 1, 0), makeCell('RIGHT B', 1, 2), makeCell('RIGHT C', 2, 2),
                    makeCell('<b>END</b>', 4, 0)]}};
            v.appendReadingTable(v.readingContent, table, {});
        }""")
        rows = page.locator("#reading-content .table-text p")
        await expect(rows).to_have_text(
            ["MERGED LABEL · RIGHT A", "RIGHT B", "RIGHT C", "<b>END</b>"]
        )
        await expect(page.locator("#reading-content table")).to_have_count(0)
        await expect(page.locator("#reading-content .table-crop")).to_have_count(0)
        assert await page.locator("#reading-content b").count() == 0
        assert not await page.page_errors()
        await browser.close()
