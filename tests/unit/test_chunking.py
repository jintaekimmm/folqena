"""
합성 Docling 문서로 구조 기반 청킹의 제목 경로·본문 분할·표 분할·검토 사유 연결을 검사한다.

실제 모델·파일·OpenSearch를 사용하지 않는다.
"""

from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import TableCell, TableData
from docling_core.types.doc.labels import DocItemLabel

from domain.common.reading import build_reading_result
from worker.chunking import (
    CHUNKING_POLICY,
    ChunkingPolicy,
    ChunkingResult,
    ReviewIssue,
    build_chunks,
    split_text,
)

SMALL_POLICY = ChunkingPolicy(
    name="test_small",
    length_unit="characters",
    max_length=200,
    overlap_length=40,
    max_heading_length=60,
    excluded_kinds=frozenset({"page_header", "page_footer", "picture"}),
)


def chunk_document(
    document: DoclingDocument,
    policy: ChunkingPolicy = SMALL_POLICY,
    issues: list[ReviewIssue] | None = None,
) -> ChunkingResult:
    """
    합성 문서의 읽기 결과를 만들고 지정 정책으로 청킹한다.

    :param document: 테스트용 Docling 문서.
    :param policy: 적용할 청킹 정책.
    :param issues: 연결할 검토 사유. 없으면 빈 목록.
    :return: 청킹 결과.
    """

    reading = build_reading_result(document)
    return build_chunks(document, reading, issues or [], policy, len)


def cell(
    text: str,
    row: int,
    col: int,
    row_span: int = 1,
    col_span: int = 1,
    header: bool = False,
) -> TableCell:
    """
    행·열 위치와 병합 범위를 지정한 표 셀을 만든다.

    :param text: 셀 문구.
    :param row: 시작 행 번호.
    :param col: 시작 열 번호.
    :param row_span: 병합 행 수.
    :param col_span: 병합 열 수.
    :param header: 열 머리글 셀 여부.
    :return: Docling 표 셀.
    """

    return TableCell(
        text=text,
        row_span=row_span,
        col_span=col_span,
        start_row_offset_idx=row,
        end_row_offset_idx=row + row_span,
        start_col_offset_idx=col,
        end_col_offset_idx=col + col_span,
        column_header=header,
    )


def test_headings_become_paths_and_page_furniture_is_excluded() -> None:
    """
    제목은 독립 chunk가 아니라 경로로 붙고, 제목이 바뀌면 본문 묶음을 나누며,
    머리글은 빠지는지 확인한다.

    :return: 없음.
    """

    document = DoclingDocument(name="public headings")
    document.add_text(label=DocItemLabel.PAGE_HEADER, text="반복 머리글")
    document.add_heading(text="1장 개요", level=1)
    document.add_text(label=DocItemLabel.TEXT, text="첫 번째 문단입니다.")
    document.add_text(label=DocItemLabel.TEXT, text="두 번째 문단입니다.")
    document.add_heading(text="1.1 범위", level=2)
    document.add_text(label=DocItemLabel.TEXT, text="범위 문단입니다.")
    document.add_heading(text="2장 결론", level=1)
    document.add_text(label=DocItemLabel.TEXT, text="결론 문단입니다.")
    document.add_heading(text="뒤에 본문이 없는 제목", level=1)

    result = chunk_document(document)

    assert result.policy == "test_small"
    assert [chunk.index for chunk in result.chunks] == [0, 1, 2]
    assert [chunk.heading_path for chunk in result.chunks] == [
        ["1장 개요"],
        ["1장 개요", "1.1 범위"],
        ["2장 결론"],
    ]
    assert result.chunks[0].body == "첫 번째 문단입니다.\n두 번째 문단입니다."
    assert result.chunks[1].text == "1장 개요 > 1.1 범위\n범위 문단입니다."
    assert all("반복 머리글" not in chunk.text for chunk in result.chunks)
    assert all(chunk.kind == "text" and chunk.source_refs for chunk in result.chunks)
    assert chunk_document(document) == result


