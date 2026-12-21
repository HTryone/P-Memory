package backup

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"modernc.org/sqlite"

	"github.com/HTryone/P-Memory/go/internal/fernet"
	"github.com/HTryone/P-Memory/go/internal/version"
)

type Options struct {
	DBPath        string
	BackupDir     string
	KeyFile       string
	Retention     int
	SchemaVersion int
	SystemVersion string
}

type backuper interface {
	NewBackup(string) (*sqlite.Backup, error)
	NewRestore(string) (*sqlite.Backup, error)
}

func timestamp() string {
	now := time.Now().UTC()
	return now.Format("2006-01-02T15-04-05") + fmt.Sprintf("-%03dZ", now.Nanosecond()/1_000_000)
}

func nowISO() string {
	now := time.Now().UTC()
	return now.Format("2006-01-02T15:04:05") + fmt.Sprintf(".%03dZ", now.Nanosecond()/1_000_000)
}

func loadKey(keyFile string) (*fernet.Key, error) {
	if err := os.MkdirAll(filepath.Dir(keyFile), 0o700); err != nil {
		return nil, err
	}
	raw, err := os.ReadFile(keyFile)
	if errors.Is(err, os.ErrNotExist) {
		raw, err = fernet.GenerateKey()
		if err != nil {
			return nil, err
		}
		if err := os.WriteFile(keyFile, raw, 0o600); err != nil {
			return nil, err
		}
	} else if err != nil {
		return nil, err
	}
	return fernet.ParseKey(raw)
}

func resolveInDir(dir, file string) (string, error) {
	if strings.TrimSpace(file) == "" {
		return "", fmt.Errorf("backup file is required")
	}
	base, err := filepath.Abs(dir)
	if err != nil {
		return "", err
	}
	target := file
	if !filepath.IsAbs(target) {
		target = filepath.Join(base, target)
	}
	target, err = filepath.Abs(target)
	if err != nil {
		return "", err
	}
	if !strings.EqualFold(filepath.Dir(target), base) {
		return "", fmt.Errorf("backup must be an existing file inside the configured backup directory")
	}
	info, err := os.Stat(target)
	if err != nil || info.IsDir() {
		return "", fmt.Errorf("backup must be an existing file inside the configured backup directory")
	}
	return target, nil
}

func canonicalJSON(value any) ([]byte, error) {
	var builder strings.Builder
	encoder := json.NewEncoder(&builder)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		return nil, err
	}
	return []byte(strings.TrimSuffix(builder.String(), "\n")), nil
}

func Create(ctx context.Context, db *sql.DB, options Options) (map[string]any, error) {
	if strings.TrimSpace(options.BackupDir) == "" {
		return nil, fmt.Errorf("backup directory is not configured")
	}
	if options.Retention <= 0 {
		options.Retention = 30
	}
	if options.SchemaVersion == 0 {
		options.SchemaVersion = 6
	}
	if options.SystemVersion == "" {
		options.SystemVersion = version.Version
	}
	if err := os.MkdirAll(options.BackupDir, 0o700); err != nil {
		return nil, err
	}
	key, err := loadKey(options.KeyFile)
	if err != nil {
		return nil, err
	}
	var credentialCount int
	_ = db.QueryRowContext(ctx, `SELECT COUNT(*) FROM credentials`).Scan(&credentialCount)

	stamp := timestamp()
	plainName := "pmemory-" + stamp + ".sqlite3"
	encryptedName := plainName + ".enc"
	temporaryDir, err := os.MkdirTemp(options.BackupDir, ".backup-*")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(temporaryDir)
	dumpPath := filepath.Join(temporaryDir, plainName)
	conn, err := db.Conn(ctx)
	if err != nil {
		return nil, err
	}
	err = conn.Raw(func(driverConn any) error {
		source, ok := driverConn.(backuper)
		if !ok {
			return fmt.Errorf("sqlite driver does not support online backup")
		}
		target, err := source.NewBackup(dumpPath)
		if err != nil {
			return err
		}
		for {
			more, err := target.Step(-1)
			if err != nil {
				return err
			}
			if !more {
				break
			}
		}
		return target.Finish()
	})
	_ = conn.Close()
	if err != nil {
		return nil, err
	}
	payload, err := os.ReadFile(dumpPath)
	if err != nil {
		return nil, err
	}
	digest := sha256.Sum256(payload)
	databaseSHA := hex.EncodeToString(digest[:])
	manifest := map[string]any{
		"format": "pmemory-backup", "format_version": 1, "created_at": nowISO(),
		"system_version": options.SystemVersion, "schema_version": options.SchemaVersion,
		"database_filename": plainName, "database_sha256": databaseSHA,
		"include_secrets": false, "credential_count": credentialCount,
		"credentials_included": credentialCount > 0, "credentials_encrypted": true,
		"credential_master_key_included": false, "restore_requires_original_credential_key": true,
	}
	archive := map[string]any{"manifest": manifest, "database": hex.EncodeToString(payload)}
	archiveBytes, err := canonicalJSON(archive)
	if err != nil {
		return nil, err
	}
	encrypted, err := key.Encrypt(archiveBytes)
	if err != nil {
		return nil, err
	}
	outputPath := filepath.Join(options.BackupDir, encryptedName)
	if err := os.WriteFile(outputPath, encrypted, 0o600); err != nil {
		return nil, err
	}
	encryptedDigest := sha256.Sum256(encrypted)
	encryptedSHA := hex.EncodeToString(encryptedDigest[:])
	manifest["encrypted_file"] = encryptedName
	manifest["encrypted_sha256"] = encryptedSHA
	manifestBytes, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		return nil, err
	}
	manifestPath := outputPath + ".manifest.json"
	if err := os.WriteFile(manifestPath, manifestBytes, 0o600); err != nil {
		return nil, err
	}
	prune(options.BackupDir, options.Retention)
	return map[string]any{
		"backup_file": outputPath, "manifest_file": manifestPath,
		"database_sha256": databaseSHA, "encrypted_sha256": encryptedSHA,
	}, nil
}

