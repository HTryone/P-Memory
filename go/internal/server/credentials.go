package server

import (
	"net/http"
	"strings"

	memstore "github.com/HTryone/P-Memory/go/internal/store"
)

func (handler *Handler) requireScope(writer http.ResponseWriter, request *http.Request, scope string) (Principal, bool) {
	principal, authenticated, allowed := handler.authorized(request, scope)
	if !authenticated {
		writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
		return Principal{}, false
	}
	if !allowed {
		writeError(writer, http.StatusForbidden, "FORBIDDEN", "Scope '"+scope+"' is required for this operation.", nil)
		return Principal{}, false
	}
	return principal, true
}

func (handler *Handler) handleCredentialRoute(writer http.ResponseWriter, request *http.Request) bool {
	path := request.URL.Path
	if path != "/api/credentials" && !strings.HasPrefix(path, "/api/credentials/") {
		return false
	}
	query := request.URL.Query()
	workspaceQuery := query.Get("workspace")

	switch {
	case request.Method == http.MethodGet && path == "/api/credentials":
		principal, ok := handler.requireScope(writer, request, "read_secrets")
		if !ok {
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, workspaceQuery)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		domain, domains, err := scope.readFilter(query.Get("domain"))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.ListCredentials(domain, domains, false)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true

	case request.Method == http.MethodPost && path == "/api/credentials":
		principal, ok := handler.requireScope(writer, request, "manage_secrets")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, stringValue(payload["workspace"]))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		domain, err := scope.writeDomain(stringValue(payload["domain"]))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.CreateCredential(memstore.CredentialCreateRequest{
			Domain: domain, Entity: stringValue(payload["entity"]), Key: stringValue(payload["key"]),
			Value: rawString(payload["value"]), Label: stringValue(payload["label"]),
			Identity: memstore.WriteIdentity{ActorID: principal.KeyID, ClientID: clientID(request, principal)},
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true

	case request.Method == http.MethodPost && path == "/api/credentials/scan":
		principal, ok := handler.requireScope(writer, request, "manage_secrets")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, firstNonEmpty(stringValue(payload["workspace"]), workspaceQuery))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		domain, domains, err := scope.readFilter(stringValue(payload["domain"]))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.ScanCredentials(domain, domains)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true

	case request.Method == http.MethodPost && path == "/api/credentials/migrate":
		principal, ok := handler.requireScope(writer, request, "manage_secrets")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, firstNonEmpty(stringValue(payload["workspace"]), workspaceQuery))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		domain, domains, err := scope.readFilter(stringValue(payload["domain"]))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		dryRun := true
		if value, exists := payload["dry_run"]; exists {
			dryRun = boolValue(value)
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.MigrateCredentials(memstore.CredentialMigrationRequest{
			Domain: domain, Domains: domains, DryRun: dryRun, Confirm: stringValue(payload["confirm"]),
			Identity: memstore.WriteIdentity{ActorID: principal.KeyID, ClientID: clientID(request, principal)},
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true

	case request.Method == http.MethodPost && path == "/api/credentials/purge":
		principal, ok := handler.requireScope(writer, request, "manage_secrets")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, firstNonEmpty(stringValue(payload["workspace"]), workspaceQuery))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		_, domains, err := scope.readFilter(stringValue(payload["domain"]))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		dryRun := true
		if value, exists := payload["dry_run"]; exists {
			dryRun = boolValue(value)
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.PurgeSecrets(dryRun, domains)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true

	case request.Method == http.MethodPost && path == "/api/credentials/reencrypt":
		principal, ok := handler.requireScope(writer, request, "admin")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		newKeyFile := stringValue(payload["new_key_file"])
		if newKeyFile == "" {
			writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "new_key_file is required.", nil)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.ReencryptCredentials(newKeyFile, memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: clientID(request, principal),
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	}

	rest := strings.TrimPrefix(path, "/api/credentials/")
	parts := strings.Split(rest, "/")
	if len(parts) == 0 || strings.TrimSpace(parts[0]) == "" || len(parts) > 2 {
		return false
	}
	secretID := parts[0]
	action := ""
	if len(parts) == 2 {
		action = parts[1]
	}
	switch {
	case request.Method == http.MethodGet && action == "":
		principal, ok := handler.requireScope(writer, request, "read_secrets")
		if !ok {
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, workspaceQuery)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		metadata, err := handler.credentialVisible(scope, secretID)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, metadata)
		return true
	case request.Method == http.MethodPost && action == "reveal":
		principal, ok := handler.requireScope(writer, request, "read_secrets")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, firstNonEmpty(stringValue(payload["workspace"]), workspaceQuery))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		if _, err := handler.credentialVisible(scope, secretID); err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.RevealCredential(secretID, memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: clientID(request, principal),
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodPost && action == "rotate":
		principal, ok := handler.requireScope(writer, request, "manage_secrets")
		if !ok {
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, firstNonEmpty(stringValue(payload["workspace"]), workspaceQuery))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		if _, err := handler.credentialVisible(scope, secretID); err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.RotateCredential(secretID, rawString(payload["value"]), memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: clientID(request, principal),
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodDelete && action == "":
		principal, ok := handler.requireScope(writer, request, "manage_secrets")
		if !ok {
			return true
		}
		scope, err := handler.scopeFor(writer, request, principal, workspaceQuery)
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		if _, err := handler.credentialVisible(scope, secretID); err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "credentials require the native store", nil)
			return true
		}
		result, err := native.ForgetCredential(secretID, memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: clientID(request, principal),
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	default:
		return false
	}
}
