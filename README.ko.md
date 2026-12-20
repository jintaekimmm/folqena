# Folqena

**직접 운영하는 한국어·영어 문서 지식베이스.**

PDF·스캔본·이미지·Office 파일을 올리면 OCR과 레이아웃 분석으로 글자와 표를 추출하고, 키워드와 의미로 함께 검색할 수 있게 색인합니다. 질문하면 찾은 문단을 근거로 답하고, 답변의 인용을 누르면 원본 문서의 해당 쪽이 열립니다. 근거를 찾지 못하면 지어내지 않고 근거가 부족하다고 답합니다.

문서 분석과 검색은 외부 서비스 없이 직접 운영하는 서버 안에서 처리하고, 원본·추출 결과·검색 색인도 그 서버에 저장합니다. 답변 모델은 Ollama 같은 로컬 모델이나 OpenAI·Claude API 중에서 고르며, 답변 모델이 없어도 업로드·분석·검색은 그대로 쓸 수 있습니다.

[English](README.md)

![텍스트 PDF와 스캔 회의록을 인용한 채팅 답변](docs/images/chat.png)

*텍스트 PDF의 표와 OCR로 읽은 스캔 회의록을 함께 인용한 답변입니다(합성 예제 문서).*

## 기능

- **문서 분석**: PDF(텍스트·스캔·혼합), PNG/JPEG, Word, PowerPoint, Excel, 한글(HWP/HWPX), TXT, Markdown, CSV, HTML과 이 파일들을 묶은 ZIP. OCR과 레이아웃 분석으로 글자와 표를 추출하고, 형식에 있는 경우 원래 페이지·슬라이드·시트 위치를 남깁니다.
- **하이브리드 검색**: 한국어·영어 문서를 키워드와 의미로 함께 찾습니다. 파일·태그·올린 날짜로 찾을 범위를 좁힐 수 있습니다.
- **에이전트**: 지시문·모델·문서 범위를 정해 둔 도우미를 프로젝트마다 만들고 채팅에서 골라 씁니다. 문서 검색과 읽기만 할 수 있습니다.
- **인용이 있는 답변**: 실제로 찾은 문단만 인용하고, 근거를 찾지 못하면 근거가 부족하다고 답합니다. 답변 모델이 없으면 관련 문단을 보여 줍니다.
- **문서 비교**: 같은 규정의 이전·이후 파일에서 바뀐 조항·문장·표 행을 원문 위치와 함께 보여 줍니다.
- **모델 선택**: Ollama, vLLM 같은 OpenAI 호환 서버, OpenAI API, Claude API.
- **프로젝트와 역할**, 프로젝트 **API 키**, 읽기 전용 **MCP 서버**, **사용량** 화면.

![분석 결과 화면: 왼쪽은 추출한 줄을 표시한 원본 페이지, 오른쪽은 추출 본문](docs/images/analysis.png)

*분석 결과 화면에서는 추출한 줄·문단·표 셀이 원본 페이지의 어디에서 왔는지 볼 수 있습니다.*

## 요구 사항

- Docker Engine과 Compose v2가 있는 Linux 또는 macOS. 설치하는 사용자가 `sudo` 없이 `docker`를 쓸 수 있어야 합니다.
- CPU 4코어, 메모리 16GB, 디스크 60GB. GPU는 필요 없습니다.
- Linux는 `vm.max_map_count`가 262144 이상이어야 합니다(OpenSearch 요구 사항).

## 설치

