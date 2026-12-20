"""
실제 영상 연산으로 닫힌 표선·병합 셀·빈 페이지·여러 줄 분리를 검사한다.
"""

import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2", reason="structure-checks image required")

from worker.ruled_grid import detect_ruled_grids
from worker.ruled_table_model import line_bands


def test_cell_text_boxes_trim_outer_space_and_preserve_internal_gaps() -> None:
    """
    넓은 빈 셀 여백만 제외하고 글자 간격과 작은 괄호·두 줄의 상대 위치를 유지한다.

    :return: 없음.
    """

    import numpy as np

    from worker.ruled_table_model import cell_text_boxes

    with Image.new("RGB", (600, 100), "white") as image:
        draw = ImageDraw.Draw(image)
        draw.rectangle((200, 15, 220, 40), fill="black")
        draw.rectangle((280, 15, 300, 40), fill="black")
        draw.line((180, 20, 180, 35), fill="black", width=1)
        draw.rectangle((230, 65, 250, 90), fill="black")
        bounds = cell_text_boxes(image)
        assert bounds == [(177, 12, 304, 44), (227, 62, 254, 94)]
        with image.crop(bounds[0]) as crop:
            assert int((np.asarray(crop)[:, :, 0] < 230).sum()) == 2 * 21 * 26 + 16
            assert crop.width == 127

        assert image.size == (600, 100)


def test_empty_cell_has_no_text_input() -> None:
    """
    빈 셀은 텍스트 영역이나 OCR 호출 대상을 만들지 않는다.

    :return: 없음.
    """

    from worker.ruled_table_model import cell_text_boxes

    with Image.new("RGB", (600, 100), "white") as image:
        assert cell_text_boxes(image) == []


def test_closed_grid_preserves_merged_cells_and_empty_cells() -> None:
    """
    선으로 만든 2행 3열 표의 병합 셀과 빈 셀을 텍스트 유무와 무관하게 복원한다.

    :return: 없음.
    """

    with Image.new("RGB", (300, 200), "white") as image:
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 20, 260, 160), outline="black", width=2)
        draw.line((20, 90, 260, 90), fill="black", width=2)
        draw.line((180, 20, 180, 160), fill="black", width=2)
        draw.line((100, 90, 100, 160), fill="black", width=2)
        grids = detect_ruled_grids(image)

    assert len(grids) == 1
    grid = grids[0]
    assert (grid.rows, grid.columns) == (2, 3)
    assert len(grid.cells) == 5
    assert sum(c.column_span == 2 for c in grid.cells) == 1
    occupied = set()

    for cell in grid.cells:
        for row in range(cell.row, cell.row + cell.row_span):
            for col in range(cell.column, cell.column + cell.column_span):
                assert (row, col) not in occupied
                occupied.add((row, col))

    assert len(occupied) == 6


@pytest.mark.parametrize("width", [2, 8, 12, 16])
def test_shared_thick_borders_do_not_create_extra_rows_or_columns(width: int) -> None:
    """
    굵은 공통 경계의 양쪽 가장자리를 별도 행열로 세지 않고 3행 3열을 유지한다.

    :param width: 합성 표선의 픽셀 두께.
    :return: 없음.
    """

    with Image.new("RGB", (600, 400), "white") as image:
        draw = ImageDraw.Draw(image)
        for x in (40, 190, 340, 490):
            draw.line((x, 40, x, 340), fill="black", width=width)

        for y in (40, 140, 240, 340):
            draw.line((40, y, 490, y), fill="black", width=width)

        grids = detect_ruled_grids(image)

    assert len(grids) == 1
    assert (grids[0].rows, grids[0].columns, len(grids[0].cells)) == (3, 3, 9)
    assert all(cell.row_span == cell.column_span == 1 for cell in grids[0].cells)


def test_boundary_assignment_rejects_overlapping_cells() -> None:
    """
    경계 보정으로 서로 다른 물리 셀이 같은 논리 영역을 차지하면 후보를 거부한다.

    :return: 없음.
    """

    from worker.ruled_grid import assign_grid_cells

    boxes = [(10, 10, 90, 90), (100, 10, 180, 90), (10, 100, 90, 180)]
    boundaries = [(10, 10, 90, 90), (10, 10, 90, 90), (10, 100, 180, 180)]
    assert assign_grid_cells(boxes, boundaries) is None


