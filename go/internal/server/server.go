package server

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/HTryone/P-Memory/go/internal/config"
	"github.com/HTryone/P-Memory/go/internal/keys"
	memstore "github.com/HTryone/P-Memory/go/internal/store"
	"github.com/HTryone/P-Memory/go/internal/version"
)

type Handler struct {
	settings  config.Settings
	proxy     *httputil.ReverseProxy
	logger    *slog.Logger
	started   time.Time
	store     Store
	keys      *keys.Manager
	authorize func(string, string) (Principal, bool, error)
}

type Principal struct {
	KeyID             string
	ClientID          string
	Label             string
	Scopes            []string
	AllowedDomains    []string
	AllowedWorkspaces []string
}

var scopeGrants = map[string][]string{
	"read":              {"read"},
	"propose_term":      {"propose_term", "read"},
	"write_candidate":   {"write_candidate", "propose_term", "read"},
	"manage_memory":     {"manage_memory", "read"},
	"manage_vocabulary": {"manage_vocabulary", "propose_term", "read"},
	"read_secrets":      {"read_secrets", "read"},
	"manage_secrets":    {"manage_secrets", "read_secrets", "read"},
	"admin": {
		"read", "write_candidate", "propose_term", "manage_memory",
		"manage_vocabulary", "read_secrets", "manage_secrets", "admin",
	},
}

func effectiveScopes(scopes []string) []string {
	seen := make(map[string]struct{})
	for _, scope := range scopes {
		for _, granted := range scopeGrants[scope] {
			seen[granted] = struct{}{}
		}
	}
	result := make([]string, 0, len(seen))
	for scope := range seen {
		result = append(result, scope)
	}
	return result
}

func New(settings config.Settings, logger *slog.Logger) http.Handler {
	return NewWithStore(settings, logger, nil)
}

func NewWithStore(settings config.Settings, logger *slog.Logger, store Store) http.Handler {
	upstream, err := url.Parse(settings.UpstreamURL)
	if err != nil {
		panic(fmt.Sprintf("invalid upstream URL: %v", err))
	}
	proxy := httputil.NewSingleHostReverseProxy(upstream)
	proxy.Director = func(request *http.Request) {
		target := *upstream
		target.Path = strings.TrimSuffix(upstream.Path, "/") + request.URL.Path
		target.RawQuery = request.URL.RawQuery
		request.URL = &target
		request.Host = upstream.Host
		forwardedFor := request.Header.Get("X-Forwarded-For")
		clientHost := ""
		if request.RemoteAddr != "" {
			if host, _, err := net.SplitHostPort(request.RemoteAddr); err == nil {
				clientHost = host
			} else {
				clientHost = request.RemoteAddr
			}
		}
		if forwardedFor != "" && clientHost != "" {
			request.Header.Set("X-Forwarded-For", forwardedFor+", "+clientHost)
		} else if clientHost != "" {
			request.Header.Set("X-Forwarded-For", clientHost)
		}
		request.Header.Set("X-Forwarded-Proto", request.URL.Scheme)
	}
	proxy.ErrorHandler = func(writer http.ResponseWriter, request *http.Request, err error) {
		logger.Error("upstream request failed", "method", request.Method, "path", request.URL.Path, "error", err)
		writeJSON(writer, http.StatusBadGateway, map[string]any{
			"error": map[string]any{
				"code":    "UPSTREAM_UNAVAILABLE",
				"message": "the legacy P-Memory upstream is not reachable",
			},
		})
	}
	handler := &Handler{
		settings: settings,
		proxy:    proxy,
		logger:   logger,
		started:  time.Now().UTC(),
		store:    store,
		keys:     keys.NewManager(settings.IssuedKeysFile),
	}
	handler.authorize = func(key, scope string) (Principal, bool, error) {
		if key == "" {
			return Principal{}, false, nil
		}
		matched := false
		granted := []string{}
		for candidate, scopes := range settings.Scopes {
			if subtle.ConstantTimeCompare([]byte(key), []byte(candidate)) == 1 {
				matched = true
				granted = append(granted, scopes...)
				break
			}
		}
		if !matched && settings.ReadKey != "" &&
			subtle.ConstantTimeCompare([]byte(key), []byte(settings.ReadKey)) == 1 {
			matched = true
			granted = []string{"admin"}
		}
		if !matched && settings.IssuedKeysFile != "" {
			if principal, ok := authenticateIssuedKey(settings.IssuedKeysFile, key); ok {
				matched = true
				effective := effectiveScopes(principal.Scopes)
				allowed := false
				for _, item := range effective {
					if item == scope {
						allowed = true
						break
					}
				}
				principal.Scopes = effective
				return principal, allowed, nil
			}
		}
		if !matched {
			return Principal{}, false, nil
		}
		effective := effectiveScopes(granted)
		allowed := false
		for _, item := range effective {
			if item == scope {
				allowed = true
				break
			}
		}
		sum := sha256.Sum256([]byte(key))
		return Principal{
			KeyID: "key_" + fmt.Sprintf("%x", sum[:8]), ClientID: "go-client", Scopes: effective,
		}, allowed, nil
	}
	return handler
}

