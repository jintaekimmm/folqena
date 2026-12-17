# 운영

설치, 상태 점검, 로그, 백업·복원, 업그레이드, 문제 해결을 다룬다. 모든 명령은 저장소 루트에서 실행한다.

## 설치

```sh
docker/create-env LOCAL
docker/setup LOCAL
```

`docker/create-env`는 `.env.local.example`을 `.env.local`로 복사하면서 비밀 값을 무작위로 채운다. 이미 `.env.local`이 있으면 아무것도 바꾸지 않는다. 각 설정의 뜻은 `.env.local`의 주석에 있다. setup은 `.env.local`이 없으면 멈춘다.

setup은 이미지 빌드, 모델 다운로드, DB·파일 저장소·검색 인덱스 준비, 서비스 시작을 차례로 한다. 전체 출력은 `.runtime/setup.log`에 남는다. 실패하면 원인을 고친 뒤 같은 명령을 다시 실행한다. 다시 실행해도 기존 데이터·비밀 값·모델은 그대로 남는다.

설치할 때 정할 수 있는 값은 다음과 같다.

| 변수 | 내용 |
| --- | --- |
| `FOLQENA_HOSTS` | 자체 서명 인증서에 넣을 서버 IP·도메인(쉼표로 구분). 한 번 넣으면 다음 실행에도 유지된다. 가지고 있는 인증서를 쓰면 필요 없다 |
| `FOLQENA_ALLOW_EXTERNAL_MODELS` | `false`면 외부 모델 제공자(OpenAI API·Claude API)를 등록할 수 없다. 지정하지 않으면 기존 값을 유지한다(새 설치는 허용) |
| `FOLQENA_ADMIN_PASSWORD_FILE` | 첫 관리자 비밀번호를 정해 둔 파일(0600, 첫 줄). 지정하지 않으면 무작위로 만든다 |

