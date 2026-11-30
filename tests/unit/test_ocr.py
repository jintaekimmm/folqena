"""
모델 없이 OCR 좌표 변환·중복 제거·영역 병합과 모델 준비 검증을 검사한다.
"""

from itertools import pairwise
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest
from docling_core.types.doc.base import BoundingBox, CoordOrigin
from docling_core.types.doc.document import DoclingDocument
from PIL import Image

from domain.common.ooxml import InvalidDocument
from tests.fixtures.pdf import make_pdf
from worker.ocr import PDFOCR, OCRLine
from worker.parse_pdf import add_ocr_region, merge_regions, parse_pdf


def test_configured_tiles_cover_image_without_resizing(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    작은 감지 타일 설정에서도 원본 픽셀 전체를 덮고 크기를 결과 정책에 기록한다.

    :param monkeypatch: OCR 최대 변 환경을 테스트 동안만 대체한다.
    :return: 없음.
    """

    from worker.ocr import tile_starts

    monkeypatch.setenv("OCR_MAX_SIDE", "1024")
    engine = PDFOCR()
    assert (engine.tile_width, engine.tile_height, engine.detection_limit) == (1024, 1024, 1024)

    positions = tile_starts(3505, engine.tile_height)
    assert positions[0] == 0
    assert positions[-1] + engine.tile_height == 3505
    assert all(right <= left + 1024 for left, right in pairwise(positions))


class FixedOCR(PDFOCR):
    """
    좌표 정책 검사에만 쓰는 고정 응답이며 실제 OCR 정확도 검사와 구분한다.
    """

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        """
        기존 텍스트와 겹친 행 및 새 이미지 행을 고정 좌표로 반환한다.

        :param image: 테스트의 200x200 픽셀 crop.
        :return: 기존 텍스트와 신규 텍스트를 나타내는 합성 두 행.
        """

        assert image.size == (200, 200)
        return [
            OCRLine(
                text="duplicate", confidence=0.9, polygon=[(10, 10), (100, 10), (100, 40), (10, 40)]
            ),
            OCRLine(
                text="new evidence",
                confidence=0.95,
                polygon=[(10, 100), (100, 100), (100, 140), (10, 140)],
            ),
        ]


@pytest.mark.parametrize("native_bottom", [130, 140, 139.984])
def test_ocr_preserves_pdf_geometry_and_removes_native_overlap(native_bottom: float) -> None:
    """
    고정 응답으로 픽셀→PDF 좌표와 기존 텍스트/높이가 1pt 미만인 기준선의 겹침 제거를 확인한다.

    :param native_bottom: 일반 사각형 또는 높이가 1pt 미만인 글자 기준선의 아래 좌표.
    :return: 없음.
    """

    document = DoclingDocument(name="synthetic")
    ocr = FixedOCR()
    image = Image.new("RGB", (400, 400))

    try:
        add_ocr_region(
            document,
            1,
            image,
            (100, 100, 300, 300),
            [
                (
                    BoundingBox(
                        l=55, r=100, b=native_bottom, t=140, coord_origin=CoordOrigin.BOTTOMLEFT
                    ),
                    "duplicate",
                )
            ],
            ocr,
        )
    finally:
        image.close()

    assert [item.text for item in document.texts] == ["new evidence"]
    box = document.texts[0].prov[0].bbox
    assert (box.l, box.r, box.t, box.b) == (55, 100, 100, 120)
    assert ocr.items == [{"ref": "#/texts/0", "confidence": 0.95}]


def test_overlapping_image_regions_are_merged_and_clipped() -> None:
    """
    겹친 이미지와 페이지 밖 영역이 중복 인식 영역을 만들지 않는지 확인한다.

    :return: 없음.
    """

    regions = merge_regions([(-5, 0, 50, 50), (40, 40, 120, 110), (20, 20, 30, 30)], 100, 100)
    assert regions == [(0, 0, 200, 200)]


def test_text_pdf_does_not_call_ocr() -> None:
    """
    OCR 모델이 없는 기본 컨테이너에서도 텍스트 PDF는 OCR 호출 없이 추출되는지 확인한다.

    :return: 없음.
    """

    ocr = PDFOCR()
    result = parse_pdf(make_pdf(), ocr)
    assert len(result.texts) == 2
    assert ocr.regions == 0 and not ocr.items


def test_missing_ocr_models_are_explicit_failure(tmp_path: Path) -> None:
    """
    준비하지 않은 모델을 다운로드하거나 빈 결과로 바꾸지 않는지 확인한다.

    :param tmp_path: 모델이 없는 임시 디렉터리.
    :return: 없음.
    """

    with pytest.raises(InvalidDocument, match="OCR_MODELS_NOT_PROVISIONED"):
        PDFOCR(tmp_path).verify_models()


class TiledOCR(PDFOCR):
    """
    고정 타일 응답으로 겹침/저신뢰도 보존을 검사한다. 실제 모델 검사는 별도다.
    """

    def __init__(self) -> None:
        """
        두 타일의 호출 순서만 테스트 인스턴스에 기록한다.

        :return: 없음.
        """

        super().__init__()
        self.calls = 0

    def predict_tile(self, image: Image.Image) -> list[OCRLine]:
        """
        겹친 같은 행과 각 타일의 고유 행을 반환한다.

        :param image: 너비 1000/높이 1536인 합성 타일.
        :return: 낮은 점수 행과 정상 행을 포함한 고정 응답.
        """

        assert image.size == (1000, 1536)
        self.calls += 1

        if self.calls == 1:
            return [
                OCRLine(
                    text="faint text",
                    confidence=0.2,
                    polygon=[(10, 100), (200, 100), (200, 130), (10, 130)],
                ),
                OCRLine(
                    text="shared text",
                    confidence=0.9,
                    polygon=[(10, 1400), (200, 1400), (200, 1430), (10, 1430)],
                ),
            ]

        return [
            OCRLine(
                text="shared text",
                confidence=0.95,
                polygon=[(10, 120), (200, 120), (200, 150), (10, 150)],
            ),
            OCRLine(
                text="bottom text",
                confidence=0.9,
                polygon=[(10, 900), (200, 900), (200, 930), (10, 930)],
            ),
        ]


def test_tiled_ocr_keeps_faint_text_and_page_edges_without_duplicates() -> None:
    """
    낮은 점수도 보존하고 타일 중복은 제거하며 검토 필요 품질로 구분한다.

    :return: 없음.
    """

    document = DoclingDocument(name="tile fixture")
    ocr = TiledOCR()

    with Image.new("RGB", (1000, 2816), "white") as image:
        add_ocr_region(document, 1, image, (0, 0, 1000, 2816), [], ocr, scale=1)

    assert [item.text for item in document.texts] == ["faint text", "shared text", "bottom text"]
    assert ocr.calls == 2
    assert ocr.quality()["status"] == "needs_review"
    assert ocr.quality()["low_confidence_lines"] == 1
    assert document.texts[-1].prov[0].bbox.t == 2180


def test_native_overlap_cannot_discard_different_ocr_text() -> None:
    """
    위치가 겹쳐도 기존 문자열과 다르면 새 OCR 내용을 버리지 않는다.

    :return: 없음.
    """

    document = DoclingDocument(name="partial native fixture")
    ocr = FixedOCR()

    with Image.new("RGB", (400, 400)) as image:
        add_ocr_region(
            document,
            1,
            image,
            (100, 100, 300, 300),
            [
                (
                    BoundingBox(l=55, r=100, b=130, t=145, coord_origin=CoordOrigin.BOTTOMLEFT),
                    "partial native",
                )
            ],
            ocr,
        )

    assert [item.text for item in document.texts] == ["duplicate", "new evidence"]


class FormImageOCR(PDFOCR):
    """
    폼 이미지 crop 좌표만 확인하는 고정 adapter이며 모델 정확도 검사와 구분한다.
    """

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        """
        실제 PDF 렌더에서 두 폼의 이동 행렬이 합성된 crop 크기를 확인한다.

        :param image: 원본 폼의 이미지 영역만 렌더한 crop.
        :return: 위치 변환 확인용 합성 행.
        """

        assert image.size == (168, 84)
        return [
            OCRLine(
                text="image evidence",
                confidence=0.9,
                polygon=[(1, 1), (100, 1), (100, 30), (1, 30)],
            )
        ]


def test_nested_form_image_uses_combined_page_transform() -> None:
    """
    폼 안의 이미지를 페이지 전체로 오인하거나 잘못된 위치에서 crop하지 않는지 확인한다.

    :return: 없음.
    """

    from tests.fixtures.pdf import make_form_pdf

    document = parse_pdf(make_form_pdf(image=True), FormImageOCR())
    assert "FORM EVIDENCE" in document.texts[0].text
    box = document.texts[1].prov[0].bbox
    assert box.l == pytest.approx(70.08)
    assert box.t == pytest.approx(110.16)


def test_missing_or_unknown_quality_cannot_be_published_as_success() -> None:
    """
    이전 버전·누락·알 수 없는 품질 상태가 자동 완료로 바뀌지 않는지 확인한다.

    :return: 없음.
    """

    from pydantic import ValidationError

    from worker.documents import ParsedResultGate

    for payload in [
        '{"schema_version":1}',
        '{"schema_version":2}',
        '{"schema_version":2,"quality":{"status":"unknown"}}',
    ]:
        with pytest.raises(ValidationError):
            ParsedResultGate.model_validate_json(payload)

    accepted = ParsedResultGate.model_validate_json(
        '{"schema_version":2,"quality":{"status":"needs_review"}}'
    )
    assert accepted.quality.status == "needs_review"


def test_rapidocr_input_uses_bgr_instead_of_swapping_colored_text() -> None:
    """
    색 있는 글자가 Pillow/RapidOCR의 색상 순서 차이로 뒤바뀌는 회귀를 방지한다.

    :return: 없음.
    """

    from worker.ocr import to_bgr_image

    with Image.new("RGB", (1, 1), (255, 20, 3)) as image:
        array = to_bgr_image(image)

    assert array[0, 0].tolist() == [3, 20, 255]
    assert array.flags.c_contiguous


class RefinedOCR(FixedOCR):
    """
    원래 점수도 높은 행의 문구가 바뀐 경우를 고정 응답으로 재현한다.
    """

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        """
        바뀐 본문과 이전 본문/점수를 같은 행에 넣어 게시 경계를 검사한다.

        :param image: 기존 고정 응답과 같은 200x200 crop.
        :return: 실제 모델이 아닌 변경 전/후 문구를 포함한 두 행.
        """

        return [
            line.model_copy(
                update={"original_text": "previous reading", "original_confidence": 0.9}
            )
            for line in super().recognize(image)
        ]


def test_changed_text_cannot_pass_review_even_with_high_original_score() -> None:
    """
    두 결과의 점수가 높더라도 다른 문구를 자동 완료로 게시하지 않는지 확인한다.

    :return: 없음.
    """

    document = DoclingDocument(name="synthetic")
    ocr = RefinedOCR()

    with Image.new("RGB", (400, 400), "white") as image:
        add_ocr_region(document, 1, image, (100, 100, 300, 300), [], ocr)

    assert ocr.quality()["low_confidence_lines"] == 0
    assert ocr.quality()["status"] == "needs_review"
    assert all(issue["code"] == "OCR_RECOGNITION_CHANGED" for issue in ocr.issues)
    assert len(ocr.issues) == 2
    assert all(item["original_text"] == "previous reading" for item in ocr.items)


def test_fragment_filter_preserves_new_text_positions_and_short_numbers() -> None:
    """
    같은 위치의 포함 문자열만 제거하고 새 문구·다른 위치·짧은 숫자는 보존한다.

    :return: 없음.
    """

    from worker.ocr import remove_contained_fragments

    lines = [
        OCRLine(
            text="DOCUMENT TEXT", confidence=0.9, polygon=[(0, 0), (200, 0), (200, 20), (0, 20)]
        ),
        OCRLine(text="TEXT", confidence=0.9, polygon=[(150, 0), (200, 0), (200, 20), (150, 20)]),
        OCRLine(text="NEW", confidence=0.9, polygon=[(150, 0), (200, 0), (200, 20), (150, 20)]),
        OCRLine(text="TEXT", confidence=0.9, polygon=[(300, 0), (350, 0), (350, 20), (300, 20)]),
        OCRLine(text="0", confidence=0.9, polygon=[(10, 0), (20, 0), (20, 20), (10, 20)]),
    ]
    result = remove_contained_fragments(lines)
    assert len(result) == 4
    assert any(line.text == "NEW" for line in result)
    assert any(line.text == "0" for line in result)
    assert any(line.text == "TEXT" and line.polygon[0][0] == 300 for line in result)


class SeamOCR(PDFOCR):
    """
    타일 절단선이 줄 중간을 지날 때의 고정 응답이며 실제 모델 정확도 검사와 구분한다.
    """

    def __init__(self) -> None:
        """
        타일 호출 순서만 기록한다.

        :return: 없음.
        """

        super().__init__()
        self.calls = 0

    def predict_tile(self, image: Image.Image) -> list[OCRLine]:
        """
        첫 타일은 아래 절단선의 줄 조각을, 둘째 타일은 같은 줄 전체와 위 절단선 조각을 반환한다.

        :param image: 너비 1000/높이 1536인 합성 타일.
        :return: 절단 조각과 온전한 줄을 포함한 고정 응답.
        """

        assert image.size == (1000, 1536)
        self.calls += 1

        if self.calls == 1:
            return [
                OCRLine(
                    text="upper text",
                    confidence=0.99,
                    polygon=[(10, 1000), (300, 1000), (300, 1040), (10, 1040)],
                ),
                OCRLine(
                    text="line above seam",
                    confidence=0.97,
                    polygon=[(10, 1265), (300, 1265), (300, 1300), (10, 1300)],
                ),
                OCRLine(
                    text="cut garbage",
                    confidence=0.4,
                    polygon=[(10, 1510), (300, 1510), (300, 1536), (10, 1536)],
                ),
                OCRLine(
                    text="only evidence",
                    confidence=0.6,
                    polygon=[(600, 1515), (900, 1515), (900, 1536), (600, 1536)],
                ),
            ]

        return [
            OCRLine(
                text="lower half",
                confidence=0.3,
                polygon=[(10, 0), (300, 0), (300, 15), (10, 15)],
            ),
            OCRLine(
                text="whole seam line",
                confidence=0.98,
                polygon=[(10, 230), (300, 230), (300, 275), (10, 275)],
            ),
        ]


def test_tile_seam_fragments_are_replaced_by_the_covering_tile_line() -> None:
    """
    절단선 조각은 다른 타일이 같은 위치를 읽은 경우에만 버리고, 유일한 근거인 조각은 남긴다.

    :return: 없음.
    """

    ocr = SeamOCR()
    with Image.new("RGB", (1000, 2816), "white") as image:
        lines = ocr.recognize_tiled(image)

    assert [line.text for line in lines] == [
        "upper text",
        "line above seam",
        "whole seam line",
        "only evidence",
    ]
    assert ocr.seam_fragments_removed == 2
    assert ocr.metadata()["seam_fragments_removed"] == 2


def test_seam_rule_keeps_image_borders_and_lines_without_covering_tile() -> None:
    """
    이미지 바깥 경계에 닿은 줄과 다른 타일이 온전히 덮지 못하는 큰 박스는 버리지 않는다.

    :return: 없음.
    """

    from worker.ocr import is_seam_fragment

    tiles = [(0, 0, 1000, 1536), (0, 1280, 1000, 2816)]
    first_tile, second_tile = tiles

    page_top_line = OCRLine(
        text="title", confidence=0.9, polygon=[(10, 2), (300, 2), (300, 40), (10, 40)]
    )
    page_bottom_line = OCRLine(
        text="footer", confidence=0.9, polygon=[(10, 2790), (300, 2790), (300, 2816), (10, 2816)]
    )
    tall_line = OCRLine(
        text="tall", confidence=0.9, polygon=[(10, 1300), (300, 1300), (300, 1536), (10, 1536)]
    )
    small_cut_line = OCRLine(
        text="cut", confidence=0.4, polygon=[(10, 1500), (300, 1500), (300, 1536), (10, 1536)]
    )
    near_but_uncut_line = OCRLine(
        text="near", confidence=0.9, polygon=[(10, 1480), (300, 1480), (300, 1525), (10, 1525)]
    )

    assert not is_seam_fragment(page_top_line, first_tile, tiles, 1000, 2816)
    assert not is_seam_fragment(page_bottom_line, second_tile, tiles, 1000, 2816)
    assert not is_seam_fragment(tall_line, first_tile, tiles, 1000, 2816)
    assert is_seam_fragment(small_cut_line, first_tile, tiles, 1000, 2816)
    assert not is_seam_fragment(small_cut_line, first_tile, [first_tile], 1000, 2816)
    assert not is_seam_fragment(near_but_uncut_line, first_tile, tiles, 1000, 2816)


class WideLineOCR(PDFOCR):
    """
    넓은 페이지에서 긴 줄이 두 가로 타일에 각각 잘린 고정 응답이며 실제 모델 정확도 검사와 구분한다.
    """

    def __init__(self, crop_text: str | None) -> None:
        """
        합친 영역 재인식이 반환할 문구와 호출 기록을 준비한다.

        :param crop_text: recognize_crop 응답 문구. None이면 응답 없음을 흉내 낸다.
        :return: 없음.
        """

        super().__init__()
        self.crop_text = crop_text
        self.tile_calls = 0
        self.crop_sizes: list[tuple[int, int]] = []

    def predict_tile(self, image: Image.Image) -> list[OCRLine]:
        """
        왼쪽 타일은 오른쪽 경계에, 오른쪽 타일은 왼쪽 경계에 잘린 같은 행 조각과 별도 셀을 반환한다.

        :param image: 3072x1000 합성 타일.
        :return: 타일 좌표의 고정 행.
        """

        assert image.size == (3072, 1000)
        self.tile_calls += 1

        if self.tile_calls == 1:
            return [
                OCRLine(
                    text="left part of the long line",
                    confidence=0.95,
                    polygon=[(298, 100), (3072, 100), (3072, 145), (298, 145)],
                ),
                OCRLine(
                    text="left cell",
                    confidence=0.97,
                    polygon=[(50, 400), (300, 400), (300, 440), (50, 440)],
                ),
            ]

        return [
            OCRLine(
                text="the long line right",
                confidence=0.9,
                polygon=[(0, 101), (2738, 101), (2738, 146), (0, 146)],
            ),
        ]

    def recognize_crop(self, image: Image.Image) -> OCRLine | None:
        """
        합친 영역 크기를 기록하고 고정 문구를 반환한다.

        :param image: 합친 줄 영역 crop.
        :return: 고정 단일 행 또는 None.
        """

        self.crop_sizes.append(image.size)
        if self.crop_text is None:
            return None

        return OCRLine(
            text=self.crop_text,
            confidence=0.96,
            polygon=[(0, 0), (image.width, 0), (image.width, image.height), (0, image.height)],
        )


def test_long_line_cut_by_both_horizontal_tiles_is_recognized_once_as_a_whole() -> None:
    """
    두 타일에 잘린 같은 행은 합친 영역 한 번의 재인식으로 대체하고 원래 조각 문구를 보존한다.

    :return: 없음.
    """

    ocr = WideLineOCR("left part of the long line right")
    with Image.new("RGB", (3502, 1000), "white") as image:
        lines = ocr.recognize_tiled(image)

    assert [line.text for line in lines] == ["left part of the long line right", "left cell"]
    stitched = lines[0]
    assert stitched.original_text == "left part of the long line | the long line right"
    assert stitched.original_confidence == 0.9
    assert min(x for x, _ in stitched.polygon) == 294
    assert max(x for x, _ in stitched.polygon) == 3173
    assert ocr.crop_sizes == [(3173 - 294, 151 - 96)]
    assert ocr.metadata()["stitched_lines"] == 1


def test_failed_stitch_keeps_previous_merge_behavior() -> None:
    """
    합친 영역 재인식이 비면 조각을 바꾸지 않고 기존 병합 규칙의 결과를 유지한다.

    :return: 없음.
    """

    ocr = WideLineOCR(None)
    with Image.new("RGB", (3502, 1000), "white") as image:
        lines = ocr.recognize_tiled(image)

    assert [line.text for line in lines] == ["left part of the long line", "left cell"]
    assert all(line.original_text is None for line in lines)
    assert ocr.stitch_calls == 1
    assert ocr.stitched_lines == 0


class FakeWordInfo:
    """
    RapidOCR 행 인식의 글자·CTC 열 출력만 흉내 낸 고정 객체다.
    """

    def __init__(self, words: list[list[str]], columns: list[list[int]], length: int) -> None:
        """
        글자 묶음과 열 위치를 저장한다.

        :param words: 단어별 글자.
        :param columns: 단어별 CTC 열.
        :param length: CTC 전체 열 수.
        :return: 없음.
        """

        self.words = words
        self.word_cols = columns
        self.line_txt_len = length


class FakeRecognitionResult:
    """
    고정 행 인식 결과다.
    """

    def __init__(self, info: FakeWordInfo) -> None:
        """
        결과 필드를 채운다.

        :param info: 글자 위치 정보.
        :return: 없음.
        """

        self.txts: object = ("x",)
        self.word_results: list[FakeWordInfo] | None = [info]


class FakeRecognitionModel:
    """
    합성 이미지의 글자 칸 위치에 맞춘 CTC 열을 반환하는 고정 모델이며 실제 모델 정확도와 무관하다.
    """

    def __init__(
        self, characters: str, centers: list[float], crop_width: int, crop_height: int
    ) -> None:
        """
        crop 좌표의 글자 중심을 CTC 열로 환산해 저장한다.

        :param characters: 공백 없는 글자열.
        :param centers: crop 좌표의 글자 중심 x.
        :param crop_width: crop 너비.
        :param crop_height: crop 높이.
        :return: 없음.
        """

        natural = -(-48 * crop_width // crop_height)
        input_width = max(320, natural)
        length = input_width // 8
        column_width = input_width / length
        to_crop = crop_width / min(input_width, natural)
        columns = [round(center / to_crop / column_width - 0.5) for center in centers]
        self.info = FakeWordInfo([list(characters)], [columns], length)
        self.calls = 0

    def __call__(
        self,
        img_content: npt.NDArray[np.uint8],
        *,
        use_det: bool,
        use_cls: bool,
        use_rec: bool,
        return_word_box: bool,
    ) -> FakeRecognitionResult:
        """
        감지 없이 행 인식을 요청받았는지 확인하고 고정 결과를 반환한다.

        :param img_content: crop 배열.
        :param use_det: 감지 사용 여부. False여야 한다.
        :param use_cls: 방향 분류 사용 여부.
        :param use_rec: 행 인식 사용 여부.
        :param return_word_box: 글자 위치 반환 여부. True여야 한다.
        :return: 고정 결과.
        """

        assert use_det is False
        assert return_word_box is True
        self.calls += 1

        return FakeRecognitionResult(self.info)


def draw_glyph_boxes(width: int, height: int, spans: list[tuple[int, int]]) -> np.ndarray:
    """
    흰 배경에 검은 글자 칸을 그린 BGR 이미지를 만든다.

    :param width: 이미지 너비.
    :param height: 이미지 높이.
    :param spans: 글자 칸 x 범위 목록.
    :return: BGR 배열.
    """

    image = np.full((height, width, 3), 255, dtype=np.uint8)
    for left, right in spans:
        image[10 : height - 10, left:right] = 0

    return image


def test_symbol_space_is_inserted_only_for_wide_real_gap() -> None:
    """
    기호 뒤 넓은 간격에는 공백을 넣고 좁은 간격·대상 아닌 기호는 그대로 둔다.

    :return: 없음.
    """

    # 기호 간격 복원은 cv2로 글자 열을 잰다. 전체 검사는 structure-checks 이미지에서 실행한다.
    pytest.importorskip("cv2", reason="structure-checks image required")
    from domain.common.symbol_spacing import restore_symbol_spaces

    # 줄 높이는 잉크 기준 40px. '※'와 '가' 사이 빈 열 20px(0.5배), '가'-'나' 4px, '('-'다' 18px.
    spans = [(10, 40), (60, 90), (94, 124), (142, 160), (178, 208)]
    image = draw_glyph_boxes(220, 60, spans)
    centers = [(left + right) / 2 for left, right in spans]
    polygon = [(3.0, 3.0), (217.0, 3.0), (217.0, 57.0), (3.0, 57.0)]
    model = FakeRecognitionModel("※가나(다", centers, 220, 60)

    spaced = restore_symbol_spaces(model, image, polygon, "※가나(다")

    assert spaced == "※ 가나(다"
    assert model.calls == 1


def test_symbol_spacing_skips_lines_without_candidates_or_with_different_rerecognition() -> None:
    """
    대상 위치가 없으면 모델을 부르지 않고, 다시 읽은 글자가 다르면 바꾸지 않는다.

    :return: 없음.
    """

    from domain.common.symbol_spacing import restore_symbol_spaces

    spans = [(10, 40), (60, 90), (94, 124)]
    image = draw_glyph_boxes(140, 60, spans)
    polygon = [(3.0, 3.0), (137.0, 3.0), (137.0, 57.0), (3.0, 57.0)]
    centers = [(left + right) / 2 for left, right in spans]

    no_candidate_model = FakeRecognitionModel("가나다", centers, 140, 60)
    assert restore_symbol_spaces(no_candidate_model, image, polygon, "가나다") is None
    assert no_candidate_model.calls == 0

    different_model = FakeRecognitionModel("※가다", centers, 140, 60)
    assert restore_symbol_spaces(different_model, image, polygon, "※가나") is None
    assert restore_symbol_spaces(different_model, image, polygon, "※ 가나") is None


def box_line(text: str, left: float, top: float, right: float, bottom: float) -> OCRLine:
    """
    축에 맞춘 사각형 OCR 행을 만든다.

    :param text: 문구.
    :param left: 왼쪽 x.
    :param top: 위 y.
    :param right: 오른쪽 x.
    :param bottom: 아래 y.
    :return: 합성 OCR 행.
    """

    return OCRLine(
        text=text,
        confidence=0.99,
        polygon=[(left, top), (right, top), (right, bottom), (left, bottom)],
    )


def test_reading_rows_keep_left_to_right_order_for_jittered_fragments() -> None:
    """
    중심 높이가 몇 px 다른 같은 줄 조각은 x 순서로, 다음 줄과 위첨자는 별도 행으로 둔다.

    :return: 없음.
    """

    from worker.ocr import sort_reading_rows

    lines = [
        box_line("발표", 900, 2426, 980, 2470),
        box_line("범정부", 100, 2428, 220, 2472),
        box_line("국가전략", 700, 2421, 880, 2466),
        box_line("역량을", 240, 2428, 360, 2472),
        box_line("다음 줄", 100, 2560, 300, 2604),
        box_line("최대", 400, 2540, 440, 2556),
    ]

    ordered = [line.text for line in sort_reading_rows(lines)]

    assert ordered == ["범정부", "역량을", "국가전략", "발표", "최대", "다음 줄"]
