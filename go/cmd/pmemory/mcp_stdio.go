package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

func runMCPStdio(args []string) int {
	flags := flag.NewFlagSet("mcp-stdio", flag.ContinueOnError)
	serviceURL := flags.String("url", envOr("PMEMORY_URL", "http://127.0.0.1:8787"), "P-Memory service URL")
	apiKey := flags.String("api-key", strings.TrimSpace(os.Getenv("PMEMORY_API_KEY")), "API key (prefer PMEMORY_API_KEY)")
	clientID := flags.String("client-id", envOr("PMEMORY_CLIENT_ID", "mcp-stdio"), "client identity for audit")
	domain := flags.String("domain", firstEnv("PMEMORY_DOMAIN", "PMEMORY_DEFAULT_DOMAIN"), "pin the bridge to a business domain")
	workspace := flags.String("workspace", strings.TrimSpace(os.Getenv("PMEMORY_WORKSPACE")), "absolute workspace path")
	keyFile := flags.String("key-file", strings.TrimSpace(os.Getenv("PMEMORY_KEY_FILE")), "optional local client key file")
	timeout := flags.Float64("timeout", 30, "HTTP timeout in seconds")
	if err := flags.Parse(args); err != nil {
		return 2
	}
	key := strings.TrimSpace(*apiKey)
	if key == "" {
		path := *keyFile
		if path == "" {
			path = filepath.Join(executableRoot(), ".secrets", "client-keys.txt")
		}
		key = loadClientKey(path, "shared-ai")
	}
	if key == "" {
		fmt.Fprintln(os.Stderr, "PMEMORY_API_KEY is required (or pass --api-key).")
		return 2
	}
	endpoint := strings.TrimRight(*serviceURL, "/")
	if !strings.HasSuffix(endpoint, "/mcp") && !strings.HasSuffix(endpoint, "/mcp/messages") {
		endpoint += "/mcp/messages"
	}
	explicitDomain := strings.ToLower(strings.TrimSpace(*domain))
	explicitWorkspace := strings.TrimSpace(*workspace)
	activeWorkspace := explicitWorkspace
	if activeWorkspace == "" && explicitDomain == "" {
		if cwd, err := os.Getwd(); err == nil {
			activeWorkspace = cwd
		}
	}
	httpClient := &http.Client{Timeout: time.Duration(*timeout * float64(time.Second))}
	reader := bufio.NewReaderSize(os.Stdin, 1024*1024)
	writer := bufio.NewWriter(os.Stdout)
	defer writer.Flush()
	for {
		raw, err := reader.ReadBytes('\n')
		if len(raw) == 0 && err != nil {
			if err == io.EOF {
				return 0
			}
			fmt.Fprintln(os.Stderr, "read stdin failed:", err)
			return 1
		}
		line := strings.TrimSpace(string(raw))
		if line == "" {
			if err == io.EOF {
				return 0
			}
			continue
		}
		var message any
		if unmarshalErr := json.Unmarshal([]byte(line), &message); unmarshalErr != nil {
			writeStdioMessage(writer, map[string]any{
				"jsonrpc": "2.0", "id": nil, "error": map[string]any{"code": -32700, "message": "Parse error"},
			})
			if err == io.EOF {
				return 0
			}
			continue
		}
		var requestID any
		if object, ok := message.(map[string]any); ok {
			requestID = object["id"]
		}
		request, requestErr := http.NewRequest(http.MethodPost, endpoint, bytes.NewReader([]byte(line)))
		if requestErr == nil {
			request.Header.Set("Authorization", "Bearer "+key)
			request.Header.Set("X-Client-Id", *clientID)
			request.Header.Set("Content-Type", "application/json")
			request.Header.Set("Accept", "application/json")
			if explicitDomain != "" {
				request.Header.Set("X-P-Memory-Domain", explicitDomain)
			}
			if activeWorkspace != "" {
				request.Header.Set("X-P-Memory-Workspace", url.QueryEscape(activeWorkspace))
			}
		}
		if requestErr != nil {
			if requestID != nil {
				writeStdioMessage(writer, map[string]any{
					"jsonrpc": "2.0", "id": requestID,
					"error": map[string]any{"code": -32000, "message": "P-Memory request failed: " + requestErr.Error()},
				})
			}
			if err == io.EOF {
				return 0
			}
			continue
		}
		response, postErr := httpClient.Do(request)
		if postErr != nil {
			if requestID != nil {
				writeStdioMessage(writer, map[string]any{
					"jsonrpc": "2.0", "id": requestID,
					"error": map[string]any{"code": -32000, "message": "P-Memory request failed: " + postErr.Error()},
				})
			}
			if err == io.EOF {
				return 0
			}
			continue
		}
		body, readErr := io.ReadAll(io.LimitReader(response.Body, 16*1024*1024))
		_ = response.Body.Close()
		if readErr == nil && response.StatusCode != http.StatusAccepted && len(bytes.TrimSpace(body)) > 0 {
			var payload any
			if json.Unmarshal(body, &payload) == nil {
				writeStdioMessage(writer, payload)
			} else if requestID != nil {
				writeStdioMessage(writer, map[string]any{
					"jsonrpc": "2.0", "id": requestID,
					"error": map[string]any{"code": -32000, "message": fmt.Sprintf("P-Memory returned HTTP %d", response.StatusCode)},
				})
			}
		}
		if err == io.EOF {
			return 0
		}
	}
}

func writeStdioMessage(writer *bufio.Writer, payload any) {
	raw, err := json.Marshal(payload)
	if err != nil {
		return
	}
	_, _ = writer.Write(raw)
	_ = writer.WriteByte('\n')
	_ = writer.Flush()
}

func firstEnv(names ...string) string {
	for _, name := range names {
		if value := strings.TrimSpace(os.Getenv(name)); value != "" {
			return value
		}
	}
	return ""
}

func executableRoot() string {
	if value := strings.TrimSpace(os.Getenv("PMEMORY_HOME")); value != "" {
		return value
	}
	if executable, err := os.Executable(); err == nil {
		dir := filepath.Dir(executable)
		if strings.EqualFold(filepath.Base(dir), "bin") {
			return filepath.Dir(dir)
		}
		if info, statErr := os.Stat(filepath.Join(dir, "data")); statErr == nil && info.IsDir() {
			return dir
		}
	}
	if cwd, err := os.Getwd(); err == nil {
		return cwd
	}
	return "."
}
