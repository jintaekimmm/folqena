"""
Docling 레이아웃 정리에서 글줄 순서가 섞인 쪽만, 여러 문단을 덮는 포괄 영역을 빼고 다시 정리한다.

레이아웃 모델은 문단 영역들과 그 전부를 덮는 큰 영역을 함께 내기도 한다. Docling은 글줄을 가장 많이
겹치는 영역에 하나씩 붙인 뒤 겹친 영역을 합치므로, 큰 영역에 먼저 붙은 글줄이 엉뚱한 문단으로 옮겨져
문장의 줄 순서가 섞인다. 안쪽 문단들이 글줄을 거의 다 덮을 때만 큰 영역을 뺀다.
섞이지 않은 쪽은 큰 영역이 온전한 한 문단이고 작은 영역이 그 줄 하나씩일 수 있어 건드리지 않는다.
글줄이나 글자는 지우지 않으며, 어느 문단에도 들지 못한 글줄은 Docling이 한 줄 문단으로 남긴다.
"""

import copy
from collections.abc import Sequence

from docling.datamodel.base_models import Cluster, LayoutPrediction, Page
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import ThreadedPdfPipelineOptions
from docling.models.stages.layout.layout_postprocessing_model import LayoutPostprocessingModel
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
from docling.utils.layout_postprocessor import LayoutPostprocessor
from docling_core.types.doc.base import BoundingBox

# 글줄이나 작은 영역이 큰 영역 안에 있다고 보는 넓이 비율.
INSIDE_RATIO = 0.8
# 글줄이 문단에 속한다고 보는 넓이 비율.
LINE_RATIO = 0.5
# 포괄 영역 안의 글줄 가운데 안쪽 문단들이 덮어야 하는 비율. 장 제목 같은 한두 줄은 빠질 수 있다.
COVERED_RATIO = 0.8
# 같은 문단을 두 번 잡은 영역과 구분하려고 서로 겹치지 않는 안쪽 문단이 이만큼 있어야 한다.
MIN_INNER_REGIONS = 2


def drop_enclosing_regions(clusters: list[Cluster], lines: list[BoundingBox]) -> list[Cluster]:
    """
    안쪽 문단들이 글줄을 거의 다 덮는 포괄 영역을 뺀다.

    표·그림·양식처럼 다른 영역을 담는 종류와, Docling이 점수가 낮아 버릴 영역은 판단에 쓰지 않고
    그대로 돌려준다. 큰 영역부터 보므로 포괄 영역이 여러 겹이면 바깥부터 빠진다.

    :param clusters: 레이아웃 모델이 낸 한 쪽의 영역.
    :param lines: 같은 쪽의 빈 줄이 아닌 글줄 좌표(왼쪽 위 기준).
    :return: 포괄 영역을 뺀 영역. 순서는 유지한다.
    """

    regions = [
        cluster
        for cluster in clusters
        if cluster.label not in LayoutPostprocessor.SPECIAL_TYPES
        and cluster.confidence >= LayoutPostprocessor.CONFIDENCE_THRESHOLDS[cluster.label]
    ]
    regions.sort(key=lambda cluster: cluster.bbox.area(), reverse=True)
    dropped: set[int] = set()

    for index, region in enumerate(regions):
        inner = [
            other
            for other in regions[index + 1 :]
            if other.bbox.intersection_over_self(region.bbox) > INSIDE_RATIO
            and region.bbox.intersection_over_self(other.bbox) <= INSIDE_RATIO
        ]
        if count_separate(inner) < MIN_INNER_REGIONS:
            continue

        inside = [line for line in lines if line.intersection_over_self(region.bbox) > LINE_RATIO]
        covered = sum(
            any(line.intersection_over_self(other.bbox) > LINE_RATIO for other in inner)
            for line in inside
        )
        if inside and covered >= len(inside) * COVERED_RATIO:
            dropped.add(region.id)

    return [cluster for cluster in clusters if cluster.id not in dropped]


