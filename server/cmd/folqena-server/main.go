// folqena-server는 화면과 HTTP API(/api, /mcp, /health)를 제공하고 운영 명령을 실행한다.
//
// 인자 없이 실행하면 서버를 시작한다. 명령은 다음과 같으며 성공하면 종료 코드 0, 실패하면 1이다.
//
//	healthcheck    같은 컨테이너의 서버가 응답하는지 확인한다
//	migrate        DB 구조를 최신 버전으로 올린다
//	create-admin   시스템 관리자 계정을 만든다(비밀번호는 표준 입력)
//	search-ready   검색이 실제로 답하는지 확인한다
//
// 설정이 잘못됐으면 변수 이름만 출력하고 종료 코드 1로 끝난다.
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
	"folqena/server/internal/agents"
	"folqena/server/internal/answermodels"
	"folqena/server/internal/answers"
	"folqena/server/internal/chat"
	"folqena/server/internal/compare"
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
	"folqena/server/internal/webui"
)

const (
	listenAddress   = ":8000"
	shutdownTimeout = 25 * time.Second
	// webRoot는 이미지를 만들 때 빌드한 화면을 넣은 폴더다(docker/Dockerfile.server).
	webRoot = "/app/web"
	// previewFontRoot는 이미지를 만들 때 usr/share/fonts 아래에 글꼴만 넣은 폴더다(docker/Dockerfile.server).
	previewFontRoot = "/app/preview-fonts"
)

// errStartFailed는 서버가 시작하지 못했다는 것만 알린다. 이유는 로그 정책에 맞춰 로그에 남긴다.
var errStartFailed = errors.New("API_START_FAILED")

// version은 빌드할 때 pyproject.toml의 version으로 채운다.
var version = "development"

// main은 설정을 읽어 명령을 실행하고 실패하면 종료 코드 1로 끝난다.
func main() {
	settings, err := config.Load()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	err = run(ctx, settings, os.Args[1:])
	stop()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

// run은 첫 인자로 고른 명령을 실행한다. 인자가 없으면 서버를 실행한다.
func run(ctx context.Context, settings config.Settings, arguments []string) error {
	root := logging.New(os.Stdout, settings.LogErrorMessages)
	if len(arguments) == 0 {
		return serve(ctx, settings, root)
	}

	switch arguments[0] {
	case "healthcheck":
		return checkHealth(settings)
	case "migrate":
		return migrate(ctx, settings, root)
	case "create-admin":
		return createAdmin(ctx, settings, root, arguments[1:])
	case "search-ready":
		return checkSearch(ctx, settings, root)
	}

	return errors.New("unknown command: use healthcheck, migrate, create-admin, or search-ready")
}

// serve는 연결을 준비해 HTTP 서버를 실행하고, ctx가 끝나면 처리 중인 요청을 기다린 뒤 끝낸다.
func serve(ctx context.Context, settings config.Settings, root logging.Logger) error {
	logger := root.Component("folqena.server")
	handler, closeConnections, err := newHandler(ctx, settings, root)
	if err != nil {
		logger.Failure("API_START_FAILED", err)
		return errStartFailed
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
		return errStartFailed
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
	agentService := agents.NewService(store)
	previews := preview.New(ctx, previewFontRoot, root.Component("folqena.api.previews"))
	answerService := answers.NewService(searchService, documentService, previews, root.Component("folqena.api.answers"))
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
		Comparisons:      compare.NewService(documentService, root.Component("folqena.api.comparison")),
		Previews:         previews,
		Search:           searchService,
		Keywords:         keywords.NewService(store, searchService, modelService, gatewayClient, root.Component("folqena.api.keywords")),
		Answers:          answerService,
		Chat:             chat.NewService(store, searchService, answerService, modelService, agentService, gatewayClient, root.Component("folqena.api.conversations")),
		Models:           modelService,
		Agents:           agentService,
		Gateway:          gatewayClient,
		AnswerSettings:   settings.Answers,
		HeartbeatMaxAge:  settings.HeartbeatMaxAge,
		DocumentsEnabled: settings.DocumentsEnabled,
		SecureCookie:     settings.SecureCookie,
		Logger:           root.Component("folqena.api"),
	}).Register(router)

	webui.Register(router, webRoot)

	return router, store.Close, nil
}
