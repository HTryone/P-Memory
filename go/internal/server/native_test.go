package server

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"github.com/HTryone/P-Memory/go/internal/config"
)

type fakeStore struct{}

type captureStore struct {
	fakeStore
	candidate *CandidateRequest
}

func (store *captureStore) AddCandidate(_ context.Context, request CandidateRequest) (map[string]any, error) {
	store.candidate = &request
	return map[string]any{"candidate_status": "CREATED"}, nil
}

func (fakeStore) Health(context.Context) (map[string]any, error) {
	return map[string]any{"status": "ok", "native": true}, nil
}

func (fakeStore) Search(_ context.Context, query StoreQuery) (map[string]any, error) {
	return map[string]any{"query": query.Query, "count": 0, "results": []any{}}, nil
}

func (fakeStore) ListMemories(context.Context, StoreQuery) (map[string]any, error) {
	return map[string]any{"count": 0, "results": []any{}}, nil
}

func (fakeStore) GetMemory(_ context.Context, memoryID string, _ bool) (map[string]any, error) {
	return map[string]any{"memory_id": memoryID}, nil
}

func (fakeStore) ListCloseouts(context.Context, CloseoutQuery) (map[string]any, error) {
	return map[string]any{"count": 0, "results": []any{}}, nil
}

func (fakeStore) ListVocabulary(context.Context, VocabularyQuery) (map[string]any, error) {
	return map[string]any{"terms": []any{}}, nil
}

func (fakeStore) GetInstruction(_ context.Context, docKey string) (map[string]any, error) {
	return map[string]any{"doc_key": docKey}, nil
}

func (fakeStore) ListInstructions(context.Context) (map[string]any, error) {
	return map[string]any{"count": 0, "docs": []any{}}, nil
}

func (fakeStore) UpdateInstruction(_ context.Context, docKey string, _ map[string]any, _ Identity) (map[string]any, error) {
	return map[string]any{"doc_key": docKey, "changed": true}, nil
}

func (fakeStore) InstructionHistory(_ context.Context, docKey string, _ bool) (map[string]any, error) {
	return map[string]any{"doc_key": docKey, "versions": []any{}}, nil
}

func (fakeStore) ListSources(context.Context, int, []string) ([]map[string]any, error) {
	return []map[string]any{}, nil
}

func (fakeStore) ListConflicts(context.Context, string, int, []string) ([]map[string]any, error) {
	return []map[string]any{}, nil
}

func (fakeStore) ListClients(context.Context) ([]map[string]any, error) {
	return []map[string]any{}, nil
}

func (fakeStore) ListAudit(context.Context, int) ([]map[string]any, error) {
	return []map[string]any{}, nil
}

func (fakeStore) AddCandidate(context.Context, CandidateRequest) (map[string]any, error) {
	return map[string]any{"candidate_status": "CREATED"}, nil
}

func (fakeStore) UpdateMemory(_ context.Context, memoryID string, _ MemoryUpdate) (map[string]any, error) {
	return map[string]any{"memory_id": memoryID}, nil
}

func (fakeStore) RestoreVersion(_ context.Context, memoryID string, _ int, _ Identity) (map[string]any, error) {
	return map[string]any{"memory_id": memoryID}, nil
}

func (fakeStore) ReclassifyMemory(_ context.Context, memoryID string, _, _, _, _, _, _ string, _ bool, _ Identity) (map[string]any, error) {
	return map[string]any{"memory_id": memoryID}, nil
}

func (fakeStore) DeleteMemory(_ context.Context, memoryID string, _ bool, _ string, _ Identity) (map[string]any, error) {
	return map[string]any{"memory_id": memoryID, "deleted": true}, nil
}

func (fakeStore) CreateConflict(context.Context, ConflictRequest) (map[string]any, error) {
	return map[string]any{"conflict_id": "conf_test"}, nil
}

