package server

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
)

type writeRoute struct {
	Method   string
	Exact    string
	Prefix   string
	Suffix   string
	Scope    string
	Action   string
	AllowAny bool
}

var writeRoutes = []writeRoute{
	{Method: http.MethodPost, Exact: "/api/memories/candidates", Scope: "write_candidate", Action: "candidate.create"},
	{Method: http.MethodPost, Exact: "/api/sources", Scope: "write_candidate", Action: "source.create"},
	{Method: http.MethodPut, Exact: "/api/memories/{id}", Prefix: "/api/memories/", Scope: "manage_memory", Action: "memory.update"},
	{Method: http.MethodPost, Exact: "/api/memories/{id}/restore", Prefix: "/api/memories/", Suffix: "/restore", Scope: "manage_memory", Action: "memory.restore"},
	{Method: http.MethodPost, Exact: "/api/memories/{id}/reclassify", Prefix: "/api/memories/", Suffix: "/reclassify", Scope: "manage_memory", Action: "memory.reclassify"},
	{Method: http.MethodPost, Exact: "/api/memories/{id}/archive", Prefix: "/api/memories/", Suffix: "/archive", Scope: "manage_memory", Action: "memory.archive"},
	{Method: http.MethodDelete, Exact: "/api/memories/{id}", Prefix: "/api/memories/", Scope: "manage_memory", Action: "memory.delete"},
	{Method: http.MethodPost, Exact: "/api/memories/merge", Scope: "manage_memory", Action: "memory.merge"},
	{Method: http.MethodPost, Exact: "/api/memories/batch", Scope: "manage_memory", Action: "memory.batch"},
	{Method: http.MethodPost, Exact: "/api/conflicts", Scope: "write_candidate", Action: "conflict.create"},
	{Method: http.MethodPost, Exact: "/api/conflicts/{id}/resolve", Prefix: "/api/conflicts/", Suffix: "/resolve", Scope: "manage_memory", Action: "conflict.resolve"},
	{Method: http.MethodPost, Exact: "/api/vocabulary/domains", Scope: "manage_vocabulary", Action: "vocabulary.domain"},
	{Method: http.MethodPost, Exact: "/api/vocabulary/proposals", Scope: "propose_term", Action: "vocabulary.propose"},
	{Method: http.MethodPost, Exact: "/api/vocabulary/terms/{id}/approve", Prefix: "/api/vocabulary/terms/", Suffix: "/approve", Scope: "manage_vocabulary", Action: "vocabulary.approve"},
	{Method: http.MethodPost, Exact: "/api/vocabulary/terms/{id}/reject", Prefix: "/api/vocabulary/terms/", Suffix: "/reject", Scope: "manage_vocabulary", Action: "vocabulary.reject"},
	{Method: http.MethodPatch, Exact: "/api/vocabulary/terms/{id}", Prefix: "/api/vocabulary/terms/", Scope: "manage_vocabulary", Action: "vocabulary.update"},
	{Method: http.MethodPost, Exact: "/api/vocabulary/terms/{id}/deprecate", Prefix: "/api/vocabulary/terms/", Suffix: "/deprecate", Scope: "manage_vocabulary", Action: "vocabulary.deprecate"},
	{Method: http.MethodPost, Exact: "/api/vocabulary/terms/{id}/merge", Prefix: "/api/vocabulary/terms/", Suffix: "/merge", Scope: "manage_vocabulary", Action: "vocabulary.merge"},
	{Method: http.MethodGet, Exact: "/api/maintenance/status", Scope: "read", Action: "maintenance.status"},
	{Method: http.MethodPost, Exact: "/api/maintenance/run", Scope: "manage_memory", Action: "maintenance.run"},
	{Method: http.MethodPost, Exact: "/api/maintenance/consolidate", Scope: "manage_memory", Action: "maintenance.consolidate"},
	{Method: http.MethodPost, Exact: "/api/maintenance/evolve", Scope: "manage_memory", Action: "maintenance.evolve"},
	{Method: http.MethodPost, Exact: "/api/clients/register", Scope: "read", Action: "client.register"},
	{Method: http.MethodPost, Exact: "/api/admin/reindex", Scope: "admin", Action: "admin.reindex"},
	{Method: http.MethodPut, Exact: "/api/instructions/{id}", Prefix: "/api/instructions/", Scope: "admin", Action: "instruction.update"},
}

