"""
명시적으로 준비한 ONNX 모델 또는 인증된 호스트 OCR 서비스로 OCR 텍스트·점수·좌표를 검증한다.
"""

import time
import unicodedata
from pathlib import Path
from typing import NotRequired, TypedDict

import numpy as np
import numpy.typing as npt
from PIL.Image import Image

from domain.common.ocr import (
    MODEL_RELEASE,
    MODEL_SHA256,
    ORT_VERSION,
    RAPID_VERSION,
    RapidEngine,
    verify_ocr_models,
)
from domain.common.ocr import OCRLine as OCRLine
from domain.common.ocr_config import OCRSettings
from domain.common.ooxml import InvalidDocument
from worker.progress import ParserProgress, report_progress

MODEL_REVISIONS = dict(MODEL_SHA256)
MIN_OCR_CONFIDENCE = 0.5
DETECTION_MAX_SIDE = 3072
TILE_HEIGHT = 1536
TILE_OVERLAP = 256
# 감지기는 타일에서 잘린 줄의 박스를 타일 경계에 붙여 반환한다. 이 거리 안이면 잘린 박스로 본다.
# 경계에서 떨어진 정상 박스는 다른 타일의 감지 품질과 무관하게 그대로 둔다.
SEAM_TOUCH_MARGIN = 2
# 절단 조각의 실제 줄이 이 거리만큼 더 뻗어도 다른 타일 안에 온전히 들어올 때만 조각을 버린다.
SEAM_EXTENT_MARGIN = TILE_OVERLAP // 2
# 다른 타일의 줄이 조각 면적의 이 비율 이상을 덮을 때만 조각을 버려 내용 손실을 막는다.
SEAM_COVERAGE_MIN = 0.5
# 긴 줄이 여러 타일에 잘린 경우 합친 영역을 다시 인식하는 문서당 최대 호출 수.
MAX_STITCH_CALLS = 256
# 같은 행으로 볼 조각의 세로 겹침(작은 높이 대비)과 높이 비율 기준.
STITCH_ROW_OVERLAP_MIN = 0.6
STITCH_HEIGHT_RATIO_MAX = 1.5
# 같은 행으로 묶을 두 박스 중심 높이 차이의 상한(두 박스 중 작은 높이 대비).
ROW_CENTER_TOLERANCE = 0.5


class OCRItem(TypedDict):
    """
    검증한 OCR 행과 Docling 출처 참조를 결과 metadata에서 연결한다.
    """

    ref: str
    confidence: float
    original_text: NotRequired[str]
    original_confidence: NotRequired[float]


