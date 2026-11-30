"""
같은 줄에서 겹친 감지 박스를 제한된 행 재인식으로 비교하고 원래 문구를 보존한다.

표 셀 경계·여러 줄·고신뢰도 문구 손실이 있는 후보는 원래 박스를 유지한다.
"""

import unicodedata
from typing import TYPE_CHECKING

import numpy as np
from PIL import ImageOps
from PIL.Image import Image

from domain.common.ocr import OCRLine

if TYPE_CHECKING:
    from worker.ocr import PDFOCR

MAX_RECONCILIATION_CALLS = 16
MIN_CONSENSUS_CONFIDENCE = 0.95
MAX_GROUP_LINES = 6
MAX_GROUP_CANDIDATES = 256


def bounds(line: OCRLine) -> tuple[float, float, float, float]:
    """
    인식 사각형의 좌상단과 우하단을 계산한다.

    :param line: 현재 이미지 좌표의 OCR 행.
    :return: left/top/right/bottom 좌표.
    """

    return (
        min(x for x, _ in line.polygon),
        min(y for _, y in line.polygon),
        max(x for x, _ in line.polygon),
        max(y for _, y in line.polygon),
    )


def same_overlapping_row(first: OCRLine, second: OCRLine) -> bool:
    """
    높이가 비슷하고 가로로 겹치는 같은 기준선의 박스인지 검사한다.

    :param first: 먼저 비교할 박스.
    :param second: 나중에 비교할 박스.
    :return: 단일 행의 겹침 조건을 만족하면 True.
    """

    left, top, right, bottom = bounds(first)
    other_left, other_top, other_right, other_bottom = bounds(second)
    height, other_height = bottom - top, other_bottom - other_top

    if (
        min(height, other_height) < 24
        or min(height, other_height) < max(height, other_height) * 0.65
    ):
        return False

    center_distance = abs((top + bottom - other_top - other_bottom) / 2)

    return center_distance <= min(height, other_height) * 0.25 and min(right, other_right) > max(
        left, other_left
    )


def overlapping_groups(lines: list[OCRLine]) -> list[list[int]]:
    """
    겹친 같은 줄 박스의 연결 그룹을 만들고 후보 수가 많으면 재인식을 생략한다.

    :param lines: 원본 인식 행 목록.
    :return: 두 개 이상 박스가 연결된 원본 인덱스 그룹.
    """

    candidates = [
        index
        for index, line in enumerate(lines)
        if line.original_text is None and bounds(line)[3] - bounds(line)[1] >= 24
    ]
    if len(candidates) > MAX_GROUP_CANDIDATES:
        return []

    groups: list[list[int]] = []
    while candidates:
        group = [candidates.pop(0)]
        for index in group:
            neighbors = [
                other for other in candidates if same_overlapping_row(lines[index], lines[other])
            ]
            group.extend(neighbors)
            candidates = [other for other in candidates if other not in neighbors]

        if 2 <= len(group) <= MAX_GROUP_LINES:
            groups.append(group)

    return groups


def crosses_table_rule(image: Image, box: tuple[int, int, int, int]) -> bool:
    """
    박스 위아래로 이어지는 수직 표선이 있으면 서로 다른 셀의 병합을 거부한다.

    :param image: 원본 RGB 이미지.
    :param box: 병합 후보의 정수 좌표.
    :return: 후보 내부에 위아래로 이어지는 긴 수직선이 있으면 True.
    """

    left, top, right, bottom = box
    padding = max(8, (bottom - top) // 4)

    if top < padding or bottom + padding > image.height:
        return True

    with image.crop((left, top - padding, right, bottom + padding)) as crop:
        with ImageOps.grayscale(crop) as gray:
            ink = np.asarray(gray) < 100
            above = ink[:padding].mean(axis=0) >= 0.8
            below = ink[-padding:].mean(axis=0) >= 0.8
            through = ink.mean(axis=0) >= 0.8
            return bool(np.any(above & below & through))


def normalized_text(text: str) -> str:
    """
    문구 보존 검사에서만 호환 문자와 공백을 정규화한다. 출력 본문은 바꾸지 않는다.

    :param text: 원본 또는 후보의 인식 문구.
    :return: NFKC 정규화 뒤 공백을 제외한 비교 문자열.
    """

    return "".join(unicodedata.normalize("NFKC", text).split())


def reconcile_overlapping_lines(ocr: "PDFOCR", image: Image, lines: list[OCRLine]) -> list[OCRLine]:
    """
    겹친 단일 행을 두 번 읽어 일치할 때만 합치고 변경 전 문구·점수를 보존한다.

    문서당 추가 호출은 16회다. 일치 여부는 정확도 보장이 아니므로 변경 결과는 검토 필요로 남긴다.

    :param ocr: 추가 호출과 병합 수를 기록하는 현재 작업의 OCR 실행기.
    :param image: 박스 좌표의 기준이 되는 원본 RGB 이미지.
    :param lines: 감지·타일 병합을 마친 행.
    :return: 확인된 병합 결과와 변경하지 않은 원래 행.
    """

    removed: set[int] = set()
    merged: list[OCRLine] = []

    for group in overlapping_groups(lines):
        if ocr.reconciliation_calls + 2 > MAX_RECONCILIATION_CALLS:
            break

        originals = sorted((lines[index] for index in group), key=lambda line: bounds(line)[0])
        boxes = [bounds(line) for line in originals]
        height = max(box[3] - box[1] for box in boxes)
        padding = max(4, min(16, round(height * 0.05)))
        left = max(0, int(min(box[0] for box in boxes)) - padding)
        top = max(0, int(min(box[1] for box in boxes)) - padding)
        right = min(image.width, int(max(box[2] for box in boxes)) + padding + 1)
        bottom = min(image.height, int(max(box[3] for box in boxes)) + padding + 1)
        if right <= left or bottom <= top or crosses_table_rule(image, (left, top, right, bottom)):
            continue

        with image.crop((left, top, right, bottom)) as crop:
            ocr.reconciliation_calls += 1
            first = ocr.recognize_crop(crop)
            with ImageOps.autocontrast(crop) as adjusted:
                ocr.reconciliation_calls += 1
                second = ocr.recognize_crop(adjusted)

        if first is None or second is None or first.text != second.text or not first.text.strip():
            continue

        if min(first.confidence, second.confidence) < MIN_CONSENSUS_CONFIDENCE:
            continue

        text = normalized_text(first.text)
        if any(
            line.confidence >= MIN_CONSENSUS_CONFIDENCE and normalized_text(line.text) not in text
            for line in originals
        ):
            continue

        if len(text) < max(len(normalized_text(line.text)) for line in originals):
            continue

        merged.append(
            OCRLine(
                text=first.text,
                confidence=min(first.confidence, second.confidence),
                polygon=[(left, top), (right, top), (right, bottom), (left, bottom)],
                original_text=" | ".join(line.text for line in originals),
                original_confidence=min(line.confidence for line in originals),
            )
        )
        removed.update(group)
        ocr.reconciled_groups += 1

    return [line for index, line in enumerate(lines) if index not in removed] + merged