func matchWriteRoute(request *http.Request) (writeRoute, string, bool) {
	for _, route := range writeRoutes {
		if route.Method != request.Method {
			continue
		}
		if route.Exact == request.URL.Path && route.Prefix == "" {
			return route, "", true
		}
		if route.Prefix == "" || !strings.HasPrefix(request.URL.Path, route.Prefix) {
			continue
		}
		id := strings.TrimPrefix(request.URL.Path, route.Prefix)
		if route.Suffix != "" {
			if !strings.HasSuffix(id, route.Suffix) {
				continue
			}
			id = strings.TrimSuffix(id, route.Suffix)
		}
		if id == "" || strings.Contains(id, "/") {
			continue
		}
		return route, id, true
	}
	return writeRoute{}, "", false
}

func (handler *Handler) handleNativeWrite(writer http.ResponseWriter, request *http.Request) bool {
	route, id, matched := matchWriteRoute(request)
	if !matched {
		return false
	}
	principal, authenticated, allowed := handler.authorized(request, route.Scope)
	if !authenticated {
		writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
		return true
	}
	if !allowed {
		writeError(writer, http.StatusForbidden, "FORBIDDEN", fmt.Sprintf("Scope '%s' is required for this operation.", route.Scope), nil)
		return true
	}
	payload, err := decodeJSONObject(request)
	if err != nil {
		writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", err.Error(), nil)
		return true
	}
	applyQueryPayload(payload, request)
	payload["actor_id"] = principal.KeyID
	payload["client_id"] = clientID(request, principal)
	if route.Action == "candidate.create" || route.Action == "memory.reclassify" {
		payload["auto_register_terms"] = principalHasScope(principal, "manage_vocabulary")
	}
	if route.Action == "vocabulary.propose" {
		payload["auto_approve"] = principalHasScope(principal, "manage_vocabulary")
	}
	if id != "" {
		payload["id"] = id
	}
	scope, err := handler.prepareScopedWrite(writer, request, principal, route, id, payload)
	if err != nil {
		handler.writeStoreError(writer, err)
		return true
	}
	result, status, err := handler.dispatchWriteContext(request.Context(), route, payload)
	if err != nil {
		handler.writeStoreError(writer, err)
		return true
	}
	if result == nil {
		result = map[string]any{"status": "ok"}
	}
	if scope != nil {
		if route.Action == "candidate.create" {
			result["scope"] = scope.snapshot()
		}
	}
	writeJSON(writer, status, result)
	return true
}

