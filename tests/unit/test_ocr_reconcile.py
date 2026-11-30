"""
합성 박스로 한 줄 병합의 문구 보존·표선 차단·재인식 합의와 호출 상한을 검사한다.
"""

from PIL import Image, ImageDraw

from worker.ocr import PDFOCR, OCRLine
from worker.ocr_reconcile import MAX_RECONCILIATION_CALLS, reconcile_overlapping_lines


def make_line(text: str, left: int, right: int, confidence: float = 0.8) -> OCRLine:
    """
    높이 40픽셀인 합성 인식 행을 생성한다.

    :param text: 공개 합성 문구.
    :param left: 왼쪽 좌표.
    :param right: 오른쪽 좌표.
    :param confidence: 합성 모델 점수.
    :return: 테스트용 인식 행.
    """

    return OCRLine(
        text=text,
        confidence=confidence,
        polygon=[(left, 40), (right, 40), (right, 80), (left, 80)],
    )


class ConsensusOCR(PDFOCR):
    """
    실제 모델 없이 합성 재인식 응답을 순서대로 반환한다.
    """

    def __init__(self, responses: list[OCRLine]) -> None:
        """
        호출 예산과 순서가 고정된 재인식 응답을 준비한다.

        :param responses: 각 재인식 호출에서 반환할 합성 응답.
        :return: 없음.
        """

        super().__init__()
        self.responses = iter(responses)

    def recognize_crop(self, image: Image.Image) -> OCRLine | None:
        """
        호출자가 전달한 합성 crop 대신 고정 응답을 사용한다.

        :param image: 이 테스트에서 모델에 보내지 않는 합성 이미지.
        :return: 다음 고정 응답.
        """

        return next(self.responses)


def test_overlap_consensus_preserves_originals_and_coordinates() -> None:
    """
    겹친 행을 합칠 때 고신뢰도 문구와 원래 박스 문구·최소 점수를 보존한다.

    :return: 없음.
    """

    lines = [make_line("ALPHA", 20, 100, 0.99), make_line("BETA", 90, 180)]
    consensus = make_line("ALPHA BETA", 0, 170, 0.99)
    ocr = ConsensusOCR([consensus, consensus])

    with Image.new("RGB", (240, 140), "white") as image:
        result = reconcile_overlapping_lines(ocr, image, lines)

    assert len(result) == 1
    assert result[0].text == "ALPHA BETA"
    assert result[0].original_text == "ALPHA | BETA"
    assert result[0].original_confidence == 0.8
    assert result[0].polygon == [(16, 36), (185, 36), (185, 85), (16, 85)]
    assert ocr.reconciliation_calls == 2
    assert ocr.reconciled_groups == 1


def test_overlap_rejects_disagreement_and_loss_of_trusted_text() -> None:
    """
    두 응답이 다르거나 고신뢰도 문구가 빠지면 원래 박스를 그대로 유지한다.

    :return: 없음.
    """

    lines = [make_line("ALPHA", 20, 100, 0.99), make_line("BETA", 90, 180)]
    first = make_line("ALPHA BETA", 0, 170, 0.99)
    missing = make_line("OTHER BETA", 0, 170, 0.99)

    for responses in ([first, missing], [missing, missing]):
        ocr = ConsensusOCR(responses)
        with Image.new("RGB", (240, 140), "white") as image:
            assert reconcile_overlapping_lines(ocr, image, lines) == lines

        assert ocr.reconciled_groups == 0


def test_overlap_preserves_table_cells_and_adjacent_rows() -> None:
    """
    위아래로 이어진 표선·인접하지만 겹치지 않는 셀·다른 줄은 재인식하지 않는다.

    :return: 없음.
    """

    lines = [make_line("ALPHA", 20, 100), make_line("BETA", 90, 180)]
    ocr = ConsensusOCR([])

    with Image.new("RGB", (240, 140), "white") as image:
        ImageDraw.Draw(image).line((95, 0, 95, 140), fill="black", width=2)
        assert reconcile_overlapping_lines(ocr, image, lines) == lines

    with Image.new("RGB", (240, 140), "white") as image:
        adjacent = [lines[0], make_line("BETA", 105, 180)]
        assert reconcile_overlapping_lines(ocr, image, adjacent) == adjacent
        second_row = lines[1].model_copy(
            update={"polygon": [(90, 70), (180, 70), (180, 110), (90, 110)]}
        )
        assert reconcile_overlapping_lines(ocr, image, [lines[0], second_row]) == [
            lines[0],
            second_row,
        ]

    assert ocr.reconciliation_calls == 0


def test_overlap_respects_document_call_budget() -> None:
    """
    문서 호출 상한이 남지 않으면 추가 모델 호출 없이 원래 결과를 반환한다.

    :return: 없음.
    """

    lines = [make_line("ALPHA", 20, 100), make_line("BETA", 90, 180)]
    ocr = ConsensusOCR([])
    ocr.reconciliation_calls = MAX_RECONCILIATION_CALLS - 1

    with Image.new("RGB", (240, 140), "white") as image:
        assert reconcile_overlapping_lines(ocr, image, lines) == lines

    assert ocr.reconciliation_calls == MAX_RECONCILIATION_CALLS - 1


class FragmentOCR(PDFOCR):
    """
    포함 중복이 있는 고정 감지 결과로 기본 모드의 출력 보존을 검사한다.
    """

    def recognize_tiled(self, image: Image.Image) -> list[OCRLine]:
        """
        같은 위치의 포함 문구와 짧은 숫자·다른 문구를 반환한다.

        :param image: 실제 모델로 전달하지 않는 합성 이미지.
        :return: 중복 제거와 내용 보존을 함께 검사할 고정 행.
        """

        return [
            OCRLine(
                text="PUBLIC DOCUMENT",
                confidence=0.99,
                polygon=[(10, 10), (220, 10), (220, 30), (10, 30)],
            ),
            OCRLine(
                text="DOCUMENT",
                confidence=0.99,
                polygon=[(100, 10), (210, 10), (210, 30), (100, 30)],
            ),
            OCRLine(
                text="OTHER",
                confidence=0.99,
                polygon=[(100, 10), (210, 10), (210, 30), (100, 30)],
            ),
            OCRLine(
                text="0",
                confidence=0.99,
                polygon=[(20, 10), (30, 10), (30, 30), (20, 30)],
            ),
        ]


def test_standard_mode_removes_only_evidenced_contained_fragment() -> None:
    """
    기본 모드에서도 위치·문구가 일치하는 포함 중복만 제거하고 다른 내용과 숫자는 보존한다.

    :return: 없음.
    """

    with Image.new("RGB", (240, 140), "white") as image:
        ocr = FragmentOCR()
        result = ocr.recognize(image)

    assert {line.text for line in result} == {"PUBLIC DOCUMENT", "OTHER", "0"}
    assert ocr.merged_fragments == 1
    assert ocr.reconciliation_calls == 0