func prune(dir string, retention int) {
	matches, err := filepath.Glob(filepath.Join(dir, "pmemory-*.sqlite3.enc"))
	if err != nil {
		return
	}
	type item struct {
		path string
		mod  time.Time
	}
	files := make([]item, 0, len(matches))
	for _, match := range matches {
		if info, err := os.Stat(match); err == nil && !info.IsDir() {
			files = append(files, item{path: match, mod: info.ModTime()})
		}
	}
	sort.Slice(files, func(left, right int) bool { return files[left].mod.After(files[right].mod) })
	for index := retention; index < len(files); index++ {
		_ = os.Remove(files[index].path)
		_ = os.Remove(files[index].path + ".manifest.json")
	}
}

func decryptArchive(path, keyFile string) (map[string]any, []byte, error) {
	key, err := loadKey(keyFile)
	if err != nil {
		return nil, nil, err
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, nil, err
	}
	plaintext, err := key.Decrypt(raw)
	if err != nil {
		return nil, nil, fmt.Errorf("backup cannot be decrypted or parsed with the current backup key")
	}
	var archive map[string]any
	if err := json.Unmarshal(plaintext, &archive); err != nil {
		return nil, nil, fmt.Errorf("backup cannot be decrypted or parsed with the current backup key")
	}
	manifest, _ := archive["manifest"].(map[string]any)
	encoded, _ := archive["database"].(string)
	if manifest == nil || encoded == "" {
		return nil, nil, fmt.Errorf("backup archive is missing manifest or database")
	}
	payload, err := hex.DecodeString(encoded)
	if err != nil {
		return nil, nil, fmt.Errorf("backup database payload is invalid")
	}
	return manifest, payload, nil
}

func inspectPayload(dir string, payload []byte) (string, error) {
	handle, err := os.CreateTemp(dir, ".probe-*.sqlite3")
	if err != nil {
		return "", err
	}
	probePath := handle.Name()
	defer os.Remove(probePath)
	if _, err := handle.Write(payload); err != nil {
		_ = handle.Close()
		return "", err
	}
	if err := handle.Close(); err != nil {
		return "", err
	}
	db, err := sql.Open("sqlite", probePath)
	if err != nil {
		return "", err
	}
	defer db.Close()
	var tables int
	if err := db.QueryRow(`SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='memories'`).Scan(&tables); err != nil {
		return "error: " + err.Error(), nil
	}
	if tables != 1 {
		return "missing_schema", nil
	}
	var integrity string
	if err := db.QueryRow(`PRAGMA integrity_check`).Scan(&integrity); err != nil {
		return "error: " + err.Error(), nil
	}
	return integrity, nil
}