- HTTPS 포트는 443이다. 다른 서비스가 쓰고 있으면 `.env.local`의 `HTTPS_PORT`를 바꾼다.
- 접속 주소는 기본으로 모두 허용한다(`ALLOWED_HOSTS=["*"]`). 쓸 도메인이 정해졌다면 `.env.local`에 그 주소만 적는다.
- 인증서는 README의 [HTTPS 인증서](../README.ko.md#https-인증서)를 본다. 자체 서명 인증서는 주소가 바뀌었거나 만료가 가까우면 setup이 새로 만든다.
- 설치 뒤 이미지와 모델이 약 32GB를 쓴다. 여유 공간이 모자라면 아무것도 바꾸지 않고 처음에 멈춘다.

### 다른 환경

`docker/setup`은 `LOCAL` 환경(`.env.local`)만 준비한다. `PRODUCTION` 환경(`.env`)은 `docker/create-env PRODUCTION`으로 `.env`를 만들고 인증서 경로(웹 HTTPS·OpenSearch 내부 통신)를 채운 뒤, `docker/setup`과 같은 순서로 `docker/compose PRODUCTION …`을 실행한다.

### 첫 관리자

설치 끝에 첫 관리자 `admin`의 비밀번호를 한 번 출력한다. 같은 비밀번호가 `.runtime/local/initial-admin-password`에도 있으니, 로그인해 **계정** 화면에서 비밀번호를 바꾼 뒤 이 파일을 지운다.

비밀번호를 잊었다면 다른 관리자를 만든다(터미널에서 비밀번호를 묻는다).

```sh
docker/compose LOCAL --profile tools run --rm manage create-admin --login admin2 --display-name Admin
```

## 상태 점검

```sh
docker/doctor LOCAL
```

서비스 상태, 인증서 만료일, 디스크 사용률, 검색 모델 배포, DB 버전, 문서 작업 상태, HTTPS 응답을 OK·WARN·FAIL로 보여 준다. 아무것도 바꾸지 않으며, FAIL이 있으면 종료 코드 1이다.

## 인증서 갱신

setup이 만드는 인증서는 두 종류이고 유효 기간은 모두 1년이다.

| 인증서 | 쓰는 곳 | 새로 만드는 시점 |
| --- | --- | --- |
| OpenSearch 인증서(`.runtime/local/opensearch`) | API·MCP·worker와 OpenSearch 사이의 내부 통신 | 만료 30일 전부터 |
| 자체 서명 HTTPS 인증서(`.runtime/local/tls.crt`) | 브라우저 접속 | 만료 7일 전부터 |

OpenSearch 인증서가 만료되면 API·MCP·worker가 OpenSearch에 연결하지 못해 검색과 색인이 멈춘다. `docker/doctor LOCAL`이 만료 30일 전부터 경고한다.

```sh
docker/renew-certificates LOCAL
```

만료가 가까운 인증서만 새로 만들고, 그 인증서를 쓰는 서비스 중 실행 중인 것만 다시 시작한다. 아직 많이 남았으면 아무것도 하지 않으므로 cron에 매일 실행하도록 등록해 두면 자동으로 갱신된다. Docker를 쓸 수 있는 사용자의 `crontab -e`에 넣는다.

```cron
0 4 * * * /opt/folqena/docker/renew-certificates LOCAL >> /opt/folqena/.runtime/renew-certificates.log 2>&1
```

- `/opt/folqena`는 저장소 경로로 바꾼다. cron이 `docker` 명령을 찾지 못하면 crontab 첫 줄에 `PATH`를 적는다.
- 갱신하는 날에는 검색과 채팅이 몇 분 끊기고, 그때 분석 중이던 문서는 중단될 수 있다.
- `docker/setup LOCAL`도 같은 기준으로 갱신한다.
- 바로 전 OpenSearch 인증서는 `.runtime/local/opensearch-previous`에 남는다.
- OpenSearch 인증서의 키가 유출됐다면 `docker/renew-certificates LOCAL --force`로 만료일과 관계없이 바로 바꾼다.
- 자체 서명 HTTPS 인증서가 바뀌면 컴퓨터의 신뢰 목록에도 새 인증서를 넣어야 한다.
- 직접 준비한 인증서는 바꾸지 않는다.

## 문서 처리 병렬 실행

worker 하나는 문서를 하나씩 처리한다. 문서가 많이 쌓이면 `.env.local`에 worker 수를 넣고 setup을 다시 실행한다.

```sh
echo 'WORKER_REPLICAS=2' >> .env.local
docker/setup LOCAL
```

- worker를 늘리면 쌓인 문서 전체를 처리하는 시간이 줄지만 worker 수에 비례하지는 않는다. 동시에 분석하는 문서는 하나만 분석할 때보다 각각 조금 느려진다. 문서 하나의 처리 시간은 줄지 않는다.
- worker마다 `WORKER_MEM_LIMIT`(기본 6GB)과 `WORKER_CPUS`(OCR을 켠 설치의 기본 2)를 따로 받는다. 한 문서가 메모리 한도를 넘으면 그 worker의 문서만 `PARSE_MEMORY_LIMIT`으로 실패한다.
- 문서 분석은 worker 하나에 CPU 2개를 쓰도록 맞춰져 있다. `WORKER_CPUS`를 2보다 낮추면 문서 하나의 처리 시간이 늘어난다.
- worker는 처리할 문서가 없으면 다음 문서용 분석 프로세스를 하나 미리 띄워 둔다. 구조 분석 설치는 레이아웃·표·OCR 모델까지 미리 불러 둔다. 그래서 쉬던 worker에 올라온 문서는 문서마다 몇 초 빨리 끝난다. 미리 띄운 프로세스는 쉬는 동안 worker 메모리 한도 안에서 약 0.9GB(구조 분석 설치 기준)를 쓴다. 문서를 처리할 때 어차피 불러오는 모델이라 처리 중 최대 메모리는 늘지 않는다. 문서를 처리하는 동안에는 띄우지 않는다.
- 큰 스캔 PDF를 분석하는 worker는 수 GB를 쓴다. worker 수는 (서버 메모리 − OpenSearch 6GB − 나머지 서비스 약 3GB) ÷ `WORKER_MEM_LIMIT`을 넘지 않게 정한다. 16GB 서버는 1로 둔다.
- worker마다 검색 색인 작업도 함께 처리하므로 OpenSearch의 CPU 사용도 늘어난다.
- 늘린 worker는 `docker/doctor LOCAL`에 `service worker #1`, `#2`처럼 따로 나오고, 웹의 **시스템 관리 > 시스템 상태**에도 응답 중인 worker로 나온다.
- 줄이려면 값을 낮추고 setup을 다시 실행한다. 분석 중이던 문서는 lease가 끝난 뒤 다른 worker가 다시 가져가거나, 자동 재시도가 꺼져 있으면 `WORKER_INTERRUPTED`로 실패한다.

## 동시 검색

검색·MCP 검색·답변은 처음 보는 질문마다 OpenSearch가 CPU로 질문 임베딩을 만든다. 여러 사람이 동시에 검색하면 OpenSearch CPU(`OPENSEARCH_CPUS`, 기본 4)가 먼저 가득 차고, 그 뒤로는 동시 사용자가 늘어난 만큼 응답이 느려진다.

- 문서를 처리하는 동안에는 색인용 임베딩도 같은 CPU를 쓰므로 검색이 평소보다 느리다.
- 동시 검색이 많으면 서버에 남는 코어만큼 `OPENSEARCH_CPUS`를 올리고 setup을 다시 실행한다.
- 같은 질문이 반복되면 API가 보관한 질문 임베딩을 다시 써서 CPU를 쓰지 않는다(`SEARCH_QUERY_CACHE_SIZE`).

## 로그

```sh
docker/compose LOCAL logs -f --tail 100 api mcp worker
```

API와 worker는 JSON 한 줄씩 로그를 남긴다. 문서 본문·질문은 남기지 않으므로 문서 ID와 요청 ID(`X-Request-ID`)로 찾는다.

오류 로그에는 원인을 찾을 수 있도록 다음이 함께 남는다.

- `exception_type`·`exception_location`·`traceback`: 예외 종류와 발생 위치(`모듈:함수:줄` 호출 경로). 다른 예외를 감싼 경우 `cause_type`과 원인 위치.
- 문서 분석이 실패하면 `PARSER_FAILED`(파서가 알린 예외) 또는 `PARSER_EXITED`(종료 코드·신호, 걸린 시간, CPU 시간, 메모리 초과로 종료된 수 `oom_kills`, 비정상 종료 위치).

예외 메시지는 입력값이 섞일 수 있어 기본으로 남기지 않는다. 원인을 찾을 때만 `.env.local`에 `LOG_EXCEPTION_MESSAGES=true`를 넣고 `docker/setup LOCAL`을 다시 실행한 뒤, 끝나면 되돌린다.

## 백업

```sh
BACKUP_DIR=/mnt/backup docker/backup LOCAL
```

`BACKUP_DIR`(기본 `./backups`) 아래 `local-<UTC 시각>/`에 DB 덤프, 파일 저장소, 검색 인덱스, env 파일, 인증서와 파일별 SHA-256을 담는다.

- 백업하는 몇 분 동안 서비스를 멈추고, 끝나면 다시 시작한다.
- 백업에는 비밀 값이 들어 있다. 파일 저장소(Garage)는 복제 없는 단일 노드라 백업이 유일한 복구 수단이다.
- 오래된 백업은 자동으로 지우지 않는다.

## 복원

```sh
docker/restore LOCAL /mnt/backup/local-20261126T120000Z --confirm-overwrite
```

현재 DB·파일 저장소·검색 데이터를 백업 시점으로 바꾼다. 백업 파일의 SHA-256이 맞지 않으면 아무것도 바꾸지 않는다. 백업이 이전 버전이면 현재 코드에 맞게 DB를 올린다. env 파일과 인증서는 덮어쓰지 않는다.

### 다른 서버로 옮기기

DB 비밀번호는 처음 설치할 때 정해지므로, 새 서버에는 설치 전에 원래 서버의 비밀 값을 둔다.

```sh
cp <백업>/env .env.local && chmod 600 .env.local
mkdir -p .runtime && tar -xzf <백업>/runtime-local.tar.gz -C .runtime
FOLQENA_HOSTS=<새 서버 주소> docker/setup LOCAL
docker/restore LOCAL <백업> --confirm-overwrite
```

계정·프로젝트·API 키가 그대로 옮겨진다. 인증서는 새 주소로 다시 만들어진다.

## 업그레이드

릴리스 태그 단위로 올린다. 지금 설치된 버전은 `git describe --tags`로 확인하고, 올릴 버전은 GitHub Releases에서 고른다.

```sh
docker/backup LOCAL
git fetch --tags
git checkout v0.4.0
docker/setup LOCAL
```

- 백업은 소스를 바꾸기 전에 지금 버전으로 만든다. 되돌릴 때 이 백업이 필요할 수 있다.
- `git clone --branch <태그>`로 설치한 저장소는 브랜치가 아니라 태그를 가리키므로 `git pull`이 동작하지 않는다. 위처럼 `git checkout <태그>`로 바꾼다.
- setup이 바뀐 이미지를 다시 빌드하고, DB를 새 버전에 맞게 올린 뒤 서비스를 다시 만든다. 데이터·비밀 값·모델은 그대로 남는다.

## 이전 버전으로 되돌리기

```sh
git checkout v0.3.0
docker/setup LOCAL
```

DB 구조가 같은 버전 사이에서는 이것으로 끝난다. 데이터는 그대로 남는다.

DB 구조를 바꾼 버전에서 되돌리면 setup이 `Database migrations` 단계에서 멈추고 `.runtime/setup.log`에 `DATABASE_NEWER_THAN_CODE`가 남는다(이 안내가 없는 v0.1.1까지의 버전은 `MIGRATION_FAILED ... CommandError`). 이때 DB는 바뀌지 않지만 API는 이전 버전 코드로 새 DB에 연결된 채 다시 시작돼 있을 수 있다. 이 상태로 쓰지 말고 바로 업그레이드 전에 만든 백업을 복원한 뒤 setup을 다시 실행한다.

```sh
docker/restore LOCAL backups/local-<업그레이드 전 시각> --confirm-overwrite
docker/setup LOCAL
```

- 이전 버전 setup → 복원 → setup 순서를 지킨다. 복원은 그 시점에 빌드된 이미지로 DB를 맞추므로, 새 버전 이미지가 남아 있을 때 복원하면 DB가 다시 새 버전으로 올라간다.
- 업그레이드 뒤에 올린 문서, 대화, 바꾼 설정은 복원하면 사라진다.

## 문제 해결

| 증상 | 조치 |
| --- | --- |
| 400 `Invalid host header` | `.env.local`의 `ALLOWED_HOSTS`에 접속한 주소를 넣거나 `["*"]`로 두고 `docker/setup LOCAL`을 다시 실행한다 |
| OpenSearch가 시작하지 않음(Linux) | `sudo sysctl -w vm.max_map_count=262144`를 실행하고 `/etc/sysctl.conf`에도 넣는다 |
| 검색이 `SEARCH_UNAVAILABLE` | 재시작·복원 직후면 1~2분 기다린다. 계속되면 `docker/doctor LOCAL`을 본다 |
| 디스크 부족, 검색 모델 등록 실패 | OpenSearch는 디스크 90%를 넘으면 쓰기를 막는다. 디스크를 비운다 |
| 문서가 `failed` | `docker/compose LOCAL logs worker`에서 문서 ID로 `PARSER_FAILED`·`PARSER_EXITED` 줄을 찾는다. `PARSE_TIMEOUT`은 분석 제한 시간 초과(웹의 시스템 설정, 기본 5분 + PDF 쪽당 30초, 로그의 `PARSE_TIMEOUT_EXTENDED` 줄에 PDF 쪽수와 늘린 제한 시간이 있다), `WORKER_INTERRUPTED`는 분석 도중 worker가 멈춘 것(자동 재시도를 켜면 다시 처리), `PDF_PAGE_LIMIT`·`PPTX_SLIDE_LIMIT`은 시스템 설정의 분석 범위 초과, `PARSE_MEMORY_LIMIT`은 `WORKER_MEM_LIMIT`, `PARSE_KILLED`·`PARSE_CRASHED`는 강제·비정상 종료다. 원인을 고친 뒤 파일 화면에서 다시 처리한다 |
| 컨테이너가 반복 재시작 | `docker/doctor LOCAL`의 재시작 횟수를 본다. 메모리 부족이면 `.env.local`의 `*_MEM_LIMIT`을 올린다 |
| 답변이 시간 초과 | 답변 모델을 GPU 장비나 외부 제공자로 옮긴다([답변 모델](answer-models.md)) |