type issuedKeyRecord struct {
	KeyID             string   `json:"key_id"`
	Label             string   `json:"label"`
	ClientID          string   `json:"client_id"`
	Scopes            []string `json:"scopes"`
	AllowedDomains    []string `json:"allowed_domains"`
	AllowedWorkspaces []string `json:"allowed_workspaces"`
	RevokedAt         any      `json:"revoked_at"`
}

type issuedKeyDocument struct {
	Keys map[string]issuedKeyRecord `json:"keys"`
}

func authenticateIssuedKey(path, rawKey string) (Principal, bool) {
	raw, err := os.ReadFile(filepath.Clean(path))
	if err != nil {
		return Principal{}, false
	}
	var document issuedKeyDocument
	if err := json.Unmarshal(raw, &document); err != nil {
		return Principal{}, false
	}
	sum := sha256.Sum256([]byte(rawKey))
	record, ok := document.Keys[hex.EncodeToString(sum[:])]
	if !ok || record.RevokedAt != nil {
		return Principal{}, false
	}
	if len(record.Scopes) == 0 {
		return Principal{}, false
	}
	valid := true
	for _, scope := range record.Scopes {
		if _, ok := scopeGrants[scope]; !ok {
			valid = false
			break
		}
	}
	if !valid {
		return Principal{}, false
	}
	keyID := record.KeyID
	if keyID == "" {
		keyID = "key_" + hex.EncodeToString(sum[:8])
	}
	clientID := record.ClientID
	if clientID == "" {
		clientID = "unspecified"
	}
	return Principal{
		KeyID: keyID, ClientID: clientID, Label: record.Label,
		Scopes: record.Scopes, AllowedDomains: record.AllowedDomains,
		AllowedWorkspaces: record.AllowedWorkspaces,
	}, true
}

func (handler *Handler) WithStore(store Store) *Handler {
	handler.store = store
	return handler
}

func (handler *Handler) proxiedResponse(writer http.ResponseWriter, request *http.Request) {
	buffer := &bufferedWriter{ResponseWriter: writer, status: http.StatusOK}
	handler.proxy.ServeHTTP(buffer, request)
	if !buffer.wroteHeader {
		writer.WriteHeader(buffer.status)
	}
}

type bufferedWriter struct {
	http.ResponseWriter
	status      int
	wroteHeader bool
}

func (writer *bufferedWriter) WriteHeader(status int) {
	if writer.wroteHeader {
		return
	}
	writer.status = status
	writer.wroteHeader = true
	writer.ResponseWriter.WriteHeader(status)
}

