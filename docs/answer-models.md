# 답변 모델

Folqena는 함께 설치되는 LiteLLM Gateway를 거쳐 답변 모델을 부른다. 설치 직후에는 답변 모델이 없다. 이때도 검색과 문서 관리는 동작하고, 채팅은 생성 답변 대신 질문과 관련된 문단을 보여 준다. 채팅 화면 위쪽에는 이 상태를 알리는 안내가 뜬다. 시스템 관리자에게는 **답변 모델** 화면으로 가는 링크가 함께 보인다. 안내는 닫으면 그 탭에서만, **다시 보지 않기**를 누르면 그 브라우저에서 그 사용자에게 다시 보이지 않는다.

## 모델 등록

시스템 관리자가 **답변 모델** 화면에서 시스템 기본 모델을 등록한다.

| 종류 | 입력 |
| --- | --- |
| Ollama | 호스트, 포트, 모델 이름 |
| OpenAI 호환 서버(vLLM 등) | 주소(`https://<장비>/v1`), API 키(선택), 모델 이름 |
| OpenAI API | API 키, 모델 이름 |
| Claude API | API 키, 모델 이름 |

저장하기 전에 짧은 시험 호출을 하고, 실패하면 등록하지 않고 원인을 보여 준다.

프로젝트마다 다른 모델을 쓰게 하려면 같은 화면의 **프로젝트에서 쓸 모델**에 모델을 추가한다. 추가한 모델은 각 프로젝트의 **설정 > 답변 설정 > 답변 모델**에 선택지로 나타나고, 프로젝트 관리자가 그중 하나와 답변 방식([검색과 답변](search.md#답변-방식))을 고른다. 고르지 않은 프로젝트는 시스템 기본 모델을 쓴다.

이미지를 읽는 모델이면 답변할 때 [원본 페이지 이미지](search.md#원본-페이지-이미지)도 함께 보낼 수 있다.

OpenAI API·Claude API 같은 외부 제공자를 등록하지 못하게 하려면 `FOLQENA_ALLOW_EXTERNAL_MODELS=false docker/setup LOCAL`로 설치(또는 다시 실행)한다.

## 모델 실행 위치

CPU만 있는 서버에서는 8B 모델로도 답변 하나에 1분 가까이 걸리고, 느린 CPU에서는 제한 시간(180초)을 넘긴다([CPU·GPU 성능](performance.md)). GPU 장비에서 Ollama나 vLLM 같은 OpenAI 호환 서버를 실행해 그 주소로 등록하거나, 외부 제공자를 쓴다.

Folqena 서버에 GPU가 있으면 선택 서비스 `model-server`(Ollama)를 함께 실행할 수 있다. 서버에 NVIDIA 드라이버와 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)이 있어야 한다. 먼저 컨테이너에서 GPU가 보이는지 확인한다.

```sh
docker run --rm --gpus all ubuntu:24.04 nvidia-smi
```

GPU 이름이 나오면 모델 서버를 실행한다.

```sh
GPU_ENABLED=true docker/compose LOCAL --profile models up -d --wait model-server
docker/compose LOCAL exec model-server ollama pull qwen3:8b
```

답변 모델 화면에서 종류 Ollama, 호스트는 `.env.local`의 `MODEL_HOST` 값(기본 `folqena-local-model`), 포트 11434로 등록한다. 컨테이너의 일반 메모리 상한은 기본 6GB다. GPU 메모리에 다 들어가는 모델은 기본값으로 충분하다. GPU 없이 qwen3:8b를 실행하면 `.env.local`에 `MODEL_MEM_LIMIT=9g`가 필요하다.

`model-server`는 이전 질문을 일반 메모리에 쌓아 두는 Ollama의 캐시(최대 8GB)를 끈다. Ollama를 따로 실행하고 메모리가 부족하면 Ollama에 환경 변수 `LLAMA_ARG_CACHE_RAM=0`을 준다.

## 호출 제한

답변 모델에는 동시 1개, 분당 30개 요청까지만 보낸다. API는 모델 호출을 한 번에 하나씩 보내고, 앞 호출이 끝나기를 최대 30초 기다린다. 그 안에 차례가 오지 않거나 분당 요청 수를 넘으면 답변이 `ANSWER_RATE_LIMITED`로 실패한다. 호출 수·토큰·지연은 [사용량](usage.md)에 기록된다.

채팅에서 답변을 멈추면 API가 모델 호출을 끊는다. Gateway는 모델이 첫 글자를 내기 전에 끊긴 호출을 모델이 답을 끝낼 때까지 잡고 있으므로, API는 첫 글자(일반 호출이면 응답)가 올 때까지 기다렸다가 끊는다. 화면은 멈춘 뒤 `POST /api/projects/{project_id}/conversations/{conversation_id}/messages/stop`을 불러 이 정리가 끝날 때까지 새 질문을 막는다. 이 API는 대화의 진행 중인 답변을 취소하고 정리를 최대 10초 기다린 뒤 `{"running": false}`(끝남) 또는 `{"running": true}`(아직 정리 중, 다시 부른다)를 돌려준다. 진행 중인 답변은 API 프로세스 메모리에만 기록하므로 API는 프로세스 하나로 실행한다. 멈춘 답변은 사용량에 실패(`REQUEST_CANCELLED`)로 남는다.
