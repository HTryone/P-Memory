package main

import (
	"bufio"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const (
	startMarker = "<!-- P-MEMORY:GLOBAL:START -->"
	endMarker   = "<!-- P-MEMORY:GLOBAL:END -->"
)

type installOptions struct {
	client       string
	target       string
	clientID     string
	serviceURL   string
	keyFile      string
	dryRun       bool
	provisionKey bool
	selfUpdate   bool
	syncKnown    bool
}

func runInstallClient(args []string) int {
	options := installOptions{}
	flags := flag.NewFlagSet("install-client", flag.ContinueOnError)
	flags.StringVar(&options.client, "client", "", "preset client target: codex, dsh or claude")
	flags.StringVar(&options.target, "target", "", "explicit global instruction file path")
	flags.StringVar(&options.clientID, "client-id", "codex-desktop", "client identity used for bootstrap verification")
	flags.StringVar(&options.serviceURL, "url", envOr("PMEMORY_URL", "http://127.0.0.1:8787"), "P-Memory service URL")
	flags.StringVar(&options.keyFile, "key-file", envOr("PMEMORY_KEY_FILE", filepath.Join(executableRoot(), ".secrets", "client-keys.txt")), "path to the local client key file")
	flags.BoolVar(&options.dryRun, "dry-run", false, "print the planned change without writing")
	flags.BoolVar(&options.provisionKey, "provision-key", false, "provision or replace the shared local-AI key when necessary")
	flags.BoolVar(&options.selfUpdate, "self-update", false, "resolve the target from client-id and update its managed block")
	flags.BoolVar(&options.syncKnown, "sync-known", false, "update all installed known client global instruction files")
	if err := flags.Parse(args); err != nil {
		return 2
	}
	if options.syncKnown && options.target != "" {
		fmt.Fprintln(os.Stderr, "INSTALL FAIL: --sync-known cannot be combined with --target")
		return 1
	}
	if options.syncKnown {
		failures := 0
		synced := 0
		seen := map[string]struct{}{}
		for _, name := range []string{"codex-desktop", "generic-ai", "claude-desktop"} {
			presetClient, target, err := resolvePreset(name)
			if err != nil {
				continue
			}
			identity := presetClient + "|" + normalizedPath(target)
			if _, exists := seen[identity]; exists {
				continue
			}
			seen[identity] = struct{}{}
			if _, statErr := os.Stat(target); statErr != nil {
				if _, parentErr := os.Stat(filepath.Dir(target)); parentErr != nil {
					continue
				}
			}
			synced++
			item := options
			item.clientID = presetClient
			item.target = target
			if err := installForTarget(item); err != nil {
				failures++
				fmt.Fprintf(os.Stderr, "FAILED client_id=%s target=%s reason=%v\n", presetClient, target, err)
			} else {
				fmt.Printf("OK client_id=%s target=%s\n", presetClient, target)
			}
		}
		if synced == 0 {
			fmt.Println("SKIP sync-known: no installed known client targets found")
		}
		if failures > 0 {
			return 1
		}
		return 0
	}
	if options.target == "" {
		presetName := options.client
		if presetName == "" {
			if options.selfUpdate {
				presetName = options.clientID
			} else {
				presetName = "codex"
			}
		}
		canonical, resolved, err := resolveSelfUpdateTarget(presetName)
		if err != nil {
			fmt.Fprintln(os.Stderr, "INSTALL FAIL:", err)
			return 1
		}
		if options.selfUpdate {
			options.clientID = canonical
		}
		options.target = resolved
	}
	if err := installForTarget(options); err != nil {
		fmt.Fprintln(os.Stderr, "INSTALL FAIL:", err)
		return 1
	}
	return 0
}

func installForTarget(options installOptions) error {
	key := loadClientKey(options.keyFile, options.clientID)
	if key == "" && options.provisionKey && !options.dryRun {
		var err error
		key, err = provisionSharedKey(options.keyFile, options.serviceURL)
		if err != nil {
			return err
		}
		fmt.Printf("PASS key: provisioned shared admin key for %s\n", options.clientID)
	}
	if key == "" {
		return fmt.Errorf("no API key available in %s", options.keyFile)
	}
	summary, bootstrap, err := fetchBootstrap(options.serviceURL, key, options.clientID)
	if err != nil && isUnauthorized(err) && options.provisionKey && !options.dryRun {
		key, provisionErr := provisionSharedKey(options.keyFile, options.serviceURL)
		if provisionErr != nil {
			return provisionErr
		}
		summary, bootstrap, err = fetchBootstrap(options.serviceURL, key, options.clientID)
		if err == nil {
			fmt.Printf("PASS key: replaced invalid key with shared admin key for %s\n", options.clientID)
		}
	}
	if err != nil {
		return err
	}
	globalDocument, ok := bootstrap["global_instructions"].(map[string]any)
	if !ok {
		return fmt.Errorf("bootstrap did not return global_instructions")
	}
	text := stringFromAny(globalDocument["text"])
	if strings.TrimSpace(text) == "" {
		return fmt.Errorf("bootstrap global_instructions text is empty")
	}
	block := buildManagedBlock(globalDocument, options.clientID, options.target)
	action, err := installManagedBlock(options.target, block, options.dryRun)
	if err != nil {
		return err
	}
	fmt.Printf("PASS verify: %s\n", summary)
	fmt.Printf("PASS install: %s (embedded %s v%d, %d chars)\n",
		action, stringFromAny(globalDocument["doc_key"]), intFromAny(globalDocument["version"]), len([]rune(text)))
	return nil
}

func resolvePreset(client string) (string, string, error) {
	home, _ := os.UserHomeDir()
	codexHome := envOr("CODEX_HOME", filepath.Join(home, ".codex"))
	dshHome := envOr("DSH_HOME", filepath.Join(home, ".dsh"))
	claudeHome := envOr("CLAUDE_CONFIG_DIR", filepath.Join(home, ".claude"))
	switch strings.ToLower(strings.TrimSpace(client)) {
	case "codex", "codex-desktop":
		return "codex-desktop", filepath.Join(codexHome, "AGENTS.md"), nil
	case "dsh", "generic-ai":
		return "generic-ai", filepath.Join(dshHome, "AGENTS.md"), nil
	case "claude", "claude-desktop":
		return "claude-desktop", filepath.Join(claudeHome, "CLAUDE.md"), nil
	default:
		return "", "", fmt.Errorf("unknown client preset %q; pass --target <path>", client)
	}
}

// resolveSelfUpdateTarget resolves a preset name or an arbitrary client_id (for example
// the shared "shared-ai" identity) to a concrete global rules file. Unknown client IDs
// are matched against existing managed blocks first so the generated command stays
// runnable without requiring --target on every call.
func resolveSelfUpdateTarget(client string) (string, string, error) {
	if canonical, target, err := resolvePreset(client); err == nil {
		return canonical, target, nil
	}
	needle := "--client-id " + strings.ToLower(strings.TrimSpace(client))
	var fallbackPreset, fallbackTarget string
	for _, name := range []string{"generic-ai", "codex-desktop", "claude-desktop"} {
		preset, target, err := resolvePreset(name)
		if err != nil {
			continue
		}
		raw, readErr := os.ReadFile(target)
		if readErr != nil {
			continue
		}
		if fallbackTarget == "" {
			fallbackPreset, fallbackTarget = preset, target
		}
		if strings.Contains(strings.ToLower(string(raw)), needle) {
			return preset, target, nil
		}
	}
	if fallbackTarget != "" {
		return fallbackPreset, fallbackTarget, nil
	}
	return "", "", fmt.Errorf("unknown client preset %q; pass --target <path>", client)
}

func buildManagedBlock(globalDocument map[string]any, clientID string, target string) string {
	checksum := stringFromAny(globalDocument["checksum"])
	if len(checksum) > 12 {
		checksum = checksum[:12]
	}
	if checksum == "" {
		checksum = "-"
	}
	command := "install-client --self-update --client-id " + clientID
	if strings.TrimSpace(target) != "" {
		command += ` --target "` + target + `"`
	}
	header := fmt.Sprintf("%s\n<!-- 由 P-Memory 记忆库自动生成：instruction_docs/%s v%d · sha256:%s · 更新请重跑 %s -->\n",
		startMarker, stringFromAny(globalDocument["doc_key"]), intFromAny(globalDocument["version"]), checksum, command)
	return header + strings.TrimSpace(stringFromAny(globalDocument["text"])) + "\n" + endMarker
}

func installManagedBlock(target, block string, dryRun bool) (string, error) {
	raw, err := os.ReadFile(target)
	if err != nil && !os.IsNotExist(err) {
		return "", err
	}
	hasBOM := len(raw) >= 3 && raw[0] == 0xEF && raw[1] == 0xBB && raw[2] == 0xBF
	existing := strings.TrimPrefix(string(raw), "\ufeff")
	existing = strings.ReplaceAll(existing, "\r\n", "\n")
	existing = strings.ReplaceAll(existing, "\r", "\n")
	lines := strings.Split(existing, "\n")
	startLines := make([]int, 0, 1)
	endLines := make([]int, 0, 1)
	for index, line := range lines {
		trimmed := strings.TrimSpace(line)
		if trimmed == startMarker {
			startLines = append(startLines, index)
		}
		if trimmed == endMarker {
			endLines = append(endLines, index)
		}
	}
	pattern := regexp.MustCompile(`(?ms)^` + regexp.QuoteMeta(startMarker) + `$.*?^` + regexp.QuoteMeta(endMarker) + `$`)
	var updated, action string
	switch {
	case len(startLines) == 0 && len(endLines) == 0:
		action = "inserted"
		if strings.TrimSpace(existing) == "" {
			updated = block + "\n"
		} else {
			updated = strings.TrimRight(existing, "\n") + "\n\n" + block + "\n"
		}
	case len(startLines) == 1 && len(endLines) == 1 && startLines[0] < endLines[0] && pattern.MatchString(existing):
		action = "updated"
		updated = pattern.ReplaceAllString(existing, block)
	default:
		return "", fmt.Errorf("invalid P-MEMORY managed block markers in %s; refusing to modify", target)
	}
	if updated == existing {
		return "unchanged: " + target, nil
	}
	if dryRun {
		return "would be " + action + ": " + target, nil
	}
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return "", err
	}
	if len(raw) > 0 {
		if err := os.WriteFile(target+".pmemory.bak", raw, 0o644); err != nil {
			return "", err
		}
	}
	payload := []byte(updated)
	if hasBOM {
		payload = append([]byte{0xEF, 0xBB, 0xBF}, payload...)
	}
	temporary := target + ".pmemory.tmp"
	if err := os.WriteFile(temporary, payload, 0o644); err != nil {
		return "", err
	}
	if err := os.Rename(temporary, target); err != nil {
		_ = os.Remove(temporary)
		return "", err
	}
	return action + ": " + target, nil
}

