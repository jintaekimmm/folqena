"""
문단을 통째로 덮는 포괄 영역만 빠지고 나머지 레이아웃 영역은 그대로 남는지 검사한다.

PDF 처리 의존성이 있는 이미지(docker/test-structure)에서만 실행하고, 없으면 건너뛴다.
"""

import pytest

pytest.importorskip("torch")

from docling.datamodel.base_models import Cluster  # noqa: E402
from docling_core.types.doc.base import BoundingBox  # noqa: E402
from docling_core.types.doc.labels import DocItemLabel  # noqa: E402
from docling_core.types.doc.page import BoundingRectangle, TextCell  # noqa: E402

from worker.layout_regions import count_mixed_lines, drop_enclosing_regions  # noqa: E402

LINE_HEIGHT = 10


def region(
    number: int, top: int, bottom: int, label: DocItemLabel = DocItemLabel.TEXT, score: float = 0.7
) -> Cluster:
    """
    가로 폭이 같은 레이아웃 영역을 만든다.

    :param number: 영역 번호.
    :param top: 위쪽 좌표.
    :param bottom: 아래쪽 좌표.
    :param label: 영역 종류.
    :param score: 모델 점수.
    :return: 글줄이 없는 영역.
    """

    return Cluster(
        id=number, label=label, bbox=BoundingBox(l=0, t=top, r=100, b=bottom), confidence=score
    )


def text_lines(count: int) -> list[BoundingBox]:
    """
    위에서부터 빈틈없이 쌓인 글줄을 만든다.

    :param count: 글줄 수.
    :return: 글줄 좌표.
    """

    return [
        BoundingBox(l=0, t=index * LINE_HEIGHT, r=100, b=(index + 1) * LINE_HEIGHT)
        for index in range(count)
    ]


def remaining(clusters: list[Cluster], lines: int) -> list[int]:
    """
    포괄 영역을 뺀 뒤 남은 영역 번호를 구한다.

    :param clusters: 한 쪽의 영역.
    :param lines: 글줄 수.
    :return: 순서를 유지한 영역 번호.
    """

    return [cluster.id for cluster in drop_enclosing_regions(clusters, text_lines(lines))]


def test_region_enclosing_paragraphs_is_dropped() -> None:
    """
    문단 둘과 그 둘을 덮는 영역이 있으면 덮는 영역만 빠진다.

    :return: 없음.
    """

    assert remaining([region(0, 0, 100), region(1, 0, 50), region(2, 50, 100)], 10) == [1, 2]


def test_nested_enclosing_regions_are_dropped_from_outside() -> None:
    """
    포괄 영역이 두 겹이면 둘 다 빠지고 가장 안쪽 문단이 남는다.

    :return: 없음.
    """

    clusters = [region(0, 0, 100), region(1, 0, 60), region(2, 0, 30), region(3, 30, 60)]
    clusters.append(region(4, 60, 100))

    assert remaining(clusters, 10) == [2, 3, 4]


def test_uncovered_lines_keep_the_large_region() -> None:
    """
    안쪽 문단들이 글줄의 80%를 덮지 못하면 큰 영역을 남겨 글줄이 흩어지지 않게 한다.

    :return: 없음.
    """

    assert remaining([region(0, 0, 100), region(1, 0, 30), region(2, 60, 90)], 10) == [0, 1, 2]


def test_duplicate_detection_of_one_paragraph_is_kept() -> None:
    """
    같은 문단을 두 종류로 잡은 영역은 Docling이 고르도록 모두 남긴다.

    :return: 없음.
    """

    clusters = [region(0, 0, 50), region(1, 0, 49, DocItemLabel.LIST_ITEM)]

    assert remaining(clusters, 5) == [0, 1]


def test_tables_and_low_score_regions_do_not_take_part() -> None:
    """
    표는 안에 문단이 있어도 남고, 버려질 낮은 점수의 문단은 포괄 영역을 빼는 근거가 되지 않는다.

    :return: 없음.
    """

    table = [region(0, 0, 100, DocItemLabel.TABLE), region(1, 0, 50), region(2, 50, 100)]
    weak = [region(0, 0, 100), region(1, 0, 50, score=0.3), region(2, 50, 100, score=0.3)]

    assert remaining(table, 10) == [0, 1, 2]
    assert remaining(weak, 10) == [0, 1, 2]


def region_with_lines(
    number: int, lines: list[int], label: DocItemLabel = DocItemLabel.TEXT
) -> Cluster:
    """
    글줄 번호가 정해진 영역을 만든다.

    :param number: 영역 번호.
    :param lines: 영역에 배정된 글줄 번호.
    :param label: 영역 종류.
    :return: 글줄이 있는 영역.
    """

    cluster = region(number, 0, 100, label)
    cluster.cells = [
        TextCell(
            index=line,
            rect=BoundingRectangle.from_bounding_box(BoundingBox(l=0, t=line, r=100, b=line + 1)),
            text="글",
            orig="글",
            from_ocr=False,
        )
        for line in lines
    ]
    return cluster


def test_mixed_lines_are_counted_only_between_text_regions() -> None:
    """
    다른 문단에 끼어든 글줄만 세고, 차례로 이어진 문단과 표 안의 글줄은 세지 않는다.

    :return: 없음.
    """

    ordered = [region_with_lines(0, [0, 1, 2]), region_with_lines(1, [3, 4])]
    mixed = [region_with_lines(0, [0, 1, 3]), region_with_lines(1, [2, 4])]
    table = [region_with_lines(0, [0, 1, 3]), region_with_lines(1, [2, 4], DocItemLabel.TABLE)]

    assert count_mixed_lines(ordered) == 0
    assert count_mixed_lines(mixed) == 2
    assert count_mixed_lines(table) == 0