func (writer *bufferedWriter) Write(payload []byte) (int, error) {
	if !writer.wroteHeader {
		writer.WriteHeader(http.StatusOK)
	}
	return writer.ResponseWriter.Write(payload)
}

func (writer *bufferedWriter) Flush() {
	if flusher, ok := writer.ResponseWriter.(http.Flusher); ok {
		if !writer.wroteHeader {
			writer.WriteHeader(http.StatusOK)
		}
		flusher.Flush()
	}
}

func (writer *bufferedWriter) Unwrap() http.ResponseWriter {
	return writer.ResponseWriter
}

func (handler *Handler) ServeHTTP(writer http.ResponseWriter, request *http.Request) {
	started := time.Now()
	if handler.store != nil {
		writer.Header().Set("X-PMemory-Go", "native-go")
	} else {
		writer.Header().Set("X-PMemory-Go", "migration-phase-3")
	}
	defer func() {
		elapsed := time.Since(started).Milliseconds()
		writer.Header().Set("X-Response-Time-Ms", strconv.FormatInt(elapsed, 10))
	}()
	writer.Header().Set("X-Content-Type-Options", "nosniff")
	writer.Header().Set("X-Frame-Options", "DENY")
	writer.Header().Set("Referrer-Policy", "no-referrer")
	if strings.HasPrefix(request.URL.Path, "/api/credentials") {
		writer.Header().Set("Cache-Control", "no-store")
		writer.Header().Set("Pragma", "no-cache")
	}

	switch {
	case request.Method == http.MethodGet && request.URL.Path == "/healthz":
		handler.handleHealth(writer)
	case request.Method == http.MethodGet && request.URL.Path == "/api/protocol":
		handler.handleProtocol(writer)
	case request.Method == http.MethodGet && request.URL.Path == "/api/migration/plan":
		handler.handlePlan(writer)
	case request.Method == http.MethodGet && request.URL.Path == "/api/vector/capabilities":
		handler.handleVectorCapabilities(writer)
	case handler.store != nil && handler.handleNativeRead(writer, request):
		return
	case handler.store != nil && handler.handleNativeWrite(writer, request):
		return
	case handler.store != nil && handler.handleWorkspaceRoute(writer, request):
		return
	case handler.store != nil && handler.handleCredentialRoute(writer, request):
		return
	case handler.store != nil && handler.handleAdminRoute(writer, request):
		return
	case handler.store != nil && handler.handleMCP(writer, request):
		return
	case handler.store != nil && isProxied(request.URL.Path):
		writeJSON(writer, http.StatusNotFound, map[string]any{
			"error": map[string]any{"code": "NOT_FOUND", "message": "route not found"},
		})
	case handler.store == nil && isNativeReadPath(request.URL.Path):
		handler.proxyIfNeeded(writer, request)
	case isProxied(request.URL.Path):
		handler.proxyIfNeeded(writer, request)
	default:
		writeJSON(writer, http.StatusNotFound, map[string]any{
			"error": map[string]any{"code": "NOT_FOUND", "message": "route not found"},
		})
	}
}

func (handler *Handler) proxyIfNeeded(writer http.ResponseWriter, request *http.Request) {
	request.Header.Set("X-PMemory-Go-Proxy", "migration-phase-3")
	handler.proxiedResponse(writer, request)
}

func isNativeReadPath(path string) bool {
	if strings.HasPrefix(path, "/api/memories/") || strings.HasPrefix(path, "/api/instructions/") ||
		strings.HasPrefix(path, "/api/sources/") {
		return true
	}
	switch path {
	case "/api/health", "/api/search", "/api/memories", "/api/closeouts", "/api/vocabulary",
		"/api/vocabulary/proposals", "/api/bootstrap", "/api/first-read", "/api/scope",
		"/api/sources", "/api/conflicts", "/api/clients", "/api/audit", "/api/instructions",
		"/api/mcp-rest-map":
		return true
	default:
		return false
	}
}

