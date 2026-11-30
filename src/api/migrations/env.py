"""
Alembic 실행 환경. api.migrate가 넘긴 DB 연결에 전체 모델 metadata를 연결해 revision을 적용한다.
"""

from alembic import context
from sqlalchemy.engine import Connection

from domain.models import Base


def run_migrations() -> None:
    """
    외부에서 전달한 DB 연결에 전체 모델 metadata와 migration을 연결한다.

    :return: 없음.
    """

    connection: Connection = context.config.attributes["connection"]
    context.configure(
        connection=connection, target_metadata=Base.metadata, transaction_per_migration=False
    )

    with context.begin_transaction():
        context.run_migrations()


run_migrations()
