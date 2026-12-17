// folqena-server는 Go로 옮긴 HTTP API를 실행한다. 화면과 API 키 클라이언트가 쓰는 /api 경로와
// MCP 서버(/mcp), /health를 제공한다.
//
// 인자 없이 실행하면 서버를 시작하고, healthcheck 인자는 같은 컨테이너의 /health가 200이면 종료 코드 0으로
// 끝난다. 설정이 잘못됐으면 변수 이름만 출력하고 종료 코드 1로 끝난다.
package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"folqena/server/internal/accounts"
	"folqena/server/internal/answermodels"
	"folqena/server/internal/answers"
	"folqena/server/internal/chat"
	"folqena/server/internal/config"
	"folqena/server/internal/database"
	"folqena/server/internal/documents"
	"folqena/server/internal/gateway"
	"folqena/server/internal/httpapi"
	"folqena/server/internal/keywords"
	"folqena/server/internal/logging"
	"folqena/server/internal/mcp"
	"folqena/server/internal/preview"
	"folqena/server/internal/projects"
	"folqena/server/internal/search"
	"folqena/server/internal/storage"
	"folqena/server/internal/systemsettings"
	"folqena/server/internal/webapi"
)

const (
	listenAddress      = ":8000"
	shutdownTimeout    = 25 * time.Second
	healthcheckTimeout = 3 * time.Second
	// previewFontRoot는 이미지를 만들 때 usr/share/fonts 아래에 글꼴만 넣은 폴더다(docker/Dockerfile.server).
	previewFontRoot = "/app/preview-fonts"
)

// version은 빌드할 때 pyproject.toml의 version으로 채운다.
var version = "development"

// main은 인자에 따라 서버나 상태 검사를 실행하고 실패하면 종료 코드 1로 끝난다.
func main() {
	settings, err := config.Load()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}

	if len(os.Args) == 2 && os.Args[1] == "healthcheck" {
		err = checkHealth(settings.AllowedHosts[0])
	} else {
		err = serve(settings)
	}
	if err != nil {
		os.Exit(1)
	}
}

// checkHealth는 허용된 Host 헤더로 /health를 불러 200인지 확인한다.
func checkHealth(allowedHost string) error {
	request, err := http.NewRequest(http.MethodGet, "http://127.0.0.1"+listenAddress+"/health", nil)
	if err != nil {
		return err
	}
	request.Host = allowedHost
	if allowedHost == "*" {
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

// serve는 연결을 준비해 HTTP 서버를 실행하고, SIGTERM·SIGINT를 받으면 처리 중인 요청을 기다린 뒤 끝낸다.
func serve(settings config.Settings) error {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()

	root := logging.New(os.Stdout, settings.LogErrorMessages)
	logger := root.Component("folqena.server")
	handler, closeConnections, err := newHandler(ctx, settings, root)
	if err != nil {
		logger.Failure("API_START_FAILED", err)
		return err
	}
	defer closeConnections()

	server := &http.Server{
		Addr:              listenAddress,
		Handler:           handler,
		ReadHeaderTimeout: 15 * time.Second,
		ReadTimeout:       30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	failed := make(chan error, 1)
	go func() { failed <- server.ListenAndServe() }()
	logger.Event("API_STARTED", "environment", settings.Environment)

	select {
	case err := <-failed:
		logger.Failure("API_START_FAILED", err)
		return err
	case <-ctx.Done():
	}

	shutdown, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
	defer cancel()
	err = server.Shutdown(shutdown)
	logger.Event("API_STOPPED")

	return err
}

// newHandler는 설정에 맞는 연결과 경로를 만든다. 돌려준 함수로 연결을 닫는 것은 호출자의 책임이다.
func newHandler(ctx context.Context, settings config.Settings, root logging.Logger) (http.Handler, func(), error) {
	store, err := database.Open(ctx, settings.Database)
	if err != nil {
		return nil, nil, err
	}

	accountService, err := accounts.NewService(store)
	if err != nil {
		store.Close()
		return nil, nil, err
	}

	var searchService *search.Service
	if settings.Search.Enabled {
		searchService, err = search.NewService(settings.Search, store, root.Component("folqena.api.search"))
		if err != nil {
			store.Close()
			return nil, nil, err
		}
	}

	router, err := httpapi.NewRouter(settings.AllowedHosts, root.Component("folqena.api.requests"))
	if err != nil {
		store.Close()
		return nil, nil, err
	}
	projectService := projects.NewService(store)
	documentService := documents.NewService(store, storage.New(settings.Storage), root.Component("folqena.api.documents"))
	// 모델 호출은 한 번에 하나만 보내야 하므로 클라이언트를 하나만 만들어 함께 쓴다.
	var gatewayClient *gateway.Client
	if settings.Answers.Enabled {
		gatewayClient = gateway.NewClient(settings.Answers)
	}
	modelService := answermodels.NewService(store, settings.Answers, gatewayClient, root.Component("folqena.api.models"))
	answerService := answers.NewService(searchService)
	mcp.NewHandler(mcp.Options{
		Projects:         projectService,
		Documents:        documentService,
		Search:           searchService,
		AllowedHosts:     settings.AllowedHosts,
		DocumentsEnabled: settings.DocumentsEnabled,
		Version:          version,
		Logger:           root.Component("folqena.api.mcp"),
	}).Register(router)
	webapi.NewHandler(webapi.Options{
		Store:            store,
		Accounts:         accountService,
		Projects:         projectService,
		SystemSettings:   systemsettings.NewService(store),
		Documents:        documentService,
		Previews:         preview.New(ctx, previewFontRoot, root.Component("folqena.api.previews")),
		Search:           searchService,
		Keywords:         keywords.NewService(store, searchService, modelService, gatewayClient, root.Component("folqena.api.keywords")),
		Answers:          answerService,
		Chat:             chat.NewService(store, answerService, modelService, gatewayClient, root.Component("folqena.api.conversations")),
		Models:           modelService,
		Gateway:          gatewayClient,
		AnswerSettings:   settings.Answers,
		HeartbeatMaxAge:  settings.HeartbeatMaxAge,
		DocumentsEnabled: settings.DocumentsEnabled,
		SecureCookie:     settings.SecureCookie,
		Logger:           root.Component("folqena.api"),
	}).Register(router)

	return router, store.Close, nil
}