def count_separate(clusters: list[Cluster]) -> int:
    """
    서로 겹치지 않는 영역의 개수를 센다.

    :param clusters: 포괄 영역 안의 영역.
    :return: 작은 것부터 골랐을 때 서로 겹치지 않는 영역 수.
    """

    chosen: list[Cluster] = []
    for cluster in sorted(clusters, key=lambda item: item.bbox.area()):
        if all(cluster.bbox.intersection_area_with(other.bbox) == 0 for other in chosen):
            chosen.append(cluster)

    return len(chosen)


def count_mixed_lines(clusters: list[Cluster]) -> int:
    """
    한 영역의 글줄 사이에 다른 영역의 글줄이 끼어든 횟수를 센다.

    글줄 번호는 PDF에 적힌 순서다. 표·그림·양식은 안의 글줄을 따로 정렬하므로 세지 않는다.

    :param clusters: 글줄 배정까지 끝난 한 쪽의 영역.
    :return: 이미 끝난 영역의 글줄이 다시 나오는 횟수. 0이면 섞이지 않았다.
    """

    owners = {
        cell.index: cluster.id
        for cluster in clusters
        if cluster.label not in LayoutPostprocessor.SPECIAL_TYPES
        for cell in cluster.cells
    }
    mixed = 0
    finished: set[int] = set()
    current: int | None = None

    for index in sorted(owners):
        owner = owners[index]
        if owner == current:
            continue

        if current is not None:
            finished.add(current)

        mixed += owner in finished
        current = owner

    return mixed


class ParagraphLayoutPostprocessingModel(LayoutPostprocessingModel):
    """
    글줄이 섞인 쪽만 포괄 영역을 빼고 Docling의 겹침 정리와 글줄 배정을 실행한다.
    """

    def postprocess_layout(
        self, conv_res: ConversionResult, pages: Sequence[Page]
    ) -> Sequence[LayoutPrediction]:
        """
        쪽마다 정리 결과를 미리 계산해, 섞임이 줄어드는 경우에만 포괄 영역을 빼고 정리한다.

        :param conv_res: Docling 변환 상태. 배치 점수를 기록하는 데 쓴다.
        :param pages: 레이아웃과 글줄이 준비된 쪽.
        :return: 쪽 순서대로 정리한 레이아웃.
        """

        for page in pages:
            layout = page.predictions.layout
            if layout is None or not self.options.run_postprocessor:
                continue

            mixed = self.mixed_after_cleanup(page, layout.clusters)
            if mixed == 0:
                continue

            lines = [cell.rect.to_bounding_box() for cell in page.cells if cell.text.strip()]
            separated = drop_enclosing_regions(
                layout.clusters, [line for line in lines if line.area() > 0]
            )
            if self.mixed_after_cleanup(page, separated) < mixed:
                layout.clusters = separated

        return super().postprocess_layout(conv_res, pages)

    def mixed_after_cleanup(self, page: Page, clusters: list[Cluster]) -> int:
        """
        영역의 사본으로 정리를 실행해 섞인 글줄을 센다.

        :param page: 글줄이 있는 쪽.
        :param clusters: 레이아웃 모델이 낸 영역. 바꾸지 않는다.
        :return: 정리 뒤 섞인 횟수.
        """

        cleaned = LayoutPostprocessor(page, copy.deepcopy(clusters), self.options).postprocess()
        return count_mixed_lines(cleaned)


class ParagraphPdfPipeline(StandardPdfPipeline):
    """
    레이아웃 정리 단계만 바꾼 Docling 표준 PDF 처리 흐름.
    """

    def __init__(self, pipeline_options: ThreadedPdfPipelineOptions) -> None:
        """
        표준 모델을 불러온 뒤 레이아웃 정리 단계를 같은 옵션으로 바꾼다.

        :param pipeline_options: 표준 처리 흐름에 주는 것과 같은 설정.
        :return: 없음.
        """

        super().__init__(pipeline_options)
        self.layout_postprocessing_model = ParagraphLayoutPostprocessingModel(
            options=self.layout_postprocessing_model.options
        )
