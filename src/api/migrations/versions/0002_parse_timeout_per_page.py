"""
시스템 설정에 PDF 쪽당 추가 분석 시간(document_parse_timeout_per_page_seconds) 열을 더한다.

실제 분석 제한 시간 = 분석 제한 시간 + 쪽당 추가 시간 × PDF 쪽수(최대 3600초)다. 기존 행에는
기본값 30초가 들어가고, 0이면 쪽수와 관계없이 이전과 같은 고정 제한 시간이 된다. 범위 0~600초는
CHECK 제약으로 지킨다. downgrade는 열을 지운다(바꾼 값도 사라진다).
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_parse_timeout_per_page"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

COLUMN = "document_parse_timeout_per_page_seconds"
CHECK_NAME = f"system_settings_{COLUMN}_range"


def upgrade() -> None:
    """
    쪽당 추가 분석 시간 열(기본 30초)과 0~600 범위 CHECK 제약을 만든다.

    :return: 없음.
    """

    op.add_column(
        "system_settings",
        sa.Column(COLUMN, sa.Integer(), nullable=False, server_default="30"),
    )
    op.create_check_constraint(CHECK_NAME, "system_settings", f"{COLUMN} BETWEEN 0 AND 600")


def downgrade() -> None:
    """
    CHECK 제약과 쪽당 추가 분석 시간 열을 지운다.

    :return: 없음.
    """

    op.drop_constraint(CHECK_NAME, "system_settings", type_="check")
    op.drop_column("system_settings", COLUMN)
