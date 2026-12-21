package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"github.com/HTryone/P-Memory/go/internal/config"
	"github.com/HTryone/P-Memory/go/internal/server"
	memstore "github.com/HTryone/P-Memory/go/internal/store"
)

func main() {
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "install-client":
			os.Exit(runInstallClient(os.Args[2:]))
		case "mcp-stdio":
			os.Exit(runMCPStdio(os.Args[2:]))
		case "backup":
			os.Exit(runBackupCLI(os.Args[2:]))
		}
	}
	configPath := flag.String("config", "", "optional path to the Go migration config file")
	addr := flag.String("addr", "", "override listen address, for example 127.0.0.1:18788")
	upstream := flag.String("upstream", "", "override legacy upstream URL used only when no native store is configured")
	dbPath := flag.String("db", "", "optional SQLite database path for native read endpoints")
	readKey := flag.String("read-key", "", "override read API key for native read endpoints")
	issuedKeys := flag.String("issued-keys", "", "path to the issued API key registry JSON file")
	credentialsKey := flag.String("credentials-key", "", "path to the Fernet credential encryption key file")
	dataDir := flag.String("data-dir", "", "override data directory")
	backupDir := flag.String("backup-dir", "", "override backup directory")
	backupKey := flag.String("backup-key", "", "path to the Fernet backup encryption key file")
	backupRetention := flag.Int("backup-retention", 0, "number of encrypted backups to keep")
	writableDB := flag.Bool("writable-db", false, "open native SQLite database in writable mode")
	flag.Parse()

	settings, err := config.Load(*configPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	if *addr != "" {
		settings.Addr = *addr
	}
	if *upstream != "" {
		settings.UpstreamURL = *upstream
	}
	if *readKey != "" {
		settings.ReadKey = *readKey
	}
	if *issuedKeys != "" {
		settings.IssuedKeysFile = *issuedKeys
	}
	if *credentialsKey != "" {
		settings.CredentialsKeyFile = *credentialsKey
	}
	if *dataDir != "" {
		settings.DataDir = *dataDir
	}
	if *backupDir != "" {
		settings.BackupDir = *backupDir
	}
	if *backupKey != "" {
		settings.BackupKeyFile = *backupKey
	}
	if *backupRetention > 0 {
		settings.BackupRetention = *backupRetention
	}
	if err := config.Validate(settings); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}

	logger := slog.New(slog.NewTextHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))
	var handler http.Handler = server.New(settings, logger)
	if *dbPath != "" {
		resolvedDB := config.ResolvePath(*dbPath)
		nativeStore, err := memstore.Open(resolvedDB, !*writableDB)
		if err != nil {
			logger.Error("open native store failed", "error", err)
			os.Exit(2)
		}
		defer nativeStore.Close()
		resolvedDataDir := config.ResolvePath(settings.DataDir)
		if resolvedDataDir == "" {
			resolvedDataDir = filepath.Dir(resolvedDB)
		}
		root := filepath.Dir(resolvedDataDir)
		resolvedBackupDir := config.ResolvePath(settings.BackupDir)
		if resolvedBackupDir == "" {
			resolvedBackupDir = filepath.Join(root, "backups")
		}
		resolvedBackupKey := config.ResolvePath(settings.BackupKeyFile)
		if resolvedBackupKey == "" {
			resolvedBackupKey = filepath.Join(root, ".secrets", "backup.key")
		}
		resolvedCredentialsKey := config.ResolvePath(settings.CredentialsKeyFile)
		if resolvedCredentialsKey == "" {
			resolvedCredentialsKey = filepath.Join(root, ".secrets", "credentials.key")
		}
		if settings.IssuedKeysFile == "" {
			settings.IssuedKeysFile = filepath.Join(root, ".secrets", "issued-keys.json")
		}
		nativeStore.ConfigureRuntime(resolvedDataDir, resolvedBackupDir, resolvedBackupKey,
			settings.BackupRetention, resolvedCredentialsKey)
		handler = server.NewWithStore(settings, logger, server.NewStoreAdapter(nativeStore))
		logger.Info("native store enabled", "db", resolvedDB, "writable", *writableDB)
	}
	httpServer := &http.Server{
		Addr:              settings.Addr,
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      60 * time.Second,
		IdleTimeout:       90 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if err := httpServer.Shutdown(shutdownCtx); err != nil {
			logger.Error("graceful shutdown failed", "error", err)
		}
	}()

	logger.Info("P-Memory Go server starting", "addr", settings.Addr)
	err = httpServer.ListenAndServe()
	if err != nil && !errors.Is(err, http.ErrServerClosed) {
		logger.Error("server stopped", "error", err)
		os.Exit(1)
	}
	logger.Info("P-Memory Go server stopped")
}