func (handler *Handler) prepareScopedWrite(writer http.ResponseWriter, request *http.Request, principal Principal, route writeRoute, id string, payload map[string]any) (*DomainScope, error) {
	scope, err := handler.scopeFor(writer, request, principal, stringValue(payload["workspace"]))
	if err != nil {
		return nil, err
	}
	ctx := request.Context()
	validation := func(message string) error {
		return &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: message}
	}
	switch route.Action {
	case "candidate.create":
		for _, field := range []string{"entity", "category", "key", "value"} {
			if stringValue(payload[field]) == "" {
				return nil, validation("Missing required field: " + field)
			}
		}
		for _, sourceID := range stringSlice(payload["source_ids"]) {
			if err := handler.sourceVisible(ctx, scope, sourceID); err != nil {
				return nil, err
			}
		}
		if supersedes := stringValue(payload["supersedes"]); supersedes != "" {
			if _, err := handler.memoryVisible(ctx, scope, supersedes); err != nil {
				return nil, err
			}
		}
		domain, err := scope.writeDomain(stringValue(payload["domain"]))
		if err != nil {
			return nil, err
		}
		payload["domain"] = domain
		if scope.WorkspacePath != "" {
			payload["workspace"] = scope.WorkspacePath
			payload["workspace_key"] = scope.WorkspaceKey
		}
	case "source.create":
		domain, err := scope.writeDomain(stringValue(payload["domain"]))
		if err != nil {
			return nil, err
		}
		payload["domain"] = domain
	case "memory.update", "memory.restore", "memory.archive", "memory.delete":
		if _, err := handler.memoryVisible(ctx, scope, id); err != nil {
			return nil, err
		}
	case "memory.reclassify":
		if _, err := handler.memoryVisible(ctx, scope, id); err != nil {
			return nil, err
		}
		if stringValue(payload["domain"]) != "" {
			domain, err := scope.writeDomain(stringValue(payload["domain"]))
			if err != nil {
				return nil, err
			}
			payload["domain"] = domain
		}
	case "memory.merge":
		for _, field := range []string{"primary_id", "duplicate_id"} {
			if _, err := handler.memoryVisible(ctx, scope, stringValue(payload[field])); err != nil {
				return nil, err
			}
		}
	case "memory.batch":
		ids := stringSlice(payload["memory_ids"])
		if len(ids) == 0 {
			ids = stringSlice(payload["ids"])
		}
		for _, memoryID := range ids {
			if _, err := handler.memoryVisible(ctx, scope, memoryID); err != nil {
				return nil, err
			}
		}
	case "conflict.create":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(payload["memory_id"])); err != nil {
			return nil, err
		}
		for _, sourceID := range stringSlice(payload["proposed_sources"]) {
			if err := handler.sourceVisible(ctx, scope, sourceID); err != nil {
				return nil, err
			}
		}
	case "conflict.resolve":
		conflict, err := handler.store.GetConflict(ctx, id)
		if err != nil {
			return nil, err
		}
		if _, err := handler.memoryVisible(ctx, scope, stringValue(conflict["memory_id"])); err != nil {
			return nil, err
		}
	case "vocabulary.propose":
		domain, err := scope.proposeDomain(stringValue(payload["domain"]))
		if err != nil {
			return nil, err
		}
		payload["domain"] = domain
	case "vocabulary.approve", "vocabulary.reject", "vocabulary.deprecate", "vocabulary.update":
		if err := handler.termVisible(scope, id); err != nil {
			return nil, err
		}
	case "vocabulary.merge":
		if err := handler.termVisible(scope, id); err != nil {
			return nil, err
		}
		target := stringWithDefault(payload["target_term_id"], stringValue(payload["target"]))
		if err := handler.termVisible(scope, target); err != nil {
			return nil, err
		}
	case "maintenance.status", "maintenance.run", "maintenance.consolidate", "maintenance.evolve":
		payload["domains"] = scope.VisibleDomains
	}
	return scope, nil
}

func decodeJSONObject(request *http.Request) (map[string]any, error) {
	payload := map[string]any{}
	if request.Body == nil {
		return payload, nil
	}
	raw, err := io.ReadAll(request.Body)
	if err != nil {
		return nil, fmt.Errorf("read request body: %w", err)
	}
	if len(strings.TrimSpace(string(raw))) == 0 {
		return payload, nil
	}
	if err := json.Unmarshal(raw, &payload); err != nil {
		return nil, fmt.Errorf("invalid JSON body: %w", err)
	}
	return payload, nil
}

func clientID(request *http.Request, principal Principal) string {
	if value := strings.TrimSpace(request.Header.Get("X-Client-Id")); value != "" {
		return value
	}
	return principal.ClientID
}

func (handler *Handler) authorized(request *http.Request, required string) (Principal, bool, bool) {
	key := apiKey(request)
	if key == "" {
		return Principal{}, false, false
	}
	principal, allowed, err := handler.authorize(key, required)
	if err != nil || principal.KeyID == "" {
		return Principal{}, false, false
	}
	return principal, true, allowed
}

