package config

import (
	"bufio"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

type VectorMode string

const (
	VectorDisabled VectorMode = "disabled"
	VectorSidecar  VectorMode = "sidecar"
)

type Settings struct {
	Addr               string              `json:"addr"`
	UpstreamURL        string              `json:"upstream_url"`
	ReadKey            string              `json:"read_key"`
	IssuedKeysFile     string              `json:"issued_keys_file"`
	CredentialsKeyFile string              `json:"credentials_key_file"`
	DataDir            string              `json:"data_dir"`
	BackupDir          string              `json:"backup_dir"`
	BackupKeyFile      string              `json:"backup_key_file"`
	BackupRetention    int                 `json:"backup_retention"`
	Scopes             map[string][]string `json:"scopes"`
	Vector             Vector              `json:"vector"`
	Capabilities       []string            `json:"capabilities"`
	Routes             []Route             `json:"routes"`
}

var validScopes = map[string]struct{}{
	"read": {}, "write_candidate": {}, "propose_term": {},
	"manage_memory": {}, "manage_vocabulary": {},
	"read_secrets": {}, "manage_secrets": {}, "admin": {},
}

type Vector struct {
	Mode       VectorMode `json:"mode"`
	Endpoint   string     `json:"endpoint"`
	Model      string     `json:"model"`
	Dimension  int        `json:"dimension"`
	APIKeyFile string     `json:"api_key_file"`
}

type Route struct {
	Method  string `json:"method"`
	Path    string `json:"path"`
	Backend string `json:"backend"`
	Purpose string `json:"purpose"`
}

func Default() Settings {
	return Settings{
		Addr:            "127.0.0.1:8787",
		UpstreamURL:     "http://127.0.0.1:8787",
		BackupRetention: 30,
		Vector: Vector{
			Mode:      VectorDisabled,
			Dimension: 0,
		},
		Capabilities: []string{
			"rest-passthrough",
			"mcp-passthrough",
			"vector-disabled",
		},
		Routes: defaultRoutes(),
	}
}

func defaultRoutes() []Route {
	return []Route{
		{Method: httpMethodGet, Path: "/healthz", Backend: "local", Purpose: "local readiness"},
		{Method: httpMethodGet, Path: "/api/protocol", Backend: "local", Purpose: "migration protocol metadata"},
		{Method: httpMethodGet, Path: "/api/migration/plan", Backend: "local", Purpose: "Go migration and vector plan"},
		{Method: httpMethodGet, Path: "/api/vector/capabilities", Backend: "local", Purpose: "vector mode without model execution"},
		{Method: httpMethodAny, Path: "/api/*", Backend: "upstream", Purpose: "phase-one REST compatibility"},
		{Method: httpMethodAny, Path: "/mcp", Backend: "upstream", Purpose: "phase-one MCP compatibility"},
		{Method: httpMethodAny, Path: "/mcp/messages", Backend: "upstream", Purpose: "phase-one MCP compatibility"},
	}
}

const (
	httpMethodGet = "GET"
	httpMethodAny = "ANY"
)

func Load(path string) (Settings, error) {
	settings := Default()
	loadDotEnv(".env")
	if fromEnv := fromEnvironment(settings); fromEnv.Addr != "" || fromEnv.UpstreamURL != "" {
		settings = merge(settings, fromEnv)
	}
	if path == "" {
		if err := Validate(settings); err != nil {
			return Settings{}, err
		}
		return settings, nil
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return Settings{}, fmt.Errorf("read config: %w", err)
	}
	var fileSettings Settings
	if err := json.Unmarshal(raw, &fileSettings); err != nil {
		return Settings{}, fmt.Errorf("parse config: %w", err)
	}
	settings = merge(settings, fileSettings)
	if err := Validate(settings); err != nil {
		return Settings{}, err
	}
	return settings, nil
}

func merge(base, overlay Settings) Settings {
	if overlay.Addr != "" {
		base.Addr = overlay.Addr
	}
	if overlay.UpstreamURL != "" {
		base.UpstreamURL = overlay.UpstreamURL
	}
	if overlay.ReadKey != "" {
		base.ReadKey = overlay.ReadKey
	}
	if overlay.IssuedKeysFile != "" {
		base.IssuedKeysFile = overlay.IssuedKeysFile
	}
	if overlay.CredentialsKeyFile != "" {
		base.CredentialsKeyFile = overlay.CredentialsKeyFile
	}
	if overlay.DataDir != "" {
		base.DataDir = overlay.DataDir
	}
	if overlay.BackupDir != "" {
		base.BackupDir = overlay.BackupDir
	}
	if overlay.BackupKeyFile != "" {
		base.BackupKeyFile = overlay.BackupKeyFile
	}
	if overlay.BackupRetention != 0 {
		base.BackupRetention = overlay.BackupRetention
	}
	if len(overlay.Scopes) > 0 {
		if base.Scopes == nil {
			base.Scopes = make(map[string][]string)
		}
		for key, scopes := range overlay.Scopes {
			base.Scopes[key] = append([]string{}, scopes...)
		}
	}
	if overlay.Vector.Mode != "" {
		base.Vector.Mode = overlay.Vector.Mode
	}
	if overlay.Vector.Endpoint != "" {
		base.Vector.Endpoint = overlay.Vector.Endpoint
	}
	if overlay.Vector.Model != "" {
		base.Vector.Model = overlay.Vector.Model
	}
	if overlay.Vector.Dimension != 0 {
		base.Vector.Dimension = overlay.Vector.Dimension
	}
	if overlay.Vector.APIKeyFile != "" {
		base.Vector.APIKeyFile = overlay.Vector.APIKeyFile
	}
	if len(overlay.Capabilities) > 0 {
		base.Capabilities = overlay.Capabilities
	}
	if len(overlay.Routes) > 0 {
		base.Routes = overlay.Routes
	}
	return base
}

func fromEnvironment(base Settings) Settings {
	if value := strings.TrimSpace(os.Getenv("PMEMORY_GO_ADDR")); value != "" {
		base.Addr = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_GO_UPSTREAM")); value != "" {
		base.UpstreamURL = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_GO_READ_KEY")); value != "" {
		base.ReadKey = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_GO_ISSUED_KEYS")); value != "" {
		base.IssuedKeysFile = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_GO_CREDENTIALS_KEY")); value != "" {
		base.CredentialsKeyFile = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_DATA_DIR")); value != "" {
		base.DataDir = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_BACKUP_DIR")); value != "" {
		base.BackupDir = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_BACKUP_KEY_FILE")); value != "" {
		base.BackupKeyFile = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_BACKUP_RETENTION")); value != "" {
		if parsed, err := strconv.Atoi(value); err == nil && parsed > 0 {
			base.BackupRetention = parsed
		}
	}
	if raw := strings.TrimSpace(os.Getenv("PMEMORY_GO_SCOPES")); raw != "" {
		var scopes map[string][]string
		if err := json.Unmarshal([]byte(raw), &scopes); err == nil && len(scopes) > 0 {
			if base.Scopes == nil {
				base.Scopes = make(map[string][]string)
			}
			for key, values := range scopes {
				base.Scopes[key] = append([]string{}, values...)
			}
		}
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_VECTOR_MODE")); value != "" {
		base.Vector.Mode = VectorMode(value)
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_VECTOR_ENDPOINT")); value != "" {
		base.Vector.Endpoint = value
	}
	if value := strings.TrimSpace(os.Getenv("PMEMORY_VECTOR_MODEL")); value != "" {
		base.Vector.Model = value
	}
	return base
}

func Validate(settings Settings) error {
	if settings.Addr == "" {
		return fmt.Errorf("addr must not be empty")
	}
	parsed, err := url.Parse(settings.UpstreamURL)
	if err != nil || parsed.Scheme == "" || parsed.Host == "" {
		return fmt.Errorf("upstream_url must be an absolute URL")
	}
	if settings.Vector.Mode != VectorDisabled {
		return fmt.Errorf("vector.mode=%q is reserved but not implemented; use %q", settings.Vector.Mode, VectorDisabled)
	}
	for key, scopes := range settings.Scopes {
		if strings.TrimSpace(key) == "" {
			return fmt.Errorf("scopes must not contain an empty API key")
		}
		for _, scope := range scopes {
			if _, ok := validScopes[strings.TrimSpace(scope)]; !ok {
				return fmt.Errorf("unsupported scope %q", scope)
			}
		}
	}
	return nil
}

func loadDotEnv(path string) {
	file, err := os.Open(path)
	if err != nil {
		return
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		key, value, found := strings.Cut(line, "=")
		if !found || os.Getenv(strings.TrimSpace(key)) != "" {
			continue
		}
		value = strings.Trim(strings.TrimSpace(value), `"'`)
		_ = os.Setenv(strings.TrimSpace(key), value)
	}
}

func ResolvePath(path string) string {
	if path == "" || filepath.IsAbs(path) {
		return path
	}
	absolute, err := filepath.Abs(path)
	if err != nil {
		return path
	}
	return absolute
}