class PDFOCR:
    """
    PDF 한 작업의 OCR 모델과 호출 수를 소유한다. 모델 로드는 첫 이미지 처리 때 수행한다.
    """

    def __init__(self, models: Path = Path("/models")) -> None:
        """
        네트워크 없이 사용할 모델 경로와 작업별 처리량 카운터를 준비한다.

        감지는 PP-OCRv6 small 모델과 겹친 타일 한 가지 방식만 사용한다.

        :param models: 읽기 전용으로 마운트한 명시적 모델 디렉터리.
        :return: 없음.
        """

        self.models = models
        self.settings = OCRSettings()
        self.processed_pixels = 0
        self.merged_fragments = 0
        self.tile_width = min(DETECTION_MAX_SIDE, self.settings.max_side)
        self.tile_height = min(TILE_HEIGHT, self.settings.max_side)
        self.detection_limit = self.tile_width
        self.model_revisions = dict(MODEL_REVISIONS)
        self.regions = 0
        self.reconciliation_calls = 0
        self.reconciled_groups = 0
        self.tiles = 0
        self.seam_fragments_removed = 0
        self.stitch_calls = 0
        self.stitched_lines = 0
        self.stitch_limited = False
        self.issues: list[dict[str, object]] = []
        self.pages: list[dict[str, object]] = []
        self._model: RapidEngine | None = None
        self.runtime_metadata: dict[str, object] = {}
        self.items: list[OCRItem] = []
        self.line_geometry: dict[str, list[tuple[float, float]]] = {}

    def predict_tile(self, image: Image) -> list[OCRLine]:
        """
        한 타일의 전체 인식 행을 반환한다. 저신뢰도 행도 버리지 않고 검토 대상으로 보존한다.

        :param image: 호출자가 크기를 제한한 RGB 이미지.
        :return: 좌표와 유한 신뢰도를 검증한 인식 행 목록. 빈 인식은 빈 목록으로 전달한다.
        :raises InvalidDocument: 아키텍처·모델·응답 형식이 잘못된 경우.
        """

        self.record_input_pixels(image)
        self.tiles += 1
        lines = self.infer_image(image, recognition_only=False)

        for line in lines:
            if any(
                not 0 <= x <= image.width or not 0 <= y <= image.height for x, y in line.polygon
            ):
                raise InvalidDocument("OCR_INVALID_RESULT")

        return lines

    def infer_image(self, image: Image, recognition_only: bool) -> list[OCRLine]:
        """
        worker 프로세스 안의 ONNX 모델로 추론하고 모델 지문·장치·런타임 버전을 검증한다.

        :param image: 호출자가 수명을 관리하는 RGB 이미지.
        :param recognition_only: 감지 없이 행 인식만 실행할지 여부.
        :return: 검증한 원본 좌표의 OCR 행.
        :raises InvalidDocument: 모델·실행 장치·응답이 다른 경우.
        """

        if self._model is None:
            self._model = RapidEngine(self.models, self.settings.device, self.detection_limit)

        response = self._model.recognize(
            to_bgr_image(image), recognition_only, self.detection_limit
        )
        if (
            response.model_sha256 != self.model_revisions
            or response.device != self.settings.device
            or response.rapidocr != RAPID_VERSION
            or response.onnxruntime != ORT_VERSION
        ):
            raise InvalidDocument("OCR_MODEL_REVISION_MISMATCH")

        self.runtime_metadata = response.model_dump(exclude={"lines"})

        return response.lines

    def recognize(self, image: Image) -> list[OCRLine]:
        """
        긴 페이지를 겹친 타일로 읽어 작은 글자 축소를 피하고 타일 중복을 제거한다.

        :param image: 크기를 제한한 RGB 이미지. 인식 좌표는 이 이미지 기준이다.
        :return: 저신뢰도 행을 포함한 전체 인식 행.
        """

        from worker.ocr_reconcile import reconcile_overlapping_lines

        self.regions += 1
        lines = self.recognize_tiled(image)
        lines = reconcile_overlapping_lines(self, image, lines)

        previous_count = len(lines)
        lines = remove_contained_fragments(lines)
        self.merged_fragments += previous_count - len(lines)

        return sort_reading_rows(lines)

    def recognize_tiled(self, image: Image) -> list[OCRLine]:
        """
        현재 타일 크기로 감지하고 겹친 행을 원본 좌표로 합친다. 추가 재인식은 호출하지 않는다.

        타일 안쪽 절단선에 붙어 잘린 박스는 다른 타일이 같은 위치를 온전히 감지한 경우에만 버린다.

        :param image: 현재 영역의 RGB 이미지.
        :return: 타일 경계 중복을 합친 OCR 행.
        """

        detections: list[tuple[tuple[int, int, int, int], OCRLine]] = []
        top_positions = tile_starts(image.height, self.tile_height)
        left_positions = tile_starts(image.width, self.tile_width)
        tiles = [
            (
                left,
                top,
                min(left + self.tile_width, image.width),
                min(top + self.tile_height, image.height),
            )
            for top in top_positions
            for left in left_positions
        ]
        total = len(tiles)
        completed = 0

        for top in top_positions:
            for left in left_positions:
                tile = tiles[completed]
                started = time.monotonic()
                report_progress(
                    ParserProgress(
                        event="OCR_TILE_STARTED",
                        completed=completed,
                        total=total,
                    )
                )
                crop = image.crop(
                    (
                        left,
                        top,
                        min(left + self.tile_width, image.width),
                        min(top + self.tile_height, image.height),
                    )
                )
                try:
                    detected = self.predict_tile(crop)
                finally:
                    crop.close()

                for line in detected:
                    translated = line.model_copy(
                        update={"polygon": [(x + left, y + top) for x, y in line.polygon]}
                    )
                    detections.append((tile, translated))

                completed += 1
                report_progress(
                    ParserProgress(
                        event="OCR_TILE_FINISHED",
                        completed=completed,
                        total=total,
                        lines=len(detected),
                        elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                    )
                )

        # 모든 타일을 읽은 뒤에야 다른 타일이 같은 위치를 실제로 읽었는지 확인할 수 있다.
        remaining: list[tuple[tuple[int, int, int, int], OCRLine]] = []
        for tile, line in detections:
            fragment = is_seam_fragment(line, tile, tiles, image.width, image.height)
            if fragment and is_covered_by_other_tile(line, tile, detections):
                self.seam_fragments_removed += 1
                continue

            remaining.append((tile, line))

        stitched, consumed = self.stitch_cut_lines(image, remaining)
        lines: list[OCRLine] = []

        for index, (_, line) in enumerate(remaining):
            if index not in consumed:
                merge_ocr_line(lines, line)

        lines.extend(stitched)

        return sort_reading_rows(lines)

    def stitch_cut_lines(
        self,
        image: Image,
        detections: list[tuple[tuple[int, int, int, int], OCRLine]],
    ) -> tuple[list[OCRLine], set[int]]:
        """
        어느 타일에도 온전히 들어가지 않는 긴 줄의 조각들을 합친 영역으로 한 번 다시 인식한다.

        서로 다른 타일에서 각각 안쪽 절단선에 잘린 같은 행 조각만 묶는다. 묶음의 합친 사각형을
        감지 없이 행 인식하고, 원래 조각 문구와 최저 점수를 original_text·original_confidence에
        보존한다.
        재인식 결과가 비었거나 문서당 호출 상한을 넘으면 묶지 않고 기존 병합 규칙에 맡긴다.

        :param image: 타일 좌표의 기준이 되는 영역 이미지.
        :param detections: 절단선 조각 제거 뒤 남은 (타일, 페이지 좌표 줄) 목록.
        :return: 새로 인식한 줄 목록과 그 줄로 대체된 detections index 집합.
        :raises InvalidDocument: 행 인식 응답 검증에 실패한 경우.
        """

        cut = [
            index
            for index, (tile, line) in enumerate(detections)
            if touches_inner_seam(line, tile, image.width, image.height)
        ]
        parents = {index: index for index in cut}

        def find(index: int) -> int:
            """
            union-find 대표 index를 경로 압축과 함께 찾는다.

            :param index: detections index.
            :return: 같은 묶음의 대표 index.
            """

            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]

            return index

        for position, first in enumerate(cut):
            for second in cut[position + 1 :]:
                if detections[first][0] == detections[second][0]:
                    continue

                if same_cut_row(detections[first][1], detections[second][1]):
                    parents[find(second)] = find(first)

        groups: dict[int, list[int]] = {}
        for index in cut:
            groups.setdefault(find(index), []).append(index)

        stitched: list[OCRLine] = []
        consumed: set[int] = set()

        for members in groups.values():
            if len(members) < 2:
                continue

            if self.stitch_calls >= MAX_STITCH_CALLS:
                self.stitch_limited = True
                break

            originals = sorted(
                (detections[index][1] for index in members),
                key=lambda line: min(x for x, _ in line.polygon),
            )
            xs = [x for line in originals for x, _ in line.polygon]
            ys = [y for line in originals for _, y in line.polygon]
            left = max(0, int(min(xs)) - 4)
            top = max(0, int(min(ys)) - 4)
            right = min(image.width, int(max(xs)) + 5)
            bottom = min(image.height, int(max(ys)) + 5)

            with image.crop((left, top, right, bottom)) as crop:
                self.stitch_calls += 1
                candidate = self.recognize_crop(crop)

            if candidate is None or not candidate.text.strip():
                continue

            stitched.append(
                OCRLine(
                    text=candidate.text,
                    confidence=candidate.confidence,
                    polygon=[(left, top), (right, top), (right, bottom), (left, bottom)],
                    original_text=" | ".join(line.text for line in originals),
                    original_confidence=min(line.confidence for line in originals),
                )
            )
            consumed.update(members)
            self.stitched_lines += 1

        return stitched, consumed

    def record_input_pixels(self, image: Image) -> None:
        """
        실제 모델 입력 픽셀 수를 작업 metadata용으로 누적한다.

        :param image: 감지 또는 추가 행 인식에 전달할 픽셀 이미지.
        :return: 없음.
        """

        self.processed_pixels += image.width * image.height

    def recognize_crop(self, image: Image) -> OCRLine | None:
        """
        이미 찾은 한 행을 감지 없이 RapidOCR로 읽어 다시 감지하면서 잘리는 문제를 피한다.

        :param image: 여백/배율을 적용한 RGB 행 이미지.
        :return: 검증한 단일 인식 후보. 응답이 없으면 None.
        :raises InvalidDocument: 아키텍처·모델·응답 개수가 잘못된 경우.
        """

        self.record_input_pixels(image)
        lines = self.infer_image(image, recognition_only=True)

        if not lines:
            return None

        if len(lines) != 1:
            raise InvalidDocument("OCR_INVALID_RESULT")

        return lines[0]

    def quality(self) -> dict[str, object]:
        """
        게시된 행의 저신뢰도와 누락 의심 영역을 집계해 청킹 전 검토 필요 여부를 반환한다.

        :return: 통과/검토 필요 상태와 원문 없는 페이지별 진단.
        """

        low_count = sum(
            min(item["confidence"], item.get("original_confidence", 1.0)) < MIN_OCR_CONFIDENCE
            for item in self.items
        )
        return {
            "status": "needs_review" if low_count or self.issues else "passed",
            "low_confidence_lines": low_count,
            "issues": self.issues,
            "pages": self.pages,
        }

    def verify_models(self) -> None:
        """
        고정 release와 ONNX 모델 파일의 manifest/checksum을 검사한다.

        :return: 없음.
        :raises InvalidDocument: 모델 미준비·revision·checksum이 일치하지 않는 경우.
        """

        verify_ocr_models(self.models)
        if self._model is None:
            self._model = RapidEngine(self.models, self.settings.device, self.detection_limit)

    def metadata(self) -> dict[str, object]:
        """
        결과에 기록할 실제 OCR 사용 여부·버전·모델 revision·정책을 반환한다.

        :return: 모델/실행 설정과 변경 전 인식 문구를 포함한 비공개 추출 metadata.
        """

        return {
            "items": self.items,
            "used": self.regions > 0,
            "regions": self.regions,
            "tiles": self.tiles,
            "engine": "rapidocr",
            "version": RAPID_VERSION,
            "model_release": MODEL_RELEASE,
            "execution": "local",
            "requested_device": self.settings.device,
            "runtime": self.runtime_metadata,
            "model_revisions": self.model_revisions,
            "detection_model": "ppocrv6_small",
            "processed_pixels": self.processed_pixels,
            "merged_fragments": self.merged_fragments,
            "box_policy": "overlap_consensus_v1",
            "reconciliation_calls": self.reconciliation_calls,
            "reconciled_groups": self.reconciled_groups,
            "min_confidence": MIN_OCR_CONFIDENCE,
            "pdf_render_dpi": 300,
            "detection_max_side": self.detection_limit,
            "tile_width": self.tile_width,
            "detection_threshold": 0.2,
            "detection_box_threshold": 0.4,
            "tile_height": self.tile_height,
            "tile_overlap": TILE_OVERLAP,
            "seam_policy": "covered_seam_fragment_v2",
            "seam_coverage_min": SEAM_COVERAGE_MIN,
            "seam_touch_margin": SEAM_TOUCH_MARGIN,
            "seam_extent_margin": SEAM_EXTENT_MARGIN,
            "seam_fragments_removed": self.seam_fragments_removed,
            "stitch_policy": "cut_row_rerecognition_v1",
            "stitch_calls": self.stitch_calls,
            "stitched_lines": self.stitched_lines,
            "stitch_limited": self.stitch_limited,
            "max_stitch_calls": MAX_STITCH_CALLS,
        }


