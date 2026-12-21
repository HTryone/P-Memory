package store

import (
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"path"
	"regexp"
	"strings"

	"golang.org/x/text/unicode/norm"
)

type WorkspacePath struct {
	Path      string `json:"path"`
	Key       string `json:"key"`
	Separator string `json:"separator"`
	Windows   bool   `json:"windows"`
}

type WorkspaceBindRequest struct {
	WorkspacePath     string
	Domain            string
	DomainName        string
	DomainDescription string
	Force             bool
	Reason            string
	Identity          WriteIdentity
}

var (
	windowsAbsoluteRE = regexp.MustCompile(`^(?:[A-Za-z]:[\\/]|\\\\|//)`)
	domainFragmentRE  = regexp.MustCompile(`[^a-z0-9_-]+`)
)

func NormalizeWorkspacePath(raw string) (WorkspacePath, error) {
	text := strings.TrimSpace(norm.NFKC.String(raw))
	text = strings.Trim(text, `"'`)
	if text == "" {
		return WorkspacePath{}, &StoreError{Code: "WORKSPACE_INVALID", Status: 422, Message: "workspace path is empty"}
	}
	if windowsAbsoluteRE.MatchString(text) {
		normalized := normalizeWindowsPath(text)
		drive := normalized[:2]
		if len(normalized) < 3 || (normalized[2] != '\\' && normalized[2] != '/') {
			if !strings.HasPrefix(normalized, `\\`) {
				return WorkspacePath{}, &StoreError{Code: "WORKSPACE_INVALID", Status: 422, Message: "workspace path must be absolute"}
			}
		}
		if !strings.HasPrefix(normalized, `\\`) && !(len(drive) == 2 && drive[1] == ':' &&
			(len(normalized) == 3 && normalized[2] == '\\')) {
			if len(normalized) < 3 || normalized[2] != '\\' {
				return WorkspacePath{}, &StoreError{Code: "WORKSPACE_INVALID", Status: 422, Message: "workspace path must be absolute"}
			}
		}
		key := strings.ToLower(strings.ReplaceAll(normalized, "/", `\`))
		if len(key) > 3 && strings.HasSuffix(key, `\`) {
			key = strings.TrimRight(key, `\`)
		}
		return WorkspacePath{Path: normalized, Key: key, Separator: `\`, Windows: true}, nil
	}
	if !strings.HasPrefix(text, "/") && !strings.HasPrefix(text, `\`) {
		return WorkspacePath{}, &StoreError{Code: "WORKSPACE_INVALID", Status: 422, Message: "workspace path must be absolute"}
	}
	normalized := path.Clean(strings.ReplaceAll(text, `\`, "/"))
	key := strings.TrimRight(normalized, "/")
	if key == "" {
		key = "/"
	}
	return WorkspacePath{Path: normalized, Key: key, Separator: "/", Windows: false}, nil
}

func normalizeWindowsPath(text string) string {
	slashes := strings.ReplaceAll(text, `\`, "/")
	if strings.HasPrefix(slashes, "//") {
		rest := strings.TrimLeft(slashes, "/")
		cleaned := path.Clean("/" + rest)
		return `\\` + strings.ReplaceAll(strings.TrimPrefix(cleaned, "/"), "/", `\`)
	}
	drive := slashes[:2]
	rest := slashes[2:]
	if rest == "" {
		rest = "/"
	}
	if !strings.HasPrefix(rest, "/") {
		rest = "/" + rest
	}
	cleaned := path.Clean(rest)
	return drive + strings.ReplaceAll(cleaned, "/", `\`)
}

func WorkspaceIsWithin(candidateKey, baseKey, separator string) bool {
	if candidateKey == baseKey {
		return true
	}
	prefix := baseKey
	if !strings.HasSuffix(prefix, separator) {
		prefix += separator
	}
	return strings.HasPrefix(candidateKey, prefix)
}

func SuggestWorkspaceDomain(workspacePath string, existingDomains []string) string {
	normalized, err := NormalizeWorkspacePath(workspacePath)
	if err != nil {
		return "workspace"
	}
	display := strings.TrimRight(strings.ReplaceAll(normalized.Path, `\`, "/"), "/")
	base := path.Base(display)
	parent := path.Base(path.Dir(display))
	if base == "." || base == "/" {
		base = "workspace"
	}
	clean := func(value string) string {
		text := strings.ToLower(norm.NFKC.String(value))
		text = domainFragmentRE.ReplaceAllString(text, "-")
		text = strings.Trim(text, "-_")
		if text == "" || text[0] < 'a' || text[0] > 'z' {
			if text == "" {
				text = "workspace"
			} else {
				text = "workspace-" + text
			}
		}
		if len(text) > 40 {
			text = text[:40]
		}
		text = strings.Trim(text, "-_")
		if text == "" {
			return "workspace"
		}
		return text
	}
	occupied := map[string]struct{}{}
	for _, value := range existingDomains {
		if cleaned := strings.ToLower(strings.TrimSpace(value)); cleaned != "" {
			occupied[cleaned] = struct{}{}
		}
	}
	usable := func(value string) bool {
		if !domainRE.MatchString(value) || value == "general" {
			return false
		}
		_, exists := occupied[value]
		return !exists
	}
	baseCandidate := clean(base)
	candidates := make([]string, 0, 5)
	if baseCandidate != "workspace" && (baseCandidate != "p-memory" || parent == "." || parent == "/") {
		candidates = append(candidates, baseCandidate)
	}
	if parent != "." && parent != "/" && parent != "" {
		candidates = append(candidates, clean(parent+"-"+base))
		candidates = append(candidates, clean(parent+"-"+baseCandidate))
	}
	candidates = append(candidates, clean("workspace-"+base))
	candidates = append(candidates, clean(base+"-workspace"))
	for _, candidate := range candidates {
		if usable(candidate) {
			return candidate
		}
	}
	sum := sha256.Sum256([]byte(normalized.Key))
	digest := hex.EncodeToString(sum[:])
	stem := clean(base)
	if stem == "general" || stem == "workspace" {
		stem = "workspace"
	}
	for _, length := range []int{6, 8, 12, 40} {
		suffix := "-" + digest[:length]
		prefix := stem
		if len(prefix) > 40-len(suffix) {
			prefix = prefix[:40-len(suffix)]
		}
		prefix = strings.Trim(prefix, "-_")
		if prefix == "" {
			prefix = "workspace"
		}
		candidate := prefix + suffix
		if usable(candidate) {
			return candidate
		}
	}
	return "workspace-" + digest[:32]
}

func workspaceBindingPayload(row workspaceBindingRow) map[string]any {
	separator := "/"
	if strings.Contains(row.WorkspacePath, `\`) || (len(row.WorkspacePath) >= 2 && row.WorkspacePath[1] == ':') {
		separator = `\`
	}
	return map[string]any{
		"workspace_key": row.WorkspaceKey, "workspace_path": row.WorkspacePath,
		"separator": separator, "domain": row.DomainID, "active": row.Active == 1,
		"created_at": row.CreatedAt, "updated_at": row.UpdatedAt,
		"created_by": row.CreatedBy, "updated_by": row.UpdatedBy,
	}
}

type workspaceBindingRow struct {
	WorkspaceKey, WorkspacePath, DomainID      string
	Active                                     int
	CreatedAt, UpdatedAt, CreatedBy, UpdatedBy string
}

func scanWorkspaceBinding(row scanner) (workspaceBindingRow, error) {
	var item workspaceBindingRow
	err := row.Scan(&item.WorkspaceKey, &item.WorkspacePath, &item.DomainID, &item.Active,
		&item.CreatedAt, &item.UpdatedAt, &item.CreatedBy, &item.UpdatedBy)
	return item, err
}

func (s *Store) FindWorkspaceBinding(workspaceKey string) (map[string]any, error) {
	rows, err := s.db.Query(`SELECT workspace_key, workspace_path, domain_id, active,
		created_at, updated_at, created_by, updated_by
		FROM workspace_bindings WHERE active = 1`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var best *workspaceBindingRow
	for rows.Next() {
		item, err := scanWorkspaceBinding(rows)
		if err != nil {
			return nil, err
		}
		separator := "/"
		if strings.Contains(item.WorkspacePath, `\`) {
			separator = `\`
		}
		if WorkspaceIsWithin(workspaceKey, item.WorkspaceKey, separator) {
			if best == nil || len(item.WorkspaceKey) > len(best.WorkspaceKey) {
				copy := item
				best = &copy
			}
		}
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if best == nil {
		return nil, nil
	}
	return workspaceBindingPayload(*best), nil
}

func (s *Store) ListWorkspaceBindings(includeInactive bool) ([]map[string]any, error) {
	query := `SELECT workspace_key, workspace_path, domain_id, active,
		created_at, updated_at, created_by, updated_by FROM workspace_bindings`
	if !includeInactive {
		query += ` WHERE active = 1`
	}
	query += ` ORDER BY workspace_key`
	rows, err := s.db.Query(query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		item, err := scanWorkspaceBinding(rows)
		if err != nil {
			return nil, err
		}
		result = append(result, workspaceBindingPayload(item))
	}
	return result, rows.Err()
}

func (s *Store) ListDomains(includePending bool) ([]map[string]any, error) {
	return s.listVocabDomains(includePending)
}

func (s *Store) ValidateWorkspaceBinding(workspacePath, domain string, force bool) (map[string]any, error) {
	normalized, err := NormalizeWorkspacePath(workspacePath)
	if err != nil {
		return nil, err
	}
	domainID, err := normalizeDomain(domain)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	if domainID == "general" {
		return nil, &StoreError{
			Code: "WORKSPACE_GENERAL_FORBIDDEN", Status: 422,
			Message: "A workspace cannot be bound to general; general remains the shared cross-business domain.",
			Details: map[string]any{"domain": domainID},
		}
	}
	var row workspaceBindingRow
	err = s.db.QueryRow(`SELECT workspace_key, workspace_path, domain_id, active,
		created_at, updated_at, created_by, updated_by
		FROM workspace_bindings WHERE workspace_key = ?`, normalized.Key).Scan(
		&row.WorkspaceKey, &row.WorkspacePath, &row.DomainID, &row.Active,
		&row.CreatedAt, &row.UpdatedAt, &row.CreatedBy, &row.UpdatedBy)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	if err == nil && row.Active == 1 && row.DomainID != domainID && !force {
		return nil, &StoreError{
			Code: "WORKSPACE_ALREADY_BOUND", Status: 409,
			Message: fmt.Sprintf("Workspace is already bound to '%s'. Use force=true only for an intentional rebind.", row.DomainID),
			Details: map[string]any{
				"workspace_path": normalized.Path, "existing_domain": row.DomainID,
				"requested_domain": domainID,
			},
		}
	}
	return map[string]any{"workspace": normalized, "domain": domainID}, nil
}

func (s *Store) BindWorkspace(request WorkspaceBindRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	validated, err := s.ValidateWorkspaceBinding(request.WorkspacePath, request.Domain, request.Force)
	if err != nil {
		return nil, err
	}
	normalized, _ := validated["workspace"].(WorkspacePath)
	domainID, _ := validated["domain"].(string)
	if domainID != "general" {
		if _, err := s.CreateDomain(map[string]any{
			"domain": domainID, "name": request.DomainName, "description": request.DomainDescription,
			"actor_id": request.Identity.ActorID, "client_id": request.Identity.ClientID,
		}); err != nil {
			return nil, err
		}
	}
	timestamp := nowISO()
	var current workspaceBindingRow
	currentErr := s.db.QueryRow(`SELECT workspace_key, workspace_path, domain_id, active,
		created_at, updated_at, created_by, updated_by
		FROM workspace_bindings WHERE workspace_key = ?`, normalized.Key).Scan(
		&current.WorkspaceKey, &current.WorkspacePath, &current.DomainID, &current.Active,
		&current.CreatedAt, &current.UpdatedAt, &current.CreatedBy, &current.UpdatedBy)
	if currentErr != nil && !errors.Is(currentErr, sql.ErrNoRows) {
		return nil, currentErr
	}
	previousDomain := any(nil)
	alreadyBound := false
	if currentErr == nil {
		previousDomain = current.DomainID
		alreadyBound = current.Active == 1 && current.DomainID == domainID
	}
	_, err = s.db.Exec(`INSERT INTO workspace_bindings
		(workspace_key, workspace_path, domain_id, active, created_at, updated_at, created_by, updated_by)
		VALUES (?, ?, ?, 1, ?, ?, ?, ?)
		ON CONFLICT(workspace_key) DO UPDATE SET workspace_path=excluded.workspace_path,
			domain_id=excluded.domain_id, active=1, updated_at=excluded.updated_at,
			updated_by=excluded.updated_by`,
		normalized.Key, normalized.Path, domainID, timestamp, timestamp,
		request.Identity.ActorID, request.Identity.ActorID)
	if err != nil {
		return nil, err
	}
	action := "workspace.bind"
	if currentErr == nil && current.DomainID != domainID {
		action = "workspace.rebind"
	}
	s.audit(request.Identity, action, "workspace", normalized.Key, 201, map[string]any{
		"workspace_path": normalized.Path, "previous_domain": previousDomain,
		"domain": domainID, "force": request.Force, "reason": request.Reason,
	})
	saved, err := scanWorkspaceBinding(s.db.QueryRow(`SELECT workspace_key, workspace_path, domain_id, active,
		created_at, updated_at, created_by, updated_by
		FROM workspace_bindings WHERE workspace_key = ?`, normalized.Key))
	if err != nil {
		return nil, err
	}
	payload := workspaceBindingPayload(saved)
	payload["already_bound"] = alreadyBound
	payload["previous_domain"] = previousDomain
	return payload, nil
}

func (s *Store) UnbindWorkspace(workspacePath, reason string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	normalized, err := NormalizeWorkspacePath(workspacePath)
	if err != nil {
		return nil, err
	}
	var current workspaceBindingRow
	err = s.db.QueryRow(`SELECT workspace_key, workspace_path, domain_id, active,
		created_at, updated_at, created_by, updated_by
		FROM workspace_bindings WHERE workspace_key = ?`, normalized.Key).Scan(
		&current.WorkspaceKey, &current.WorkspacePath, &current.DomainID, &current.Active,
		&current.CreatedAt, &current.UpdatedAt, &current.CreatedBy, &current.UpdatedBy)
	if errors.Is(err, sql.ErrNoRows) || (err == nil && current.Active != 1) {
		return nil, &StoreError{Code: "WORKSPACE_NOT_BOUND", Status: 404,
			Message: fmt.Sprintf("Active workspace binding not found for '%s'.", normalized.Path)}
	}
	if err != nil {
		return nil, err
	}
	timestamp := nowISO()
	if _, err := s.db.Exec(`UPDATE workspace_bindings SET active=0, updated_at=?, updated_by=?
		WHERE workspace_key=?`, timestamp, identity.ActorID, normalized.Key); err != nil {
		return nil, err
	}
	s.audit(identity, "workspace.unbind", "workspace", normalized.Key, 200, map[string]any{
		"workspace_path": normalized.Path, "previous_domain": current.DomainID, "reason": reason,
	})
	return map[string]any{
		"workspace_key": normalized.Key, "workspace_path": normalized.Path,
		"domain": current.DomainID, "active": false,
	}, nil
}
