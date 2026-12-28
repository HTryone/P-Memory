package server

import (
	"context"
	"fmt"
	"net/http"
	"net/url"
	"strings"

	memstore "github.com/HTryone/P-Memory/go/internal/store"
)

const defaultDomain = "general"

type DomainScope struct {
	State             string
	ScopeDomain       string
	VisibleDomains    []string
	DefaultDomain     string
	WorkspacePath     string
	WorkspaceKey      string
	WorkspaceSource   string
	BindingDomain     string
	CandidateDomain   string
	ExplicitDomain    string
	AllowedDomains    []string
	AllowedWorkspaces []string
}

type nativeStoreProvider interface {
	NativeStore() *memstore.Store
}

func (handler *Handler) nativeStore() *memstore.Store {
	if provider, ok := handler.store.(nativeStoreProvider); ok {
		return provider.NativeStore()
	}
	return nil
}

func decodeWorkspaceHeader(value string) string {
	decoded, err := url.QueryUnescape(strings.TrimSpace(value))
	if err != nil {
		return strings.TrimSpace(value)
	}
	return decoded
}

func headerValue(headers http.Header, name string) string {
	return strings.TrimSpace(headers.Get(name))
}

func visibleValue(visible []string) any {
	if visible == nil {
		return nil
	}
	result := make([]string, len(visible))
	copy(result, visible)
	return result
}

func nullableString(value string) any {
	if strings.TrimSpace(value) == "" {
		return nil
	}
	return value
}

func (scope *DomainScope) snapshot() map[string]any {
	var defaultWrite any
	if scope.ScopeDomain != "" {
		defaultWrite = scope.ScopeDomain
	}
	writePolicy := "explicit_required"
	if scope.ScopeDomain != "" {
		writePolicy = "bound_default"
	}
	return map[string]any{
		"state":                          scope.State,
		"scoped":                         scope.State == "bound" || scope.State == "explicit",
		"workspace_path":                 nullableString(scope.WorkspacePath),
		"workspace_key":                  nullableString(scope.WorkspaceKey),
		"workspace_source":               nullableString(scope.WorkspaceSource),
		"binding_domain":                 nullableString(scope.BindingDomain),
		"candidate_domain":               nullableString(scope.CandidateDomain),
		"explicit_domain":                nullableString(scope.ExplicitDomain),
		"visible_domains":                visibleValue(scope.VisibleDomains),
		"default_write_domain":           defaultWrite,
		"write_requires_explicit_domain": scope.State == "unbound" || scope.State == "unscoped",
		"write_policy":                   writePolicy,
	}
}

func (scope *DomainScope) details(requireBind bool) map[string]any {
	details := map[string]any{
		"state":            scope.State,
		"workspace_path":   nullableString(scope.WorkspacePath),
		"binding_domain":   nullableString(scope.BindingDomain),
		"candidate_domain": nullableString(scope.CandidateDomain),
		"visible_domains":  visibleValue(scope.VisibleDomains),
	}
	if scope.WorkspacePath != "" {
		suggested := scope.CandidateDomain
		if suggested == "" {
			suggested = memstore.SuggestWorkspaceDomain(scope.WorkspacePath, nil)
		}
		args := map[string]any{
			"workspace": scope.WorkspacePath, "domain": suggested, "domain_name": suggested,
			"domain_description": "Workspace " + scope.WorkspacePath,
			"reason":             "Bind workspace to its business domain",
		}
		details["suggested_tool"] = "memory_bind_workspace"
		details["suggested_arguments"] = args
		details["suggested_command"] = fmt.Sprintf(`memory_bind_workspace(workspace=%q, domain=%q)`, scope.WorkspacePath, suggested)
		details["suggested_rest_command"] = fmt.Sprintf(`POST /api/workspaces/bind {"workspace":%q,"domain":%q}`, scope.WorkspacePath, suggested)
	} else if requireBind {
		details["suggested_header"] = "X-P-Memory-Workspace: <URL-encoded absolute workspace path>"
		details["suggested_command"] = "memory_get_scope(workspace=<absolute cwd>) then POST /api/workspaces/bind"
	}
	return details
}

