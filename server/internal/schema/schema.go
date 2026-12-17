// Package schema는 DB 구조를 최신 버전으로 올린다. 서버를 시작할 때가 아니라 migrate 명령에서만 실행한다.
package schema

import (
	"context"
	"database/sql"
	"errors"
	"fmt"

	"github.com/jackc/pgx/v5/stdlib"
	"github.com/pressly/goose/v3"
	goosedb "github.com/pressly/goose/v3/database"

	"folqena/server/db/migrations"
	"folqena/server/internal/config"
	"folqena/server/internal/database"
)

const (
	// lockID는 동시에 실행한 migration을 차례로 처리하는 advisory lock 번호다. v0.4까지의 migration 명령과 같다.
	lockID       = 724019183
	lockTimeout  = "30s"
	versionTable = "goose_db_version"
	// lastAlembicRevision은 마지막 Alembic revision이다. v0.4까지의 릴리스에는 없는 revision이다.
	lastAlembicRevision = "0004_result_view_version"
)

// alembicVersions는 v0.4까지 쓰던 Alembic revision과 같은 구조인 goose 버전이다.
var alembicVersions = map[string]int64{
	"0001_initial":                 1,
	"0002_parse_timeout_per_page":  2,
	"0003_document_parse_progress": 3,
	lastAlembicRevision:            4,
}

// ErrNewerDatabase는 DB 구조가 이 실행 파일이 아는 것보다 새 버전인 경우다. 아무것도 바꾸지 않는다.
var ErrNewerDatabase = errors.New("the database was created by a newer version; nothing was changed")

// Migrate는 아직 적용하지 않은 변경을 번호 순서로 적용하고 적용한 뒤의 버전을 돌려준다.
//
// 파일 하나가 transaction 하나다. 중간에 실패하면 그 파일은 되돌리고, 다시 실행하면 그 파일부터 이어 간다.
func Migrate(ctx context.Context, settings config.Database) (int64, error) {
	connectionConfig, err := database.ConnectionConfig(settings)
	if err != nil {
		return 0, err
	}
	db := stdlib.OpenDB(*connectionConfig)
	defer db.Close()

	// 잠금은 연결에 묶이므로 끝날 때까지 이 연결을 쥐고, migration은 다른 연결로 실행한다.
	locked, err := db.Conn(ctx)
	if err != nil {
		return 0, fmt.Errorf("connect: %w", err)
	}
	defer locked.Close()
	if err := lock(ctx, locked); err != nil {
		return 0, err
	}

	provider, err := goose.NewProvider(goose.DialectPostgres, db, migrations.Files)
	if err != nil {
		return 0, fmt.Errorf("read migrations: %w", err)
	}
	if err := adoptAlembic(ctx, db); err != nil {
		return 0, err
	}

	current, latest, err := provider.GetVersions(ctx)
	if err != nil {
		return 0, fmt.Errorf("read schema version: %w", err)
	}
	if current > latest {
		return current, ErrNewerDatabase
	}
	if _, err := provider.Up(ctx); err != nil {
		return current, fmt.Errorf("apply migrations: %w", err)
	}
	if err := blockOlderReleases(ctx, db); err != nil {
		return latest, err
	}

	return latest, nil
}

// lock은 다른 migration이 끝나기를 최대 30초 기다린다. 연결을 닫으면 풀린다.
func lock(ctx context.Context, connection *sql.Conn) error {
	if _, err := connection.ExecContext(ctx, "SET lock_timeout = '"+lockTimeout+"'"); err != nil {
		return fmt.Errorf("set lock timeout: %w", err)
	}
	if _, err := connection.ExecContext(ctx, "SELECT pg_advisory_lock($1)", lockID); err != nil {
		return fmt.Errorf("wait for another migration: %w", err)
	}

	return nil
}

// adoptAlembic은 Alembic으로 만든 DB를 처음 열 때 이미 적용한 구조만큼 goose 버전을 기록한다.
//
// goose 기록이 이미 있거나 빈 DB면 아무것도 하지 않는다.
func adoptAlembic(ctx context.Context, db *sql.DB) error {
	var hasGoose, hasAlembic bool
	err := db.QueryRowContext(ctx, "SELECT to_regclass($1) IS NOT NULL, to_regclass('alembic_version') IS NOT NULL",
		versionTable).Scan(&hasGoose, &hasAlembic)
	if err != nil {
		return fmt.Errorf("read schema state: %w", err)
	}
	if hasGoose || !hasAlembic {
		return nil
	}

	var revision string
	if err := db.QueryRowContext(ctx, "SELECT version_num FROM alembic_version").Scan(&revision); err != nil {
		return fmt.Errorf("read Alembic revision: %w", err)
	}
	applied, known := alembicVersions[revision]
	if !known {
		return ErrNewerDatabase
	}

	return recordVersions(ctx, db, applied)
}

// blockOlderReleases는 Alembic으로 만들었던 DB의 revision을 v0.4까지의 릴리스가 모르는 값으로 바꾼다.
// 그대로 두면 이전 버전으로 되돌렸을 때 그 migration 명령이 이미 바뀐 DB를 자기 버전으로 알고 통과시킨다.
// 모든 변경을 적용한 뒤에 실행하므로, 중간에 실패한 DB는 이전 버전으로 계속 쓸 수 있다.
func blockOlderReleases(ctx context.Context, db *sql.DB) error {
	var hasAlembic bool
	if err := db.QueryRowContext(ctx, "SELECT to_regclass('alembic_version') IS NOT NULL").Scan(&hasAlembic); err != nil {
		return fmt.Errorf("read schema state: %w", err)
	}
	if !hasAlembic {
		return nil
	}
	if _, err := db.ExecContext(ctx, "UPDATE alembic_version SET version_num = $1", lastAlembicRevision); err != nil {
		return fmt.Errorf("update Alembic revision: %w", err)
	}

	return nil
}

// recordVersions는 goose 기록 표를 만들고 0부터 applied까지 적용한 것으로 남긴다. 모두 남기거나 하나도 남기지 않는다.
func recordVersions(ctx context.Context, db *sql.DB, applied int64) error {
	store, err := goosedb.NewStore(goosedb.DialectPostgres, versionTable)
	if err != nil {
		return err
	}
	transaction, err := db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("record schema version: %w", err)
	}
	defer func() { _ = transaction.Rollback() }()

	if err := store.CreateVersionTable(ctx, transaction); err != nil {
		return fmt.Errorf("record schema version: %w", err)
	}
	for version := range applied + 1 {
		if err := store.Insert(ctx, transaction, goosedb.InsertRequest{Version: version}); err != nil {
			return fmt.Errorf("record schema version: %w", err)
		}
	}

	return transaction.Commit()
}
