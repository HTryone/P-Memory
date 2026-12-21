package server

import (
	"net/http"

	memstore "github.com/HTryone/P-Memory/go/internal/store"
)

func (handler *Handler) handleWorkspaceRoute(writer http.ResponseWriter, request *http.Request) bool {
	switch {
	case request.Method == http.MethodGet && request.URL.Path == "/api/workspaces":
		principal, authenticated, allowed := handler.authorized(request, "manage_vocabulary")
		if !authenticated {
			writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
			return true
		}
		if !allowed {
			writeError(writer, http.StatusForbidden, "FORBIDDEN", "Scope 'manage_vocabulary' is required for this operation.", nil)
			return true
		}
		_ = principal
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "workspace bindings require the native store", nil)
			return true
		}
		bindings, err := native.ListWorkspaceBindings(queryBool(request.URL.Query().Get("include_inactive")))
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, map[string]any{"count": len(bindings), "bindings": bindings})
		return true
	case request.Method == http.MethodPost && request.URL.Path == "/api/workspaces/bind":
		principal, authenticated, allowed := handler.authorized(request, "manage_vocabulary")
		if !authenticated {
			writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
			return true
		}
		if !allowed {
			writeError(writer, http.StatusForbidden, "FORBIDDEN", "Scope 'manage_vocabulary' is required for this operation.", nil)
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		workspace := stringValue(payload["workspace"])
		if workspace == "" {
			writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "workspace is required.", nil)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "workspace bindings require the native store", nil)
			return true
		}
		result, err := native.BindWorkspace(memstore.WorkspaceBindRequest{
			WorkspacePath: workspace, Domain: stringValue(payload["domain"]),
			DomainName:        firstNonEmpty(stringValue(payload["domain_name"]), stringValue(payload["name"])),
			DomainDescription: firstNonEmpty(stringValue(payload["domain_description"]), stringValue(payload["description"])),
			Force:             boolValue(payload["force"]),
			Reason:            stringWithDefault(payload["reason"], "Bound through REST"),
			Identity: memstore.WriteIdentity{
				ActorID: principal.KeyID, ClientID: clientID(request, principal),
			},
		})
		if err != nil {
			handler.writeStoreError(writer, err)
			return true
		}
		writeJSON(writer, http.StatusOK, result)
		return true
	case request.Method == http.MethodPost && request.URL.Path == "/api/workspaces/unbind":
		principal, authenticated, allowed := handler.authorized(request, "manage_vocabulary")
		if !authenticated {
			writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
			return true
		}
		if !allowed {
			writeError(writer, http.StatusForbidden, "FORBIDDEN", "Scope 'manage_vocabulary' is required for this operation.", nil)
			return true
		}
		payload, err := decodeJSONObject(request)
		if err != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
			return true
		}
		workspace := stringValue(payload["workspace"])
		if workspace == "" {
			writeError(writer, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "workspace is required.", nil)
			return true
		}
		native := handler.nativeStore()
		if native == nil {
			writeError(writer, http.StatusNotImplemented, "NOT_IMPLEMENTED", "workspace bindings require the native store", nil)
			return true
		}
		result, err := native.UnbindWorkspace(workspace, stringWithDefault(payload["reason"], "Unbound through REST"),
			memstore.WriteIdentity{ActorID: principal.KeyID, ClientID: clientID(request, principal)})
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