func (scope *DomainScope) forbidden(domain string) error {
	visible := scope.VisibleDomains
	if visible == nil {
		visible = []string{defaultDomain}
	}
	return &storeErrorShape{
		Code: "FORBIDDEN", Status: http.StatusForbidden,
		Message: fmt.Sprintf("Domain '%s' is outside the current workspace scope. Visible domains: %s.",
			domain, strings.Join(visible, ", ")),
	}
}

func (scope *DomainScope) requireWorkspaceUnbound() error {
	return &storeErrorShape{
		Code: "WORKSPACE_UNBOUND", Status: http.StatusConflict,
		Message: "This workspace is not bound to a business domain. Bind it before business reads or writes; " +
			"only explicitly targeted general memories are available while unbound.",
		Details: scope.details(true),
	}
}

func (scope *DomainScope) requireScope() error {
	return &storeErrorShape{
		Code: "DOMAIN_SCOPE_REQUIRED", Status: http.StatusConflict,
		Message: "A workspace binding or explicit domain is required. Implicit writes to general are no longer allowed; pass domain=\"general\" for cross-project notes, X-P-Memory-Domain, or bind the workspace first.",
		Details: scope.details(true),
	}
}

func normalizeScopeDomain(raw string) (string, error) {
	if strings.TrimSpace(raw) == "" {
		return "", nil
	}
	normalized, err := memstore.NormalizeDomain(raw)
	if err != nil {
		return "", &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: err.Error()}
	}
	return normalized, nil
}

func containsString(items []string, wanted string) bool {
	for _, item := range items {
		if item == wanted {
			return true
		}
	}
	return false
}

func (scope *DomainScope) readFilter(explicitDomain string) (string, []string, error) {
	chosen, err := normalizeScopeDomain(explicitDomain)
	if err != nil {
		return "", nil, err
	}
	if scope.State == "unscoped" {
		visible := scope.VisibleDomains
		if chosen != "" {
			if visible != nil && !containsString(visible, chosen) {
				return "", nil, scope.forbidden(chosen)
			}
			return chosen, nil, nil
		}
		return "", visible, nil
	}
	visible := scope.VisibleDomains
	if visible == nil {
		visible = []string{defaultDomain}
	}
	if scope.State == "unbound" {
		if chosen == "" {
			return "", []string{defaultDomain}, nil
		}
		if chosen != defaultDomain {
			return "", nil, scope.requireWorkspaceUnbound()
		}
		return chosen, nil, nil
	}
	if chosen != "" {
		if !containsString(visible, chosen) {
			return "", nil, scope.forbidden(chosen)
		}
		return chosen, nil, nil
	}
	return "", visible, nil
}

func (scope *DomainScope) writeDomain(explicitDomain string) (string, error) {
	chosen, err := normalizeScopeDomain(explicitDomain)
	if err != nil {
		return "", err
	}
	if scope.State == "unscoped" {
		if chosen == "" {
			return "", scope.requireScope()
		}
		if scope.VisibleDomains != nil && !containsString(scope.VisibleDomains, chosen) {
			return "", scope.forbidden(chosen)
		}
		return chosen, nil
	}
	if scope.State == "unbound" {
		if chosen == defaultDomain {
			return defaultDomain, nil
		}
		return "", scope.requireWorkspaceUnbound()
	}
	visible := scope.VisibleDomains
	if visible == nil {
		visible = []string{defaultDomain}
	}
	target := chosen
	if target == "" {
		target = scope.ScopeDomain
	}
	if target == "" {
		return "", scope.requireScope()
	}
	if !containsString(visible, target) {
		return "", scope.forbidden(target)
	}
	return target, nil
}