def test_blank_and_open_lines_do_not_become_tables() -> None:
    """
    빈 페이지와 닫힌 셀이 없는 선을 표로 만들지 않는다.

    :return: 없음.
    """

    with Image.new("RGB", (300, 200), "white") as image:
        assert detect_ruled_grids(image) == []
        draw = ImageDraw.Draw(image)
        draw.line((20, 20, 260, 20), fill="black", width=2)
        draw.line((20, 90, 260, 90), fill="black", width=2)
        draw.line((100, 20, 100, 160), fill="black", width=2)
        assert detect_ruled_grids(image) == []


def test_dense_grid_preserves_small_cells_above_old_cell_limit() -> None:
    """
    작은 셀이 600개인 닫힌 표도 한 셀로 축약하지 않고 실제30행 20열로 복원한다.

    :return: 없음.
    """

    with Image.new("RGB", (1000, 1200), "white") as image:
        drawing = ImageDraw.Draw(image)
        for column in range(21):
            x = 40 + column * 40
            drawing.line((x, 40, x, 1090), fill="black", width=2)

        for row in range(31):
            y = 40 + row * 35
            drawing.line((40, y, 840, y), fill="black", width=2)

        grids = detect_ruled_grids(image)

    assert len(grids) == 1
    assert (grids[0].rows, grids[0].columns) == (30, 20)
    assert len(grids[0].cells) == 600


def test_multiple_lines_remain_separate_inside_one_cell() -> None:
    """
    한 셀 안의 두 줄은 유지하고 각 글자의 가로 간격을 별도 셀로 만들지 않는다.

    :return: 없음.
    """

    with Image.new("RGB", (240, 120), "white") as image:
        draw = ImageDraw.Draw(image)
        for x in (20, 70, 120):
            draw.rectangle((x, 15, x + 15, 40), fill="black")
            draw.rectangle((x, 70, x + 15, 95), fill="black")

        assert line_bands(image) == [(15, 41), (70, 96)]


def test_gap_candidate_preserves_dark_glyph_pixels() -> None:
    """
    큰 공백을 줄여도 기준값 미만의 글자 픽셀 수와 원본 이미지 크기는 바꾸지 않는다.

    :return: 없음.
    """

    import numpy as np

    from worker.ruled_table_model import compact_wide_gaps

    with Image.new("RGB", (240, 60), "white") as image:
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 10, 40, 45), fill="black")
        draw.rectangle((180, 10, 200, 45), fill="black")
        original = int((np.asarray(image)[:, :, 0] < 180).sum())
        with compact_wide_gaps(image) as candidate:
            assert candidate.width < image.width
            assert int((np.asarray(candidate)[:, :, 0] < 180).sum()) == original

        assert image.size == (240, 60)


def test_unassigned_ocr_is_restored_once_without_dropping_text() -> None:
    """
    구조 항목이 없는 OCR 문구를 원본 좌표로 보존하고 같은 근거를 중복 추가하지 않는다.

    :return: 없음.
    """

    from docling_core.types.doc.base import CoordOrigin, Size
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.page import BoundingRectangle, TextCell

    from worker.structure_result import restore_unassigned_cells

    document = DoclingDocument(name="public synthetic")
    document.add_page(page_no=1, size=Size(width=600, height=800))
    cell = TextCell(
        index=0,
        text="UNASSIGNED TEXT",
        orig="UNASSIGNED TEXT",
        confidence=0.8,
        from_ocr=True,
        rect=BoundingRectangle(
            r_x0=100,
            r_y0=100,
            r_x1=220,
            r_y1=100,
            r_x2=220,
            r_y2=130,
            r_x3=100,
            r_y3=130,
            coord_origin=CoordOrigin.TOPLEFT,
        ),
    )
    restored = restore_unassigned_cells(document, {1: [cell]}).items
    assert len(restored) == 1
    assert restored[0].text == cell.text
    assert restored[0].prov[0].bbox.l == 100
    assert restore_unassigned_cells(document, {1: [cell]}).items == []


def test_contained_glyph_holes_do_not_become_extra_cells() -> None:
    """
    셀 안에 완전히 포함된 기호 윤곽만 제외하고 바깥 셀과 이웃 crop은 유지한다.

    :return: 없음.
    """

    from worker.ruled_grid import assign_grid_cells, remove_nested_cell_boxes

    boxes = [
        (10, 10, 200, 100),
        (150, 60, 175, 85),
        (210, 10, 400, 100),
        (10, 110, 200, 200),
        (210, 110, 400, 200),
    ]
    cleaned = remove_nested_cell_boxes(boxes)
    assert cleaned == [boxes[0], *boxes[2:]]
    assigned = assign_grid_cells(cleaned, cleaned)
    assert assigned is not None
    assert len(assigned[2]) == 4
    assert assigned[2][0].box == (14, 14, 196, 96)


