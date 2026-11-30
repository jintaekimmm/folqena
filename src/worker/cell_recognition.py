"""
셀 재인식이 반환한 줄별 픽셀 영역과 선택 전후 문구를 내부 결과로 보존한다.
"""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from domain.common.recognition import RecognitionLine


class CellSpacingMatch(BaseModel):
    """
    공백 선택에 사용한 원래 OCR ID와 변경 전 셀 줄 인덱스를 연결한다.
    """

    model_config = ConfigDict(extra="forbid")
    crop_line_index: int
    raw_id: str


class CropCandidate(BaseModel):
    """
    공백 선택 전 셀 재인식의 본문·점수·줄 다각형·이전 변경 근거를 모두 보존한다.
    """

    model_config = ConfigDict(extra="forbid")
    text: str
    confidence: float | None
    original_text: str | None
    original_confidence: float | None
    lines: list[RecognitionLine]
    spacing_matches: list[CellSpacingMatch]


@dataclass(frozen=True)
class CellLine:
    """
    셀 crop 원점 기준의 글자 줄 영역과 실제 인식 점수를 기록한다.
    """

    bounds: tuple[int, int, int, int]
    text: str
    confidence: float
    original_text: str | None
    original_confidence: float | None
    compact_selected: bool


@dataclass(frozen=True)
class CellRecognition:
    """
    기존 셀 본문 계약을 유지하면서 선택된 각 줄의 위치와 근거를 함께 반환한다.
    """

    text: str
    confidence: float | None
    original_text: str | None
    original_confidence: float | None
    lines: tuple[CellLine, ...]