func (scope *DomainScope) proposeDomain(explicitDomain string) (string, error) {
	chosen, err := normalizeScopeDomain(explicitDomain)
	if err != nil {
		return "", err
	}
	if scope.State == "unscoped" {
		if chosen == "" {
			return "", scope.requireScope()
		}
		if scope.VisibleDomains != nil && !containsString(scope.VisibleDomains, chosen) {
			return "", scope.forbidden(chosen)
		}
		return chosen, nil
	}
	if scope.State == "unbound" {
		if chosen == defaultDomain {
			return defaultDomain, nil
		}
		return "", scope.requireWorkspaceUnbound()
	}
	visible := scope.VisibleDomains
	if visible == nil {
		visible = []string{defaultDomain}
	}
	target := chosen
	if target == "" {
		target = scope.ScopeDomain
	}
	if target == "" {
		return "", scope.requireScope()
	}
	if !containsString(visible, target) {
		if scope.State == "bound" {
			return "", &storeErrorShape{
				Code: "WORKSPACE_ALREADY_BOUND", Status: http.StatusConflict,
				Message: fmt.Sprintf("Workspace is already bound to '%s'. Rebind it with memory_bind_workspace before proposing another business domain.", scope.BindingDomain),
				Details: scope.details(false),
			}
		}
		return "", scope.forbidden(target)
	}
	return target, nil
}

func (scope *DomainScope) canSeeDomain(domain string) bool {
	chosen, err := memstore.NormalizeDomain(domain)
	if err != nil {
		return false
	}
	if scope.State == "unscoped" {
		if scope.VisibleDomains == nil {
			return true
		}
		return containsString(scope.VisibleDomains, chosen)
	}
	if scope.State == "unbound" {
		return chosen == defaultDomain
	}
	visible := scope.VisibleDomains
	if visible == nil {
		visible = []string{defaultDomain}
	}
	return containsString(visible, chosen)
}

func (scope *DomainScope) assertDomainVisible(domain string) error {
	if !scope.canSeeDomain(domain) {
		return scope.forbidden(domain)
	}
	return nil
}

