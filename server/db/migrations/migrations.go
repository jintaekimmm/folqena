// Package migrations는 goose 형식의 DB 구조 변경 SQL을 실행 파일에 넣는다.
//
// 파일 이름 앞의 번호가 schema 버전이다. 적용한 파일은 고치지 않고 새 번호를 더한다.
// 되돌리기(Down)는 두지 않는다. 이전 버전으로 돌아갈 때는 업그레이드 전 백업을 복원한다.
package migrations

import "embed"

// Files는 이 폴더의 모든 SQL 파일이다.
//
//go:embed *.sql
var Files embed.FS
