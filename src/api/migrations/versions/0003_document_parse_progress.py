"""
문서에 분석 진행 쪽수(parse_pages_done·parse_pages_total) 열을 더한다.

worker가 PDF를 분석하는 동안 센 전체 쪽수와 글자 인식을 마친 쪽수를 적고, 화면은 분석 중인 문서에
"3/12쪽"처럼 보여 준다. 쪽수를 모르는 형식(DOCX 등)·분석 전 문서는 NULL이다. 새 시도를 가져가면
worker가 NULL로 되돌린다. 기존 행은 NULL로 남는다. 두 값은 0 이상이고 마친 쪽수는 전체 쪽수를
넘지 않는다(CHECK). downgrade는 두 열을 지운다.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_document_parse_progress"
down_revision = "0002_parse_timeout_per_page"
branch_labels = None
depends_on = None

CHECK_NAME = "documents_parse_progress_check"


def upgrade() -> None:
    """
    진행 쪽수 두 열(NULL 허용)과 범위 CHECK 제약을 만든다.

    :return: 없음.
    """

    op.add_column("documents", sa.Column("parse_pages_done", sa.Integer(), nullable=True))
    op.add_column("documents", sa.Column("parse_pages_total", sa.Integer(), nullable=True))
    op.create_check_constraint(
        CHECK_NAME,
        "documents",
        "parse_pages_done IS NULL OR (parse_pages_total IS NOT NULL"
        " AND parse_pages_done BETWEEN 0 AND parse_pages_total)",
    )


def downgrade() -> None:
    """
    CHECK 제약과 진행 쪽수 두 열을 지운다.

    :return: 없음.
    """

    op.drop_constraint(CHECK_NAME, "documents", type_="check")
    op.drop_column("documents", "parse_pages_total")
    op.drop_column("documents", "parse_pages_done")