def tile_starts(length: int, limit: int) -> list[int]:
    """
    끝부분을 빠뜨리거나 매우 작은 타일을 만들지 않는 겹친 타일 시작점을 반환한다.

    :param length: 이미지 한 변의 픽셀 길이.
    :param limit: 타일의 최대 한 변 길이.
    :return: 첫 픽셀부터 마지막 픽셀까지 덮는 시작점 목록.
    """

    if length <= limit:
        return [0]

    positions = list(range(0, length - limit + 1, limit - TILE_OVERLAP))
    if positions[-1] != length - limit:
        positions.append(length - limit)

    return positions


def is_seam_fragment(
    line: OCRLine,
    tile: tuple[int, int, int, int],
    tiles: list[tuple[int, int, int, int]],
    image_width: int,
    image_height: int,
) -> bool:
    """
    타일 안쪽 절단선에 닿은 박스 중 다른 타일이 온전히 다시 읽는 박스인지 판정한다.

    절단선이 줄 중간을 지나면 해당 타일은 줄의 일부만 읽어 다른 문구를 만든다. 박스를 상하좌우로
    SEAM_EXTENT_MARGIN만큼 넓힌 영역 전체를 다른 타일이 포함할 때만 True를 반환하므로, 버린 줄은
    그 타일에서 절단 없이 감지된다. 이미지 바깥 경계는 절단선이 아니며 큰 박스는 그대로 둔다.

    :param line: 페이지 좌표로 옮긴 현재 타일의 OCR 행.
    :param tile: 현재 타일의 left/top/right/bottom 페이지 좌표.
    :param tiles: 같은 영역의 전체 타일 좌표.
    :param image_width: 영역 이미지 너비.
    :param image_height: 영역 이미지 높이.
    :return: 다른 타일이 온전히 덮는 절단선 조각이면 True.
    """

    left = min(x for x, _ in line.polygon)
    right = max(x for x, _ in line.polygon)
    top = min(y for _, y in line.polygon)
    bottom = max(y for _, y in line.polygon)
    tile_left, tile_top, tile_right, tile_bottom = tile

    touches_inner_top = tile_top > 0 and top - tile_top <= SEAM_TOUCH_MARGIN
    touches_inner_bottom = tile_bottom < image_height and tile_bottom - bottom <= SEAM_TOUCH_MARGIN
    touches_inner_left = tile_left > 0 and left - tile_left <= SEAM_TOUCH_MARGIN
    touches_inner_right = tile_right < image_width and tile_right - right <= SEAM_TOUCH_MARGIN

    if not (touches_inner_top or touches_inner_bottom or touches_inner_left or touches_inner_right):
        return False

    extent = (
        max(0.0, left - SEAM_EXTENT_MARGIN),
        max(0.0, top - SEAM_EXTENT_MARGIN),
        min(float(image_width), right + SEAM_EXTENT_MARGIN),
        min(float(image_height), bottom + SEAM_EXTENT_MARGIN),
    )
    for other in tiles:
        if other == tile:
            continue

        other_left, other_top, other_right, other_bottom = other
        covers_extent = (
            other_left <= extent[0]
            and other_top <= extent[1]
            and other_right >= extent[2]
            and other_bottom >= extent[3]
        )
        if covers_extent:
            return True

    return False