func fetchBootstrap(serviceURL, key, clientID string) (string, map[string]any, error) {
	base := strings.TrimRight(serviceURL, "/")
	healthResponse, err := http.Get(base + "/healthz")
	if err != nil {
		return "", nil, err
	}
	healthBody, _ := io.ReadAll(healthResponse.Body)
	healthResponse.Body.Close()
	if healthResponse.StatusCode != http.StatusOK {
		return "", nil, fmt.Errorf("healthz returned HTTP %d", healthResponse.StatusCode)
	}
	var health map[string]any
	if err := json.Unmarshal(healthBody, &health); err != nil {
		return "", nil, err
	}
	if stringFromAny(health["status"]) != "ok" {
		return "", nil, fmt.Errorf("healthz is not ok")
	}
	summary := fmt.Sprintf("healthz ok: %s %s", stringFromAny(health["service"]), stringFromAny(health["version"]))
	request, err := http.NewRequest(http.MethodGet, base+"/api/bootstrap", nil)
	if err != nil {
		return "", nil, err
	}
	request.Header.Set("X-API-Key", key)
	request.Header.Set("X-Client-Id", clientID)
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return "", nil, err
	}
	defer response.Body.Close()
	body, _ := io.ReadAll(response.Body)
	if response.StatusCode != http.StatusOK {
		return "", nil, &httpStatusError{status: response.StatusCode, body: string(body)}
	}
	var bootstrap map[string]any
	if err := json.Unmarshal(body, &bootstrap); err != nil {
		return "", nil, err
	}
	globalDocument, _ := bootstrap["global_instructions"].(map[string]any)
	summary += fmt.Sprintf(", bootstrap ok: compact_index=%d, global_instructions=v%d, instruction_docs=%d",
		intFromAny(bootstrap["compact_index_count"]), intFromAny(globalDocument["version"]), countSlice(bootstrap["instruction_docs"]))
	return summary, bootstrap, nil
}

