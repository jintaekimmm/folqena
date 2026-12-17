# MCP 서버

Model Context Protocol(MCP)을 지원하는 AI 도구(Claude Desktop, Claude Code, Cursor 등)가 프로젝트 문서를 검색하고 읽을 수 있게 한다. 도구는 모두 읽기 전용이다.

## 연결

1. 프로젝트 관리자가 프로젝트 설정 화면의 **API 키**에서 키를 만든다. `viewer` 권한이면 충분하다.
2. MCP 클라이언트에 서버 주소 `https://<서버>/mcp`와 `Authorization: Bearer fq_…` 헤더를 등록한다. Claude Code는 다음과 같다.

   ```sh
   claude mcp add --transport http folqena https://folqena.internal/mcp --header "Authorization: Bearer fq_..."
   ```

키로는 그 키를 만든 프로젝트만 볼 수 있다. 키를 폐기하면 바로 접속할 수 없다.

## 도구

| 도구 | 입력 | 결과 |
| --- | --- | --- |
| `search_documents` | `query`, `size`(1~20, 기본 8), `mode`(`hybrid` 기본·`keyword`·`vector`) | 파일 이름, 쪽, 제목 경로, 문단, 문서 ID |
| `list_documents` | `filename`(이 글자가 든 파일만), `limit`, `offset` | 최근 올린 순 문서 목록과 처리 상태 |
| `read_document` | `document_id`, `start`, `max_blocks`, `page`(이 쪽만) | 문서의 문단·표를 순서대로, 다음에 읽을 위치 `next_start` |

서버는 Streamable HTTP의 JSON 응답 방식(`POST /mcp`)으로 동작한다.

## 실행 구성

`/mcp` 요청은 HTTPS 프록시가 별도 컨테이너(`mcp` 서비스, Go)로 보낸다. 같은 컨테이너가 로그인·계정·프로젝트·시스템 설정 API도 처리하고, 나머지 요청은 `api` 서비스가 처리한다. 로그는 `docker/compose LOCAL logs mcp`로 본다.

문제가 생기면 `api` 서비스가 `/mcp`를 처리하게 되돌릴 수 있다. `.env.local`에 `MCP_UPSTREAM=<API_HOST 값>:8000`을 넣고(기본 설치는 `folqena-local-api:8000`) `docker/compose LOCAL up -d proxy`를 실행한다. 이 줄을 지우고 같은 명령을 실행하면 다시 `mcp` 서비스를 쓴다. 로그인·계정·프로젝트·문서·검색·사용량·시스템 관리 API는 같은 방법으로 `WEB_API_UPSTREAM`을 쓴다. 로그인 상태는 어느 쪽으로 바꿔도 유지된다.