def test_partial_overlap_is_not_silently_removed_or_accepted() -> None:
    """
    부분 겹침을 내부 기호로 오인해 버리지 않고 잘못된 논리 배정을 거부한다.

    :return: 없음.
    """

    from worker.ruled_grid import assign_grid_cells, remove_nested_cell_boxes

    boxes = [(10, 10, 110, 110), (100, 10, 200, 110), (10, 120, 110, 220)]
    assert remove_nested_cell_boxes(boxes) == boxes
    assert assign_grid_cells(boxes, boxes) is None


def test_connected_closed_symbol_does_not_split_a_real_cell() -> None:
    """
    표선과 연결된 작은 닫힌 기호가 큰 셀 안의 추가 셀/행열을 만들지 않는지 검사한다.

    :return: 없음.
    """

    with Image.new("RGB", (500, 500), "white") as image:
        draw = ImageDraw.Draw(image)
        for value in (40, 240, 440):
            draw.line((value, 40, value, 440), fill="black", width=2)
            draw.line((40, value, 440, value), fill="black", width=2)

        # 글자 획보다 큰 기호로, 세로획 제거가 아닌 겹친 칸 제거를 검사한다.
        draw.rectangle((110, 60, 170, 200), outline="black", width=2)
        draw.line((40, 120, 110, 120), fill="black", width=2)
        grids = detect_ruled_grids(image)

    assert len(grids) == 1
    assert (grids[0].rows, grids[0].columns, len(grids[0].cells)) == (2, 2, 4)
    assert grids[0].nested_candidates_removed == 1


def test_independent_nested_table_is_preserved() -> None:
    """
    바깥 표와 연결되지 않은 안쪽 2행 2열 표는 다른 연결 그룹으로 유지한다.

    :return: 없음.
    """

    with Image.new("RGB", (500, 500), "white") as image:
        draw = ImageDraw.Draw(image)
        for value in (40, 240, 440):
            draw.line((value, 40, value, 440), fill="black", width=2)
            draw.line((40, value, 440, value), fill="black", width=2)

        for value in (80, 140, 200):
            draw.line((value, 80, value, 200), fill="black", width=2)
            draw.line((80, value, 200, value), fill="black", width=2)

        grids = detect_ruled_grids(image)

    assert len(grids) == 2
    assert all((grid.rows, grid.columns, len(grid.cells)) == (2, 2, 4) for grid in grids)


@pytest.mark.parametrize("inner", [(10, 10, 50, 30), (30, 80, 60, 100), (80, 20, 100, 40)])
def test_symbol_sharing_outer_boundary_is_not_a_cell(inner: tuple[int, int, int, int]) -> None:
    """
    윤곽의 한쪽 경계가 큰 셀과 같은 기호도 별도 셀로 남기지 않는다.

    :param inner: 큰 셀의 경계에 닿는 안쪽 기호 윤곽.
    :return: 없음.
    """

    from worker.ruled_grid import remove_nested_cell_boxes

    outer = (10, 10, 100, 100)
    assert remove_nested_cell_boxes([outer, inner]) == [outer]


