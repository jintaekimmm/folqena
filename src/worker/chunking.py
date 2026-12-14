"""
파서 결과의 읽기 블록과 Docling 표를 검색·임베딩용 chunk로 나눈다.

제목은 독립 chunk로 만들지 않고 뒤따르는 본문·표 chunk의 제목 경로로 붙인다.
본문은 같은 제목 아래에서 순서대로 모으고, 상한을 넘는 문단은 문장 경계에서 나눠 겹침을 둔다.
표는 본문과 섞지 않고 HTML로 직렬화하며, 상한을 넘으면 행 묶음으로 나누면서 머리글 행을 반복한다.

길이는 호출자가 넘긴 측정 함수로 잰다. 운영 정책은 임베딩 모델(BGE-M3) 토크나이저의 토큰 수로 재며,
측정 함수는 worker.chunk_length가 만든다. 정책의 length_unit에 측정 단위를 기록한다.
같은 입력·정책·측정 함수이면 항상 같은 chunk 목록을 반환한다.
파일·네트워크·모델을 직접 사용하지 않는다.
"""

import hashlib
import html
import re
from collections.abc import Callable
from typing import Literal

from docling_core.types.doc.common.reference import RefItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table import TableItem
from docling_core.types.doc.items.table.table_data import TableCell
from docling_core.types.doc.items.text import TextItem
from pydantic import BaseModel, ConfigDict, Field

from domain.common.reading import ReadingBlock, ReadingResult

HEADING_KINDS = frozenset({"title", "section_header"})
TABLE_KIND = "table"
CAPTION_KIND = "caption"
TABLE_CELL_SEPARATOR = "/data/table_cells/"
# 문장 끝 부호 뒤 공백 또는 줄바꿈에서만 문장을 나눈다. 한국어 평서문의 "다."도 마침표로 끝난다.
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?。])\s+|\n+")

LengthMeasure = Callable[[str], int]


