package server

import (
	"net/http"
	"path/filepath"
	"strings"

	"github.com/HTryone/P-Memory/go/internal/backup"
	"github.com/HTryone/P-Memory/go/internal/version"
)

func (handler *Handler) backupOptions() backup.Options {
	dbPath := ""
	if native := handler.nativeStore(); native != nil {
		dbPath = native.DBPath()
	}
	root := ""
	if dbPath != "" {
		root = filepath.Dir(filepath.Dir(dbPath))
	}
	backupDir := handler.settings.BackupDir
	if backupDir == "" && root != "" {
		backupDir = filepath.Join(root, "backups")
	}
	backupKey := handler.settings.BackupKeyFile
	if backupKey == "" && root != "" {
		backupKey = filepath.Join(root, ".secrets", "backup.key")
	}
	retention := handler.settings.BackupRetention
	if retention <= 0 {
		retention = 30
	}
	return backup.Options{
		DBPath: dbPath, BackupDir: backupDir, KeyFile: backupKey, Retention: retention,
		SchemaVersion: version.SchemaVersion, SystemVersion: version.Version,
	}
}

func (handler *Handler) handleAdminRoute(writer http.ResponseWriter, request *http.Request) bool {
	path := request.URL.Path
	switch {
	case request.Method == http.MethodGet && path == "/api/keys":
		if _, ok := handler.requireScope(writer, request, "admin"); !ok {
			return true
		}
		if handler.keys == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "issued-key registry is not configured", nil)
			return true
		}
		result, err := handler.keys.List()
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodPost && path == "/api/keys":
		principal, ok := handler.requireScope(writer, request, "admin")
		if !ok {
			return true
		}
		if handler.keys == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "issued-key registry is not configured", nil)
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		for _, field := range []string{"allowed_domains", "allowed_workspaces"} {
			if value, exists := payload[field]; exists && value != nil {
				switch value.(type) {
				case []any, []string:
				default:
					writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", field+" must be an array.", nil)
					return true
				}
			}
		}
		rawKey, record, err := handler.keys.Issue(
			stringWithDefault(payload["label"], "Unlabeled key"),
			stringSlice(payload["scopes"]),
			firstNonEmpty(stringValue(payload["client_id"]), clientID(request, principal)),
			stringSlice(payload["allowed_domains"]), stringSlice(payload["allowed_workspaces"]),
		)
		if err != nil {
			writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		writeJSON(writer, http.StatusCreated, map[string]any{"key": rawKey, "record": record})
		return true
	case request.Method == http.MethodDelete && strings.HasPrefix(path, "/api/keys/"):
		if _, ok := handler.requireScope(writer, request, "admin"); !ok {
			return true
		}
		if handler.keys == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "issued-key registry is not configured", nil)
			return true
		}
		keyID := strings.TrimPrefix(path, "/api/keys/")
		if keyID == "" || strings.Contains(keyID, "/") {
			return false
		}
		result, err := handler.keys.Revoke(keyID)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodPost && path == "/api/backup":
		if _, ok := handler.requireScope(writer, request, "admin"); !ok {
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "backup requires the native store", nil)
			return true
		}
		result, err := backup.Create(request.Context(), native.DB(), handler.backupOptions())
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodGet && path == "/api/backups":
		if _, ok := handler.requireScope(writer, request, "admin"); !ok {
			return true
		}
		result, err := backup.List(handler.backupOptions().BackupDir)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodPost && path == "/api/backup/verify":
		if _, ok := handler.requireScope(writer, request, "admin"); !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		result, err := backup.Verify(handler.backupOptions(), stringValue(payload["file"]))
		if err != nil {
			writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodPost && path == "/api/backup/restore":
		if _, ok := handler.requireScope(writer, request, "admin"); !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "backup requires the native store", nil)
			return true
		}
		result, err := backup.Restore(request.Context(), native.DB(), handler.backupOptions(),
			stringValue(payload["file"]), stringValue(payload["confirm_phrase"]))
		if err != nil {
			writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		reconcile, reconcileErr := native.ReconcileForgottenCredentials()
		if reconcileErr == nil {
			result["credential_reconcile"] = reconcile
			if scan, scanErr := native.ScanCredentials("", nil); scanErr == nil {
				result["credential_scan"] = scan
			}
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	default:
		return false
	}
}