func (handler *Handler) dispatchWriteContext(ctx context.Context, route writeRoute, payload map[string]any) (map[string]any, int, error) {
	if handler.store == nil {
		return nil, 0, &storeErrorShape{Code: "STORE_UNAVAILABLE", Status: http.StatusServiceUnavailable, Message: "native store is not configured"}
	}
	switch route.Action {
	case "candidate.create":
		result, err := handler.store.AddCandidate(ctx, decodeCandidate(payload))
		return result, http.StatusOK, err
	case "source.create":
		result, err := handler.store.CreateSource(ctx, decodeSource(payload))
		return result, http.StatusOK, err
	case "memory.update":
		result, err := handler.store.UpdateMemory(ctx, stringValue(payload["id"]), decodeMemoryUpdate(payload))
		return result, http.StatusOK, err
	case "memory.restore":
		result, err := handler.store.RestoreVersion(ctx, stringValue(payload["id"]), intValue(payload["version"]), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "memory.reclassify":
		result, err := handler.store.ReclassifyMemory(ctx, stringValue(payload["id"]),
			stringValue(payload["entity"]), stringValue(payload["category"]), stringValue(payload["key"]),
			stringValue(payload["domain"]), stringValue(payload["type"]), stringValue(payload["reason"]),
			boolValue(payload["auto_register_terms"]), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "memory.delete":
		result, err := handler.store.DeleteMemory(ctx, stringValue(payload["id"]), boolValue(payload["hard"]), stringValue(payload["reason"]), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "memory.archive":
		result, err := handler.store.ArchiveMemory(ctx, stringValue(payload["id"]),
			stringWithDefault(payload["status"], "ARCHIVED"),
			stringWithDefault(payload["reason"], "Administrative archive"), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "memory.merge":
		result, err := handler.store.MergeMemories(ctx, payload)
		return result, http.StatusOK, err
	case "memory.batch":
		result, err := handler.store.BatchUpdate(ctx, payload)
		return result, http.StatusOK, err
	case "conflict.create":
		result, err := handler.store.CreateConflict(ctx, decodeConflict(payload))
		return result, http.StatusOK, err
	case "conflict.resolve":
		result, err := handler.store.ResolveConflict(ctx, stringValue(payload["id"]), stringValue(payload["resolution"]), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "vocabulary.propose":
		result, err := handler.store.ProposeTerm(ctx, decodeTerm(payload))
		return result, http.StatusOK, err
	case "vocabulary.domain":
		result, err := handler.store.CreateDomain(ctx, payload)
		return result, http.StatusOK, err
	case "vocabulary.approve":
		result, err := handler.store.ReviewTerm(ctx, stringValue(payload["id"]), "approve",
			stringWithDefault(payload["reason"], "Approved via REST"), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "vocabulary.reject":
		result, err := handler.store.ReviewTerm(ctx, stringValue(payload["id"]), "reject",
			stringWithDefault(payload["reason"], "Rejected via REST"), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "vocabulary.deprecate":
		result, err := handler.store.ReviewTerm(ctx, stringValue(payload["id"]), "deprecate",
			stringWithDefault(payload["reason"], "Deprecated via REST"), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "vocabulary.update":
		result, err := handler.store.UpdateTerm(ctx, stringValue(payload["id"]), decodeTermChanges(payload),
			stringWithDefault(payload["reason"], "Updated via REST"), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "vocabulary.merge":
		target := stringWithDefault(payload["target_term_id"], stringValue(payload["target"]))
		result, err := handler.store.MergeTerm(ctx, stringValue(payload["id"]), target,
			stringWithDefault(payload["reason"], "Merged via REST"), decodeIdentity(payload))
		return result, http.StatusOK, err
	case "maintenance.status":
		result, err := handler.store.MaintenanceStatus(ctx, payload)
		return result, http.StatusOK, err
	case "maintenance.run":
		result, err := handler.store.RunMaintenance(ctx, payload)
		return result, http.StatusOK, err
	case "maintenance.consolidate":
		result, err := handler.store.Consolidate(ctx, payload)
		return result, http.StatusOK, err
	case "maintenance.evolve":
		result, err := handler.store.Evolve(ctx, payload)
		return result, http.StatusOK, err
	case "client.register":
		result, err := handler.store.RegisterClient(ctx, stringValue(payload["client_id"]), stringValue(payload["client_version"]), stringSlice(payload["capabilities"]))
		return result, http.StatusOK, err
	case "admin.reindex":
		result, err := handler.store.RebuildIndex(ctx, payload)
		return result, http.StatusOK, err
	case "instruction.update":
		result, err := handler.store.UpdateInstruction(ctx, stringValue(payload["id"]), payload, decodeIdentity(payload))
		return result, http.StatusOK, err
	default:
		return nil, 0, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "route is not implemented natively yet: " + route.Action}
	}
}

func principalHasScope(principal Principal, wanted string) bool {
	for _, scope := range principal.Scopes {
		if scope == wanted {
			return true
		}
	}
	return false
}

func applyQueryPayload(payload map[string]any, request *http.Request) {
	for key, values := range request.URL.Query() {
		if len(values) == 0 {
			continue
		}
		if _, exists := payload[key]; exists {
			continue
		}
		value := values[0]
		switch key {
		case "hard", "purge_sources", "dry_run", "redacted", "auto_register_terms", "auto_approve", "force":
			payload[key] = value == "1" || strings.EqualFold(value, "true")
		case "threshold":
			if parsed, err := strconv.ParseFloat(value, 64); err == nil {
				payload[key] = parsed
			}
		default:
			payload[key] = value
		}
	}
}

func decodeCandidate(payload map[string]any) CandidateRequest {
	confidence := 0.7
	if value, ok := payload["confidence"].(float64); ok {
		confidence = value
	}
	importance := optionalFloat(payload["importance"])
	return CandidateRequest{
		Domain: stringValue(payload["domain"]), WorkspacePath: stringValue(payload["workspace"]),
		WorkspaceKey: stringValue(payload["workspace_key"]),
		Entity:       stringValue(payload["entity"]), Category: stringValue(payload["category"]),
		Key: stringValue(payload["key"]), Value: stringValue(payload["value"]),
		Type: stringWithDefault(payload["type"], "INFERENCE"), Detail: mapValue(payload["detail"]),
		SourceIDs: stringSlice(payload["source_ids"]), Tags: stringSlice(payload["tags"]),
		Confidence: confidence, Importance: importance, Supersedes: stringValue(payload["supersedes"]),
		IdempotencyKey: stringValue(payload["idempotency_key"]),
		Headline:       stringValue(payload["headline"]), Summary: stringValue(payload["summary"]),
		Reason:       stringWithDefault(payload["reason"], "Candidate submitted through Go REST"),
		AutoRegister: boolValue(payload["auto_register_terms"]), Identity: decodeIdentity(payload),
	}
}

func decodeSource(payload map[string]any) SourceRequest {
	redacted := true
	if value, exists := payload["redacted"]; exists {
		redacted = boolValue(value)
	}
	return SourceRequest{
		Domain: stringValue(payload["domain"]), Kind: stringWithDefault(payload["kind"], "message"),
		Title: stringValue(payload["title"]), Content: rawString(payload["content"]),
		Metadata: mapValue(payload["metadata"]), CapturedAt: stringValue(payload["captured_at"]),
		Redacted: redacted, Identity: decodeIdentity(payload),
	}
}

func rawString(value any) string {
	text, _ := value.(string)
	return text
}

func decodeMemoryUpdate(payload map[string]any) MemoryUpdate {
	update := MemoryUpdate{
		Detail: mapValue(payload["detail"]), HasDetail: payload["detail"] != nil,
		Tags: stringSlice(payload["tags"]), HasTags: payload["tags"] != nil,
		SourceIDs: stringSlice(payload["source_ids"]), HasSources: payload["source_ids"] != nil,
		Event:    stringWithDefault(payload["event"], "UPDATE"),
		Reason:   stringWithDefault(payload["reason"], "Administrative update"),
		Identity: decodeIdentity(payload),
	}
	if value, ok := payload["value"].(string); ok {
		update.Value = &value
	}
	if value, ok := payload["status"].(string); ok {
		update.Status = &value
	}
	update.Confidence = optionalFloat(payload["confidence"])
	update.Importance = optionalFloat(payload["importance"])
	return update
}

func decodeConflict(payload map[string]any) ConflictRequest {
	return ConflictRequest{
		MemoryID: stringValue(payload["memory_id"]), ProposedValue: stringValue(payload["proposed_value"]),
		ProposedDetail: mapValue(payload["proposed_detail"]), ProposedSources: stringSlice(payload["proposed_sources"]),
		Reason: stringValue(payload["reason"]), Identity: decodeIdentity(payload),
	}
}

func decodeTerm(payload map[string]any) TermRequest {
	return TermRequest{
		Domain: stringValue(payload["domain"]), Dimension: stringValue(payload["dimension"]),
		CanonicalName: stringValue(payload["canonical_name"]), Category: stringValue(payload["category"]),
		Definition: stringValue(payload["definition"]), Aliases: stringSlice(payload["aliases"]),
		ValueFormat: stringWithDefault(payload["value_format"], "text"), EnumValues: stringSlice(payload["enum_values"]),
		Examples: stringSlice(payload["examples"]), Reason: stringValue(payload["reason"]),
		DomainName: stringValue(payload["domain_name"]), DomainDescription: stringValue(payload["domain_description"]),
		AutoApprove: boolValue(payload["auto_approve"]), Identity: decodeIdentity(payload),
	}
}

func decodeTermChanges(payload map[string]any) map[string]any {
	changes := map[string]any{}
	if value := stringValue(payload["canonical_name"]); value != "" {
		changes["canonical_name"] = value
	} else if value := stringValue(payload["new_name"]); value != "" {
		changes["canonical_name"] = value
	}
	for _, key := range []string{"definition", "category", "value_format"} {
		if value, exists := payload[key]; exists && value != nil {
			changes[key] = value
		}
	}
	for _, key := range []string{"aliases", "enum_values", "examples"} {
		if _, exists := payload[key]; exists {
			changes[key] = stringSlice(payload[key])
		}
	}
	return changes
}

func decodeIdentity(payload map[string]any) Identity {
	return Identity{ActorID: stringValue(payload["actor_id"]), ClientID: stringValue(payload["client_id"])}
}

func stringValue(value any) string {
	text, _ := value.(string)
	return strings.TrimSpace(text)
}

func stringWithDefault(value any, fallback string) string {
	if text := stringValue(value); text != "" {
		return text
	}
	return fallback
}

func boolValue(value any) bool {
	flag, _ := value.(bool)
	return flag
}

func optionalFloat(value any) *float64 {
	switch typed := value.(type) {
	case float64:
		return &typed
	case int:
		converted := float64(typed)
		return &converted
	default:
		return nil
	}
}

func intValue(value any) int {
	switch typed := value.(type) {
	case float64:
		return int(typed)
	case int:
		return typed
	default:
		return 0
	}
}

func stringSlice(value any) []string {
	switch typed := value.(type) {
	case []string:
		result := make([]string, 0, len(typed))
		for _, item := range typed {
			if text := strings.TrimSpace(item); text != "" {
				result = append(result, text)
			}
		}
		return result
	case []any:
		result := make([]string, 0, len(typed))
		for _, item := range typed {
			if text := stringValue(item); text != "" {
				result = append(result, text)
			}
		}
		return result
	default:
		return []string{}
	}
}

func mapValue(value any) map[string]any {
	result, _ := value.(map[string]any)
	return result
}
