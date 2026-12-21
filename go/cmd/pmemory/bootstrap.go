package main

import (
	"os"
	"path/filepath"

	"github.com/HTryone/P-Memory/go/internal/keys"
)

func executableRoot() string {
	if value := os.Getenv("PMEMORY_HOME"); value != "" {
		return value
	}
	executable, err := os.Executable()
	if err != nil {
		workingDirectory, cwdErr := os.Getwd()
		if cwdErr != nil {
			return "."
		}
		return workingDirectory
	}
	return filepath.Dir(executable)
}

func ensureInitialKey(registryPath string) (string, string, bool, error) {
	manager := keys.NewManager(registryPath)
	if manager == nil {
		return "", "", false, nil
	}
	records, err := manager.List()
	if err != nil {
		return "", "", false, err
	}
	for _, record := range records {
		clientID, _ := record["client_id"].(string)
		revoked, _ := record["revoked_at"].(string)
		if clientID == "shared-ai" && revoked == "" {
			keyID, _ := record["key_id"].(string)
			return keyFilePath(registryPath), keyID, false, nil
		}
	}
	rawKey, record, err := manager.Issue("shared-ai", []string{"admin"}, "shared-ai", nil, nil)
	if err != nil {
		return "", "", false, err
	}
	keyFile := keyFilePath(registryPath)
	rows, err := os.ReadFile(keyFile)
	if err != nil && !os.IsNotExist(err) {
		return "", "", false, err
	}
	if err == nil && containsKey(rows, "shared-ai") {
		return keyFile, stringValue(record["key_id"]), true, nil
	}
	if err := os.WriteFile(keyFile, []byte("shared-ai="+rawKey+"\n"), 0o600); err != nil {
		return "", "", false, err
	}
	return keyFile, stringValue(record["key_id"]), true, nil
}

func keyFilePath(registryPath string) string {
	return filepath.Join(filepath.Dir(registryPath), "client-keys.txt")
}

func containsKey(rows []byte, name string) bool {
	prefix := name + "="
	start := 0
	for index, value := range rows {
		if value != '\n' {
			continue
		}
		line := rows[start:index]
		start = index + 1
		if len(line) > len(prefix) && string(line[:len(prefix)]) == prefix {
			return true
		}
	}
	if start < len(rows) {
		line := rows[start:]
		if len(line) > len(prefix) && string(line[:len(prefix)]) == prefix {
			return true
		}
	}
	return false
}

func stringValue(value any) string {
	text, _ := value.(string)
	return text
}