func (fakeStore) GetConflict(_ context.Context, conflictID string) (map[string]any, error) {
	return map[string]any{"conflict_id": conflictID}, nil
}

func (fakeStore) ResolveConflict(_ context.Context, conflictID, _ string, _ Identity) (map[string]any, error) {
	return map[string]any{"conflict_id": conflictID, "status": "RESOLVED"}, nil
}

func (fakeStore) ProposeTerm(context.Context, TermRequest) (map[string]any, error) {
	return map[string]any{"term_id": "term_test", "status": "PENDING"}, nil
}

func (fakeStore) ReviewTerm(_ context.Context, termID, _, _ string, _ Identity) (map[string]any, error) {
	return map[string]any{"term_id": termID, "status": "ACTIVE"}, nil
}

func (fakeStore) MaintenanceStatus(context.Context, map[string]any) (map[string]any, error) {
	return map[string]any{"status": "ok"}, nil
}

func (fakeStore) RunMaintenance(context.Context, map[string]any) (map[string]any, error) {
	return map[string]any{"status": "ok"}, nil
}

func (fakeStore) Consolidate(context.Context, map[string]any) (map[string]any, error) {
	return map[string]any{"status": "ok"}, nil
}

func (fakeStore) Evolve(context.Context, map[string]any) (map[string]any, error) {
	return map[string]any{"status": "ok"}, nil
}

func (fakeStore) RegisterClient(_ context.Context, clientID, _ string, _ []string) (map[string]any, error) {
	return map[string]any{"client_id": clientID}, nil
}

func (fakeStore) ArchiveMemory(_ context.Context, memoryID, status, _ string, _ Identity) (map[string]any, error) {
	return map[string]any{"memory_id": memoryID, "status": status}, nil
}

func (fakeStore) MergeMemories(_ context.Context, payload map[string]any) (map[string]any, error) {
	return map[string]any{"primary_id": payload["primary_id"], "merged": true}, nil
}

func (fakeStore) CreateSource(_ context.Context, request SourceRequest) (map[string]any, error) {
	return map[string]any{"source_id": "src_test", "kind": request.Kind, "title": request.Title}, nil
}

func (fakeStore) GetSource(_ context.Context, sourceID string) (map[string]any, error) {
	return map[string]any{"source_id": sourceID}, nil
}

func (fakeStore) History(_ context.Context, memoryID string) ([]map[string]any, error) {
	return []map[string]any{{"memory_id": memoryID, "version": 1}}, nil
}

func (fakeStore) CreateDomain(_ context.Context, payload map[string]any) (map[string]any, error) {
	return map[string]any{"domain": payload["domain"], "already_exists": false}, nil
}

func (fakeStore) BatchUpdate(_ context.Context, payload map[string]any) (map[string]any, error) {
	return map[string]any{"updated_count": len(stringSlice(payload["memory_ids"]))}, nil
}

func (fakeStore) UpdateTerm(_ context.Context, termID string, changes map[string]any, _ string, _ Identity) (map[string]any, error) {
	return map[string]any{"term_id": termID, "changes": len(changes)}, nil
}

func (fakeStore) MergeTerm(_ context.Context, sourceTermID, targetTermID, _ string, _ Identity) (map[string]any, error) {
	return map[string]any{"term_id": sourceTermID, "target_term_id": targetTermID}, nil
}

func (fakeStore) RebuildIndex(context.Context, map[string]any) (map[string]any, error) {
	return map[string]any{"status": "healthy", "fts5": "ok"}, nil
}

func (fakeStore) Bootstrap(context.Context, map[string]any) (map[string]any, error) {
	return map[string]any{
		"compact_index": []any{}, "vocabulary": map[string]any{"terms": []any{}},
		"global_instructions": map[string]any{"doc_key": "global-memory", "version": 8, "checksum": "abcdef1234567890"},
		"instruction_docs":    []any{},
	}, nil
}