func (handler *Handler) resolveScope(request *http.Request, principal Principal, workspaceOverride string) (*DomainScope, error) {
	native := handler.nativeStore()
	allowedDomains := make([]string, 0, len(principal.AllowedDomains))
	for _, item := range principal.AllowedDomains {
		if text := strings.TrimSpace(item); text != "" {
			allowedDomains = append(allowedDomains, text)
		}
	}
	allowedWorkspaces := make([]string, 0, len(principal.AllowedWorkspaces))
	for _, item := range principal.AllowedWorkspaces {
		if text := strings.TrimSpace(item); text != "" {
			allowedWorkspaces = append(allowedWorkspaces, text)
		}
	}
	restrictVisible := func(base []string) ([]string, error) {
		if len(allowedDomains) == 0 {
			return base, nil
		}
		allowed := make(map[string]struct{}, len(allowedDomains))
		ordered := make([]string, 0, len(allowedDomains))
		for _, item := range allowedDomains {
			normalized, err := memstore.NormalizeDomain(item)
			if err != nil {
				continue
			}
			if _, exists := allowed[normalized]; exists {
				continue
			}
			allowed[normalized] = struct{}{}
			ordered = append(ordered, normalized)
		}
		if base == nil {
			if len(ordered) == 0 {
				return nil, &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
					Message: "This API key has no allowed domains within the current workspace or request scope."}
			}
			return ordered, nil
		}
		result := make([]string, 0, len(base))
		for _, item := range base {
			if _, ok := allowed[item]; ok {
				result = append(result, item)
			}
		}
		if len(result) == 0 {
			return nil, &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
				Message: "This API key has no allowed domains within the current workspace or request scope."}
		}
		return result, nil
	}

	explicit, err := normalizeScopeDomain(headerValue(request.Header, "X-P-Memory-Domain"))
	if err != nil {
		return nil, err
	}
	workspaceRaw := strings.TrimSpace(workspaceOverride)
	workspaceSource := ""
	if workspaceRaw != "" {
		workspaceSource = "tool_argument"
	} else if header := headerValue(request.Header, "X-P-Memory-Workspace"); header != "" {
		workspaceRaw = decodeWorkspaceHeader(header)
		workspaceSource = "request_header"
	}

	scope := &DomainScope{
		ExplicitDomain: explicit, AllowedDomains: allowedDomains, AllowedWorkspaces: allowedWorkspaces,
	}
	var normalizedPath memstore.WorkspacePath
	var binding map[string]any
	if workspaceRaw != "" {
		normalizedPath, err = memstore.NormalizeWorkspacePath(workspaceRaw)
		if err != nil {
			return nil, &storeErrorShape{
				Code: "WORKSPACE_INVALID", Status: http.StatusUnprocessableEntity,
				Message: "workspace must be an absolute path (plain in tool arguments or URL-encoded in the header).",
				Details: map[string]any{"workspace": workspaceRaw},
			}
		}
		scope.WorkspacePath = normalizedPath.Path
		scope.WorkspaceKey = normalizedPath.Key
		scope.WorkspaceSource = workspaceSource
		if native != nil {
			binding, err = native.FindWorkspaceBinding(normalizedPath.Key)
			if err != nil {
				return nil, err
			}
		}
		if binding == nil {
			var existing []string
			if native != nil && explicit == "" {
				if domains, listErr := native.ListDomains(true); listErr == nil {
					for _, item := range domains {
						existing = append(existing, stringValue(item["domain"]))
					}
				}
			}
			scope.CandidateDomain = memstore.SuggestWorkspaceDomain(normalizedPath.Path, existing)
		}
	}

	if len(allowedWorkspaces) > 0 {
		if scope.WorkspacePath == "" {
			return nil, &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
				Message: "This API key is restricted to specific workspaces; provide an absolute workspace path or use a workspace-bound MCP bridge."}
		}
		allowed := false
		for _, allowedPath := range allowedWorkspaces {
			base, baseErr := memstore.NormalizeWorkspacePath(allowedPath)
			if baseErr != nil || base.Windows != normalizedPath.Windows {
				continue
			}
			if memstore.WorkspaceIsWithin(normalizedPath.Key, base.Key, base.Separator) {
				allowed = true
				break
			}
		}
		if !allowed {
			return nil, &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
				Message: fmt.Sprintf("Workspace '%s' is outside the workspaces allowed for this API key.", scope.WorkspacePath)}
		}
	}

	if explicit != "" && binding != nil {
		bindingDomain := stringValue(binding["domain"])
		if bindingDomain != "" && explicit != bindingDomain {
			return nil, &storeErrorShape{
				Code: "WORKSPACE_DOMAIN_MISMATCH", Status: http.StatusConflict,
				Message: fmt.Sprintf("Explicit domain '%s' conflicts with workspace binding '%s'.", explicit, bindingDomain),
				Details: map[string]any{
					"workspace_path": scope.WorkspacePath, "explicit_domain": explicit, "binding_domain": bindingDomain,
				},
			}
		}
	}

	if binding != nil {
		domain := stringValue(binding["domain"])
		visible, restrictErr := restrictVisible([]string{domain, defaultDomain})
		if restrictErr != nil {
			return nil, restrictErr
		}
		scope.State = "bound"
		scope.ScopeDomain = domain
		scope.DefaultDomain = domain
		scope.BindingDomain = domain
		scope.VisibleDomains = visible
		return scope, nil
	}
	if explicit != "" {
		visible, restrictErr := restrictVisible([]string{explicit, defaultDomain})
		if restrictErr != nil {
			return nil, restrictErr
		}
		scope.State = "explicit"
		scope.ScopeDomain = explicit
		scope.DefaultDomain = explicit
		scope.VisibleDomains = visible
		return scope, nil
	}
	if scope.WorkspacePath != "" {
		visible, restrictErr := restrictVisible([]string{defaultDomain})
		if restrictErr != nil {
			return nil, restrictErr
		}
		scope.State = "unbound"
		scope.VisibleDomains = visible
		return scope, nil
	}
	var visible []string
	if len(allowedDomains) > 0 {
		visible, err = restrictVisible(nil)
		if err != nil {
			return nil, err
		}
	} else if !principalHasScope(principal, "admin") {
		visible = []string{defaultDomain}
	}
	scope.State = "unscoped"
	scope.VisibleDomains = visible
	return scope, nil
}