func (handler *Handler) handleNativeRead(writer http.ResponseWriter, request *http.Request) bool {
	isSearchPost := request.Method == http.MethodPost && request.URL.Path == "/api/search"
	if (request.Method != http.MethodGet && !isSearchPost) || !isNativeReadPath(request.URL.Path) {
		return false
	}
	principal, authenticated, allowed := handler.authorized(request, "read")
	if !authenticated {
		writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
		return true
	}
	if !allowed {
		writeError(writer, http.StatusForbidden, "FORBIDDEN", "Scope 'read' is required for this operation.", nil)
		return true
	}
	ctx := request.Context()
	var (
		result any
		err    error
		scope  *DomainScope
	)
	query := request.URL.Query()
	searchPayload := map[string]any{}
	if isSearchPost {
		var decodeErr error
		searchPayload, decodeErr = decodeJSONObject(request)
		if decodeErr != nil {
			writeError(writer, http.StatusBadRequest, "VALIDATION_ERROR", decodeErr.Error(), nil)
			return true
		}
	}
	switch {
	case request.URL.Path == "/api/health":
		result, err = handler.store.Health(ctx)
	case request.URL.Path == "/api/mcp-rest-map":
		mappings := make([]map[string]any, 0, len(mcpRESTEndpoints))
		for _, spec := range mcpToolSpecs() {
			mappings = append(mappings, map[string]any{
				"mcp_tool": spec.Name, "permission": spec.Permission,
				"rest_endpoint": mcpRESTEndpoints[spec.Name],
			})
		}
		result = map[string]any{"count": len(mappings), "mappings": mappings}
	case request.URL.Path == "/api/search":
		workspace := firstNonEmpty(stringValue(searchPayload["workspace"]), query.Get("workspace"))
		scope, err = handler.scopeFor(writer, request, principal, workspace)
		if err != nil {
			break
		}
		explicitDomain := firstNonEmpty(stringValue(searchPayload["domain"]), query.Get("domain"))
		domain, domains, filterErr := scope.readFilter(explicitDomain)
		if filterErr != nil {
			err = filterErr
			break
		}
		if isSearchPost {
			result, err = handler.store.Search(ctx, StoreQuery{
				Query: stringValue(searchPayload["query"]), Domain: domain,
				Domains: domains, Category: stringValue(searchPayload["category"]),
				Type: stringValue(searchPayload["type"]), Status: stringWithDefault(searchPayload["status"], "ACTIVE"),
				Entity: stringValue(searchPayload["entity"]), Tag: stringValue(searchPayload["tag"]),
				ValidFrom: stringValue(searchPayload["valid_from"]), ValidUntil: stringValue(searchPayload["valid_until"]),
				AsOf: stringValue(searchPayload["as_of"]), IncludeExpired: boolValue(searchPayload["include_expired"]),
				IncludeCloseouts: boolValue(searchPayload["include_closeouts"]), Cursor: stringValue(searchPayload["cursor"]),
				Limit: intValue(searchPayload["limit"]), Detail: boolValue(searchPayload["detail"]),
			})
		} else {
			result, err = handler.store.Search(ctx, StoreQuery{
				Query: query.Get("query"), Domain: domain, Domains: domains,
				Category: query.Get("category"), Type: query.Get("type"), Status: stringWithDefault(query.Get("status"), "ACTIVE"),
				Entity: query.Get("entity"), Tag: query.Get("tag"), Limit: queryInt(query.Get("limit"), 20),
				Detail:    queryBool(query.Get("detail")),
				ValidFrom: query.Get("valid_from"), ValidUntil: query.Get("valid_until"),
				AsOf: query.Get("as_of"), IncludeExpired: queryBool(query.Get("include_expired")),
				IncludeCloseouts: queryBool(query.Get("include_closeouts")), Cursor: query.Get("cursor"),
			})
		}
	case request.URL.Path == "/api/memories":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		domain, domains, filterErr := scope.readFilter(query.Get("domain"))
		if filterErr != nil {
			err = filterErr
			break
		}
		result, err = handler.store.ListMemories(ctx, StoreQuery{
			Domain: domain, Domains: domains, Category: query.Get("category"),
			Type: query.Get("type"), Status: query.Get("status"), Entity: query.Get("entity"),
			Tag: query.Get("tag"), ValidFrom: query.Get("valid_from"), ValidUntil: query.Get("valid_until"),
			AsOf: query.Get("as_of"), IncludeExpired: queryBool(query.Get("include_expired")),
			Limit: queryInt(query.Get("limit"), 20), Detail: queryBool(query.Get("detail")),
		})
	case strings.HasPrefix(request.URL.Path, "/api/memories/"):
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		rest := strings.TrimPrefix(request.URL.Path, "/api/memories/")
		switch {
		case strings.HasSuffix(rest, "/history") && len(rest) > len("/history"):
			memoryID := strings.TrimSuffix(rest, "/history")
			if _, visibleErr := handler.memoryVisible(ctx, scope, memoryID); visibleErr != nil {
				err = visibleErr
				break
			}
			result, err = handler.store.History(ctx, memoryID)
		case strings.HasSuffix(rest, "/detail") && len(rest) > len("/detail"):
			memoryID := strings.TrimSuffix(rest, "/detail")
			if _, visibleErr := handler.memoryVisible(ctx, scope, memoryID); visibleErr != nil {
				err = visibleErr
				break
			}
			result, err = handler.store.GetMemory(ctx, memoryID, true)
		default:
			if strings.Contains(rest, "/") {
				return false
			}
			_, err = handler.memoryVisible(ctx, scope, rest)
			if err == nil {
				result, err = handler.store.GetMemory(ctx, rest, queryBool(query.Get("detail")))
			}
		}
	case strings.HasPrefix(request.URL.Path, "/api/sources/"):
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		sourceID := strings.TrimPrefix(request.URL.Path, "/api/sources/")
		if err = handler.sourceVisible(ctx, scope, sourceID); err == nil {
			result, err = handler.store.GetSource(ctx, sourceID)
		}
	case request.URL.Path == "/api/sources":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		_, domains, filterErr := scope.readFilter(query.Get("domain"))
		if filterErr != nil {
			err = filterErr
			break
		}
		limit := queryInt(query.Get("limit"), 100)
		if limit < 1 {
			limit = 1
		}
		if limit > 500 {
			limit = 500
		}
		result, err = handler.store.ListSources(ctx, limit, domains)
	case request.URL.Path == "/api/conflicts":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		_, domains, filterErr := scope.readFilter(query.Get("domain"))
		if filterErr != nil {
			err = filterErr
			break
		}
		result, err = handler.store.ListConflicts(ctx, stringWithDefault(query.Get("status"), "OPEN"), 100, domains)
	case request.URL.Path == "/api/clients":
		if !principalHasScope(principal, "admin") {
			err = &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
				Message: "Scope 'admin' is required for this operation."}
			break
		}
		result, err = handler.store.ListClients(ctx)
	case request.URL.Path == "/api/audit":
		if !principalHasScope(principal, "admin") {
			err = &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
				Message: "Scope 'admin' is required for this operation."}
			break
		}
		limit := queryInt(query.Get("limit"), 200)
		if limit > 1000 {
			limit = 1000
		}
		result, err = handler.store.ListAudit(ctx, limit)
	case request.URL.Path == "/api/closeouts":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		mode := stringWithDefault(query.Get("scope"), "visible")
		var domain string
		var domains []string
		if mode == "all" {
			if !principalHasScope(principal, "admin") {
				err = &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
					Message: "Cross-domain closeout timeline requires the admin scope; use scope=visible otherwise."}
				break
			}
			domain = query.Get("domain")
		} else {
			if mode != "visible" {
				err = &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: "scope must be visible or all."}
				break
			}
			domain, domains, err = scope.readFilter(query.Get("domain"))
			if err != nil {
				break
			}
		}
		result, err = handler.store.ListCloseouts(ctx, CloseoutQuery{
			Domain: domain, Domains: domains, Limit: queryInt(query.Get("limit"), 20),
			Before: query.Get("before"), Query: query.Get("q"),
		})
		if err == nil {
			if payload, ok := result.(map[string]any); ok {
				payload["scope_mode"] = mode
				payload["read_only"] = true
				payload["workspace_scope"] = scope.snapshot()
			}
		}
	case request.URL.Path == "/api/vocabulary":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		domain, domains, filterErr := scope.readFilter(query.Get("domain"))
		if filterErr != nil {
			err = filterErr
			break
		}
		result, err = handler.store.ListVocabulary(ctx, VocabularyQuery{
			Domain: domain, Domains: domains, Dimension: query.Get("dimension"),
			Status: stringWithDefault(query.Get("status"), "ACTIVE"), Category: query.Get("category"),
			Limit: queryInt(query.Get("limit"), 100),
		})
	case request.URL.Path == "/api/vocabulary/proposals":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		domain, domains, filterErr := scope.readFilter(query.Get("domain"))
		if filterErr != nil {
			err = filterErr
			break
		}
		result, err = handler.store.ListVocabulary(ctx, VocabularyQuery{
			Domain: domain, Domains: domains, Status: stringWithDefault(query.Get("status"), "PENDING"),
		})
	case request.URL.Path == "/api/bootstrap":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		payload := map[string]any{"domains": scope.VisibleDomains}
		clientID := firstNonEmpty(request.Header.Get("X-Client-Id"), principal.ClientID)
		payload["client_id"] = clientID
		payload["service_url"] = requestBaseURL(request)
		payload["client_keys_file"] = defaultClientKeysFile(handler.settings.IssuedKeysFile)
		lite := strings.EqualFold(query.Get("profile"), "lite") || queryBool(query.Get("lite"))
		if lite {
			payload["compact_limit"] = 5
			payload["compact_max_bytes"] = 2000
			payload["vocab_max_bytes"] = 1
		}
		result, err = handler.store.Bootstrap(ctx, payload)
		if err == nil {
			if payload, ok := result.(map[string]any); ok {
				permissions := mcpPermissions(principal)
				permissions["client_id"] = clientID
				payload["permissions"] = permissions
				payload["client_id"] = clientID
				payload["domain_scope"] = scope.snapshot()
				if lite {
					applyBootstrapLite(payload)
				}
			}
		}
	case request.URL.Path == "/api/first-read":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err != nil {
			break
		}
		limit := queryInt(query.Get("limit"), 5)
		result, err = handler.store.Bootstrap(ctx, map[string]any{"compact_limit": limit, "domains": scope.VisibleDomains})
		if err == nil {
			if payload, ok := result.(map[string]any); ok {
				result = map[string]any{
					"compact_index":      payload["compact_index"],
					"vocabulary_version": payload["vocabulary_version"],
					"domain_scope":       scope.snapshot(),
				}
			}
		}
	case request.URL.Path == "/api/scope":
		scope, err = handler.scopeFor(writer, request, principal, query.Get("workspace"))
		if err == nil {
			result = scope.snapshot()
		}
	case request.URL.Path == "/api/instructions":
		result, err = handler.store.ListInstructions(ctx)
	case strings.HasPrefix(request.URL.Path, "/api/instructions/"):
		rest := strings.TrimPrefix(request.URL.Path, "/api/instructions/")
		if strings.HasSuffix(rest, "/history") && len(rest) > len("/history") {
			docKey := strings.TrimSuffix(rest, "/history")
			result, err = handler.store.InstructionHistory(ctx, docKey, queryBool(query.Get("include_content")))
			break
		}
		doc, docErr := handler.store.GetInstruction(ctx, rest)
		if docErr != nil {
			err = docErr
			break
		}
		result = hydrateInstructionDoc(doc, clientID(request, principal))
	default:
		return false
	}
	if err != nil {
		handler.writeStoreError(writer, err)
		return true
	}
	writeJSON(writer, http.StatusOK, result)
	return true
}