def test_long_paragraph_splits_at_sentences_with_overlap_and_keeps_all_sentences() -> None:
    """
    상한을 넘는 문단이 문장 경계에서 나뉘고, 모든 chunk가 상한 이하이며
    문장이 빠지지 않는지 확인한다.

    :return: 없음.
    """

    sentences = [
        f"{number}번째 문장은 검색 단위를 확인하기 위한 합성 문장이다." for number in range(12)
    ]
    document = DoclingDocument(name="public long paragraph")
    document.add_text(label=DocItemLabel.TEXT, text=" ".join(sentences))

    chunks = chunk_document(document).chunks

    assert len(chunks) > 1
    assert all(len(chunk.text) <= SMALL_POLICY.max_length for chunk in chunks)

    for sentence in sentences:
        assert any(sentence in chunk.body for chunk in chunks)

    for previous, following in zip(chunks, chunks[1:], strict=False):
        last_sentence = previous.body.rsplit(". ", 1)[-1]
        assert following.body.startswith(last_sentence)


def test_sentence_without_boundary_is_cut_within_budget() -> None:
    """
    문장 경계와 공백이 없는 긴 문구도 상한 이하 조각으로 잘리고 문자가 빠지지 않는지 확인한다.

    :return: 없음.
    """

    text = "가" * 450

    pieces = split_text(text, budget=200, overlap_length=0)

    assert all(len(piece) <= 200 for piece in pieces)
    assert "".join(pieces) == text


def test_small_table_is_one_html_chunk_with_caption_and_escaped_cells() -> None:
    """
    작은 표가 캡션을 포함한 HTML chunk 하나가 되고, 캡션이 본문 chunk로 중복되지 않는지 확인한다.

    :return: 없음.
    """

    document = DoclingDocument(name="public table")
    document.add_heading(text="재정 현황", level=1)
    caption = document.add_text(label=DocItemLabel.CAPTION, text="표 1. 지역별 세입")
    data = TableData(
        num_rows=2,
        num_cols=2,
        table_cells=[
            cell("지역", 0, 0, header=True),
            cell("세입 <억원>", 0, 1, header=True),
            cell("서울", 1, 0),
            cell("1,234 & 5", 1, 1),
        ],
    )
    document.add_table(data=data, caption=caption)

    chunks = chunk_document(document).chunks

    assert len(chunks) == 1
    table = chunks[0]
    assert table.kind == "table"
    assert table.heading_path == ["재정 현황"]
    assert table.body.startswith("표 1. 지역별 세입\n<table>")
    assert "<th>세입 &lt;억원&gt;</th>" in table.body
    assert "<td>1,234 &amp; 5</td>" in table.body
    assert table.source_refs == ["#/tables/0", caption.self_ref]


def test_large_table_repeats_header_and_carries_row_span_into_next_group() -> None:
    """
    큰 표가 행 묶음으로 나뉠 때 머리글 행이 반복되고, 모든 본문 행이 한 번씩 나오며,
    묶음 경계를 넘는 병합 셀이 다음 묶음 첫 행에 줄어든 rowspan으로 다시 나오는지 확인한다.

    :return: 없음.
    """

    rows = 12
    cells = [cell("구분", 0, 0, header=True), cell("값", 0, 1, header=True)]
    cells.append(cell("병합 구분", 1, 0, row_span=rows - 1))

    for row in range(1, rows):
        cells.append(cell(f"행{row:02d} 합성 값입니다", row, 1))

    document = DoclingDocument(name="public large table")
    document.add_table(data=TableData(num_rows=rows, num_cols=2, table_cells=cells))

    chunks = chunk_document(document).chunks

    assert len(chunks) > 1

    for chunk in chunks:
        assert chunk.body.startswith("<table>\n<tr><th>구분</th><th>값</th></tr>")
        assert "병합 구분" in chunk.body

    for row in range(1, rows):
        assert sum(f"행{row:02d} 합성" in chunk.body for chunk in chunks) == 1

    second_rows = chunks[1].body.count("<tr>") - 1
    assert f'<td rowspan="{second_rows}">병합 구분</td>' in chunks[1].body


