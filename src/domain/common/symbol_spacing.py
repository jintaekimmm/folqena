"""
한국어 인식 모델이 기호 뒤에서 빠뜨린 단어 공백을 줄 이미지의 실제 글자 간격으로만 복원한다.

대상은 글머리·닫는 괄호·구분 기호(SPACE_AFTER_SYMBOLS) 바로 뒤에 한글/영문이 공백 없이 붙은 위치다.
줄 영역을 감지 없이 한 번 더 행 인식해 CTC 열 위치로 글자 중심을 얻는다.
두 글자 사이 가장 긴 빈 열 구간이 줄 잉크 높이의 MIN_GAP_RATIO 이상일 때만 공백을 넣는다.
글자는 바꾸지 않는다. 다시 읽은 글자열이 원래 글자열(공백 제외)과 다르면 아무것도 바꾸지 않는다.
언어 모델·사전·정답으로 공백을 추측하지 않는다.

KDoc 개발 분할 97페이지에서 임계 0.3은 빠진 공백 1,040개를 복원하고 3개를 잘못 넣었다(정밀도 99.7%).
"""

import math
from collections.abc import Sequence
from typing import Protocol

import numpy as np
import numpy.typing as npt

SPACING_POLICY = "symbol_gap_v2"
# 개발 자료에서 넓은 간격 뒤 공백이 거의 항상 맞았던 기호만 둔다.
# 여는 괄호·하이픈·가운뎃점·물결 등은 붙여 쓰는 경우가 많아 제외했다. ']'는 법령명 낫표 '」'를
# 잘못 읽은 경우가 섞여(「법률」에, 「주택법」제5조) 넓은 여백에도 붙여 쓰므로 제외했다.
# ','·'.'는 뒤 글자가 한글/영문일 때만 대상이 되므로 숫자 구분자에는 적용되지 않는다.
SPACE_AFTER_SYMBOLS = frozenset(")>:;※ᄋ→*=%,.")
MIN_GAP_RATIO = 0.3
CROP_PADDING = 3
MIN_CROP_HEIGHT = 8
# RapidOCR 3.10.0 행 인식 입력은 높이 48·최소 너비 320이다. CTC 열을 crop 좌표로 바꿀 때 사용한다.
REC_INPUT_HEIGHT = 48
REC_MIN_INPUT_WIDTH = 320


class WordPositions(Protocol):
    """
    행 인식 결과의 글자 묶음과 CTC 열 위치(RapidOCR WordInfo의 공개 필드)다.
    """

    @property
    def words(self) -> Sequence[Sequence[str]]:
        """
        단어별 글자 목록.

        :return: 글자 목록.
        """

    @property
    def word_cols(self) -> Sequence[Sequence[int]]:
        """
        단어별 글자의 CTC 열 위치.

        :return: 열 위치 목록.
        """

    @property
    def line_txt_len(self) -> float:
        """
        CTC 출력 전체 열 수.

        :return: 열 수.
        """


class LineRecognition(Protocol):
    """
    감지 없는 행 인식 응답에서 이 모듈이 읽는 필드다.
    """

    @property
    def txts(self) -> object:
        """
        인식 문구 묶음. None이면 인식 결과가 없다.

        :return: 문구 묶음 또는 None.
        """

    @property
    def word_results(self) -> Sequence[WordPositions] | None:
        """
        줄별 글자 위치 정보.

        :return: 위치 정보 목록 또는 None.
        """


class LineRecognizer(Protocol):
    """
    return_word_box를 지원하는 행 인식 호출 형태다. 고정 RapidOCR 인스턴스가 이를 만족한다.
    """

    def __call__(
        self,
        img_content: npt.NDArray[np.uint8],
        *,
        use_det: bool,
        use_cls: bool,
        use_rec: bool,
        return_word_box: bool,
    ) -> LineRecognition:
        """
        crop 한 장을 감지 없이 행 인식한다.

        :param img_content: BGR crop.
        :param use_det: 감지 사용 여부.
        :param use_cls: 방향 분류 사용 여부.
        :param use_rec: 행 인식 사용 여부.
        :param return_word_box: 글자 위치 반환 여부.
        :return: 인식 응답.
        """


def is_word_character(character: str) -> bool:
    """
    공백 복원 대상의 뒤 글자(한글 음절 또는 ASCII 영문)인지 확인한다.

    :param character: 한 글자.
    :return: 한글 음절이나 ASCII 영문이면 True.
    """

    return "가" <= character <= "힣" or (character.isascii() and character.isalpha())