type httpStatusError struct {
	status int
	body   string
}

func (err *httpStatusError) Error() string {
	return fmt.Sprintf("HTTP %d: %s", err.status, strings.TrimSpace(err.body))
}

func isUnauthorized(err error) bool {
	statusErr, ok := err.(*httpStatusError)
	return ok && statusErr.status == http.StatusUnauthorized
}

func loadClientKey(keyFile, clientID string) string {
	if envKey := strings.TrimSpace(os.Getenv("PMEMORY_API_KEY")); envKey != "" {
		return envKey
	}
	keys := map[string]string{}
	file, err := os.Open(keyFile)
	if err != nil {
		return ""
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		name, value, found := strings.Cut(strings.TrimSpace(scanner.Text()), "=")
		if !found {
			continue
		}
		value = strings.TrimSpace(value)
		if strings.HasPrefix(value, "pm_") {
			keys[strings.TrimSpace(name)] = value
		}
	}
	if value := keys["shared-ai"]; value != "" {
		return value
	}
	return keys[clientID]
}

type issuedKeyRegistry struct {
	Version int                       `json:"version"`
	Keys    map[string]issuedKeyEntry `json:"keys"`
}

type issuedKeyEntry struct {
	KeyID             string   `json:"key_id"`
	Label             string   `json:"label"`
	ClientID          string   `json:"client_id"`
	Scopes            []string `json:"scopes"`
	AllowedDomains    []string `json:"allowed_domains"`
	AllowedWorkspaces []string `json:"allowed_workspaces"`
	KeyHash           string   `json:"key_hash"`
	CreatedAt         string   `json:"created_at"`
	RevokedAt         any      `json:"revoked_at"`
	LastUsedAt        any      `json:"last_used_at"`
}

