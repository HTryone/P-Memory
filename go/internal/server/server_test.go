package server

import (
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"

	"github.com/HTryone/P-Memory/go/internal/config"
)

func newTestHandler(t *testing.T, upstream string) http.Handler {
	t.Helper()
	settings := config.Default()
	settings.UpstreamURL = upstream
	return New(settings, slog.New(slog.NewTextHandler(os.Stderr, nil)))
}

func TestHealthz(t *testing.T) {
	handler := newTestHandler(t, "http://127.0.0.1:1")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d", recorder.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload["status"] != "ok" {
		t.Fatalf("status field = %v", payload["status"])
	}
}

func TestVectorCapabilitiesAreReservedDisabled(t *testing.T) {
	handler := newTestHandler(t, "http://127.0.0.1:1")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/api/vector/capabilities", nil))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d", recorder.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload["mode"] != string(config.VectorDisabled) || payload["implemented"] != false {
		t.Fatalf("unexpected payload: %v", payload)
	}
}

func TestAPIIsProxied(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		if request.Header.Get("X-PMemory-Go-Proxy") != "migration-phase-3" {
			t.Errorf("upstream proxy header = %q", request.Header.Get("X-PMemory-Go-Proxy"))
		}
		if request.Header.Get("X-Forwarded-For") == "" {
			t.Error("upstream X-Forwarded-For header is empty")
		}
		writer.Header().Set("Content-Type", "application/json")
		_, _ = writer.Write([]byte(`{"ok":true}`))
	}))
	defer upstream.Close()
	handler := newTestHandler(t, upstream.URL)
	recorder := httptest.NewRecorder()
	request := httptest.NewRequest(http.MethodGet, "/api/health", nil)
	request.Header.Set("X-API-Key", "test-key")
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d body = %s", recorder.Code, recorder.Body.String())
	}
	if got := recorder.Body.String(); got != `{"ok":true}` {
		t.Fatalf("body = %q", got)
	}
}

func TestProtocolKeepsLegacyField(t *testing.T) {
	handler := newTestHandler(t, "http://127.0.0.1:1")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/api/protocol", nil))
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload["protocol_version"] != "1.5" {
		t.Fatalf("protocol_version = %v", payload["protocol_version"])
	}
}

func TestUpstreamUnavailable(t *testing.T) {
	handler := newTestHandler(t, "http://127.0.0.1:1")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/api/health", nil))
	if recorder.Code != http.StatusBadGateway {
		t.Fatalf("status = %d", recorder.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	errorPayload, ok := payload["error"].(map[string]any)
	if !ok || errorPayload["code"] != "UPSTREAM_UNAVAILABLE" {
		t.Fatalf("unexpected payload: %v", payload)
	}
}