func nativeSettings() config.Settings {
	settings := config.Default()
	settings.ReadKey = "read-test"
	return settings
}

func newNativeHandler() http.Handler {
	return NewWithStore(nativeSettings(), slog.New(slog.NewTextHandler(os.Stderr, nil)), fakeStore{})
}

func TestNativeHealthRequiresReadKey(t *testing.T) {
	handler := newNativeHandler()
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/api/health", nil))
	if recorder.Code != http.StatusUnauthorized {
		t.Fatalf("status = %d", recorder.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	errorPayload := payload["error"].(map[string]any)
	if errorPayload["code"] != "UNAUTHORIZED" || errorPayload["details"] != nil {
		t.Fatalf("unexpected error payload: %v", errorPayload)
	}
}

func TestNativeHealthWithBearerKey(t *testing.T) {
	handler := newNativeHandler()
	request := httptest.NewRequest(http.MethodGet, "/api/health", nil)
	request.Header.Set("Authorization", "Bearer read-test")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d body = %s", recorder.Code, recorder.Body.String())
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload["native"] != true {
		t.Fatalf("unexpected payload: %v", payload)
	}
}

func TestNativeSearchWithXAPIKey(t *testing.T) {
	handler := newNativeHandler()
	request := httptest.NewRequest(http.MethodGet, "/api/search?query=%E5%A4%87%E5%BF%98&limit=5&detail=true", nil)
	request.Header.Set("X-API-Key", "read-test")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d body = %s", recorder.Code, recorder.Body.String())
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload["query"] != "备忘" {
		t.Fatalf("query = %v", payload["query"])
	}
}

func TestNativeMemoryDetailRoute(t *testing.T) {
	handler := newNativeHandler()
	request := httptest.NewRequest(http.MethodGet, "/api/memories/mem_test?detail=1", nil)
	request.Header.Set("X-API-Key", "read-test")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d", recorder.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload["memory_id"] != "mem_test" {
		t.Fatalf("memory_id = %v", payload["memory_id"])
	}
}

func TestNativeFallsBackToUpstreamWithoutStore(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		_, _ = writer.Write([]byte(`{"native":false}`))
	}))
	defer upstream.Close()
	settings := config.Default()
	settings.UpstreamURL = upstream.URL
	handler := New(settings, slog.New(slog.NewTextHandler(os.Stderr, nil)))
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/api/search?query=%E5%A4%87%E5%BF%98", nil))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d", recorder.Code)
	}
	if got := recorder.Body.String(); got != `{"native":false}` {
		t.Fatalf("body = %q", got)
	}
}

func scopedHandler(store Store) http.Handler {
	settings := config.Default()
	settings.Scopes = map[string][]string{
		"read-key":  {"read"},
		"write-key": {"write_candidate"},
		"admin-key": {"admin"},
	}
	return NewWithStore(settings, slog.New(slog.NewTextHandler(os.Stderr, nil)), store)
}

func TestNativeReadRejectsInvalidKeyAndWriteEnforcesScope(t *testing.T) {
	store := &captureStore{}
	handler := scopedHandler(store)

	request := httptest.NewRequest(http.MethodGet, "/api/health", nil)
	request.Header.Set("X-API-Key", "invalid-key")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusUnauthorized {
		t.Fatalf("invalid key status = %d", recorder.Code)
	}

	request = httptest.NewRequest(http.MethodPost, "/api/memories/candidates",
		strings.NewReader(`{"domain":"general","entity":"task","category":"EVENTS","key":"task_closeout_log","value":"done"}`))
	request.Header.Set("X-API-Key", "read-key")
	recorder = httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusForbidden {
		t.Fatalf("read-only write status = %d body=%s", recorder.Code, recorder.Body.String())
	}

	request = httptest.NewRequest(http.MethodPost, "/api/memories/candidates",
		strings.NewReader(`{"domain":"general","entity":"task","category":"EVENTS","key":"task_closeout_log","value":"done"}`))
	request.Header.Set("X-API-Key", "write-key")
	request.Header.Set("X-Client-Id", "scope-test")
	recorder = httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK || store.candidate == nil {
		t.Fatalf("write status = %d body=%s", recorder.Code, recorder.Body.String())
	}
	if store.candidate.AutoRegister || store.candidate.Identity.ClientID != "scope-test" {
		t.Fatalf("unexpected candidate request: %#v", store.candidate)
	}

	request = httptest.NewRequest(http.MethodPost, "/api/memories/candidates",
		strings.NewReader(`{"domain":"general","entity":"task","category":"EVENTS","key":"task_closeout_log","value":"done"}`))
	request.Header.Set("Authorization", "Bearer admin-key")
	recorder = httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK || store.candidate == nil || !store.candidate.AutoRegister {
		t.Fatalf("admin write status = %d candidate=%#v", recorder.Code, store.candidate)
	}
}