func (handler *Handler) authorizedRead(writer http.ResponseWriter, request *http.Request) bool {
	_, authenticated, allowed := handler.authorized(request, "read")
	if !authenticated {
		writeError(writer, http.StatusUnauthorized, "UNAUTHORIZED", "A valid API key is required.", nil)
		return false
	}
	if !allowed {
		writeError(writer, http.StatusForbidden, "FORBIDDEN", "Scope 'read' is required for this operation.", nil)
		return false
	}
	return true
}

func apiKey(request *http.Request) string {
	authorization := request.Header.Get("Authorization")
	if strings.HasPrefix(authorization, "Bearer ") {
		return strings.TrimSpace(strings.TrimPrefix(authorization, "Bearer "))
	}
	return strings.TrimSpace(request.Header.Get("X-API-Key"))
}

func (handler *Handler) writeStoreError(writer http.ResponseWriter, err error) {
	shape := asStoreError(err)
	if shape.Code == "STORE_ERROR" {
		handler.logger.Error("native store request failed", "error", err)
		writeError(writer, shape.Status, shape.Code, "Native store request failed.", nil)
		return
	}
	writeError(writer, shape.Status, shape.Code, shape.Message, shape.Details)
}

type storeErrorShape struct {
	Code    string
	Status  int
	Message string
	Details any
}