릴리스 버전으로 설치합니다. `v0.7.0`은 [Releases](https://github.com/jintaekimmm/folqena/releases)의 최신 버전으로 바꿉니다. `main`에는 아직 릴리스하지 않은 변경이 있을 수 있습니다.

```sh
git clone --branch v0.7.0 https://github.com/jintaekimmm/folqena.git
cd folqena
docker/create-env LOCAL   # .env.local 만들기(비밀 값은 무작위로 채움)
docker/setup LOCAL
```

`docker/create-env`가 만든 `.env.local`에 설정이 모두 들어 있습니다. 기본값 그대로 설치해도 되고, 포트·인증서 등을 바꾸려면 setup 전에 고칩니다. 항목마다 설명이 주석으로 붙어 있습니다.

setup을 처음 실행하면 이미지를 빌드하고 OCR·레이아웃·임베딩 모델을 내려받으므로 20~45분쯤 걸립니다. 다시 실행해도 데이터는 그대로 남습니다.

다른 릴리스로 올리거나 되돌리는 방법은 [docs/operations.md](docs/operations.md)를 봅니다.

## 접속과 첫 로그인

setup이 끝나면 마지막에 접속 주소와 첫 관리자 계정이 출력됩니다.

```text
Folqena is running at https://localhost/ (setup took 24m10s, log: .runtime/setup.log)
From other computers, open https://<this server's IP or domain>/.

First administrator
  login:    admin
  password: <무작위 비밀번호>
```

1. 브라우저에서 `https://localhost/`(다른 컴퓨터에서는 `https://<서버 IP 또는 도메인>/`)에 접속합니다. 처음에는 자체 서명 인증서라 브라우저가 경고를 보여 줍니다. 경고를 없애려면 아래 [HTTPS 인증서](#https-인증서)를 봅니다.
2. 로그인 ID `admin`과 출력된 비밀번호로 로그인합니다. 비밀번호는 `.runtime/local/initial-admin-password`에도 저장되어 있습니다(소유자만 읽기).
3. 왼쪽 아래 계정 아이콘(**내 계정**)에서 비밀번호를 바꾸고, 위 파일을 지웁니다.

다른 사용자는 **시스템 관리 > 사용자**에서 계정을 만들고, 프로젝트의 **구성원** 화면에서 역할(관리자·구성원·조회자)을 정해 추가합니다.

## 답변 모델 연결

설치 직후에는 답변 모델이 없습니다. 이때도 문서 업로드·분석·검색은 모두 동작하지만, 채팅은 문장으로 정리한 답변 대신 질문과 관련된 문서 문단을 그대로 보여 줍니다. 답변을 받으려면 시스템 관리자가 모델을 한 번 등록합니다.

1. 답변 모델을 실행할 곳을 준비합니다. CPU만 있는 서버에서는 답변이 너무 느리므로 GPU가 있는 장비나 외부 제공자를 씁니다.
   - **Ollama**(예: GPU가 있는 다른 컴퓨터): 모델을 받고(`ollama pull qwen3:8b`), Folqena 서버에서 접속할 수 있도록 Ollama를 `OLLAMA_HOST=0.0.0.0`으로 실행합니다. Folqena와 같은 컴퓨터에서 돌리더라도 `localhost`가 아니라 그 컴퓨터의 IP 주소로 등록합니다.
   - **OpenAI 호환 서버**(vLLM 등), **OpenAI API**, **Claude API**는 주소·API 키·모델 이름만 있으면 됩니다.
2. 관리자로 로그인해 **시스템 관리 > 답변 모델**을 엽니다.
3. **시스템 기본** 카드의 **모델 바꾸기**를 누르고 아래 값을 입력합니다.

   | 종류 | 입력 |
   | --- | --- |
   | Ollama | 호스트(예: `192.168.0.30`), 포트 `11434`, 모델 이름(예: `qwen3:8b`) |
   | OpenAI 호환 서버 | 주소(예: `https://llm.internal:8000/v1`), API 키(선택), 모델 이름 |
   | OpenAI API | API 키, 모델 이름 |
   | Claude API | API 키, 모델 이름 |

4. **연결 확인 후 적용**을 누릅니다. 짧은 확인 호출이 성공해야 적용되고, 실패하면 원인(주소·모델 이름·API 키 등)을 보여 줍니다.
5. 프로젝트의 **채팅**에서 질문하면 이제 출처를 인용한 답변이 나옵니다.

모든 프로젝트는 시스템 기본 모델을 씁니다. 프로젝트마다 다른 모델을 쓰게 하는 방법, 같은 서버에서 Ollama를 함께 돌리는 방법, 외부 제공자를 막는 방법은 [docs/answer-models.md](docs/answer-models.md)에 있습니다.

## 사용 시작

1. **모든 프로젝트** 화면 오른쪽 위의 **새 프로젝트**로 프로젝트를 만듭니다.
2. 프로젝트의 **파일** 화면에서 문서를 업로드합니다. 분석이 끝나면 상태가 **완료**(또는 원본과 대조해 볼 곳이 있으면 **검토 필요**)로 바뀝니다.
3. **채팅**에서 문서 내용을 물어봅니다. 답변의 인용을 누르면 그 문서의 해당 쪽이 열립니다.

업로드 최대 크기, 분석 제한 시간, 로그인 잠금 같은 운영 설정은 **시스템 관리 > 시스템 설정**에서 바꿉니다. **시스템 관리 > 시스템 상태**에서는 문서 처리 worker 응답, 대기·실패한 작업, 검색 엔진 디스크 사용률을 봅니다.

## HTTPS 인증서

기본으로 setup이 자체 서명 인증서(`.runtime/local/tls.crt`)를 만듭니다. 브라우저가 경고를 보여 주므로, 이 인증서를 컴퓨터의 신뢰 목록에 넣거나 가지고 있는 인증서를 씁니다.

다른 주소로 접속한다면 그 주소를 인증서에 넣습니다. 다시 실행할 때마다 지정할 필요는 없습니다.

```sh
FOLQENA_HOSTS=192.168.0.20,kb.example.com docker/setup LOCAL
```

setup이 만든 인증서는 1년 동안 유효합니다. `docker/renew-certificates LOCAL`을 cron에 등록하면 자동으로 갱신됩니다([인증서 갱신](docs/operations.md#인증서-갱신)).

가지고 있는 인증서를 쓰려면:

1. 인증서(중간 인증서까지 포함한 PEM)와 개인 키를 서버에 둡니다. 개인 키는 프록시 컨테이너 사용자(UID 101)가 읽을 수 있어야 합니다.

   ```sh
   sudo chown 101 /etc/folqena/tls/privkey.pem && sudo chmod 400 /etc/folqena/tls/privkey.pem
   ```

2. `.env.local`의 `TLS_CERT_FILE`·`TLS_KEY_FILE`을 그 파일 경로로 바꾸고 `docker/setup LOCAL`을 실행합니다. setup은 이 파일을 만들거나 바꾸지 않습니다.
3. 인증서를 갱신하면 `docker/compose LOCAL up -d --force-recreate proxy`로 프록시를 다시 만듭니다.

## MCP

프로젝트 설정 화면에서 API 키를 만든 뒤 MCP 클라이언트에 서버를 추가합니다. Claude Code라면 다음과 같습니다.

```sh
claude mcp add --transport http folqena https://folqena.internal/mcp --header "Authorization: Bearer fq_..."
```

자세한 내용은 [docs/mcp.md](docs/mcp.md)에 있습니다.

## 문서

| 주제 | 문서 |
| --- | --- |
| 설치·백업·업그레이드·문제 해결 | [docs/operations.md](docs/operations.md) |
| 답변 모델 | [docs/answer-models.md](docs/answer-models.md) |
| CPU·GPU 성능 | [docs/performance.md](docs/performance.md) |
| 문서 형식과 처리, OCR | [docs/documents.md](docs/documents.md) |
| 검색·답변·채팅·연관 키워드 | [docs/search.md](docs/search.md) |
| 계정·역할·API 키 | [docs/auth.md](docs/auth.md) |
| MCP 서버 | [docs/mcp.md](docs/mcp.md) |
| 웹 화면 | [docs/web.md](docs/web.md) |
| 사용량 기록 | [docs/usage.md](docs/usage.md) |
| 개발과 검사 | [docs/development.md](docs/development.md) |

## 제약 사항

- OCR과 표 인식은 틀릴 수 있습니다. 중요한 수치는 원본 페이지와 대조하세요.
- 암호가 걸린 파일, 매크로가 있는 Office 파일, 배포용 HWP 파일은 지원하지 않습니다.

## 보안

취약점은 [SECURITY.md](SECURITY.md)의 방법으로 비공개 제보해 주세요.

## 라이선스

Folqena는 [Apache License 2.0](LICENSE)으로 배포합니다. 제3자 소프트웨어·모델·폰트는 각자의 라이선스를 따릅니다. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)를 참고하세요.