func mcpRequest(t *testing.T, handler http.Handler, key string, payload map[string]any) map[string]any {
	t.Helper()
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatal(err)
	}
	request := httptest.NewRequest(http.MethodPost, "/mcp", strings.NewReader(string(raw)))
	request.Header.Set("Content-Type", "application/json")
	if key != "" {
		request.Header.Set("X-API-Key", key)
	}
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("MCP status = %d body=%s", recorder.Code, recorder.Body.String())
	}
	var response map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &response); err != nil {
		t.Fatal(err)
	}
	return response
}

func TestNativeMCPInitializeListAndScopedToolCalls(t *testing.T) {
	store := &captureStore{}
	handler := scopedHandler(store)

	initialized := mcpRequest(t, handler, "", map[string]any{
		"jsonrpc": "2.0", "id": 1, "method": "initialize",
		"params": map[string]any{"protocolVersion": "2025-06-18"},
	})
	result := initialized["result"].(map[string]any)
	if result["protocolVersion"] != "2025-06-18" {
		t.Fatalf("initialize = %#v", initialized)
	}

	listed := mcpRequest(t, handler, "read-key", map[string]any{
		"jsonrpc": "2.0", "id": 2, "method": "tools/list",
	})
	tools := listed["result"].(map[string]any)["tools"].([]any)
	if len(tools) != 31 {
		t.Fatalf("tool count = %d", len(tools))
	}

	health := mcpRequest(t, handler, "read-key", map[string]any{
		"jsonrpc": "2.0", "id": 3, "method": "tools/call",
		"params": map[string]any{"name": "memory_health", "arguments": map[string]any{}},
	})
	healthResult := health["result"].(map[string]any)
	if healthResult["isError"] != false {
		t.Fatalf("health tool = %#v", health)
	}

	arguments := map[string]any{
		"entity": "task", "category": "EVENTS", "key": "task_closeout_log",
		"value": "done", "type": "INFERENCE", "tags": []any{"日志"}, "domain": "general",
	}
	forbidden := mcpRequest(t, handler, "read-key", map[string]any{
		"jsonrpc": "2.0", "id": 4, "method": "tools/call",
		"params": map[string]any{"name": "memory_add_candidate", "arguments": arguments},
	})
	forbiddenResult := forbidden["result"].(map[string]any)
	if forbiddenResult["isError"] != true || !strings.Contains(forbiddenResult["content"].([]any)[0].(map[string]any)["text"].(string), "FORBIDDEN") {
		t.Fatalf("forbidden tool call = %#v", forbidden)
	}

	allowed := mcpRequest(t, handler, "write-key", map[string]any{
		"jsonrpc": "2.0", "id": 5, "method": "tools/call",
		"params": map[string]any{"name": "memory_add_candidate", "arguments": arguments},
	})
	if allowed["result"].(map[string]any)["isError"] != false || store.candidate == nil {
		t.Fatalf("allowed tool call = %#v candidate=%#v", allowed, store.candidate)
	}
}