func (err *storeErrorShape) Error() string { return err.Message }

func (err *storeErrorShape) ErrorCode() (string, int, string, any) {
	return err.Code, err.Status, err.Message, err.Details
}

func asStoreError(err error) *storeErrorShape {
	if err == nil {
		return nil
	}
	if typed, ok := err.(interface {
		ErrorCode() (string, int, string, any)
	}); ok {
		code, status, message, details := typed.ErrorCode()
		return &storeErrorShape{Code: code, Status: status, Message: message, Details: details}
	}
	if errors.Is(err, context.Canceled) {
		return &storeErrorShape{Code: "REQUEST_CANCELED", Status: http.StatusRequestTimeout, Message: "request canceled"}
	}
	if errors.Is(err, memstore.ErrNotFound) {
		return &storeErrorShape{Code: "NOT_FOUND", Status: http.StatusNotFound, Message: "resource not found"}
	}
	if errors.Is(err, memstore.ErrReadOnlyStore) {
		return &storeErrorShape{Code: "READ_ONLY_STORE", Status: http.StatusForbidden, Message: "native store is read-only"}
	}
	return &storeErrorShape{Code: "STORE_ERROR", Status: http.StatusInternalServerError, Message: err.Error()}
}

func queryInt(value string, fallback int) int {
	parsed, err := strconv.Atoi(value)
	if err != nil || parsed <= 0 {
		return fallback
	}
	return parsed
}