def candidate_indices(text: str) -> list[int]:
    """
    공백 없이 기호 뒤에 한글/영문이 이어지는 위치를 공백 제외 글자열 index로 반환한다.

    :param text: 인식 문구.
    :return: 공백을 넣을 수 있는 앞 글자(기호)의 index 목록.
    """

    compact_index = -1
    previous_was_space = False
    previous_character = ""
    indices = []

    for character in text:
        if character.isspace():
            previous_was_space = True
            continue

        compact_index += 1
        follows_symbol = (
            previous_character in SPACE_AFTER_SYMBOLS
            and not previous_was_space
            and is_word_character(character)
        )
        if follows_symbol:
            indices.append(compact_index - 1)

        previous_character = character
        previous_was_space = False

    return indices


def longest_empty_run(empty_columns: npt.NDArray[np.bool_], start: float, end: float) -> int:
    """
    두 글자 중심 사이에서 잉크가 없는 연속 열의 최대 길이를 센다.

    :param empty_columns: 열별 잉크 없음 여부.
    :param start: 앞 글자 중심 x.
    :param end: 뒤 글자 중심 x.
    :return: 가장 긴 빈 열 구간 길이(px).
    """

    best = 0
    run = 0

    for value in empty_columns[max(0, math.floor(start)) : min(len(empty_columns), math.ceil(end))]:
        run = run + 1 if value else 0
        best = max(best, run)

    return best


def restore_symbol_spaces(
    model: LineRecognizer,
    image: npt.NDArray[np.uint8],
    polygon: list[tuple[float, float]],
    text: str,
) -> str | None:
    """
    한 인식 줄에서 기호 뒤 넓은 실제 간격에 공백을 넣은 문구를 반환한다.

    :param model: 같은 고정 모델·설정의 RapidOCR. 호출자가 동시 사용을 막는다.
    :param image: 줄 좌표 기준 BGR 이미지.
    :param polygon: 이미지 좌표의 줄 다각형.
    :param text: 원래 인식 문구.
    :return: 공백을 하나 이상 넣은 문구. 대상이 없거나 근거가 부족하면 None.
    """

    candidates = candidate_indices(text)
    if not candidates:
        return None

    height, width = image.shape[:2]
    left = max(0, math.floor(min(x for x, _ in polygon)) - CROP_PADDING)
    top = max(0, math.floor(min(y for _, y in polygon)) - CROP_PADDING)
    right = min(width, math.ceil(max(x for x, _ in polygon)) + CROP_PADDING)
    bottom = min(height, math.ceil(max(y for _, y in polygon)) + CROP_PADDING)

    if bottom - top < MIN_CROP_HEIGHT or right - left < MIN_CROP_HEIGHT:
        return None

    crop = np.ascontiguousarray(image[top:bottom, left:right])

    result = model(crop, use_det=False, use_cls=False, use_rec=True, return_word_box=True)

    if result.txts is None or not result.word_results:
        return None

    info = result.word_results[0]
    characters = [character for word in info.words for character in word]
    columns = [column for word in info.word_cols for column in word]
    compact = "".join(text.split())

    if (
        len(characters) != len(columns)
        or "".join("".join(characters).split()) != compact
        or not info.line_txt_len
    ):
        return None

    crop_height, crop_width = crop.shape[:2]
    natural_width = math.ceil(REC_INPUT_HEIGHT * crop_width / crop_height)
    input_width = max(REC_MIN_INPUT_WIDTH, natural_width)
    resized_width = min(input_width, natural_width)
    column_width = input_width / info.line_txt_len
    to_crop = crop_width / resized_width
    centers = [
        (column + 0.5) * column_width * to_crop
        for character, column in zip(characters, columns, strict=True)
        if not character.isspace()
    ]

    if len(centers) != len(compact):
        return None

    # OpenCV는 OCR worker 이미지에만 있다. OCR 결과를 다룰 때만 이 함수가 호출된다.
    import cv2

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    _, ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink_rows = np.where(ink.any(axis=1))[0]

    if not len(ink_rows):
        return None

    ink_height = float(ink_rows.max() - ink_rows.min() + 1)
    empty_columns = ~ink.any(axis=0)

    spaced_after = {
        index
        for index in candidates
        if longest_empty_run(empty_columns, centers[index], centers[index + 1]) / ink_height
        >= MIN_GAP_RATIO
    }

    if not spaced_after:
        return None

    output: list[str] = []
    compact_index = -1

    for position, character in enumerate(text):
        output.append(character)
        if character.isspace():
            continue

        compact_index += 1
        next_is_space = position + 1 < len(text) and text[position + 1].isspace()
        if compact_index in spaced_after and not next_is_space:
            output.append(" ")

    return "".join(output)
