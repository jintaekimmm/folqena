# 개발과 검사

모든 검사는 Docker 안에서 실행한다. 호스트에 Python·Go·Node를 설치할 필요가 없다.

## 저장소 구성

```text
src/worker/     비동기 worker: 파싱, OCR, 청킹, 색인, 정리
src/provision/  검색 인덱스·임베딩 모델 준비 명령
src/domain/     worker와 준비 명령이 함께 쓰는 설정·DB 모델·검색 인덱스 정의
server/         Go HTTP 서버: 웹 화면, `/api/`, MCP(`/mcp`), DB migration, 관리 명령
frontend/       React + TypeScript + Tailwind CSS 웹 화면
docker/         Dockerfile, Compose 파일, 설치·백업·검사 스크립트
tests/          단위·통합·종단 검사와 합성 fixture
```

HTTP 서버는 Go, 문서 분석·색인 worker는 Python이다. 둘은 서로 호출하지 않고 PostgreSQL의 작업 표로 일을 주고받는다.

DB 구조는 `server/db/migrations`에 새 번호의 SQL 파일을 더해서만 바꾼다(goose). 이미 배포한 파일은 고치지 않는다. 새 파일을 더하면 `src/domain/common/database.py`의 `SCHEMA_VERSION`도 같은 번호로 올린다. 적용은 `migrate` 서비스가 하며 `docker/setup`이 실행한다.

## 기본 검사

```sh
docker build -f docker/Dockerfile --target checks -t folqena-tools:0.1.0 .
docker/tools ruff check src tests
docker/tools ruff format --check src tests
docker/tools mypy src tests/unit tests/integration tests/e2e
docker/tools pytest tests/unit
```

Go 서버는 다음과 같이 검사한다.

```sh
docker build -f docker/Dockerfile.server --target checks .
docker/go-tools test ./...
docker/go-tools run golang.org/x/vuln/cmd/govulncheck@latest ./...
```

Go 서버의 SQL은 `server/db/queries`에 있다. SQL이나 migration을 바꾸면 `docker/generate-queries`로 생성 코드를 갱신한다. `docker/generate-queries --check`는 파일을 바꾸지 않고 최신인지 확인한다.

GitHub Actions도 같은 검사를 하고 배포 이미지가 빌드되는지 확인한다.

## 격리 환경 검사

아래 명령은 설치된 서비스와 다른 DB·버킷·인덱스로 실행하므로 기존 데이터에 영향을 주지 않는다. 합성 문서만 쓴다. `.env.local`이 있어야 한다(`docker/create-env LOCAL`).

| 명령 | 확인하는 것 |
| --- | --- |
| `docker/test-integration` | DB migration 재실행과 v0.4 DB 업그레이드, PostgreSQL·OpenSearch·Garage·API 서버·worker·HTTPS 프록시 연결과 재시작 뒤 데이터 유지 |
| `docker/test-documents` | 작업 큐, 업로드와 문서 처리, 계정·프로젝트·대화·API 키·사용량. HTTP 검사는 배포와 같은 프록시로 한다 |
| `docker/test-mcp` | 실제 OpenSearch(키워드 검색)와 HTTP로 MCP 서버의 인증·프로젝트 격리·도구·오류 응답과 HTTP 검색·사용량 API |
| `docker/test-chat` | 채팅(스트림·멈춤·연결 끊김), 답변, 키워드, 동의어, 답변 모델 등록을 배포와 같은 프록시로 검사한다. 모델 Gateway와 검색 엔진은 가짜 서버라 답변·검색 품질은 확인하지 않는다 |
| `docker/test-documents-ocr` | 실제 OCR 모델로 PDF 처리 |
| `docker/test-ocr` | 네트워크 없이 OCR 인식 |
| `docker/test-structure` | 구조 분석(레이아웃·표) 의존성이 있는 이미지에서 네트워크 없이 단위 검사 전체(기본 검사에서 건너뛰는 OpenCV 검사 포함) |
| `docker/test-browser` | 실제 Chromium으로 웹 화면 종단 검사 |
| `docker/test-gateway` | 호스트의 Ollama와 격리된 Gateway로 응답·스트리밍·사용량 기록 |

## 웹 화면

```sh
docker run --rm -v "$PWD/frontend":/app -w /app node:22.23.5-bookworm-slim npm ci
docker run --rm -v "$PWD/frontend":/app -w /app node:22.23.5-bookworm-slim npm run build
```

배포 이미지를 빌드할 때 화면도 함께 빌드된다.

## 이미지 보안 갱신

`docker/scan-images`는 로컬에 있는 Folqena 이미지와 고정한 외부 이미지를 Trivy로 검사하고, 수정 버전이 나온 HIGH·CRITICAL 개수를 이미지별로 출력한다.

Python 기반 이미지(worker와 준비 명령, Garage)는 빌드할 때 Debian 보안 수정을 `apt-get upgrade`로 적용한다. 이 계층은 빌드 캐시에 남으므로, 새 보안 수정을 받으려면 `docker/Dockerfile`과 `docker/garage/Dockerfile`의 `DEBIAN_SECURITY_UPDATES` 값(날짜)을 함께 바꾼다. 값이 바뀌면 `docker/setup`이 이미지를 다시 빌드한다.

## 코드 규칙

- Go 서버: gin, pgx + sqlc, goose. 함수 위에 한글 주석을 쓴다.
- Python(worker·준비 명령): Python 3.13, uv, Pydantic v2, SQLAlchemy 2.
- 외부 입력은 길이·범위·형식을 검증하고 정의 밖 필드는 거부한다.
- Python 모듈·함수 설명은 한글 docstring(`:param`·`:return:`·`:raises`)으로 쓴다.
- 로그와 오류 응답에는 문서 본문·질문·비밀 값을 넣지 않고 고정 오류 코드를 쓴다.