def touches_inner_seam(
    line: OCRLine, tile: tuple[int, int, int, int], image_width: int, image_height: int
) -> bool:
    """
    박스가 이미지 바깥 경계가 아닌 타일 안쪽 절단선에 SEAM_TOUCH_MARGIN 이내로 닿는지 확인한다.

    :param line: 페이지 좌표의 OCR 행.
    :param tile: 행을 감지한 타일의 left/top/right/bottom.
    :param image_width: 영역 이미지 너비.
    :param image_height: 영역 이미지 높이.
    :return: 안쪽 절단선에 닿으면 True.
    """

    left = min(x for x, _ in line.polygon)
    right = max(x for x, _ in line.polygon)
    top = min(y for _, y in line.polygon)
    bottom = max(y for _, y in line.polygon)
    tile_left, tile_top, tile_right, tile_bottom = tile

    return (
        (tile_top > 0 and top - tile_top <= SEAM_TOUCH_MARGIN)
        or (tile_bottom < image_height and tile_bottom - bottom <= SEAM_TOUCH_MARGIN)
        or (tile_left > 0 and left - tile_left <= SEAM_TOUCH_MARGIN)
        or (tile_right < image_width and tile_right - right <= SEAM_TOUCH_MARGIN)
    )


def same_cut_row(first: OCRLine, second: OCRLine) -> bool:
    """
    두 절단 조각이 가로로 겹치거나 맞닿은 같은 행인지 확인한다.

    :param first: 한 타일의 절단 조각.
    :param second: 다른 타일의 절단 조각.
    :return: 세로 겹침·높이 비율·가로 겹침 조건을 모두 만족하면 True.
    """

    first_left = min(x for x, _ in first.polygon)
    first_right = max(x for x, _ in first.polygon)
    first_top = min(y for _, y in first.polygon)
    first_bottom = max(y for _, y in first.polygon)
    second_left = min(x for x, _ in second.polygon)
    second_right = max(x for x, _ in second.polygon)
    second_top = min(y for _, y in second.polygon)
    second_bottom = max(y for _, y in second.polygon)

    first_height = first_bottom - first_top
    second_height = second_bottom - second_top
    smaller_height = min(first_height, second_height)

    if smaller_height <= 0:
        return False

    if max(first_height, second_height) / smaller_height > STITCH_HEIGHT_RATIO_MAX:
        return False

    vertical_overlap = min(first_bottom, second_bottom) - max(first_top, second_top)
    horizontal_overlap = min(first_right, second_right) - max(first_left, second_left)

    return vertical_overlap / smaller_height >= STITCH_ROW_OVERLAP_MIN and horizontal_overlap >= 0


