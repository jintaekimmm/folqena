"""
채팅·답변 검사용으로 모델 Gateway와 OpenSearch의 응답을 흉내 내는 서버를 실행한다.

`python -m tests.fixtures.model_server`로 실행한다.
4000번(HTTP)은 Gateway, 9200번(HTTPS)은 검색 엔진이다.
실제 모델과 검색 품질은 검사하지 못한다. 검사 대상 서버가 요청을 보내고, 응답·실패·취소를 처리하는
흐름만 확인할 때 쓴다.

검사 코드는 Gateway 포트의 `/test/chunks`로 검색될 문단을 넣고 `/test/state`로 받은 호출을 읽는다.
모델은 마지막 메시지에 든 낱말로 동작을 고른다.

- `멈춤`: 스트림 첫 조각만 보내고 상대가 연결을 끊을 때까지 기다린다.
- `긴대기`: 35초 뒤에 답한다.
- `호출제한`: 429로 답한다.
- `인사`: 출처가 필요 없는 대화 답변을 보낸다.
- 그림이 있으면 등록한 모델 이름이 `vision`으로 끝날 때만 읽는다. `blind`로 끝나면 그림을 무시하고,
  그 밖에는 400으로 거절한다. 시험 그림에는 숫자로 답한다.
- 그 밖에는 출처 S1과 없는 출처 S9를 인용한 답을 보낸다.
"""

import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

GATEWAY_PORT = 4000
SEARCH_PORT = 9200
CERTS = "/run/search-node"
INDEX = "folqena-chunks-g0001"
PIPELINE = "folqena-chunks-search"
ANSWER_PIECES = ("출장비는 ", "5일 안에 ", "정산한다 [S1][S9].")
LONG_WAIT_SECONDS = 35
DIGITS_IN_TEST_IMAGE = "4827"


class State:
    """
    두 서버가 함께 쓰는 문단·모델·호출 기록이다.
    """

    def __init__(self) -> None:
        """
        빈 기록을 만든다.

        :return: 없음.
        """

        self.lock = threading.Lock()
        self.chunks: list[dict[str, Any]] = []
        self.models: list[dict[str, Any]] = []
        self.allowed = ["local-chat", "custom-chat"]
        self.calls: list[dict[str, Any]] = []
        self.disconnected = 0
        self.active = 0
        self.most_active = 0


STATE = State()


