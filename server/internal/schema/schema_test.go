package schema

import (
	"os"
	"regexp"
	"strconv"
	"testing"

	"github.com/pressly/goose/v3"

	"folqena/server/db/migrations"
)

// TestWorkerExpectsLatestVersion은 worker가 기대하는 schema 버전이 가장 새 SQL 파일과 같은지 확인한다.
func TestWorkerExpectsLatestVersion(t *testing.T) {
	entries, err := migrations.Files.ReadDir(".")
	if err != nil {
		t.Fatal(err)
	}
	var latest int64
	for _, entry := range entries {
		version, err := goose.NumericComponent(entry.Name())
		if err != nil {
			t.Fatal(err)
		}
		if version != latest+1 {
			t.Errorf("%s: want version %d", entry.Name(), latest+1)
		}
		latest = version
	}

	source, err := os.ReadFile("../../../src/domain/common/database.py")
	if err != nil {
		t.Fatal(err)
	}
	found := regexp.MustCompile(`(?m)^SCHEMA_VERSION = (\d+)$`).FindSubmatch(source)
	if found == nil {
		t.Fatal("SCHEMA_VERSION not found")
	}
	if string(found[1]) != strconv.FormatInt(latest, 10) {
		t.Errorf("worker expects schema %s, latest migration is %d", found[1], latest)
	}
}