func provisionSharedKey(keyFile, serviceURL string) (string, error) {
	parsed, err := url.Parse(serviceURL)
	if err != nil {
		return "", err
	}
	host := strings.ToLower(parsed.Hostname())
	if host != "127.0.0.1" && host != "localhost" && host != "::1" {
		return "", fmt.Errorf("refusing to provision a local key for non-loopback URL %s", serviceURL)
	}
	registryPath := filepath.Join(filepath.Dir(keyFile), "issued-keys.json")
	registry := issuedKeyRegistry{Version: 1, Keys: map[string]issuedKeyEntry{}}
	if raw, readErr := os.ReadFile(registryPath); readErr == nil {
		if err := json.Unmarshal(raw, &registry); err != nil {
			return "", fmt.Errorf("issued-key registry is unreadable: %w", err)
		}
		if registry.Keys == nil {
			registry.Keys = map[string]issuedKeyEntry{}
		}
	}
	random := make([]byte, 32)
	if _, err := rand.Read(random); err != nil {
		return "", err
	}
	rawKey := "pm_" + base64.RawURLEncoding.EncodeToString(random)
	sum := sha256.Sum256([]byte(rawKey))
	keyHash := hex.EncodeToString(sum[:])
	idBytes := make([]byte, 8)
	_, _ = rand.Read(idBytes)
	timestamp := time.Now().UTC().Format(time.RFC3339Nano)
	registry.Keys[keyHash] = issuedKeyEntry{
		KeyID: "key_" + hex.EncodeToString(idBytes), Label: "shared-ai-auto",
		ClientID: "shared-ai", Scopes: []string{"admin"},
		AllowedDomains: []string{}, AllowedWorkspaces: []string{},
		KeyHash: keyHash, CreatedAt: timestamp, RevokedAt: nil, LastUsedAt: nil,
	}
	registryBytes, _ := json.MarshalIndent(registry, "", "  ")
	if err := writeFileAtomic(registryPath, registryBytes, 0o600); err != nil {
		return "", err
	}
	if _, _, err := fetchBootstrap(serviceURL, rawKey, "shared-ai"); err != nil {
		return "", fmt.Errorf("new shared key failed bootstrap verification: %w", err)
	}
	if err := replaceKeyFileRow(keyFile, "shared-ai", rawKey); err != nil {
		return "", err
	}
	return rawKey, nil
}

func replaceKeyFileRow(keyFile, name, value string) error {
	lines := []string{}
	raw, err := os.ReadFile(keyFile)
	if err == nil {
		lines = strings.Split(strings.TrimRight(string(raw), "\r\n"), "\n")
	} else if !os.IsNotExist(err) {
		return err
	}
	prefix := name + "="
	updated := make([]string, 0, len(lines)+1)
	for _, line := range lines {
		if strings.HasPrefix(strings.TrimSpace(line), prefix) {
			continue
		}
		updated = append(updated, line)
	}
	updated = append(updated, prefix+value)
	return writeFileAtomic(keyFile, []byte(strings.Join(updated, "\n")+"\n"), 0o600)
}

func writeFileAtomic(path string, payload []byte, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	temporary := fmt.Sprintf("%s.%d.tmp", path, os.Getpid())
	if err := os.WriteFile(temporary, payload, mode); err != nil {
		return err
	}
	if err := os.Rename(temporary, path); err != nil {
		_ = os.Remove(temporary)
		return err
	}
	return nil
}

func envOr(name, fallback string) string {
	if value := strings.TrimSpace(os.Getenv(name)); value != "" {
		return value
	}
	return fallback
}

func stringFromAny(value any) string {
	text, _ := value.(string)
	return strings.TrimSpace(text)
}

func intFromAny(value any) int {
	switch typed := value.(type) {
	case float64:
		return int(typed)
	case int:
		return typed
	case int64:
		return int(typed)
	default:
		return 0
	}
}

func countSlice(value any) int {
	switch typed := value.(type) {
	case []any:
		return len(typed)
	case []map[string]any:
		return len(typed)
	default:
		return 0
	}
}

func normalizedPath(path string) string {
	absolute, err := filepath.Abs(path)
	if err != nil {
		return path
	}
	return strings.ToLower(filepath.Clean(absolute))
}
