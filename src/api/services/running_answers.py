"""
이 API 프로세스에서 진행 중인 채팅 답변 작업을 대화별로 기억한다.

멈춤 요청이 오면 작업을 취소하고 정리 완료를 기다린다.

답변을 멈춰도 Gateway 호출은 응답 헤더를 받을 때까지 모델 호출 자리를 잡고 있다. 화면은
멈춤 API가 정리 완료를 알려 줄 때까지 다음 질문을 막는다. 기록은 프로세스 메모리에만 있으므로 API가
uvicorn 프로세스 하나로 실행된다는 전제에서만 맞다(모델 호출 자리 Lock과 같은 전제).
"""

import asyncio
from functools import lru_cache
from uuid import UUID


class RunningAnswers:
    """
    대화 ID별로 진행 중인 답변 작업(asyncio.Task)을 담는다.
    """

    def __init__(self) -> None:
        """
        빈 기록을 만든다.

        :return: 없음.
        """

        self.tasks: dict[UUID, set[asyncio.Task[object]]] = {}

    def add(self, conversation_id: UUID, task: asyncio.Task[object]) -> None:
        """
        대화의 답변 작업을 기록한다.

        :param conversation_id: 답변을 저장할 대화 ID.
        :param task: 답변 작업.
        :return: 없음.
        """

        self.tasks.setdefault(conversation_id, set()).add(task)

    def discard(self, conversation_id: UUID, task: asyncio.Future[object]) -> None:
        """
        끝난 답변 작업을 기록에서 지운다. 대화에 남은 작업이 없으면 대화 항목도 지운다.

        작업의 완료 콜백(add_done_callback)으로도 쓴다.

        :param conversation_id: 답변을 저장할 대화 ID.
        :param task: 끝난 답변 작업.
        :return: 없음.
        """

        running = self.tasks.get(conversation_id)
        if running is None:
            return

        running.discard(task)
        if not running:
            del self.tasks[conversation_id]

    async def stop(self, conversation_id: UUID, wait_seconds: float) -> bool:
        """
        대화의 답변 작업을 모두 취소하고 정리(모델 호출 자리 반환)를 최대 wait_seconds 기다린다.

        취소된 작업은 Gateway 응답 헤더를 받아 닫은 뒤에 끝나므로, 작업이 끝났으면 자리도 놓였다.
        이미 취소 중인 작업(연결 끊김·이전 멈춤 요청)은 다시 취소하지 않고 기다리기만 한다.
        기다림이 끝나도 작업을 다시 취소하거나 기록에서 지우지 않는다(호출자가 다시 물어볼 수 있다).

        :param conversation_id: 멈출 대화 ID.
        :param wait_seconds: 정리 완료를 기다릴 최대 초.
        :return: 기다린 뒤에도 끝나지 않은 작업이 있으면 True, 모두 끝났거나 없으면 False.
        """

        running = list(self.tasks.get(conversation_id, ()))
        if not running:
            return False

        for task in running:
            # 이미 취소 중인 작업을 다시 취소하면 Gateway 응답을 기다리는 정리(shield 뒤 await)가
            # 끊겨 자리를 잡은 호출을 남긴다. 처음 한 번만 취소한다.
            if task.cancelling() == 0:
                task.cancel()

        _done, still_running = await asyncio.wait(running, timeout=wait_seconds)

        return bool(still_running)


@lru_cache(maxsize=1)
def shared_running_answers() -> RunningAnswers:
    """
    프로세스에서 하나만 쓰는 답변 작업 기록을 만든다.

    :return: 공유 답변 작업 기록.
    """

    return RunningAnswers()