func queryBool(value string) bool {
	return strings.EqualFold(value, "true") || value == "1"
}

func requestBaseURL(request *http.Request) string {
	scheme := "http"
	if request.TLS != nil {
		scheme = "https"
	} else if forwarded := strings.TrimSpace(request.Header.Get("X-Forwarded-Proto")); forwarded != "" {
		scheme = strings.Split(forwarded, ",")[0]
	}
	host := strings.TrimSpace(request.Host)
	if host == "" {
		host = "127.0.0.1:8787"
	}
	return scheme + "://" + host
}

func isProxied(path string) bool {
	return path == "/mcp" || path == "/mcp/messages" || strings.HasPrefix(path, "/api/")
}

func (handler *Handler) handleHealth(writer http.ResponseWriter) {
	mode := "legacy-proxy"
	if handler.store != nil {
		mode = "native-go"
	}
	writeJSON(writer, http.StatusOK, map[string]any{
		"status":         "ok",
		"service":        "P-Memory",
		"version":        version.Version,
		"mode":           mode,
		"storage":        "sqlite",
		"vector_mode":    string(handler.settings.Vector.Mode),
		"uptime_seconds": int(time.Since(handler.started).Seconds()),
	})
}

func (handler *Handler) handleProtocol(writer http.ResponseWriter) {
	mode := "legacy-proxy"
	if handler.store != nil {
		mode = "native-go"
	}
	writeJSON(writer, http.StatusOK, map[string]any{
		"system":           "P-Memory",
		"component":        mode,
		"version":          version.Version,
		"protocol_version": version.ProtocolVersion,
		"schema_version":   strconv.Itoa(version.SchemaVersion),
		"compatibility":    "native Go SQLite store",
		"tools":            mcpToolDefinitions(),
	})
}

