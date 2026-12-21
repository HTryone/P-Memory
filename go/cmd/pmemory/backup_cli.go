package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/HTryone/P-Memory/go/internal/backup"
	memstore "github.com/HTryone/P-Memory/go/internal/store"
	"github.com/HTryone/P-Memory/go/internal/version"
)

func printJSON(payload any) {
	raw, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return
	}
	fmt.Println(string(raw))
}

func backupCLIOptions(flags *flag.FlagSet, args []string) (backup.Options, string, string, error) {
	rootDefault := executableRoot()
	root := flags.String("root", rootDefault, "P-Memory installation root")
	dbPath := flags.String("db", "", "SQLite database path")
	backupDir := flags.String("backup-dir", "", "backup directory")
	keyFile := flags.String("backup-key", "", "backup encryption key file")
	file := flags.String("file", "", "backup file")
	confirm := flags.String("confirm-phrase", "", "restore confirmation phrase")
	if err := flags.Parse(args); err != nil {
		return backup.Options{}, "", "", err
	}
	resolvedRoot, err := filepath.Abs(*root)
	if err != nil {
		return backup.Options{}, "", "", err
	}
	options := backup.Options{
		DBPath:    filepath.Join(resolvedRoot, "data", "pmemory.sqlite3"),
		BackupDir: filepath.Join(resolvedRoot, "backups"),
		KeyFile:   filepath.Join(resolvedRoot, ".secrets", "backup.key"),
		Retention: 30, SchemaVersion: version.SchemaVersion, SystemVersion: version.Version,
	}
	if strings.TrimSpace(*dbPath) != "" {
		options.DBPath = *dbPath
	}
	if strings.TrimSpace(*backupDir) != "" {
		options.BackupDir = *backupDir
	}
	if strings.TrimSpace(*keyFile) != "" {
		options.KeyFile = *keyFile
	}
	return options, *file, *confirm, nil
}

func runBackupCLI(args []string) int {
	if len(args) == 0 {
		fmt.Fprintln(os.Stderr, "usage: pmemory-go backup <create|verify|restore|list> [flags]")
		return 2
	}
	action := strings.ToLower(args[0])
	switch action {
	case "create":
		flags := flag.NewFlagSet("backup create", flag.ContinueOnError)
		options, _, _, err := backupCLIOptions(flags, args[1:])
		if err != nil {
			return 2
		}
		db, err := sql.Open("sqlite", options.DBPath)
		if err != nil {
			fmt.Fprintln(os.Stderr, "backup create failed:", err)
			return 1
		}
		defer db.Close()
		result, err := backup.Create(context.Background(), db, options)
		if err != nil {
			fmt.Fprintln(os.Stderr, "backup create failed:", err)
			return 1
		}
		printJSON(result)
		return 0
	case "verify":
		flags := flag.NewFlagSet("backup verify", flag.ContinueOnError)
		options, file, _, err := backupCLIOptions(flags, args[1:])
		if err != nil {
			return 2
		}
		result, err := backup.Verify(options, file)
		if err != nil {
			fmt.Fprintln(os.Stderr, "backup verify failed:", err)
			return 1
		}
		printJSON(result)
		if valid, _ := result["valid"].(bool); !valid {
			return 1
		}
		return 0
	case "restore":
		flags := flag.NewFlagSet("backup restore", flag.ContinueOnError)
		options, file, confirm, err := backupCLIOptions(flags, args[1:])
		if err != nil {
			return 2
		}
		store, err := memstore.Open(options.DBPath, false)
		if err != nil {
			fmt.Fprintln(os.Stderr, "backup restore failed:", err)
			return 1
		}
		defer store.Close()
		root := filepath.Dir(filepath.Dir(options.DBPath))
		store.ConfigureCredentials(filepath.Join(root, ".secrets", "credentials.key"))
		options.DBPath = store.DBPath()
		result, err := backup.Restore(context.Background(), store.DB(), options, file, confirm)
		if err != nil {
			fmt.Fprintln(os.Stderr, "backup restore failed:", err)
			return 1
		}
		if reconcile, reconcileErr := store.ReconcileForgottenCredentials(); reconcileErr == nil {
			result["credential_reconcile"] = reconcile
			if scan, scanErr := store.ScanCredentials("", nil); scanErr == nil {
				result["credential_scan"] = scan
			}
		}
		printJSON(result)
		return 0
	case "list":
		flags := flag.NewFlagSet("backup list", flag.ContinueOnError)
		options, _, _, err := backupCLIOptions(flags, args[1:])
		if err != nil {
			return 2
		}
		result, err := backup.List(options.BackupDir)
		if err != nil {
			fmt.Fprintln(os.Stderr, "backup list failed:", err)
			return 1
		}
		printJSON(result)
		return 0
	default:
		fmt.Fprintln(os.Stderr, "unknown backup action:", action)
		return 2
	}
}
