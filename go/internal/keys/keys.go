package keys

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	memstore "github.com/HTryone/P-Memory/go/internal/store"
)

var validScopes = map[string]struct{}{
	"read": {}, "write_candidate": {}, "propose_term": {},
	"manage_memory": {}, "manage_vocabulary": {},
	"read_secrets": {}, "manage_secrets": {}, "admin": {},
}

type Record struct {
	KeyID             string   `json:"key_id"`
	Label             string   `json:"label"`
	ClientID          string   `json:"client_id"`
	Scopes            []string `json:"scopes"`
	AllowedDomains    []string `json:"allowed_domains"`
	AllowedWorkspaces []string `json:"allowed_workspaces"`
	KeyHash           string   `json:"key_hash"`
	CreatedAt         string   `json:"created_at"`
	RevokedAt         *string  `json:"revoked_at"`
	LastUsedAt        *string  `json:"last_used_at"`
}

type document struct {
	Version int               `json:"version"`
	Keys    map[string]Record `json:"keys"`
}

type Manager struct {
	path string
	mu   sync.Mutex
}

func NewManager(path string) *Manager {
	if strings.TrimSpace(path) == "" {
		return nil
	}
	return &Manager{path: path}
}

func (manager *Manager) load() (document, error) {
	result := document{Version: 1, Keys: map[string]Record{}}
	raw, err := os.ReadFile(filepath.Clean(manager.path))
	if errors.Is(err, os.ErrNotExist) {
		return result, nil
	}
	if err != nil {
		return document{}, err
	}
	if err := json.Unmarshal(raw, &result); err != nil {
		return document{}, fmt.Errorf("issued-key registry is unreadable: %w", err)
	}
	if result.Keys == nil {
		result.Keys = map[string]Record{}
	}
	if result.Version == 0 {
		result.Version = 1
	}
	return result, nil
}

func (manager *Manager) save(doc document) error {
	if err := os.MkdirAll(filepath.Dir(manager.path), 0o700); err != nil {
		return err
	}
	payload, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return err
	}
	temporary := fmt.Sprintf("%s.%d.tmp", manager.path, os.Getpid())
	if err := os.WriteFile(temporary, payload, 0o600); err != nil {
		return err
	}
	if err := os.Rename(temporary, manager.path); err != nil {
		_ = os.Remove(temporary)
		return err
	}
	return nil
}

func publicRecord(record Record) map[string]any {
	return map[string]any{
		"key_id": record.KeyID, "label": record.Label, "client_id": record.ClientID,
		"scopes": record.Scopes, "allowed_domains": record.AllowedDomains,
		"allowed_workspaces": record.AllowedWorkspaces, "created_at": record.CreatedAt,
		"revoked_at": record.RevokedAt, "last_used_at": record.LastUsedAt,
	}
}

func (manager *Manager) List() ([]map[string]any, error) {
	manager.mu.Lock()
	defer manager.mu.Unlock()
	doc, err := manager.load()
	if err != nil {
		return nil, err
	}
	result := make([]map[string]any, 0, len(doc.Keys))
	for _, record := range doc.Keys {
		result = append(result, publicRecord(record))
	}
	return result, nil
}

func cleanScopes(scopes []string) ([]string, error) {
	seen := map[string]struct{}{}
	result := make([]string, 0, len(scopes))
	for _, scope := range scopes {
		normalized := strings.ToLower(strings.TrimSpace(scope))
		if normalized == "" {
			continue
		}
		if _, ok := validScopes[normalized]; !ok {
			return nil, fmt.Errorf("invalid scope: %s", normalized)
		}
		if _, exists := seen[normalized]; exists {
			continue
		}
		seen[normalized] = struct{}{}
		result = append(result, normalized)
	}
	if len(result) == 0 {
		result = []string{"read"}
	}
	return result, nil
}

func (manager *Manager) Issue(label string, scopes []string, clientID string, allowedDomains, allowedWorkspaces []string) (string, map[string]any, error) {
	cleanLabel := strings.TrimSpace(label)
	if cleanLabel == "" {
		cleanLabel = "Unlabeled key"
	}
	cleanScopes, err := cleanScopes(scopes)
	if err != nil {
		return "", nil, err
	}
	domains := make([]string, 0, len(allowedDomains))
	for _, item := range allowedDomains {
		text := strings.TrimSpace(item)
		if text == "" {
			continue
		}
		normalized, err := memstore.NormalizeDomain(text)
		if err != nil {
			return "", nil, fmt.Errorf("invalid allowed domain '%s': %w", text, err)
		}
		if !contains(domains, normalized) {
			domains = append(domains, normalized)
		}
	}
	workspaces := make([]string, 0, len(allowedWorkspaces))
	for _, item := range allowedWorkspaces {
		text := strings.TrimSpace(item)
		if text == "" {
			continue
		}
		normalized, err := memstore.NormalizeWorkspacePath(text)
		if err != nil {
			return "", nil, fmt.Errorf("invalid allowed workspace '%s': %w", text, err)
		}
		if !contains(workspaces, normalized.Path) {
			workspaces = append(workspaces, normalized.Path)
		}
	}
	random := make([]byte, 32)
	if _, err := rand.Read(random); err != nil {
		return "", nil, err
	}
	rawKey := "pm_" + base64.RawURLEncoding.EncodeToString(random)
	sum := sha256.Sum256([]byte(rawKey))
	keyHash := hex.EncodeToString(sum[:])
	idBytes := make([]byte, 8)
	if _, err := rand.Read(idBytes); err != nil {
		return "", nil, err
	}
	record := Record{
		KeyID: "key_" + hex.EncodeToString(idBytes), Label: cleanLabel,
		ClientID: firstNonEmpty(clientID, "unspecified"), Scopes: cleanScopes,
		AllowedDomains: domains, AllowedWorkspaces: workspaces, KeyHash: keyHash,
		CreatedAt: time.Now().UTC().Format(time.RFC3339Nano),
	}
	manager.mu.Lock()
	defer manager.mu.Unlock()
	doc, err := manager.load()
	if err != nil {
		return "", nil, err
	}
	doc.Keys[keyHash] = record
	if err := manager.save(doc); err != nil {
		return "", nil, err
	}
	return rawKey, publicRecord(record), nil
}

func (manager *Manager) Revoke(keyID string) (map[string]any, error) {
	manager.mu.Lock()
	defer manager.mu.Unlock()
	doc, err := manager.load()
	if err != nil {
		return nil, err
	}
	for hash, record := range doc.Keys {
		if record.KeyID != keyID {
			continue
		}
		if record.RevokedAt == nil {
			timestamp := time.Now().UTC().Format(time.RFC3339Nano)
			record.RevokedAt = &timestamp
			doc.Keys[hash] = record
			if err := manager.save(doc); err != nil {
				return nil, err
			}
		}
		return publicRecord(record), nil
	}
	return nil, &memstore.StoreError{Code: "NOT_FOUND", Status: 404, Message: "API key not found."}
}

func contains(items []string, wanted string) bool {
	for _, item := range items {
		if item == wanted {
			return true
		}
	}
	return false
}

func firstNonEmpty(values ...string) string {
	for _, value := range values {
		if text := strings.TrimSpace(value); text != "" {
			return text
		}
	}
	return ""
}