func (handler *Handler) handleVectorCapabilities(writer http.ResponseWriter) {
	writeJSON(writer, http.StatusOK, map[string]any{
		"mode":        string(handler.settings.Vector.Mode),
		"implemented": false,
		"reserved":    true,
		"model":       handler.settings.Vector.Model,
		"dimension":   handler.settings.Vector.Dimension,
		"message":     "embedding and ANN retrieval are reserved but disabled",
	})
}

func (handler *Handler) handlePlan(writer http.ResponseWriter) {
	writeJSON(writer, http.StatusOK, migrationPlan())
}

func migrationPlan() map[string]any {
	return map[string]any{
		"phases": []map[string]any{
			{
				"id":     "phase-1",
				"status": "implemented",
				"name":   "Go compatibility service",
				"details": []string{
					"single Go binary",
					"local health, protocol, migration plan and vector capability endpoints",
					"native REST /api/* and MCP endpoints with optional legacy proxy fallback when no store is configured",
				},
			},
			{
				"id":     "phase-2",
				"status": "implemented",
				"name":   "SQLite-compatible store",
				"details": []string{
					"read current schema and FTS5 search contract",
					"implement domain scope, auth and bootstrap",
					"keep SQLite as the authoritative store",
				},
			},
			{
				"id":     "phase-3",
				"status": "implemented",
				"name":   "MCP and REST parity",
				"details": []string{
					"port candidate writes, closeout logs, vocabulary, credentials, workspaces and maintenance",
					"native Go MCP stdio bridge and HTTP MCP transport",
				},
			},
			{
				"id":     "phase-4",
				"status": "planned",
				"name":   "Vector sidecar interface",
				"details": []string{
					"/embed and /search contract only in this phase",
					"vector index is a rebuildable derivative of SQLite data",
					"scope and permission filtering happens before vector recall",
				},
			},
			{
				"id":     "phase-5",
				"status": "implemented",
				"name":   "Server and desktop rollout",
				"details": []string{
					"build windows/amd64 and linux/amd64 binaries",
					"ship server/local deployment scripts",
					"pure Go server, backup/restore CLI and production cutover",
				},
			},
		},
		"vector": map[string]any{
			"current":           "reserved-disabled",
			"recommended_model": "bge-small-zh-v1.5",
			"upgrade_model":     "bge-m3",
			"deployment":        "server or workstation sidecar; desktop/mobile cache only",
		},
	}
}

func writeJSON(writer http.ResponseWriter, status int, payload any) {
	writer.Header().Set("Content-Type", "application/json; charset=utf-8")
	writer.Header().Set("X-PMemory-Version", version.Version)
	writer.WriteHeader(status)
	encoder := json.NewEncoder(writer)
	encoder.SetEscapeHTML(false)
	_ = encoder.Encode(payload)
}

func writeError(writer http.ResponseWriter, status int, code, message string, details any) {
	writeJSON(writer, status, map[string]any{
		"error": map[string]any{"code": code, "message": message, "details": details},
	})
}
