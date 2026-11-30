"""
모든 SQLAlchemy 모델이 상속하는 선언 기반 클래스. Alembic이 이 metadata로 schema를 비교한다.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """
    Folqena 모든 표 모델의 공통 기반이다.
    """
