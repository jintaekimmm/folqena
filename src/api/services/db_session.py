"""
요청 세션이 OpenSearch·모델 응답을 기다리는 동안 DB 연결을 쥐지 않게 하는 도우미.

요청 세션은 첫 조회 때 연결을 잡고 transaction이 끝날 때까지 놓지 않는다. 검색·답변 흐름은
DB를 짧게 읽은 뒤 OpenSearch·모델을 수 초씩 기다리므로, 그 전에 읽기 transaction을 끝내야
동시 요청 수가 DB 연결 풀 크기(DB_POOL_SIZE)에 묶이지 않는다.
"""

from sqlalchemy.ext.asyncio import AsyncSession


class PendingWritesError(RuntimeError):
    """
    연결을 돌려주려는 세션에 아직 저장하지 않은 변경이 있다.
    """


async def release_connection(session: AsyncSession) -> None:
    """
    읽기만 한 transaction을 commit으로 끝내 연결을 풀에 돌려준다.

    세션은 expire_on_commit=False라 이미 읽은 객체는 그대로 쓸 수 있고, 다음 조회 때 새
    transaction과 연결을 잡는다. 같은 transaction 안의 일관된 읽기가 필요한 흐름에서는 쓰지 않는다.

    :param session: 요청별 DB 세션.
    :return: 없음.
    :raises PendingWritesError: 추가·변경·삭제 대기 중인 객체가 있어 commit하면 저장되는 경우.
    """

    has_pending_writes = bool(session.new or session.dirty or session.deleted)
    if has_pending_writes:
        raise PendingWritesError("SESSION_HAS_PENDING_WRITES")

    await session.commit()