def test_split_table_chunks_carry_cell_refs_of_their_rows() -> None:
    """
    나뉜 표 chunk는 표 참조 뒤에 그 묶음 행(머리글 포함)에 걸친 셀 참조만 갖고,
    나뉘지 않은 표 chunk는 표 참조만 갖는지 확인한다.

    :return: 없음.
    """

    rows = 12
    cells = [cell("구분", 0, 0, header=True), cell("값", 0, 1, header=True)]
    for row in range(1, rows):
        cells.append(cell(f"항목{row:02d}", row, 0))
        cells.append(cell(f"행{row:02d} 합성 값입니다", row, 1))

    document = DoclingDocument(name="public split table")
    document.add_table(data=TableData(num_rows=rows, num_cols=2, table_cells=cells))

    chunks = chunk_document(document).chunks

    assert len(chunks) > 1
    covered_body_cells: list[str] = []
    for chunk in chunks:
        assert chunk.source_refs[0] == "#/tables/0"
        cell_refs = chunk.source_refs[1:]
        indexes = [int(ref.rsplit("/", 1)[1]) for ref in cell_refs]
        assert all(ref.startswith("#/tables/0/data/table_cells/") for ref in cell_refs)
        # 머리글 셀(0, 1)은 묶음마다 반복되고, 본문 셀은 그 묶음 본문에 나온 것만 있다.
        assert indexes[:2] == [0, 1]
        for index in indexes[2:]:
            assert cells[index].text in chunk.body
        covered_body_cells.extend(cell_refs[2:])

    assert len(covered_body_cells) == len(set(covered_body_cells)) == len(cells) - 2

    small = DoclingDocument(name="public small table")
    small_cells = [cell("머리", 0, 0, header=True), cell("값", 1, 0)]
    small.add_table(data=TableData(num_rows=2, num_cols=1, table_cells=small_cells))
    assert chunk_document(small).chunks[0].source_refs == ["#/tables/0"]


def test_content_issues_link_to_text_and_table_chunks() -> None:
    """
    본문·표 셀의 내용 검토 사유는 해당 chunk에 연결되고 문서 정책 사유는 연결되지 않는지 확인한다.

    :return: 없음.
    """

    document = DoclingDocument(name="public issues")
    text = document.add_text(label=DocItemLabel.TEXT, text="검토할 문장입니다.")
    data = TableData(num_rows=1, num_cols=1, table_cells=[cell("값", 0, 0)])
    document.add_table(data=data)
    issues = [
        ReviewIssue(id="text-low", category="content", ref=text.self_ref),
        ReviewIssue(id="cell-empty", category="content", ref="#/tables/0/data/table_cells/0"),
        ReviewIssue(id="policy", category="policy"),
    ]

    chunks = chunk_document(document, issues=issues).chunks

    assert [chunk.review_issue_ids for chunk in chunks] == [["text-low"], ["cell-empty"]]


def test_empty_table_and_heading_only_document_produce_no_chunks() -> None:
    """
    문구가 없는 표와 본문 없는 제목만 있는 문서는 chunk를 만들지 않는지 확인한다.

    :return: 없음.
    """

    document = DoclingDocument(name="public empty")
    document.add_heading(text="제목만 있음", level=1)
    document.add_table(data=TableData(num_rows=1, num_cols=1, table_cells=[cell(" ", 0, 0)]))

    assert chunk_document(document, CHUNKING_POLICY).chunks == []


def test_custom_measure_sets_limits_in_its_own_unit() -> None:
    """
    문자 수 대신 넘긴 측정 함수(여기서는 공백 단위 단어 수)로 상한과 겹침을 적용하는지 확인한다.

    실제 운영에서는 임베딩 모델 토크나이저의 토큰 수를 넘긴다.

    :return: 없음.
    """

    policy = ChunkingPolicy(
        name="test_words",
        length_unit="words",
        max_length=40,
        overlap_length=8,
        max_heading_length=10,
        excluded_kinds=frozenset(),
    )
    sentences = [f"문장 {number} 은 단어 수로 길이를 재는 합성 문장이다." for number in range(20)]
    document = DoclingDocument(name="public words")
    document.add_text(label=DocItemLabel.TEXT, text=" ".join(sentences))

    def word_count(text: str) -> int:
        """
        공백으로 나눈 단어 수를 센다.

        :param text: 길이를 잴 문구.
        :return: 단어 수.
        """

        return len(text.split())

    reading = build_reading_result(document)
    chunks = build_chunks(document, reading, [], policy, word_count).chunks

    assert len(chunks) > 1
    assert all(word_count(chunk.text) <= policy.max_length for chunk in chunks)
    assert any(len(chunk.text) > policy.max_length for chunk in chunks)

    for sentence in sentences:
        assert any(sentence in chunk.body for chunk in chunks)
