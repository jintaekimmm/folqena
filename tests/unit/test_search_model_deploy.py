"""
임베딩 모델 배포가 다른 배포(다시 시작한 OpenSearch의 자동 재배포)와 겹쳐 실패해도 모델의 실제
상태를 확인해 기다리는지, 실제로 배포되지 않으면 정해진 횟수 뒤 실패하는지 검사한다.
OpenSearch에 접속하지 않고 httpx MockTransport로 응답을 정한다.
"""

import httpx
import pytest

from provision import search_model
from provision.search_index import SearchIndexError
from provision.search_model import deploy_model


class DeployScenario:
    """
    배포 요청·작업 조회·모델 상태 조회에 정해 둔 응답을 돌려주는 MockTransport 처리기다.
    """

    def __init__(self, model_states: list[str]) -> None:
        """
        모델 상태 조회마다 차례로 돌려줄 상태를 저장한다. 배포 작업은 늘 FAILED로 끝난다.

        :param model_states: GET /models/{id}에 차례로 돌려줄 model_state 값.
        :return: 없음.
        """

        self.model_states = list(model_states)
        self.deploy_calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """
        경로에 따라 배포 작업 ID, 실패한 작업, 다음 모델 상태로 응답한다.

        :param request: MockTransport가 넘긴 요청.
        :return: JSON 응답.
        """

        path = request.url.path
        if path.endswith("/_deploy"):
            self.deploy_calls += 1
            return httpx.Response(200, json={"task_id": f"task-{self.deploy_calls}"})

        if "/_plugins/_ml/tasks/" in path:
            return httpx.Response(200, json={"state": "FAILED"})

        return httpx.Response(200, json={"model_state": self.model_states.pop(0)})


def run_deploy(scenario: DeployScenario) -> None:
    """
    정해 둔 응답을 쓰는 클라이언트로 deploy_model을 실행한다.

    :param scenario: 응답 처리기.
    :return: 없음.
    """

    transport = httpx.MockTransport(scenario)
    with httpx.Client(base_url="https://search", transport=transport) as client:
        deploy_model(client, "model-1")


def test_failed_deploy_waits_for_concurrent_redeploy(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    배포 작업이 실패해도 모델이 DEPLOYING이면 기다리고, DEPLOYED가 되면 다시 배포하지 않고 끝낸다.

    :param monkeypatch: 대기 시간을 0으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(search_model, "TASK_POLL_SECONDS", 0)
    monkeypatch.setattr(search_model, "DEPLOY_RETRY_SECONDS", 0)
    scenario = DeployScenario(["DEPLOYING", "DEPLOYING", "DEPLOYED"])

    run_deploy(scenario)

    assert scenario.deploy_calls == 1
    assert scenario.model_states == []


def test_deploy_fails_after_max_attempts_when_model_never_deploys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    배포가 실패하고 모델도 배포되지 않은 상태(DEPLOY_FAILED)면 DEPLOY_MAX_ATTEMPTS번 다시 배포한 뒤
    SEARCH_MODEL_TASK_FAILED로 실패한다.

    :param monkeypatch: 대기 시간을 0으로 바꾸는 pytest 도구.
    :return: 없음.
    """

    monkeypatch.setattr(search_model, "TASK_POLL_SECONDS", 0)
    monkeypatch.setattr(search_model, "DEPLOY_RETRY_SECONDS", 0)
    scenario = DeployScenario(["DEPLOY_FAILED"] * search_model.DEPLOY_MAX_ATTEMPTS)

    with pytest.raises(SearchIndexError, match="SEARCH_MODEL_TASK_FAILED"):
        run_deploy(scenario)

    assert scenario.deploy_calls == search_model.DEPLOY_MAX_ATTEMPTS
