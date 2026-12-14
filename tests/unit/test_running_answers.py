"""
답변 작업 기록(RunningAnswers)이 멈춤 요청 때 작업을 취소하고 정리 완료까지 기다리는지 검사한다.

취소된 Gateway 호출이 응답 헤더를 기다리는 시간은 취소를 받은 뒤에도 끝나지 않는 작업으로 흉내 낸다.
"""

import asyncio
from uuid import uuid4

from api.services.running_answers import RunningAnswers


async def slow_cleanup(cleanup_seconds: float, cleaned: asyncio.Event) -> object:
    """
    취소되면 cleanup_seconds 동안 정리한 뒤 끝나는 답변 작업을 흉내 낸다.

    :param cleanup_seconds: 취소 뒤 정리에 걸리는 초.
    :param cleaned: 정리를 마치면 켜는 표시.
    :return: 돌려주지 않는다(취소될 때까지 기다린다).
    :raises asyncio.CancelledError: 정리를 마친 뒤.
    """

    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.sleep(cleanup_seconds))
        cleaned.set()
        raise

    return object()


async def test_stop_without_running_answer_returns_immediately() -> None:
    """
    진행 중인 답변이 없으면 기다리지 않고 정리 중이 아니라고 답하는지 확인한다.

    :return: 없음.
    """

    running = RunningAnswers()

    assert await asyncio.wait_for(running.stop(uuid4(), wait_seconds=5), timeout=1) is False


async def test_stop_cancels_and_waits_for_cleanup() -> None:
    """
    멈춤이 작업을 취소하고 정리가 끝난 뒤에 돌아오는지 확인한다.

    :return: 없음.
    """

    running = RunningAnswers()
    conversation_id = uuid4()
    cleaned = asyncio.Event()
    task: asyncio.Task[object] = asyncio.create_task(slow_cleanup(0.2, cleaned))
    running.add(conversation_id, task)
    await asyncio.sleep(0)

    assert await running.stop(conversation_id, wait_seconds=2) is False
    assert cleaned.is_set()
    assert task.cancelled()


async def test_stop_reports_running_when_cleanup_is_slower_than_wait() -> None:
    """
    정리가 기다림보다 오래 걸리면 아직 정리 중이라고 답하고, 다시 물으면 끝났다고 답하는지 확인한다.

    :return: 없음.
    """

    running = RunningAnswers()
    conversation_id = uuid4()
    cleaned = asyncio.Event()
    task: asyncio.Task[object] = asyncio.create_task(slow_cleanup(0.3, cleaned))
    running.add(conversation_id, task)
    await asyncio.sleep(0)

    assert await running.stop(conversation_id, wait_seconds=0.05) is True
    assert not cleaned.is_set()
    assert await running.stop(conversation_id, wait_seconds=2) is False
    assert cleaned.is_set()


async def test_stop_leaves_other_conversations_running() -> None:
    """
    한 대화를 멈춰도 다른 대화의 답변 작업은 취소하지 않는지 확인한다.

    :return: 없음.
    """

    running = RunningAnswers()
    stopped_id = uuid4()
    other_id = uuid4()
    stopped_cleaned = asyncio.Event()
    other_cleaned = asyncio.Event()
    stopped: asyncio.Task[object] = asyncio.create_task(slow_cleanup(0, stopped_cleaned))
    other: asyncio.Task[object] = asyncio.create_task(slow_cleanup(0, other_cleaned))
    running.add(stopped_id, stopped)
    running.add(other_id, other)
    await asyncio.sleep(0)

    assert await running.stop(stopped_id, wait_seconds=1) is False
    assert not other.done()

    other.cancel()
    await asyncio.wait([other])