def is_covered_by_other_tile(
    fragment: OCRLine,
    tile: tuple[int, int, int, int],
    detections: list[tuple[tuple[int, int, int, int], OCRLine]],
) -> bool:
    """
    다른 타일이 조각 위치에서 실제로 줄을 감지했는지 확인한다.

    다른 타일이 해당 위치를 놓쳤다면 조각이 유일한 근거이므로 버리지 않는다.

    :param fragment: 절단선 조각 후보.
    :param tile: 조각을 감지한 타일 좌표.
    :param detections: 전체 타일의 (타일, 페이지 좌표 줄) 목록.
    :return: 다른 타일의 줄이 조각 면적의 SEAM_COVERAGE_MIN 이상을 덮으면 True.
    """

    left = min(x for x, _ in fragment.polygon)
    top = min(y for _, y in fragment.polygon)
    right = max(x for x, _ in fragment.polygon)
    bottom = max(y for _, y in fragment.polygon)
    fragment_box = [left, top, right, bottom]

    if (right - left) * (bottom - top) <= 0:
        return False

    for other_tile, other in detections:
        if other_tile == tile:
            continue

        if line_box_overlap(other, fragment_box) >= SEAM_COVERAGE_MIN:
            return True

    return False


def line_position(line: OCRLine) -> tuple[float, float]:
    """
    타일 병합 결과를 위에서 아래·왼쪽에서 오른쪽으로 표시할 위치를 반환한다.

    :param line: 이미지 기준 OCR 행.
    :return: 행 중심 높이와 왼쪽 좌표. 다단 읽기 순서 추론은 아니다.
    """

    return sum(y for _, y in line.polygon) / 4, min(x for x, _ in line.polygon)


