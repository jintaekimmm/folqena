"""
기존 실제 줄 영역을 독립 한국어/영어 모델로 읽고 글자 합의가 있는 추가 공백만 선택한다.

원래 줄/점수·기존 공백·좌표를 보존하며 네트워크·사전 교정·임의 글자 대체는 하지 않는다.
"""

import hashlib
import math
import os
import subprocess
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import pypdfium2 as pdfium
from docling_core.types.doc.document import DoclingDocument
from PIL.Image import Image
from pydantic import BaseModel, Field

from domain.common.ooxml import InvalidDocument
from domain.common.recognition import RecognitionLine, RecognitionResult
from worker.progress import ParserProgress, report_progress
from worker.word_spacing import additional_word_spaces

SPACING_POLICY: Literal["independent_visual_word_spaces_v1"] = "independent_visual_word_spaces_v1"
MAX_PAGE_CALLS = 64
MAX_DOCUMENT_CALLS = 128
MAX_SPACING_SECONDS = 30
SPACING_ROOT = Path("/opt/word-spacing")
MODEL_ROOT = SPACING_ROOT / "tessdata"
MODEL_SHA256 = {
    "kor": "6b85e11d9bbf07863b97b3523b1b112844c43e713df8b66418a081fd1060b3b2",
    "eng": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
}


class SpacingChoice(BaseModel):
    """
    선택 전 실제 줄과 독립 인식 문구를 보존하며 기존 점수는 글자 모델의 점수임을 명시한다.
    """

    previous_line: RecognitionLine
    independent_text: str
    selected_text: str
    confidence_source: Literal["previous_glyph_recognition"] = "previous_glyph_recognition"


class SpacingFailure(BaseModel):
    """
    기존 문구를 유지한 실패 위치와 원문 없는 오류 코드를 보존한다.
    """

    page_no: int
    line_id: str
    code: Literal[
        "timeout",
        "process_failed",
        "empty_inference",
        "empty_region",
        "region_limit",
        "page_geometry",
    ]


class SpacingReport(BaseModel):
    """
    실제 모델·호출/시간 예산·부분 처리·문구 변경 근거를 작업별로 보존한다.
    """

    policy: Literal["independent_visual_word_spaces_v1"] = SPACING_POLICY
    engine: Literal["Tesseract5.3.0_kor_eng_PSM7"] = "Tesseract5.3.0_kor_eng_PSM7"
    model_sha256: dict[str, str] = Field(default_factory=lambda: dict(MODEL_SHA256))
    calls: int = 0
    model_verified: bool = False
    limited: bool = False
    limited_pages: list[int] = Field(default_factory=list)
    choices: list[SpacingChoice] = Field(default_factory=list)
    failures: list[SpacingFailure] = Field(default_factory=list)


def spacing_environment() -> dict[str, str]:
    """
    독립 자식 프로세스에만 전용 공유 라이브러리/모델 경로와 CPU 스레드 제한을 전달한다.

    현재 Python/Pillow/기존 OCR의 라이브러리 검색 경로는 변경하지 않는다.

    :return: 자식 프로세스의 환경 사본.
    """

    return dict(
        os.environ,
        LD_LIBRARY_PATH=str(SPACING_ROOT / "lib"),
        TESSDATA_PREFIX=str(MODEL_ROOT),
        OMP_THREAD_LIMIT="2",
    )


