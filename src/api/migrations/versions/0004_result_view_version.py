"""
문서에 분석 결과 화면용 항목의 버전(result_view_version) 열을 더한다.

worker가 결과 파일에 화면용 항목을 저장하면 그 버전을 적는다. NULL은 아직 만들지 않은 결과이고
worker가 차례로 채운다. 0은 저장된 결과가 잘못되어 만들 수 없는 문서다. 기존 행은 NULL로 남는다.
downgrade는 열을 지운다. 결과 파일에 더한 항목은 남지만 이전 버전도 그대로 읽는다.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_result_view_version"
down_revision = "0003_document_parse_progress"
branch_labels = None
depends_on = None

CHECK_NAME = "documents_result_view_version_check"


def upgrade() -> None:
    """
    버전 열(NULL 허용)과 0 이상 CHECK 제약을 만든다.

    :return: 없음.
    """

    op.add_column("documents", sa.Column("result_view_version", sa.Integer(), nullable=True))
    op.create_check_constraint(CHECK_NAME, "documents", "result_view_version >= 0")


def downgrade() -> None:
    """
    CHECK 제약과 버전 열을 지운다.

    :return: 없음.
    """

    op.drop_constraint(CHECK_NAME, "documents", type_="check")
    op.drop_column("documents", "result_view_version")