class ChunkingPolicy(BaseModel):
    """
    청킹 결과를 재현하기 위해 정책 이름·길이 단위·길이·겹침·제외 블록 값을 함께 고정한다.

    길이 값은 length_unit 단위다. build_chunks에 넘기는 측정 함수가 같은 단위로 재야 한다.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=64)
    length_unit: str = Field(min_length=1, max_length=128)
    max_length: int = Field(ge=32, le=8000)
    overlap_length: int = Field(ge=0, le=1000)
    max_heading_length: int = Field(ge=0, le=1000)
    excluded_kinds: frozenset[str]


# 임베딩 모델 BGE-M3의 토큰 수 기준 정책이다.
# 측정 함수는 worker.chunk_length.load_token_measure로 만든다.
# OpenSearch 내장 임베딩은 입력을 512토큰에서 자르므로, 특수 토큰 2개와 여유분을 빼 508로 둔다.
# 겹침(1/8)과 제목 경로(1/4) 비율은 검색 평가에서 쓴 값과 같다.
CHUNKING_POLICY = ChunkingPolicy(
    name="structure_tokens_v1",
    length_unit="tokens:BAAI/bge-m3@5617a9f61b028005a4858fdac845db406aefb181",
    max_length=508,
    overlap_length=64,
    max_heading_length=128,
    excluded_kinds=frozenset({"page_header", "page_footer", "picture"}),
)


class ReviewIssue(BaseModel):
    """
    파서 품질 결과의 검토 사유 중 chunk 연결에 필요한 식별자·분류·참조만 읽는다.
    """

    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=64)
    category: str
    ref: str | None = None


class Chunk(BaseModel):
    """
    검색 한 단위의 본문과 제목 경로·원래 문서 참조·페이지·검토 사유를 보관한다.

    text는 BM25와 임베딩 입력이며 제목 경로 줄과 body를 합친 값이다.
    body는 인용 표시에 쓰는 원래 본문이다.
    """

    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0)
    kind: Literal["text", "table"]
    heading_path: list[str]
    body: str = Field(min_length=1)
    text: str = Field(min_length=1)
    source_refs: list[str] = Field(min_length=1)
    page_nos: list[int]
    review_issue_ids: list[str]
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChunkingResult(BaseModel):
    """
    한 문서의 chunk 목록과 적용한 정책 이름을 함께 반환한다.
    """

    model_config = ConfigDict(extra="forbid")
    policy: str
    chunks: list[Chunk]


class PendingText:
    """
    같은 제목 아래에서 아직 chunk로 내보내지 않은 본문 조각과 참조를 모은다.
    """

    def __init__(self) -> None:
        """
        비어 있는 본문 조각·참조·페이지 목록을 준비한다.

        :return: 없음.
        """

        self.parts: list[str] = []
        self.source_refs: list[str] = []
        self.page_nos: set[int] = set()

    def text(self) -> str:
        """
        모은 조각을 줄바꿈으로 이은 본문을 반환한다.

        :return: 이어 붙인 본문. 비어 있으면 빈 문자열.
        """

        return "\n".join(self.parts)

    def add(self, part: str, block: ReadingBlock) -> None:
        """
        본문 조각을 추가하고 원래 블록의 참조와 페이지를 기록한다.

        :param part: 블록 문구 전체 또는 문장 경계에서 나눈 일부.
        :param block: 조각이 나온 읽기 블록.
        :return: 없음.
        """

        self.parts.append(part)
        for ref in block.source_refs:
            if ref not in self.source_refs:
                self.source_refs.append(ref)

        self.page_nos.update(block.page_nos)


class ChunkBuilder:
    """
    한 문서의 chunk 순번·제목 경로·검토 사유 연결을 소유하며 build_chunks에서만 사용한다.
    """

    def __init__(
        self,
        document: DoclingDocument,
        issues: list[ReviewIssue],
        policy: ChunkingPolicy,
        measure: LengthMeasure,
    ) -> None:
        """
        문서·검토 사유·정책·측정 함수를 보관하고 빈 chunk 목록과 제목 경로를 준비한다.

        :param document: 표·캡션 참조를 찾을 Docling 문서.
        :param issues: 파서 품질 결과의 검토 사유.
        :param policy: 적용할 청킹 정책.
        :param measure: 정책 단위로 문구 길이를 재는 함수.
        :return: 없음.
        """

        self.document = document
        self.policy = policy
        self.measure = measure
        self.chunks: list[Chunk] = []
        self.headings: list[tuple[int, str]] = []
        self.pending = PendingText()
        self.issue_ids_by_owner = content_issue_ids_by_owner(issues)

    def heading_path(self) -> list[str]:
        """
        현재 위치의 제목들을 상위부터 순서대로 반환한다.

        :return: 제목 문구 목록. 제목이 없으면 빈 목록.
        """

        return [text for _, text in self.headings]

    def heading_context(self) -> str:
        """
        chunk 첫 줄에 붙일 제목 경로를 정책 길이 안으로 만든다.

        길이를 넘으면 가까운 하위 제목을 우선 남기고 앞쪽 상위 제목을 뺀다.

        :return: " > "로 이은 제목 경로. 제목이 없거나 상한이 0이면 빈 문자열.
        """

        path = self.heading_path()
        while path and self.measure(" > ".join(path)) > self.policy.max_heading_length:
            path = path[1:]

        return " > ".join(path)

    def body_budget(self) -> int:
        """
        제목 경로 줄을 뺀 본문 최대 길이를 계산한다.

        :return: 본문에 쓸 수 있는 길이(정책 단위).
        """

        context = self.heading_context()
        if not context:
            return self.policy.max_length

        return self.policy.max_length - self.measure(context + "\n")

    def enter_heading(self, block: ReadingBlock) -> None:
        """
        모은 본문을 내보낸 뒤 제목 단계에 맞춰 제목 경로를 갱신한다.

        :param block: title 또는 section_header 읽기 블록.
        :return: 없음.
        """

        self.flush_text()
        text = block.text.strip()

        if not text:
            return

        level = block.heading_level or 1
        while self.headings and self.headings[-1][0] >= level:
            self.headings.pop()

        self.headings.append((level, text))

    def add_text_block(self, block: ReadingBlock) -> None:
        """
        본문 블록을 현재 묶음에 넣고, 상한을 넘으면 묶음을 먼저 내보낸다.

        블록 하나가 상한을 넘으면 문장 경계에서 나눈 조각을 차례로 넣는다.

        :param block: 표·제목이 아닌 읽기 블록.
        :return: 없음.
        """

        text = block.text.strip()
        if not text:
            return

        budget = self.body_budget()
        for part in split_text(text, budget, self.policy.overlap_length, self.measure):
            if self.pending.parts:
                combined = self.pending.text() + "\n" + part
                if self.measure(combined) > budget:
                    self.flush_text()

            self.pending.add(part, block)

    def flush_text(self) -> None:
        """
        모은 본문 조각이 있으면 text chunk 하나로 내보내고 묶음을 비운다.

        :return: 없음.
        """

        if not self.pending.parts:
            return

        self.append_chunk(
            kind="text",
            body=self.pending.text(),
            source_refs=self.pending.source_refs,
            page_nos=sorted(self.pending.page_nos),
        )
        self.pending = PendingText()

    def add_table_block(self, block: ReadingBlock) -> None:
        """
        표 블록을 캡션과 함께 HTML chunk로 만들고, 상한을 넘으면 행 묶음으로 나눈다.

        :param block: kind가 table인 읽기 블록.
        :return: 없음.
        """

        self.flush_text()
        table = resolve_table(self.document, block.source_refs[0])

        if table is None or not any(cell.text.strip() for cell in table.data.table_cells):
            return

        caption = table_caption(self.document, table)
        caption_refs = [caption_ref.cref for caption_ref in table.captions]
        prefix = f"{caption}\n" if caption else ""
        budget = self.body_budget() - (self.measure(prefix) if prefix else 0)

        groups = table_row_groups(table, budget, self.measure)
        is_split = len(groups) > 1

        for group in groups:
            # 나뉜 표는 이 묶음에 나온 행의 셀 참조를 덧붙여, 인용 위치를 표 전체가 아니라 그 행들로
            # 보여 줄 수 있게 한다. 표·캡션 참조는 검토 사유 연결에 쓰므로 앞에 그대로 둔다.
            cell_refs = table_cell_refs(table, group.rows) if is_split else []
            self.append_chunk(
                kind="table",
                body=prefix + group.html,
                source_refs=[*block.source_refs, *caption_refs, *cell_refs],
                page_nos=block.page_nos,
            )

    def append_chunk(
        self,
        kind: Literal["text", "table"],
        body: str,
        source_refs: list[str],
        page_nos: list[int],
    ) -> None:
        """
        제목 경로 줄과 본문으로 검색 입력을 만들고 검토 사유를 연결해 chunk를 추가한다.

        :param kind: 본문 또는 표.
        :param body: 인용 표시에 쓸 본문.
        :param source_refs: 본문이 나온 원래 문서 참조.
        :param page_nos: 본문이 나온 페이지 번호.
        :return: 없음.
        """

        context = self.heading_context()
        text = f"{context}\n{body}" if context else body
        issue_ids: list[str] = []

        for ref in source_refs:
            for issue_id in self.issue_ids_by_owner.get(ref, []):
                if issue_id not in issue_ids:
                    issue_ids.append(issue_id)

        self.chunks.append(
            Chunk(
                index=len(self.chunks),
                kind=kind,
                heading_path=self.heading_path(),
                body=body,
                text=text,
                source_refs=list(source_refs),
                page_nos=list(page_nos),
                review_issue_ids=issue_ids,
                content_sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
        )


def build_chunks(
    document: DoclingDocument,
    reading: ReadingResult,
    issues: list[ReviewIssue],
    policy: ChunkingPolicy,
    measure: LengthMeasure,
) -> ChunkingResult:
    """
    읽기 블록 순서대로 제목 경로를 유지하며 본문·표 chunk를 만든다.

    머리글·바닥글·그림 블록은 제외한다. 표에 속한 캡션 블록은 표 chunk에 넣으므로 본문에서
    다시 쓰지 않는다. 뒤따르는 본문이나 표가 없는 제목은 chunk에 나타나지 않는다.

    :param document: 표·캡션 참조를 찾을 Docling 문서.
    :param reading: 같은 문서로 만든 읽기 결과.
    :param issues: 파서 품질 결과의 검토 사유. 내용 사유만 chunk에 연결한다.
    :param policy: 적용할 청킹 정책.
    :param measure: 정책 length_unit 단위로 문구 길이를 재는 함수. 운영 정책(CHUNKING_POLICY)은
        worker.chunk_length.load_token_measure가 만든 BGE-M3 토큰 수 함수를 넘긴다.
    :return: 정책 이름과 순번이 0부터 이어지는 chunk 목록.
    """

    builder = ChunkBuilder(document, issues, policy, measure)
    table_caption_refs = {caption.cref for table in document.tables for caption in table.captions}

    for block in reading.blocks:
        if block.kind in policy.excluded_kinds:
            continue

        if block.kind in HEADING_KINDS:
            builder.enter_heading(block)
            continue

        if block.kind == TABLE_KIND:
            builder.add_table_block(block)
            continue

        is_table_caption = block.kind == CAPTION_KIND and table_caption_refs.intersection(
            block.source_refs
        )
        if is_table_caption:
            continue

        builder.add_text_block(block)

    builder.flush_text()

    return ChunkingResult(policy=policy.name, chunks=builder.chunks)


def content_issue_ids_by_owner(issues: list[ReviewIssue]) -> dict[str, list[str]]:
    """
    내용 검토 사유를 본문·표 항목 참조별로 모은다. 표 셀 사유는 표 참조에 연결한다.

    :param issues: 파서 품질 결과의 검토 사유.
    :return: 원래 항목 참조별 사유 ID 목록.
    """

    owners: dict[str, list[str]] = {}
    for issue in issues:
        if issue.category != "content" or issue.ref is None:
            continue

        owner = issue.ref.split(TABLE_CELL_SEPARATOR)[0]
        owners.setdefault(owner, []).append(issue.id)

    return owners


def split_text(
    text: str, budget: int, overlap_length: int, measure: LengthMeasure = len
) -> list[str]:
    """
    상한을 넘는 문구를 문장 경계에서 나누고 다음 조각 앞에 이전 끝 문장을 겹친다.

    문장 하나가 상한을 넘으면 상한 안의 마지막 공백에서, 공백이 없으면 상한 위치에서 자른다.
    상한 이하인 문구는 그대로 한 조각으로 반환한다.

    :param text: 앞뒤 공백을 제거한 블록 문구.
    :param budget: 조각 하나의 최대 길이.
    :param overlap_length: 다음 조각 앞에 다시 넣을 이전 문장들의 최대 길이.
    :param measure: 문구 길이를 재는 함수.
    :return: 각각 budget 이하인 조각 목록.
    """

    if measure(text) <= budget:
        return [text]

    sentences: list[str] = []
    for sentence in SENTENCE_BOUNDARY.split(text):
        sentence = sentence.strip()
        if sentence:
            sentences.extend(hard_split(sentence, budget, measure))

    pieces: list[str] = []
    current: list[str] = []

    for sentence in sentences:
        candidate = " ".join([*current, sentence])
        if current and measure(candidate) > budget:
            pieces.append(" ".join(current))
            room = budget - measure(" " + sentence)
            current = overlap_tail(current, overlap_length, room, measure)

        current.append(sentence)

    if current:
        pieces.append(" ".join(current))

    return pieces


def hard_split(sentence: str, budget: int, measure: LengthMeasure = len) -> list[str]:
    """
    상한을 넘는 문장 하나를 공백 위치 우선으로 잘라 상한 이하 조각으로 만든다.

    상한 안에 들어가는 가장 긴 앞부분을 찾은 뒤, 그 안의 마지막 공백에서 자른다.
    공백이 없으면 앞부분 끝에서 자른다.

    :param sentence: 문장 경계로 나눈 문장.
    :param budget: 조각 하나의 최대 길이.
    :param measure: 문구 길이를 재는 함수.
    :return: 각각 budget 이하인 조각 목록.
    """

    pieces: list[str] = []
    rest = sentence

    while measure(rest) > budget:
        cut = longest_fitting_prefix(rest, budget, measure)
        space = rest.rfind(" ", 0, cut + 1)
        if space > 0:
            cut = space

        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()

    if rest:
        pieces.append(rest)

    return pieces


def longest_fitting_prefix(text: str, budget: int, measure: LengthMeasure) -> int:
    """
    길이가 상한 이하인 가장 긴 앞부분의 문자 위치를 이분 탐색으로 찾는다.

    첫 문자 하나만으로 상한을 넘더라도 진행이 멈추지 않도록 최소 1을 반환한다.

    :param text: 상한을 넘는 문구.
    :param budget: 최대 길이.
    :param measure: 문구 길이를 재는 함수.
    :return: 1 이상 len(text) 미만의 자를 위치.
    """

    low, high = 1, len(text) - 1
    best = 1

    while low <= high:
        middle = (low + high) // 2
        if measure(text[:middle]) <= budget:
            best = middle
            low = middle + 1
        else:
            high = middle - 1

    return best


def overlap_tail(
    sentences: list[str], overlap_length: int, room: int, measure: LengthMeasure = len
) -> list[str]:
    """
    직전 조각의 끝 문장 중 겹침 상한과 다음 문장 공간 안에 들어가는 것만 남긴다.

    :param sentences: 직전 조각을 이룬 문장 목록.
    :param overlap_length: 겹침 최대 길이.
    :param room: 다음 문장을 넣고 남는 길이.
    :param measure: 문구 길이를 재는 함수.
    :return: 다음 조각 앞에 다시 넣을 문장 목록. 들어갈 문장이 없으면 빈 목록.
    """

    limit = min(overlap_length, room)
    tail: list[str] = []

    for sentence in reversed(sentences):
        if measure(" ".join([sentence, *tail])) > limit:
            break

        tail.insert(0, sentence)

    return tail


def resolve_table(document: DoclingDocument, ref: str) -> TableItem | None:
    """
    읽기 블록의 참조로 원래 표 항목을 찾는다.

    :param document: 표가 있는 Docling 문서.
    :param ref: "#/tables/N" 형식의 표 참조.
    :return: 표 항목. 참조가 표가 아니면 None.
    """

    item = RefItem(cref=ref).resolve(document)
    if isinstance(item, TableItem):
        return item

    return None


def table_caption(document: DoclingDocument, table: TableItem) -> str:
    """
    표에 연결된 캡션 문구를 줄바꿈으로 잇는다.

    :param document: 캡션 항목이 있는 Docling 문서.
    :param table: 캡션 참조를 가진 표.
    :return: 캡션 문구. 없으면 빈 문자열.
    """

    texts: list[str] = []
    for caption_ref in table.captions:
        item = caption_ref.resolve(document)
        if isinstance(item, TextItem) and item.text.strip():
            texts.append(" ".join(item.text.split()))

    return "\n".join(texts)


class TableRowGroup(BaseModel):
    """
    표를 나눈 한 묶음의 HTML과 그 묶음에 들어간 행 번호(머리글 행 포함)다.
    """

    model_config = ConfigDict(extra="forbid")
    html: str
    rows: list[int]


def table_row_groups(
    table: TableItem, budget: int, measure: LengthMeasure = len
) -> list[TableRowGroup]:
    """
    표 전체 HTML이 상한 이하이면 한 개로, 넘으면 머리글 행을 반복한 행 묶음 HTML로 나눈다.

    행 하나는 나누지 않는다. 머리글과 행 하나만으로 상한을 넘는 행은 그 행만 단독으로 두며,
    이때 결과 HTML은 상한을 넘을 수 있다.

    :param table: Docling 표.
    :param budget: HTML 하나의 최대 길이.
    :param measure: 문구 길이를 재는 함수.
    :return: 순서대로 이어지는 표 묶음(HTML과 행 번호) 목록.
    """

    cells = table.data.table_cells
    header_rows = leading_header_rows(cells, table.data.num_rows)
    body_rows = [row for row in range(table.data.num_rows) if row not in header_rows]
    all_rows = header_rows + body_rows

    whole = render_table_html(cells, all_rows)

    if measure(whole) <= budget or not body_rows:
        return [TableRowGroup(html=whole, rows=all_rows)]

    groups: list[TableRowGroup] = []
    current: list[int] = []

    for row in body_rows:
        candidate = render_table_html(cells, header_rows + [*current, row])
        if current and measure(candidate) > budget:
            group_rows = header_rows + current
            groups.append(TableRowGroup(html=render_table_html(cells, group_rows), rows=group_rows))
            current = []

        current.append(row)

    if current:
        group_rows = header_rows + current
        groups.append(TableRowGroup(html=render_table_html(cells, group_rows), rows=group_rows))

    return groups


def table_cell_refs(table: TableItem, rows: list[int]) -> list[str]:
    """
    주어진 행에 걸친 셀의 참조(`#/tables/0/data/table_cells/3` 형식)를 셀 순서대로 만든다.

    병합 셀은 행 범위가 하나라도 겹치면 넣는다. 셀 번호는 table_cells 목록의 위치다.

    :param table: Docling 표.
    :param rows: 행 번호 목록.
    :return: 셀 참조 목록.
    """

    wanted = set(rows)
    refs: list[str] = []

    for index, table_cell in enumerate(table.data.table_cells):
        covered = range(table_cell.start_row_offset_idx, table_cell.end_row_offset_idx)
        if wanted.intersection(covered):
            refs.append(f"{table.self_ref}/data/table_cells/{index}")

    return refs


def leading_header_rows(cells: list[TableCell], num_rows: int) -> list[int]:
    """
    표 맨 위부터 연속해서 열 머리글 셀만 시작하는 행을 머리글 행으로 판단한다.

    :param cells: 표 셀 목록.
    :param num_rows: 표 행 수.
    :return: 머리글 행 번호 목록. 첫 행이 머리글이 아니면 빈 목록.
    """

    headers: list[int] = []
    for row in range(num_rows):
        starting = [cell for cell in cells if cell.start_row_offset_idx == row]
        if not starting or not all(cell.column_header for cell in starting):
            break

        headers.append(row)

    return headers


def row_segments(rows: list[int]) -> list[tuple[int, int]]:
    """
    출력할 행 번호를 연속 구간으로 묶는다.

    :param rows: 출력 순서의 행 번호. 머리글 행 다음에 본문 행이 온다.
    :return: (시작 행, 끝 행 다음 번호) 구간 목록.
    """

    segments: list[tuple[int, int]] = []
    for row in rows:
        if segments and segments[-1][1] == row:
            segments[-1] = (segments[-1][0], row + 1)
        else:
            segments.append((row, row + 1))

    return segments


def render_table_html(cells: list[TableCell], rows: list[int]) -> str:
    """
    선택한 행만으로 rowspan·colspan과 머리글 셀을 보존한 HTML 표를 만든다.

    선택 구간 앞에서 시작해 구간 안까지 이어지는 병합 셀은 구간 첫 행에 다시 넣는다.
    병합 행 수는 구간 끝을 넘지 않도록 줄인다. 셀 문구는 HTML escape하고 줄바꿈은 공백으로 바꾼다.

    :param cells: 표 셀 목록.
    :param rows: 출력할 행 번호. 머리글 행 다음에 본문 행 순서로 준다.
    :return: <table>로 시작하는 HTML 문자열.
    """

    lines = ["<table>"]
    for segment_start, segment_end in row_segments(rows):
        for row in range(segment_start, segment_end):
            row_cells: list[TableCell] = []
            for cell in cells:
                starts_here = cell.start_row_offset_idx == row
                continues_into_segment = (
                    row == segment_start
                    and cell.start_row_offset_idx < row < cell.end_row_offset_idx
                )
                if starts_here or continues_into_segment:
                    row_cells.append(cell)

            row_cells.sort(key=lambda cell: cell.start_col_offset_idx)
            lines.append(render_table_row(row_cells, row, segment_end))

    lines.append("</table>")

    return "\n".join(lines)


def render_table_row(row_cells: list[TableCell], row: int, segment_end: int) -> str:
    """
    한 행의 셀을 th/td로 직렬화한다. 열·행 머리글 셀은 th로 쓴다.

    :param row_cells: 이 행에 출력할 셀. 열 순서로 정렬돼 있어야 한다.
    :param row: 출력하는 행 번호.
    :param segment_end: 현재 연속 구간의 끝 행 다음 번호. rowspan 상한으로 쓴다.
    :return: <tr>로 시작하는 한 줄 HTML.
    """

    parts = ["<tr>"]
    for cell in row_cells:
        tag = "th" if cell.column_header or cell.row_header else "td"
        row_span = min(cell.end_row_offset_idx, segment_end) - row
        col_span = cell.end_col_offset_idx - cell.start_col_offset_idx

        attributes = ""
        if row_span > 1:
            attributes += f' rowspan="{row_span}"'

        if col_span > 1:
            attributes += f' colspan="{col_span}"'

        text = html.escape(" ".join(cell.text.split()))
        parts.append(f"<{tag}{attributes}>{text}</{tag}>")

    parts.append("</tr>")

    return "".join(parts)