def verify_spacing_models() -> None:
    """
    설치 시 고정한 독립 인식기의 버전과 한국어/영어 가중치 지문을 확인한다.

    :return: 없음.
    :raises InvalidDocument: 실행기·모델 버전/파일이 없거나 지문이 다른 경우.
    """

    try:
        version = subprocess.run(
            [str(SPACING_ROOT / "bin/tesseract"), "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=3,
            env=spacing_environment(),
        ).stdout.splitlines()[0]
        if version != "tesseract 5.3.0":
            raise InvalidDocument("WORD_SPACING_VERSION_MISMATCH")

        for language, expected in MODEL_SHA256.items():
            if (
                hashlib.sha256((MODEL_ROOT / f"{language}.traineddata").read_bytes()).hexdigest()
                != expected
            ):
                raise InvalidDocument("WORD_SPACING_MODEL_MISMATCH")
    except (OSError, subprocess.SubprocessError, IndexError):
        raise InvalidDocument("WORD_SPACING_NOT_PROVISIONED") from None


def update_spacing_targets(document: DoclingDocument, recognition: RecognitionResult) -> None:
    """
    선택 줄의 공백을 같은 참조의 본문/셀에 조립하고 원래 orig와 좌표는 유지한다.

    :param document: 새 결과를 생성 중인 구조 문서. 본문 문자열만 변경한다.
    :param recognition: 기존 참조/좌표와 추가 공백을 가진 선택 줄.
    :return: 없음.
    """

    groups: dict[str, list[RecognitionLine]] = defaultdict(list)
    for line in recognition.selected_lines:
        if line.item_ref is not None:
            groups[line.item_ref].append(line)

    for ref, lines in groups.items():
        if not any(line.selection_reason == "independent_spacing_consensus" for line in lines):
            continue

        text = lines[0].text_joiner.join(line.text for line in lines)
        if "/data/table_cells/" in ref:
            owner, index = ref.split("/data/table_cells/")
            table = next(table for table in document.tables if table.self_ref == owner)
            table.data.table_cells[int(index)].text = text
        else:
            item = next(item for item in document.texts if item.self_ref == ref)
            item.text = text
            if len(item.prov) == 1:
                item.prov[0].charspan = (0, len(text))


def recognize_spacing_line(
    image: Image,
    line: RecognitionLine,
    scale: tuple[float, float],
    image_path: Path,
    report: SpacingReport,
) -> None:
    """
    실제 줄 영역 한 장을 독립 인식하고 추가 공백 합의와 호출 실패를 보존한다.

    :param image: 현재 페이지의 300dpi RGB 렌더. 호출자가 종료한다.
    :param line: 기존 선택 줄. 합의한 추가 공백과 사유만 변경한다.
    :param scale: 페이지 포인트를 실제 픽셀로 옮기는 가로/세로 배율.
    :param image_path: 현재 작업의 임시 PNG. 종료 시 호출자가 디렉터리를 정리한다.
    :param report: 작업별 실제 호출 수·선택 전 줄·실패를 추가할 보고서.
    :return: 없음.
    """

    sx, sy = scale
    xs, ys = [x for x, y in line.polygon], [y for x, y in line.polygon]
    box = (
        max(0, math.floor(min(xs) * sx) - 4),
        max(0, math.floor(min(ys) * sy) - 4),
        min(image.width, math.ceil(max(xs) * sx) + 5),
        min(image.height, math.ceil(max(ys) * sy) + 5),
    )
    width, height = box[2] - box[0], box[3] - box[1]

    if width <= 0 or height <= 0 or width * height > 2_000_000:
        report.failures.append(
            SpacingFailure(
                page_no=line.page_no,
                line_id=line.id,
                code="empty_region" if width <= 0 or height <= 0 else "region_limit",
            )
        )
        return

    with image.crop(box) as crop:
        crop.save(image_path)

    report.calls += 1
    try:
        result = subprocess.run(
            [
                str(SPACING_ROOT / "bin/tesseract"),
                str(image_path),
                "stdout",
                "-l",
                "kor+eng",
                "--psm",
                "7",
                "--oem",
                "1",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=3,
            env=spacing_environment(),
        )
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
        report.failures.append(
            SpacingFailure(
                page_no=line.page_no,
                line_id=line.id,
                code="timeout"
                if isinstance(error, subprocess.TimeoutExpired)
                else "process_failed",
            )
        )
        return

    candidate = result.stdout.strip()
    if not candidate:
        report.failures.append(
            SpacingFailure(page_no=line.page_no, line_id=line.id, code="empty_inference")
        )
        return

    chosen = additional_word_spaces(line.text, candidate)
    if chosen is not None:
        report.choices.append(
            SpacingChoice(
                previous_line=line.model_copy(deep=True),
                independent_text=candidate,
                selected_text=chosen,
            )
        )
        line.text = chosen
        line.selection_reason = "independent_spacing_consensus"


def improve_word_spacing(
    content: bytes, document: DoclingDocument, recognition: RecognitionResult, temporary_root: Path
) -> SpacingReport:
    """
    한글 6자 이상인 실제 OCR 줄에만 독립 인식을 적용해 추가 공백 합의를 선택한다.

    페이지 64회·문서 128회·전체 30초를 넘으면 남은 줄은 원래 문구로 유지한다.
    한 호출은 3초로 제한하며 실패는 빈 성공으로 바꾸지 않고 보고서에 남긴다.
    기존 내장 문자·미연결 문구에는 새 모델/박스를 적용하지 않는다.

    :param content: 현재 원본 PDF bytes. 평가 정답 위치를 사용하지 않는다.
    :param document: 새 결과를 조립 중인 구조 문서. 합의한 본문/셀만 변경한다.
    :param recognition: 실제 줄·점수·원래 관찰. 선택 줄 공백/사유만 변경한다.
    :param temporary_root: 부모 worker가 작업 종료/취소 시 삭제하는 작업별 디렉터리.
    :return: 원래 줄·독립 결과·제한/실패를 보존한 실제 추론 보고서.
    :raises InvalidDocument: 고정 독립 모델을 사용할 수 없는 경우.
    """

    pages: dict[int, list[RecognitionLine]] = defaultdict(list)
    for line in recognition.selected_lines:
        if (
            line.source != "native_text"
            and sum("가" <= char <= "힣" for char in line.text) >= 6
            and len(line.text) <= 2000
        ):
            pages[line.page_no].append(line)

    report = SpacingReport()
    if not pages:
        return report

    total = min(
        MAX_DOCUMENT_CALLS, sum(min(MAX_PAGE_CALLS, len(lines)) for lines in pages.values())
    )
    report_progress(ParserProgress(event="WORD_SPACING_STARTED", total=total))
    verify_spacing_models()
    report.model_verified = True
    started = time.monotonic()

    with (
        TemporaryDirectory(prefix="word-spacing-", dir=temporary_root) as temporary,
        pdfium.PdfDocument(content) as pdf,
    ):
        image_path = Path(temporary) / "line.png"
        for page_no, lines in sorted(pages.items()):
            if (
                report.calls >= MAX_DOCUMENT_CALLS
                or time.monotonic() - started >= MAX_SPACING_SECONDS
            ):
                report.limited = True
                report.limited_pages.append(page_no)
                continue

            with closing(pdf[page_no - 1]) as page:
                size = document.pages[page_no].size
                if (
                    abs(page.get_width() - size.width) > 0.1
                    or abs(page.get_height() - size.height) > 0.1
                ):
                    report.failures.append(
                        SpacingFailure(page_no=page_no, line_id=lines[0].id, code="page_geometry")
                    )
                    continue

                with (
                    closing(page.render(scale=300 / 72, fill_color=(255, 255, 255, 255))) as bitmap,
                    bitmap.to_pil().convert("RGB") as image,
                ):
                    sx, sy = image.width / size.width, image.height / size.height
                    for index, line in enumerate(lines):
                        if (
                            index >= MAX_PAGE_CALLS
                            or report.calls >= MAX_DOCUMENT_CALLS
                            or time.monotonic() - started >= MAX_SPACING_SECONDS
                        ):
                            report.limited = True
                            report.limited_pages.append(page_no)
                            break

                        recognize_spacing_line(image, line, (sx, sy), image_path, report)

    update_spacing_targets(document, recognition)
    recognition.validate_document(document)
    report_progress(
        ParserProgress(
            event="WORD_SPACING_FINISHED",
            completed=report.calls,
            total=total,
            lines=len(report.choices),
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
        )
    )

    return report