func applyScopeHeaders(writer http.ResponseWriter, scope *DomainScope) {
	if scope == nil {
		return
	}
	writer.Header().Set("X-P-Memory-Scope-State", scope.State)
	if scope.BindingDomain != "" {
		writer.Header().Set("X-P-Memory-Workspace-Binding", scope.BindingDomain)
	}
	if scope.ScopeDomain != "" {
		writer.Header().Set("X-P-Memory-Write-Domain", scope.ScopeDomain)
	}
	if scope.VisibleDomains != nil {
		writer.Header().Set("X-P-Memory-Visible-Domains", strings.Join(scope.VisibleDomains, ","))
	}
	if scope.WorkspacePath != "" {
		writer.Header().Set("X-P-Memory-Workspace", url.QueryEscape(scope.WorkspacePath))
	}
}

func (handler *Handler) scopeFor(writer http.ResponseWriter, request *http.Request, principal Principal, workspace string) (*DomainScope, error) {
	scope, err := handler.resolveScope(request, principal, workspace)
	if err != nil {
		return nil, err
	}
	applyScopeHeaders(writer, scope)
	return scope, nil
}

func (handler *Handler) memoryVisible(ctx context.Context, scope *DomainScope, memoryID string) (map[string]any, error) {
	memory, err := handler.store.GetMemory(ctx, memoryID, false)
	if err != nil {
		return nil, err
	}
	if err := scope.assertDomainVisible(stringValue(memory["domain"])); err != nil {
		return nil, err
	}
	return memory, nil
}

func (handler *Handler) sourceVisible(ctx context.Context, scope *DomainScope, sourceID string) error {
	if native := handler.nativeStore(); native != nil {
		domains, found, err := native.SourceVisibilityDomains(sourceID)
		if err != nil {
			return err
		}
		if !found {
			return nil
		}
		if len(domains) == 0 {
			if scope.State == "unscoped" && scope.VisibleDomains == nil {
				return nil
			}
			return &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
				Message: fmt.Sprintf("Source '%s' is outside the current workspace scope.", sourceID)}
		}
		for _, domain := range domains {
			if scope.canSeeDomain(domain) {
				return nil
			}
		}
		return &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden,
			Message: fmt.Sprintf("Source '%s' is outside the current workspace scope.", sourceID)}
	}
	source, err := handler.store.GetSource(ctx, sourceID)
	if err != nil {
		return err
	}
	if domain := stringValue(source["domain"]); domain != "" {
		return scope.assertDomainVisible(domain)
	}
	return nil
}

func (handler *Handler) credentialVisible(scope *DomainScope, secretID string) (map[string]any, error) {
	native := handler.nativeStore()
	if native == nil {
		return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
	}
	metadata, err := native.GetCredentialMetadata(secretID)
	if err != nil {
		return nil, err
	}
	if err := scope.assertDomainVisible(stringValue(metadata["domain"])); err != nil {
		return nil, err
	}
	return metadata, nil
}

func (handler *Handler) termVisible(scope *DomainScope, termID string) error {
	native := handler.nativeStore()
	if native == nil {
		return nil
	}
	domain, err := native.TermDomain(termID)
	if err != nil {
		if err == memstore.ErrNotFound {
			return nil
		}
		return err
	}
	return scope.assertDomainVisible(domain)
}
