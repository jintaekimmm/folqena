"""
로그인 사용자·프로젝트별 API·Garage·PostgreSQL·실제 worker로 DOCX·PPTX·XLSX 업로드/파싱/취소/격리를
검사한다.
"""

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from io import BytesIO
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import pytest

from tests.fixtures.accounts import api_client, project_client
from tests.fixtures.documents import make_docx, make_rules_docx
from tests.fixtures.hangul import make_hwp, make_hwpx
from tests.fixtures.legacy_office import make_legacy_office
from tests.fixtures.office import make_pptx, make_xlsx
from tests.fixtures.pdf import make_pdf

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TEST_DOCUMENTS") != "1", reason="isolated document stack required"
    ),
]


def client(role: str = "admin") -> AbstractAsyncContextManager[httpx.AsyncClient]:
    """
    새 프로젝트와 그 역할을 가진 새 사용자로 로그인한 클라이언트를 연다.
    부를 때마다 다른 프로젝트다. 기준 주소가 `/api/projects/{id}`라 `/documents`처럼 부른다.

    :param role: 사용자 역할(기본 admin: 삭제·복원까지 검사).
    :return: async with로 여는 클라이언트 컨텍스트.
    """

    return project_client(role)


async def wait_finished(
    api: httpx.AsyncClient, document_id: str, attempts: int = 60
) -> dict[str, object]:
    """
    제한된 시간 동안 작업을 조회하고 종료 상태를 반환한다.

    :param api: 인증된 테스트 HTTP 클라이언트.
    :param document_id: 업로드한 문서 ID.
    :param attempts: 0.5초 간격으로 확인할 최대 횟수.
    :return: 성공/실패/취소 응답.
    """

    for _ in range(attempts):
        response = await api.get(f"/documents/{document_id}")
        assert response.status_code == 200
        body = response.json()

        if body["status"] in ("succeeded", "needs_review", "failed", "cancelled"):
            assert isinstance(body, dict)
            return body

        await asyncio.sleep(0.5)

    raise AssertionError("DOCUMENT_PROCESSING_TIMEOUT")