class JsonHandler(BaseHTTPRequestHandler):
    """
    JSON 본문을 읽고 답하는 공통 처리기다.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        """
        요청 로그를 출력하지 않는다.

        :param format: 쓰지 않는 로그 형식(기본 처리기가 넘긴다).
        :param args: 쓰지 않는 로그 값(기본 처리기가 넘긴다).
        :return: 없음.
        """

    def read_json(self) -> Any:
        """
        요청 본문을 JSON으로 읽는다.

        :return: 읽은 값. 본문이 없으면 빈 dict.
        """

        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length)) if length else {}

    def reply(self, value: Any, status: int = 200, headers: dict[str, str] | None = None) -> None:
        """
        JSON 응답을 보낸다.

        :param value: 응답 값.
        :param status: HTTP 상태.
        :param headers: 더할 응답 헤더.
        :return: 없음.
        """

        content = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        for name, text in (headers or {}).items():
            self.send_header(name, text)

        self.end_headers()
        self.wfile.write(content)


class GatewayHandler(JsonHandler):
    """
    모델 호출과 모델 관리 요청을 처리한다.
    """

    def do_GET(self) -> None:
        """
        상태 검사·호출 기록·등록 모델·키 정보를 돌려준다.

        :return: 없음.
        """

        url = urlsplit(self.path)
        if url.path == "/test/state":
            with STATE.lock:
                self.reply(
                    {
                        "calls": STATE.calls,
                        "disconnected": STATE.disconnected,
                        "most_active": STATE.most_active,
                        "models": STATE.models,
                        "allowed": STATE.allowed,
                    }
                )
        elif url.path == "/model/info":
            self.reply({"data": STATE.models})
        elif url.path == "/key/info" and parse_qs(url.query).get("key"):
            self.reply({"info": {"models": STATE.allowed}})
        else:
            self.reply({}, 404)

    def do_POST(self) -> None:
        """
        문단 등록·모델 관리·모델 호출을 처리한다.

        :return: 없음.
        """

        body = self.read_json()
        if self.path == "/test/chunks":
            STATE.chunks.append(body)
        elif self.path == "/model/new":
            info = {"id": f"id-{len(STATE.models)}-{time.time_ns()}", "db_model": True}
            STATE.models.append({**body, "model_info": info})
        elif self.path == "/model/delete":
            STATE.models = [item for item in STATE.models if item["model_info"]["id"] != body["id"]]
        elif self.path == "/key/update":
            STATE.allowed = body["models"]
        elif self.path == "/v1/chat/completions":
            self.call_model(body)
            return
        else:
            self.reply({}, 404)
            return

        self.reply({})

    def call_model(self, body: dict[str, Any]) -> None:
        """
        호출을 기록하고 동시에 처리 중인 호출 수를 센 뒤 답한다.

        :param body: chat completions 요청 본문.
        :return: 없음.
        """

        metadata = json.loads(self.headers["x-litellm-spend-logs-metadata"])
        with STATE.lock:
            STATE.calls.append(
                {
                    "model": body["model"],
                    "stream": bool(body.get("stream")),
                    "messages": body["messages"],
                    **metadata,
                }
            )
            STATE.active += 1
            STATE.most_active = max(STATE.most_active, STATE.active)
        try:
            self.answer(body)
        finally:
            with STATE.lock:
                STATE.active -= 1

    def answer(self, body: dict[str, Any]) -> None:
        """
        시스템 지시와 마지막 메시지에 맞는 정해진 답을 보낸다.

        :param body: chat completions 요청 본문.
        :return: 없음.
        """

        system, last = body["messages"][0]["content"], body["messages"][-1]["content"]
        has_images = isinstance(last, list)
        if has_images:
            last = last[0]["text"]
        question = last.rsplit("질문: ", 1)[-1]
        registered = next((m for m in STATE.models if m["model_name"] == body["model"]), None)
        model = registered["litellm_params"]["model"] if registered else ""
        if has_images and not model.endswith(("vision", "blind")):
            self.reply({}, 400)
        elif has_images and "Read the number in the image" in question:
            self.complete(DIGITS_IN_TEST_IMAGE if model.endswith("vision") else "I see no image.")
        elif registered and registered["litellm_params"]["model"].endswith("missing"):
            self.reply({}, 404)
        elif "호출제한" in question:
            self.reply({}, 429)
        elif body.get("stream"):
            self.stream("멈춤" in question, "인사" in question)
        elif body.get("tools"):
            self.research(body["messages"])
        elif "검색용 질문으로 다시 쓰는" in system:
            self.complete("검색용 질문: 출장비 정산 기한은?")
        elif "용어를 최대 10개 제안한다" in system:
            listed = [{"term": "출장비", "counterpart": "travel expense", "reason": "질의의 주제"}]
            self.complete(json.dumps({"suggestions": listed}, ensure_ascii=False))
        else:
            if "긴대기" in question:
                time.sleep(LONG_WAIT_SECONDS)
            self.complete("".join(ANSWER_PIECES))

    def research(self, messages: list[dict[str, Any]]) -> None:
        """
        처음에는 검색 도구를 부르고, 도구 결과를 받으면 첫 출처를 골라 끝낸다.

        :param messages: 지금까지의 대화.
        :return: 없음.
        """

        if messages[-1]["role"] == "tool":
            self.complete("DONE S1")
            return

        arguments = json.dumps({"query": "정산 기한"}, ensure_ascii=False)
        call = {"id": "call-1", "function": {"name": "search_documents", "arguments": arguments}}
        self.complete(None, [call])

    def complete(self, content: str | None, tool_calls: list[dict[str, Any]] | None = None) -> None:
        """
        스트리밍이 아닌 응답을 사용량과 함께 보낸다.

        :param content: 답변 문장.
        :param tool_calls: 도구 호출 목록.
        :return: 없음.
        """

        message: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls

        self.reply(
            {
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            },
            headers={"x-litellm-call-id": "fake", "x-litellm-response-cost": "0.00012"},
        )

    def stream(self, hangs: bool, greets: bool) -> None:
        """
        답을 조각으로 나눠 SSE로 보낸다.

        :param hangs: True면 첫 조각 뒤에 상대가 연결을 끊을 때까지 기다린다.
        :param greets: True면 출처 없는 대화 답변을 보낸다.
        :return: 없음.
        """

        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        pieces = ("CONVERS", "ATION: ", "안녕하세요.") if greets else ANSWER_PIECES
        for piece in pieces:
            self.send_chunk({"choices": [{"delta": {"content": piece}}]})
            if hangs:
                # 상대가 연결을 끊으면 빈 bytes를 읽는다.
                self.connection.recv(1)
                with STATE.lock:
                    STATE.disconnected += 1
                return

        usage = {"prompt_tokens": 200, "completion_tokens": 20}
        self.send_chunk({"choices": [], "usage": usage})
        self.wfile.write(b"data: [DONE]\n\n")

    def send_chunk(self, value: dict[str, Any]) -> None:
        """
        SSE 조각 하나를 바로 보낸다.

        :param value: 조각 JSON.
        :return: 없음.
        """

        self.wfile.write(f"data: {json.dumps(value, ensure_ascii=False)}\n\n".encode())
        self.wfile.flush()


class SearchHandler(JsonHandler):
    """
    검사 대상 서버가 쓰는 OpenSearch 요청만 처리한다.
    """

    def do_GET(self) -> None:
        """
        별칭이 가리키는 인덱스와 검색 pipeline의 질의 모델을 돌려준다.

        :return: 없음.
        """

        if self.path.endswith("/_alias"):
            self.reply({INDEX: {"aliases": {"folqena-chunks": {}}}})
        elif self.path.startswith("/_search/pipeline/"):
            enricher = {"neural_query_enricher": {"default_model_id": "fake-model"}}
            self.reply({PIPELINE: {"request_processors": [enricher]}})
        else:
            self.reply({}, 404)

    def do_POST(self) -> None:
        """
        질문 벡터·분석기 토큰·검색 결과를 돌려준다.

        :return: 없음.
        """

        body = self.read_json()
        if "/_predict/" in self.path:
            self.reply({"inference_results": [{"output": [{"data": [0.1, 0.2]}]}]})
        elif self.path.endswith("/_analyze"):
            self.reply({"tokens": [{"token": word} for word in body["text"].split()]})
        elif "aggs" in body:
            self.reply({"aggregations": {"terms": {"buckets": []}}})
        else:
            self.reply({"hits": {"hits": self.find(body["query"])}})

    def find(self, query: dict[str, Any]) -> list[dict[str, Any]]:
        """
        ID 조회면 그 문단을, 검색이면 프로젝트 조건에 맞는 문단을 등록 순서로 돌려준다.

        :param query: 검색 조건.
        :return: 검색 결과 목록.
        """

        if "ids" in query:
            wanted = query["ids"]["values"]
            return [chunk for chunk in STATE.chunks if chunk["_id"] in wanted]

        text = json.dumps(query)
        return [
            {**chunk, "_score": 1 - number / 100}
            for number, chunk in enumerate(STATE.chunks)
            if chunk["_source"]["project_id"] in text and not chunk["_source"].get("neighbor_only")
        ]


def main() -> None:
    """
    두 서버를 함께 실행한다.

    :return: 없음(프로세스가 끝날 때까지 돌아오지 않는다).
    """

    search = ThreadingHTTPServer(("0.0.0.0", SEARCH_PORT), SearchHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(f"{CERTS}/node.pem", f"{CERTS}/node-key.pem")
    search.socket = context.wrap_socket(search.socket, server_side=True)
    threading.Thread(target=search.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", GATEWAY_PORT), GatewayHandler).serve_forever()


if __name__ == "__main__":
    main()