def test_candidate_limit_is_applied_before_pairwise_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    후보 2000개 상한을 넘는 격자는 쌍별 포함 비교 전에 거부한다.

    :param monkeypatch: 비싼 후보 비교 함수가 호출되는지 확인할 대역.
    :return: 없음.
    """

    def fail_if_called(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
        """
        상한 초과 후보가 비교 단계에 도달하면 검사를 실패시킨다.

        :param boxes: 상한 검사 전에 전달되면 안 되는 후보.
        :return: 없음. 호출되면 실패한다.
        :raises AssertionError: 후보 상한이 적용되지 않은 경우.
        """
        raise AssertionError("GRID_CANDIDATE_LIMIT_NOT_APPLIED")

    monkeypatch.setattr("worker.ruled_grid.remove_nested_cell_boxes", fail_if_called)

    with Image.new("RGB", (1900, 1900), "white") as image:
        draw = ImageDraw.Draw(image)
        for index in range(46):
            position = 40 + index * 40
            draw.line((position, 40, position, 1840), fill="black", width=2)
            draw.line((40, position, 1840, position), fill="black", width=2)

        assert detect_ruled_grids(image) == []


def draw_low_rows(image: Image.Image, strokes: list[tuple[int, int, int]]) -> None:
    """
    행 높이가 52픽셀인 3행 2열 표와 그 안의 글자 세로획을 그린다.

    :param image: 1200×400 흰 이미지. 그 자리에서 바꾼다.
    :param strokes: 세로획의 (x, 위쪽 y, 아래쪽 y).
    :return: 없음.
    """

    draw = ImageDraw.Draw(image)
    for y in (100, 152, 204, 256):
        draw.line((100, y, 1100, y), fill="black", width=3)

    for x in (100, 600, 1100):
        draw.line((x, 100, x, 256), fill="black", width=3)

    for x, top, bottom in strokes:
        draw.line((x, top, x, bottom), fill="black", width=4)


def test_letter_strokes_do_not_split_low_rows() -> None:
    """
    가로선에 닿지 않는 획과, 닿더라도 옆에 다른 획이 붙은 글자는 칸을 나누지 않는다.

    :return: 없음.
    """

    with Image.new("RGB", (1200, 400), "white") as image:
        draw_low_rows(image, [(150, 106, 148), (650, 158, 200), (700, 204, 256)])
        ImageDraw.Draw(image).line((700, 230, 712, 230), fill="black", width=4)
        grids = detect_ruled_grids(image)

    assert [(grid.rows, grid.columns, len(grid.cells)) for grid in grids] == [(3, 2, 6)]


def test_short_divider_in_one_row_is_kept() -> None:
    """
    한 행만 나누는 짧은 세로선은 위아래 가로선에 이어지므로 칸 경계로 남는다.

    :return: 없음.
    """

    with Image.new("RGB", (1200, 400), "white") as image:
        draw_low_rows(image, [(350, 152, 204)])
        grids = detect_ruled_grids(image)

    assert [(grid.rows, grid.columns, len(grid.cells)) for grid in grids] == [(3, 3, 7)]


@pytest.mark.parametrize(("left", "right"), [(100, 1100), (20, 1100), (100, 1180)])
def test_table_with_open_outer_column_is_left_to_the_model(left: int, right: int) -> None:
    """
    가로선이 바깥 세로선 밖으로 열 하나만큼 이어진 표는 빠진 열이 있으므로 격자로 만들지 않는다.

    :param left: 가로선의 왼쪽 끝.
    :param right: 가로선의 오른쪽 끝.
    :return: 없음.
    """

    with Image.new("RGB", (1200, 400), "white") as image:
        draw_low_rows(image, [])
        draw = ImageDraw.Draw(image)
        for y in (100, 152, 204, 256):
            draw.line((left, y, right, y), fill="black", width=3)
        # 한 줄만 길게 나온 것은 표 밖의 다른 선으로 본다.
        draw.line((20, 256, 1180, 256), fill="black", width=3)
        grids = detect_ruled_grids(image)

    assert len(grids) == (1 if (left, right) == (100, 1100) else 0)


def test_skewed_table_is_straightened_and_mapped_back() -> None:
    """
    0.6도 기운 표는 바로 세우면 행이 갈라지지 않고, 칸 좌표는 원래 이미지의 표 위치로 돌아온다.

    :return: 없음.
    """

    from worker.ruled_grid import original_box, straighten, table_skew

    with Image.new("RGB", (1200, 400), "white") as flat:
        draw_low_rows(flat, [])
        assert table_skew(flat) == 0
        with flat.rotate(-0.6, resample=Image.Resampling.BICUBIC, fillcolor="white") as tilted:
            angle = table_skew(tilted)
            with straighten(tilted, angle) as image:
                grids = detect_ruled_grids(image)

    assert angle == pytest.approx(0.6, abs=0.1)
    assert [(grid.rows, grid.columns, len(grid.cells)) for grid in grids] == [(3, 2, 6)]
    # 중심(600, 200)을 기준으로 시계 방향으로 돌았으므로 왼쪽은 올라가고 오른쪽은 내려간다.
    left, top, right, bottom = original_box(grids[0].box, (1200, 400), angle)
    assert (left, top, right, bottom) == pytest.approx((100, 95, 1100, 261), abs=5)