@pytest.mark.asyncio
async def test_real_upload_parse_original_and_result() -> None:
    """
    HTTP 202 뒤 실제 worker의 텍스트/표 파싱과 원본 checksum·구조화 출처를 확인한다.

    :return: 없음.
    """

    content = make_docx()

    async with client() as api:
        response = await api.post(
            "/documents",
            params={"filename": "한영 합성.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=content,
        )
        assert response.status_code == 202
        document = response.json()
        assert document["job_id"] != document["id"]
        finished = await wait_finished(api, document["id"])
        assert finished["status"] == "succeeded", finished["error_code"]
        assert finished["attempts"] == 1
        original = await api.get(f"/documents/{document['id']}/original")
        assert original.status_code == 200
        assert hashlib.sha256(original.content).hexdigest() == document["checksum"]
        result = await api.get(f"/documents/{document['id']}/result")
        assert result.status_code == 200
        parsed = result.json()
        assert parsed["checksum"] == document["checksum"]
        assert parsed["parser"]["version"] == "2.150.1"
        assert any(
            cell["text"] == "0" for cell in parsed["document"]["tables"][0]["data"]["table_cells"]
        )
        unsupported_preview = await api.get(f"/documents/{document['id']}/pages/1/preview")
        assert unsupported_preview.status_code == 415
        status = await api.get(f"/jobs/{document['job_id']}")
        assert status.json()["status"] == "succeeded"


@pytest.mark.asyncio
async def test_real_pptx_and_xlsx_upload_parse_with_slide_and_sheet_sources() -> None:
    """
    실제 worker가 PPTX(슬라이드 출처, 통과)와 XLSX(시트 출처, 캐시 값 없는 수식으로 검토 필요)를
    변환하고, 매크로 항목이 든 XLSX는 업로드 단계에서 415로 거부하는지 확인한다.

    :return: 없음.
    """

    async with client() as api:
        uploaded: dict[str, dict[str, object]] = {}
        for filename, content in (("분기.pptx", make_pptx()), ("예산.xlsx", make_xlsx())):
            response = await api.post(
                "/documents",
                params={"filename": filename},
                headers={"Idempotency-Key": str(uuid4())},
                content=content,
            )
            assert response.status_code == 202, response.text
            uploaded[filename] = response.json()

        deck = await wait_finished(api, str(uploaded["분기.pptx"]["id"]))
        assert deck["status"] == "succeeded", deck["error_code"]
        deck_result = (await api.get(f"/documents/{deck['id']}/result")).json()
        assert deck_result["office"] == {"format": "pptx", "slides": 2}
        assert {table["prov"][0]["page_no"] for table in deck_result["document"]["tables"]} == {2}

        budget = await wait_finished(api, str(uploaded["예산.xlsx"]["id"]))
        assert budget["status"] == "needs_review"
        assert budget["error_code"] == "OFFICE_REVIEW_REQUIRED"
        budget_result = (await api.get(f"/documents/{budget['id']}/result")).json()
        issue_codes = [issue["code"] for issue in budget_result["quality"]["issues"]]
        assert issue_codes == ["XLSX_FORMULA_CACHED_VALUE_MISSING"]
        assert [sheet["name"] for sheet in budget_result["office"]["sheets"]] == ["예산", "Notes"]

        macro = make_xlsx_with_macro()
        rejected = await api.post(
            "/documents",
            params={"filename": "macro.xlsx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=macro,
        )
        assert rejected.status_code == 415
        assert rejected.json()["detail"]["code"] == "XLSX_FEATURE_NOT_SUPPORTED"


def make_xlsx_with_macro() -> bytes:
    """
    합성 XLSX에 매크로 항목(xl/vbaProject.bin)을 더한 파일을 만든다.

    :return: 매크로 항목이 든 XLSX bytes.
    """

    output = BytesIO()
    with ZipFile(BytesIO(make_xlsx())) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for entry in source.infolist():
            target.writestr(entry, source.read(entry))

        target.writestr("xl/vbaProject.bin", b"synthetic")

    return output.getvalue()


@pytest.mark.asyncio
async def test_reprocess_keeps_same_document_and_reports_same_file() -> None:
    """
    다시 처리가 새 문서를 만들지 않고 같은 문서를 다시 대기·완료시키는지, 진행 중 재요청은 바꾸지
    않는지, 다른 프로젝트는 404인지, 같은 파일 업로드 시 기존 문서를 알리는지 확인한다.

    :return: 없음.
    """

    content = make_docx()

    async with client() as api, client() as other:
        response = await api.post(
            "/documents",
            params={"filename": "reprocess.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=content,
        )
        assert response.status_code == 202
        document = response.json()
        assert (await wait_finished(api, document["id"]))["status"] == "succeeded"
        listed_before = (await api.get("/documents")).json()["total"]

        assert (await other.post(f"/documents/{document['id']}/reprocess")).status_code == 404
        reprocessed = await api.post(f"/documents/{document['id']}/reprocess")
        assert reprocessed.status_code == 202
        assert reprocessed.json()["id"] == document["id"]
        assert reprocessed.json()["status"] in ("queued", "running")
        again = await api.post(f"/documents/{document['id']}/reprocess")
        assert again.status_code == 202 and again.json()["status"] in ("queued", "running")
        finished = await wait_finished(api, document["id"])
        assert finished["status"] == "succeeded" and finished["attempts"] == 1
        assert (await api.get("/documents")).json()["total"] == listed_before

        same_file = await api.post(
            "/documents",
            params={"filename": "reprocess-copy.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=content,
        )
        assert same_file.status_code == 202
        assert document["id"] in same_file.json()["same_file_document_ids"]
        await wait_finished(api, same_file.json()["id"])


@pytest.mark.asyncio
async def test_delete_hides_document_and_restore_brings_it_back() -> None:
    """
    삭제가 원본을 보존한 채 목록·조회·재처리에서 문서를 숨기고 검색 데이터 선택을 기록하는지,
    다른 프로젝트는 삭제·복원하지 못하는지, 복원하면 다시 나타나는지 확인한다.

    :return: 없음.
    """

    async with client() as api, client() as other:
        response = await api.post(
            "/documents",
            params={"filename": "delete.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=make_docx(),
        )
        document = response.json()
        assert (await wait_finished(api, document["id"]))["status"] == "succeeded"
        url = f"/documents/{document['id']}"

        assert (await api.delete(url)).status_code == 422
        assert (await other.delete(url, params={"remove_search_data": "true"})).status_code == 404
        deleted = await api.delete(url, params={"remove_search_data": "false"})
        assert deleted.status_code == 200
        assert deleted.json()["deleted_at"] is not None
        assert deleted.json()["search_data_removed"] is False
        again = await api.delete(url, params={"remove_search_data": "true"})
        assert again.json()["search_data_removed"] is False

        active_ids = [item["id"] for item in (await api.get("/documents")).json()["items"]]
        deleted_ids = [
            item["id"]
            for item in (await api.get("/documents", params={"deleted": "true"})).json()["items"]
        ]
        assert document["id"] not in active_ids and document["id"] in deleted_ids
        assert (await api.get(f"{url}/original")).status_code == 404
        assert (await api.post(f"{url}/reprocess")).status_code == 404
        assert (await api.get(url)).json()["deleted_at"] is not None

        assert (await other.post(f"{url}/restore")).status_code == 404
        restored = await api.post(f"{url}/restore")
        assert restored.status_code == 200
        assert restored.json()["deleted_at"] is None
        assert restored.json()["status"] == "succeeded"
        assert (await api.get(f"{url}/original")).status_code == 200


@pytest.mark.asyncio
async def test_idempotency_and_project_isolation() -> None:
    """
    동시 중복 업로드를 한 문서로 처리하고 다른 프로젝트의 조회·원본·결과·취소를 모두 차단한다.

    :return: 없음.
    """

    content = make_docx()
    key = str(uuid4())

    async with client() as api, client() as other:
        first, repeated = await asyncio.gather(
            *[
                api.post(
                    "/documents",
                    params={"filename": "idempotent.docx"},
                    headers={"Idempotency-Key": key},
                    content=content,
                )
                for _ in range(2)
            ]
        )
        assert first.status_code == repeated.status_code == 202
        document = first.json()
        assert repeated.json()["id"] == document["id"]
        conflict = await api.post(
            "/documents",
            params={"filename": "different.docx"},
            headers={"Idempotency-Key": key},
            content=content,
        )
        assert conflict.status_code == 409

        for suffix in ("", "/original", "/result"):
            assert (await other.get(f"/documents/{document['id']}{suffix}")).status_code == 404

        assert (await other.post(f"/jobs/{document['job_id']}/cancel")).status_code == 404
        second = await other.post(
            "/documents",
            params={"filename": "idempotent.docx"},
            headers={"Idempotency-Key": key},
            content=content,
        )
        assert second.status_code == 202 and second.json()["id"] != document["id"]
        assert (await wait_finished(api, document["id"]))["status"] == "succeeded"
        assert (await wait_finished(other, second.json()["id"]))["status"] == "succeeded"


@pytest.mark.asyncio
async def test_rejects_unauthorized_unsupported_and_oversized_uploads() -> None:
    """
    인증 실패·실제 형식 위장·크기 초과를 저장 전에 거부한다.

    :return: 없음.
    """

    async with client() as api:
        async with api_client(api.base_url) as anonymous:
            assert (await anonymous.get("/documents")).status_code == 401

        invalid = await api.post(
            "/documents",
            params={"filename": "fake.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=b"not a ZIP",
        )
        assert invalid.status_code == 415
        too_large = await api.post(
            "/documents",
            params={"filename": "large.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=b"a" * (5 * 1024 * 1024 + 1),
        )
        assert too_large.status_code == 413


@pytest.mark.asyncio
async def test_cancelled_job_cannot_publish_late_result() -> None:
    """
    실제 실행 중 작업을 취소하고 자식 프로세스 정리 이후에도 결과가 공개되지 않는지 확인한다.

    :return: 없음.
    """

    async with client() as api:
        response = await api.post(
            "/documents",
            params={"filename": "cancel.docx"},
            headers={"Idempotency-Key": str(uuid4())},
            content=make_docx(200),
        )
        assert response.status_code == 202
        document = response.json()
        running = False

        for _ in range(100):
            state = (await api.get(f"/jobs/{document['job_id']}")).json()

            if state["status"] == "running":
                running = True
                break

            await asyncio.sleep(0.1)

        assert running
        cancelled = await api.post(f"/jobs/{document['job_id']}/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
        await asyncio.sleep(3)
        assert (await api.get(f"/jobs/{document['job_id']}")).json()["status"] == "cancelled"
        assert (await api.get(f"/documents/{document['id']}/result")).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("image", [False, True])
async def test_pdf_page_sources_or_explicit_ocr_failure(image: bool) -> None:
    """
    PDF 원본 왕복과 실제 worker의 한영 페이지 출처 또는 OCR 필요 실패를 확인한다.

    :param image: 이미지 포함이면 완료 대신 OCR 필요 실패를 기대한다.
    :return: 없음.
    """

    content = make_pdf(image=image)

    async with client() as api:
        uploaded = await api.post(
            "/documents",
            params={"filename": "synthetic.pdf"},
            headers={"Idempotency-Key": str(uuid4())},
            content=content,
        )
        assert uploaded.status_code == 202
        document = uploaded.json()
        finished = await wait_finished(api, document["id"])
        original = await api.get(f"/documents/{document['id']}/original")
        assert original.content == content
        assert original.headers["Content-Disposition"].endswith('.pdf"')
        result = await api.get(f"/documents/{document['id']}/result")

        if image:
            assert finished["status"] == "failed"
            assert finished["error_code"] == "PDF_OCR_REQUIRED"
            assert finished["attempts"] == 1
            assert result.status_code == 409
            assert (
                await api.get(f"/documents/{document['id']}/pages/1/preview")
            ).status_code == 409
        else:
            assert finished["status"] == "succeeded", finished["error_code"]
            assert result.status_code == 200
            parsed = result.json()
            assert parsed["checksum"] == hashlib.sha256(content).hexdigest()
            assert parsed["parser"]["name"] == "pypdfium2"
            preview = await api.get(f"/documents/{document['id']}/pages/1/preview")
            assert preview.status_code == 200
            assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")
            assert preview.headers["Cache-Control"] == "no-store"
            assert (
                await api.get(f"/documents/{document['id']}/pages/0/preview")
            ).status_code == 422
            assert (
                await api.get(f"/documents/{document['id']}/pages/3/preview")
            ).status_code == 422

            async with client() as other:
                assert (
                    await other.get(f"/documents/{document['id']}/pages/1/preview")
                ).status_code == 404

            assert [item["prov"][0]["page_no"] for item in parsed["document"]["texts"]] == [1, 2]
            assert "한글 문서" in parsed["document"]["texts"][0]["text"]


@pytest.mark.asyncio
async def test_document_list_pages_searches_and_counts() -> None:
    """
    문서 목록이 offset·limit으로 쪽을 나누고, 파일 이름 검색이 LIKE 특수 문자(%)를 글자 그대로
    찾으며, 상태 묶음 거르기와 상태별 수(counts)가 검색과 상관없이 전체를 세는지 확인한다.

    :return: 없음.
    """

    names = ["page-a.docx", "page-b.docx", "rate 100%.docx"]
    async with client() as api:
        ids: list[str] = []
        for index, name in enumerate(names):
            response = await api.post(
                "/documents",
                params={"filename": name},
                headers={"Idempotency-Key": str(uuid4())},
                content=make_docx(index + 1),
            )
            assert response.status_code == 202
            ids.append(response.json()["id"])

        for document_id in ids:
            assert (await wait_finished(api, document_id))["status"] == "succeeded"

        first = (await api.get("/documents", params={"limit": 2})).json()
        assert (first["total"], first["offset"], first["limit"], len(first["items"])) == (
            3,
            0,
            2,
            2,
        )
        second = (await api.get("/documents", params={"limit": 2, "offset": 2})).json()
        assert len(second["items"]) == 1
        listed = {item["id"] for item in first["items"] + second["items"]}
        assert listed == set(ids)

        percent = (await api.get("/documents", params={"q": "100%"})).json()
        assert [item["filename"] for item in percent["items"]] == ["rate 100%.docx"]
        wildcard = (await api.get("/documents", params={"q": "%"})).json()
        assert wildcard["total"] == 1

        done = (await api.get("/documents", params={"state": "done", "q": "page-"})).json()
        assert done["total"] == 2
        assert done["counts"] == {"total": 3, "done": 3, "processing": 0, "problem": 0}
        problem = (await api.get("/documents", params={"state": "problem"})).json()
        assert problem["total"] == 0

        assert (await api.get("/documents", params={"limit": 101})).status_code == 422
        assert (await api.get("/documents", params={"state": "other"})).status_code == 422


@pytest.mark.asyncio
async def test_added_formats_are_parsed() -> None:
    """
    새 형식(글자 파일·한글·구형 Office)을 올리면 실제 worker가 분석해 글자가 결과에 남는지 확인한다.

    :return: 없음.
    """

    files = {
        "규정.txt": "연차는 15일이다.".encode("cp949"),
        "규정.md": "# 여비\n\n숙박비는 80000원이다.".encode(),
        "목록.csv": "이름,연차\n홍길동,15".encode(),
        "안내.html": "<h1>안내</h1><p>신청은 3일 전까지 한다.</p>".encode(),
        "여비.hwp": make_hwp(),
        "여비.hwpx": make_hwpx(),
        "계획.doc": make_legacy_office(".doc", make_docx()),
        "계획.ppt": make_legacy_office(".ppt", make_pptx()),
        "예산.xls": make_legacy_office(".xls", make_xlsx()),
    }
    expected = {
        "규정.txt": "연차는 15일이다.",
        "규정.md": "숙박비는 80000원이다.",
        "목록.csv": "홍길동",
        "안내.html": "신청은 3일 전까지 한다.",
        "여비.hwp": "신청은 3일 전까지 한다.",
        "여비.hwpx": "신청은 3일 전까지 한다.",
        "계획.doc": "libreoffice",
        "계획.ppt": "예산 요약",
        "예산.xls": "예산",
    }
    # 읽지 않은 그림이 있으면 검토 필요로 끝난다.
    needs_review = ("여비.hwp", "여비.hwpx")

    async with client() as api:
        for filename, content in files.items():
            response = await api.post(
                "/documents",
                params={"filename": filename},
                headers={"Idempotency-Key": str(uuid4())},
                content=content,
            )
            assert response.status_code == 202, response.text
            finished = await wait_finished(api, response.json()["id"])
            status = "needs_review" if filename in needs_review else "succeeded"
            assert finished["status"] == status, (filename, finished["error_code"])
            result = await api.get(f"/documents/{finished['id']}/result")
            assert expected[filename] in result.text


@pytest.mark.asyncio
async def test_archive_registers_each_file_once() -> None:
    """
    ZIP 안의 파일이 각각 문서가 되고, 지원하지 않는 파일은 이유와 함께 건너뛰며,
    같은 멱등성 키로 다시 보내도 문서가 늘지 않는지 확인한다.

    :return: 없음.
    """

    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("규정/휴가.txt", "연차는 15일이다.")
        archive.writestr("규정/여비.docx", make_docx())
        archive.writestr("__MACOSX/규정/._휴가.txt", "x")
        archive.writestr("도구.exe", b"MZ")
        archive.writestr("안쪽.zip", b"PK")

    async with client() as api:
        headers = {"Idempotency-Key": str(uuid4())}
        first = await api.post("/documents/archive", headers=headers, content=output.getvalue())
        assert first.status_code == 202, first.text
        body = first.json()
        names = [document["filename"] for document in body["documents"]]
        assert names == ["규정 › 휴가.txt", "규정 › 여비.docx"]
        assert body["skipped"] == [
            {"filename": "도구.exe", "error_code": "UNSUPPORTED_FILE_TYPE"},
            {"filename": "안쪽.zip", "error_code": "UNSUPPORTED_FILE_TYPE"},
        ]

        second = await api.post("/documents/archive", headers=headers, content=output.getvalue())
        ids = [document["id"] for document in body["documents"]]
        assert [document["id"] for document in second.json()["documents"]] == ids
        assert (await api.get("/documents")).json()["counts"]["total"] == 2

        for document_id in ids:
            finished = await wait_finished(api, document_id)
            assert finished["status"] == "succeeded", finished["error_code"]

        broken = await api.post(
            "/documents/archive",
            headers={"Idempotency-Key": str(uuid4())},
            content=b"PK\x03\x04broken",
        )
        assert broken.status_code == 415
        assert broken.json() == {"detail": {"code": "INVALID_ARCHIVE_STRUCTURE"}}


@pytest.mark.asyncio
async def test_proxy_holds_many_large_uploads_at_once() -> None:
    """
    4.9MB 업로드 12개(약 59MB)가 동시에 프록시에 머물러도 프록시가 500으로 실패하지 않는지 확인한다.

    로그인하지 않고 보내므로 프록시가 본문을 모두 받은 뒤 서버가 401로 거부한다.
    파일은 저장되지 않는다.

    :return: 없음.
    """

    uploads = 12
    content = bytes(4_900_000)
    all_waiting = asyncio.Barrier(uploads)

    async def body() -> AsyncIterator[bytes]:
        """
        마지막 1바이트를 남기고 보낸 뒤 모든 업로드가 같은 지점에 올 때까지 기다린다.

        :return: 요청 본문 조각을 차례로 yield한다.
        """

        yield content[:-1]
        await all_waiting.wait()
        yield content[-1:]

    async def upload() -> int:
        """
        로그인하지 않은 업로드 하나를 보낸다.

        :return: HTTP 상태 코드.
        """

        async with api_client() as api:
            response = await api.post(
                f"/api/projects/{uuid4()}/documents",
                params={"filename": "large.pdf"},
                headers={"Idempotency-Key": str(uuid4()), "Content-Length": str(len(content))},
                content=body(),
            )
            return response.status_code

    statuses = await asyncio.gather(*(upload() for _ in range(uploads)))
    assert statuses == [401] * uploads


@pytest.mark.asyncio
async def test_comparison_finds_changes_and_rejects_invalid_targets() -> None:
    """
    실제로 분석한 두 DOCX에서 바뀐 문장·표 행·추가된 조를 찾고 번호만 밀린 조는 빼는지 확인한다.

    같은 문서, 없는 문서, 다른 프로젝트 문서, 잘못된 ID는 각각 고정 코드로 거부한다.

    :return: 없음.
    """

    before = make_rules_docx(
        [
            "제1조(목적) 이 규정은 출장비의 지급 기준을 정한다.",
            "제2조(신청) 출장 3일 전까지 신청한다.",
            "제3조(보관) 서류는 5년 동안 보관한다.",
            "제4조(한도) 한도는 표와 같다.",
        ],
        [("구분", "한도"), ("사원", "90,000원"), ("임원", "150,000원")],
    )
    after = make_rules_docx(
        [
            "제1조(목적) 이 규정은 출장비의 지급 기준을 정한다.",
            "제2조(신청) 출장 5일 전까지 신청한다.",
            "제3조(정산) 다녀온 뒤 7일 안에 영수증을 낸다.",
            "제4조(보관) 서류는 5년 동안 보관한다.",
            "제5조(한도) 한도는 표와 같다.",
        ],
        [("구분", "한도"), ("사원", "100,000원"), ("임원", "150,000원")],
    )

    async with client() as api, client() as other_project:
        ids = []
        for filename, content in (("여비-2025.docx", before), ("여비-2026.docx", after)):
            response = await api.post(
                "/documents",
                params={"filename": filename},
                headers={"Idempotency-Key": str(uuid4())},
                content=content,
            )
            assert response.status_code == 202, response.text
            ids.append(response.json()["id"])
        for document_id in ids:
            assert (await wait_finished(api, document_id))["status"] == "succeeded"

        target = {"before": ids[0], "after": ids[1]}
        response = await api.get("/comparison", params=target)
        assert response.status_code == 200, response.text
        compared = response.json()
        assert compared["before"] == {"id": ids[0], "filename": "여비-2025.docx"}
        assert [
            (change["section"], change["before"], change["after"]) for change in compared["changes"]
        ] == [
            ("신청", "출장 3일 전까지 신청한다.", "출장 5일 전까지 신청한다."),
            ("정산", "", "다녀온 뒤 7일 안에 영수증을 낸다."),
            ("한도", "사원 | 90,000원", "사원 | 100,000원"),
        ]
        assert compared["total_changes"] == 3
        assert compared["unchecked_tables"] == []
        assert compared["approximate"] is False
        assert compared["changes"][0]["after_source"]["source_refs"]

        for params, status, code in (
            ({"before": ids[0], "after": ids[0]}, 400, "COMPARISON_SAME_DOCUMENT"),
            ({"before": ids[0], "after": str(uuid4())}, 404, "DOCUMENT_NOT_FOUND"),
            ({"before": ids[0]}, 422, None),
            ({"before": ids[0], "after": "잘못된 ID"}, 422, None),
        ):
            refused = await api.get("/comparison", params=params)
            assert refused.status_code == status, refused.text
            assert code is None or code in refused.text

        sheets: list[str] = []
        for number in range(2):
            uploaded = await api.post(
                "/documents",
                params={"filename": f"예산-{number}.xlsx"},
                headers={"Idempotency-Key": str(uuid4())},
                content=make_xlsx(),
            )
            finished = await wait_finished(api, uploaded.json()["id"])
            sheets.append(str(finished["id"]))
        same = await api.get("/comparison", params={"before": sheets[0], "after": sheets[1]})
        assert same.status_code == 200, same.text
        assert same.json()["changes"] == []

        hidden = await other_project.get("/comparison", params=target)
        assert hidden.status_code == 404