def sort_reading_rows(lines: list[OCRLine]) -> list[OCRLine]:
    """
    같은 시각적 행에 놓인 박스를 왼쪽에서 오른쪽으로, 행은 위에서 아래로 정렬한다.

    한 줄이 굵기·색·글자 크기가 다른 여러 박스로 나뉘면 박스 중심 높이가 몇 px씩 달라진다.
    중심 높이를 먼저 비교하면 같은 줄의 단어 순서가 뒤섞이므로, 중심 높이 차이가 두 박스 중
    작은 높이의 ROW_CENTER_TOLERANCE배 이하인 박스를 한 행으로 묶는다. 비교 기준은 행에 처음
    들어온 박스로 고정해 여러 줄에 걸친 큰 박스가 행을 연쇄적으로 합치지 않게 한다.
    다단 읽기 순서 추론은 하지 않는다.

    :param lines: 이미지 좌표의 OCR 행.
    :return: 행 순서와 행 안 x 순서로 정렬한 새 목록.
    """

    rows: list[tuple[float, float, list[OCRLine]]] = []
    for line in sorted(lines, key=line_position):
        top = min(y for _, y in line.polygon)
        bottom = max(y for _, y in line.polygon)
        center = (top + bottom) / 2
        height = max(1.0, bottom - top)
        if rows:
            row_center, row_height, members = rows[-1]
            if abs(center - row_center) <= ROW_CENTER_TOLERANCE * min(height, row_height):
                members.append(line)
                continue

        rows.append((center, height, [line]))

    ordered: list[OCRLine] = []
    for _, _, members in rows:
        ordered.extend(sorted(members, key=lambda member: min(x for x, _ in member.polygon)))

    return ordered


