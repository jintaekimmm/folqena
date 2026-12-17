package main

import (
	"bufio"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"golang.org/x/term"

	"folqena/server/internal/accounts"
	"folqena/server/internal/config"
	"folqena/server/internal/database"
	"folqena/server/internal/logging"
	"folqena/server/internal/refusal"
	"folqena/server/internal/schema"
	"folqena/server/internal/search"
)

const healthcheckTimeout = 3 * time.Second

// checkHealth는 허용된 Host 헤더로 같은 컨테이너의 /health를 불러 200인지 확인한다.
func checkHealth(settings config.Settings) error {
	request, err := http.NewRequest(http.MethodGet, "http://127.0.0.1"+listenAddress+"/health", nil)
	if err != nil {
		return err
	}
	request.Host = settings.AllowedHosts[0]
	if request.Host == "*" {
		request.Host = "localhost"
	}

	client := &http.Client{Timeout: healthcheckTimeout}
	response, err := client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return errors.New("unhealthy")
	}

	return nil
}

// migrate는 DB 구조를 최신 버전으로 올리고 버전을 출력한다. 서버는 시작할 때 이 일을 하지 않는다.
func migrate(ctx context.Context, settings config.Settings, root logging.Logger) error {
	version, err := schema.Migrate(ctx, settings.Database)
	switch {
	case errors.Is(err, schema.ErrNewerDatabase):
		return fmt.Errorf("DATABASE_NEWER_THAN_CODE: %w. To go back to an earlier version, "+
			"restore the backup taken before the upgrade (docs/operations.md)", err)
	case err != nil:
		// SQL 오류 문구에는 값이 섞일 수 있어 로그 정책에 따라 종류만 남긴다.
		root.Component("folqena.migrate").Failure("MIGRATION_FAILED", err)
		return errors.New("MIGRATION_FAILED: check the database health and its schema version")
	}
	fmt.Printf("Database schema is at version %d.\n", version)

	return nil
}

// createAdmin은 시스템 관리자 계정을 만든다. 비밀번호는 인자나 환경변수로 받지 않고 표준 입력에서 읽는다.
func createAdmin(ctx context.Context, settings config.Settings, root logging.Logger, arguments []string) error {
	flags := flag.NewFlagSet("create-admin", flag.ContinueOnError)
	login := flags.String("login", "", "login ID")
	displayName := flags.String("display-name", "", "display name")
	if err := flags.Parse(arguments); err != nil {
		return err
	}
	if *login == "" || strings.TrimSpace(*displayName) == "" || flags.NArg() > 0 {
		return errors.New("usage: create-admin --login <login ID> --display-name <name>")
	}
	password, err := readPassword()
	if err != nil {
		return err
	}

	store, err := database.Open(ctx, settings.Database)
	if err != nil {
		return err
	}
	defer store.Close()
	service, err := accounts.NewService(store)
	if err != nil {
		return err
	}
	_, err = service.CreateUser(ctx, nil, accounts.NewUser{
		Login: *login, DisplayName: *displayName, Password: password, IsSystemAdmin: true,
	})
	var refused *refusal.Error
	if errors.As(err, &refused) {
		return refused
	}
	if err != nil {
		root.Component("folqena.create-admin").Failure("CREATE_ADMIN_FAILED", err)
		return errors.New("CREATE_ADMIN_FAILED: check the database health and its schema version")
	}
	fmt.Println("Created the system administrator.")

	return nil
}

// readPassword는 터미널이면 화면에 표시하지 않고 두 번 받아 비교하고, 아니면 표준 입력의 첫 줄을 읽는다.
func readPassword() (string, error) {
	input := int(os.Stdin.Fd())
	if !term.IsTerminal(input) {
		line, err := bufio.NewReader(os.Stdin).ReadString('\n')
		if err != nil && !errors.Is(err, io.EOF) {
			return "", errors.New("could not read the password")
		}

		return strings.TrimRight(line, "\r\n"), nil
	}

	var entered [2]string
	for index, prompt := range []string{"Password: ", "Repeat password: "} {
		fmt.Fprint(os.Stderr, prompt)
		typed, err := term.ReadPassword(input)
		fmt.Fprintln(os.Stderr)
		if err != nil {
			return "", errors.New("could not read the password")
		}
		entered[index] = string(typed)
	}
	if entered[0] != entered[1] {
		return "", errors.New("PASSWORD_MISMATCH")
	}

	return entered[0], nil
}

// checkSearch는 검색이 실제로 답하는지 확인해 ready·disabled 또는 오류 코드를 한 줄로 출력한다.
func checkSearch(ctx context.Context, settings config.Settings, root logging.Logger) error {
	if !settings.Search.Enabled {
		fmt.Println("disabled")
		return nil
	}

	service, err := search.NewService(settings.Search, nil, root.Component("folqena.search"))
	if err == nil {
		err = service.CheckReady(ctx)
	}
	if err != nil {
		fmt.Println(err)
		return err
	}
	fmt.Println("ready")

	return nil
}