func Verify(options Options, file string) (map[string]any, error) {
	path, err := resolveInDir(options.BackupDir, file)
	if err != nil {
		return nil, err
	}
	manifest, payload, err := decryptArchive(path, options.KeyFile)
	if err != nil {
		return nil, err
	}
	digest := sha256.Sum256(payload)
	actual := hex.EncodeToString(digest[:])
	integrity, inspectErr := inspectPayload(options.BackupDir, payload)
	if inspectErr != nil {
		integrity = "error: " + inspectErr.Error()
	}
	expected, _ := manifest["database_sha256"].(string)
	return map[string]any{
		"backup_file": path, "valid": actual == expected && integrity == "ok",
		"integrity": integrity, "manifest": manifest,
	}, nil
}

func Restore(ctx context.Context, db *sql.DB, options Options, file, confirmPhrase string) (map[string]any, error) {
	if confirmPhrase != "RESTORE OVERWRITE" {
		return nil, fmt.Errorf("confirm_phrase must be exactly 'RESTORE OVERWRITE'")
	}
	if strings.TrimSpace(options.DBPath) == "" {
		return nil, fmt.Errorf("database path is not configured")
	}
	path, err := resolveInDir(options.BackupDir, file)
	if err != nil {
		return nil, err
	}
	manifest, payload, err := decryptArchive(path, options.KeyFile)
	if err != nil {
		return nil, err
	}
	digest := sha256.Sum256(payload)
	actual := hex.EncodeToString(digest[:])
	expected, _ := manifest["database_sha256"].(string)
	if actual != expected {
		return nil, fmt.Errorf("backup checksum mismatch")
	}
	integrity, err := inspectPayload(options.BackupDir, payload)
	if err != nil {
		return nil, err
	}
	if integrity != "ok" {
		return nil, fmt.Errorf("backup integrity check failed: %s", integrity)
	}
	safetyPath := filepath.Join(options.BackupDir, "pre-restore-"+timestamp()+".sqlite3")
	if _, err := db.ExecContext(ctx, `VACUUM INTO ?`, safetyPath); err != nil {
		return nil, fmt.Errorf("create pre-restore safety backup: %w", err)
	}
	dataDir := filepath.Dir(options.DBPath)
	restoreHandle, err := os.CreateTemp(dataDir, ".restore-*.sqlite3")
	if err != nil {
		return nil, err
	}
	restorePath := restoreHandle.Name()
	defer os.Remove(restorePath)
	if _, err := restoreHandle.Write(payload); err != nil {
		_ = restoreHandle.Close()
		return nil, err
	}
	if err := restoreHandle.Close(); err != nil {
		return nil, err
	}
	sourceDB, err := sql.Open("sqlite", restorePath)
	if err != nil {
		return nil, err
	}
	defer sourceDB.Close()
	conn, err := db.Conn(ctx)
	if err != nil {
		return nil, err
	}
	err = conn.Raw(func(driverConn any) error {
		target, ok := driverConn.(backuper)
		if !ok {
			return fmt.Errorf("sqlite driver does not support online restore")
		}
		restore, err := target.NewRestore(restorePath)
		if err != nil {
			return err
		}
		for {
			more, err := restore.Step(-1)
			if err != nil {
				return err
			}
			if !more {
				break
			}
		}
		return restore.Finish()
	})
	_ = conn.Close()
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"restored_from": path, "restored_database_sha256": expected,
		"safety_backup": safetyPath, "restart_required": false,
	}, nil
}

type FileInfo struct {
	File      string  `json:"file"`
	Size      int64   `json:"size"`
	CreatedAt float64 `json:"created_at"`
}

func List(dir string) ([]FileInfo, error) {
	matches, err := filepath.Glob(filepath.Join(dir, "pmemory-*.sqlite3.enc"))
	if err != nil {
		return nil, err
	}
	result := make([]FileInfo, 0, len(matches))
	for _, match := range matches {
		info, err := os.Stat(match)
		if err != nil || info.IsDir() {
			continue
		}
		result = append(result, FileInfo{File: match, Size: info.Size(), CreatedAt: float64(info.ModTime().UnixNano()) / 1e9})
	}
	sort.Slice(result, func(left, right int) bool { return result[left].CreatedAt > result[right].CreatedAt })
	return result, nil
}