def merge_ocr_line(lines: list[OCRLine], candidate: OCRLine) -> None:
    """
    타일 겹침의 같은 위치 행만 병합하고 더 긴 텍스트·동률이면 높은 신뢰도를 보존한다.

    :param lines: 기존 페이지 좌표 행 목록.
    :param candidate: 새 타일에서 읽은 페이지 좌표 행.
    :return: 없음.
    """

    left = min(x for x, _ in candidate.polygon)
    right = max(x for x, _ in candidate.polygon)
    top = min(y for _, y in candidate.polygon)
    bottom = max(y for _, y in candidate.polygon)
    area = max(1, (right - left) * (bottom - top))

    for index, previous in enumerate(lines):
        pleft = min(x for x, _ in previous.polygon)
        pright = max(x for x, _ in previous.polygon)
        ptop = min(y for _, y in previous.polygon)
        pbottom = max(y for _, y in previous.polygon)
        intersection = max(0, min(right, pright) - max(left, pleft)) * max(
            0, min(bottom, pbottom) - max(top, ptop)
        )
        previous_area = max(1, (pright - pleft) * (pbottom - ptop))

        if intersection / min(area, previous_area) < 0.8:
            continue

        if max(area, previous_area) / min(area, previous_area) > 1.6:
            continue

        if (len(candidate.text), candidate.confidence) > (len(previous.text), previous.confidence):
            lines[index] = candidate

        return

    lines.append(candidate)


def to_bgr_image(image: Image) -> npt.NDArray[np.uint8]:
    """
    Pillow RGB를 RapidOCR BGR 입력 계약에 맞는 연속 메모리 배열로 변환한다.

    :param image: 방향/투명을 정규화한 RGB 픽셀 이미지.
    :return: 색상 순서를 BGR로 바꾼 uint8 배열.
    """

    return np.asarray(image, dtype=np.uint8)[:, :, ::-1].copy()


def line_area(line: OCRLine) -> float:
    """
    긴 원본 행을 짧은 경계 조각보다 먼저 검사할 사각형 면적을 반환한다.

    :param line: 이미지 좌표의 인식 행.
    :return: 행 사각형의 픽셀 면적.
    """

    return (max(x for x, _ in line.polygon) - min(x for x, _ in line.polygon)) * (
        max(y for _, y in line.polygon) - min(y for _, y in line.polygon)
    )


def remove_contained_fragments(lines: list[OCRLine]) -> list[OCRLine]:
    """
    3문자 이상인 조각이 긴 행의 문자열과 사각형에 90% 이상 포함될 때만 중복으로 제외한다.

    다른 위치·다른 문자열·짧은 숫자는 보존한다. 퍼지 문자열 일치로 문자를 삭제하지 않는다.

    :param lines: 분할 감지가 반환한 원본 픽셀 좌표의 행.
    :return: 검증한 포함 중복만 제외하고 위치 순서로 정렬한 행.
    """

    retained: list[OCRLine] = []
    for candidate in sorted(lines, key=line_area, reverse=True):
        # 변경 전 문구가 있는 행은 본문 중복처럼 보여도 검토 근거가 사라지지 않게 보존한다.
        if candidate.original_text is not None:
            retained.append(candidate)
            continue

        text = "".join(unicodedata.normalize("NFKC", candidate.text).split())
        box = [
            min(x for x, _ in candidate.polygon),
            min(y for _, y in candidate.polygon),
            max(x for x, _ in candidate.polygon),
            max(y for _, y in candidate.polygon),
        ]
        duplicate = any(
            len(text) >= 3
            and text in "".join(unicodedata.normalize("NFKC", previous.text).split())
            and line_box_overlap(previous, box) >= 0.9
            for previous in retained
        )
        if not duplicate:
            retained.append(candidate)

    return sort_reading_rows(retained)


def line_box_overlap(line: OCRLine, box: list[float]) -> float:
    """
    문자열을 사용하지 않고 비교할 사각형과 인식 사각형의 교집합 비율을 구한다.

    :param line: 모델이 반환한 이미지 기준 행.
    :param box: 비교할 사각형의 left/top/right/bottom.
    :return: 교집합/비교할 사각형 면적.0이면 해당 사각형과 겹치지 않는다.
    """

    left, top, right, bottom = box
    intersection = max(
        0, min(right, max(x for x, _ in line.polygon)) - max(left, min(x for x, _ in line.polygon))
    ) * max(
        0, min(bottom, max(y for _, y in line.polygon)) - max(top, min(y for _, y in line.polygon))
    )

    return intersection / max(1, (right - left) * (bottom - top))
