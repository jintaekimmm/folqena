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


def spacing_crop_box(
    image: Image, line: RecognitionLine, scale: tuple[float, float]
) -> tuple[int, int, int, int] | Literal["empty_region", "region_limit"]:
    """
    실제 줄 영역을 렌더 픽셀 박스로 바꾸고 빈 영역·면적 상한을 검사한다.

    :param image: 현재 페이지의 300dpi RGB 렌더.
    :param line: 기존 선택 줄.
    :param scale: 페이지 포인트를 실제 픽셀로 옮기는 가로/세로 배율.
    :return: 잘라낼 (left, top, right, bottom) 박스, 또는 검사에 걸린 실패 코드.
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

    if width <= 0 or height <= 0:
        return "empty_region"

    if width * height > 2_000_000:
        return "region_limit"

    return box


def run_spacing_batch(
    image_paths: list[Path], list_path: Path
) -> list[str] | Literal["timeout", "process_failed"]:
    """
    줄 이미지 여러 장을 Tesseract 프로세스 하나로 읽는다.

    프로세스 시작·모델 로드를 줄마다 반복하지 않으려고 이미지 목록 파일을 입력으로 준다.
    Tesseract는 이미지마다 인식 문구 뒤에 페이지 구분자(\\f)를 붙이므로 그 기준으로 나눈다.
    제한 시간은 줄당 3초를 합한 값이다.

    :param image_paths: 줄 이미지 경로(읽을 순서).
    :param list_path: 이미지 목록을 쓸 임시 파일. 호출자의 임시 디렉터리와 함께 지워진다.
    :return: 이미지 순서와 같은 인식 문구 목록(앞뒤 공백 제거).
        시간 초과면 timeout, 비정상 종료·출력 개수 불일치면 process_failed.
    """

    list_path.write_text("".join(f"{path}\n" for path in image_paths), encoding="utf-8")

    try:
        result = subprocess.run(
            [
                str(SPACING_ROOT / "bin/tesseract"),
                str(list_path),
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
            timeout=3 * len(image_paths),
            env=spacing_environment(),
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except subprocess.CalledProcessError:
        return "process_failed"

    texts = result.stdout.split("\f")
    # 마지막 이미지 뒤의 구분자가 만드는 빈 꼬리를 뺀다.
    if texts and not texts[-1].strip():
        texts.pop()

    if len(texts) != len(image_paths):
        return "process_failed"

    return [text.strip() for text in texts]


def apply_spacing_candidate(line: RecognitionLine, candidate: str, report: SpacingReport) -> None:
    """
    독립 인식 문구로 추가 공백 합의를 확인하고 합의하면 줄 문구와 사유를 바꾼다.

    :param line: 기존 선택 줄. 합의한 추가 공백과 사유만 변경한다.
    :param candidate: 같은 줄 영역의 독립 인식 문구.
    :param report: 선택 전 줄·실패를 추가할 보고서.
    :return: 없음.
    """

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


def recognize_spacing_page(
    image: Image,
    lines: list[RecognitionLine],
    scale: tuple[float, float],
    directory: Path,
    report: SpacingReport,
) -> None:
    """
    한 페이지에서 고른 줄을 잘라 한 번에 독립 인식하고 줄 순서대로 결과를 반영한다.

    영역 검사 실패·인식 실패·선택은 기존처럼 줄 순서대로 보고서에 남는다.
    호출 수(report.calls)는 실제로 읽은 줄 수다.

    :param image: 현재 페이지의 300dpi RGB 렌더. 호출자가 종료한다.
    :param lines: 이 페이지에서 읽을 줄(호출 상한을 이미 적용한 목록).
    :param scale: 페이지 포인트를 실제 픽셀로 옮기는 가로/세로 배율.
    :param directory: 줄 이미지와 목록 파일을 쓸 작업별 임시 디렉터리.
    :param report: 작업별 호출 수·선택 전 줄·실패를 추가할 보고서.
    :return: 없음.
    """

    boxes: list[tuple[int, int, int, int] | Literal["empty_region", "region_limit"]] = []
    image_paths: list[Path] = []
    for index, line in enumerate(lines):
        box = spacing_crop_box(image, line, scale)
        boxes.append(box)
        if isinstance(box, str):
            continue

        image_path = directory / f"line-{index}.png"
        with image.crop(box) as crop:
            crop.save(image_path)

        image_paths.append(image_path)

    results: list[str] | Literal["timeout", "process_failed"] = []
    if image_paths:
        report.calls += len(image_paths)
        results = run_spacing_batch(image_paths, directory / "lines.txt")

    read_index = 0
    for line, box in zip(lines, boxes, strict=True):
        if isinstance(box, str):
            report.failures.append(SpacingFailure(page_no=line.page_no, line_id=line.id, code=box))
            continue

        if isinstance(results, str):
            report.failures.append(
                SpacingFailure(page_no=line.page_no, line_id=line.id, code=results)
            )
            continue

        apply_spacing_candidate(line, results[read_index], report)
        read_index += 1


def improve_word_spacing(
    content: bytes, document: DoclingDocument, recognition: RecognitionResult, temporary_root: Path
) -> SpacingReport:
    """
    한글 6자 이상인 실제 OCR 줄에만 독립 인식을 적용해 추가 공백 합의를 선택한다.

    페이지 64줄·문서 128줄을 넘거나 페이지를 시작할 때 전체 30초가 지났으면
    남은 줄은 원래 문구로 유지한다.
    페이지마다 고른 줄을 Tesseract 한 번(줄당 3초를 합한 제한 시간)으로 읽는다.
    실패는 빈 성공으로 바꾸지 않고 보고서에 남긴다.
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
                    scale = (image.width / size.width, image.height / size.height)
                    allowed = min(MAX_PAGE_CALLS, MAX_DOCUMENT_CALLS - report.calls)
                    if len(lines) > allowed:
                        report.limited = True
                        report.limited_pages.append(page_no)

                    recognize_spacing_page(image, lines[:allowed], scale, Path(temporary), report)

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
