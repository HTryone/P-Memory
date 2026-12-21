package server

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

type instructionFakeStore struct {
	fakeStore
}

func (instructionFakeStore) GetInstruction(_ context.Context, docKey string) (map[string]any, error) {
	return map[string]any{
		"doc_key": docKey, "title": "Global", "format": "markdown", "version": 10,
		"checksum": "abc123", "updated_at": "2026-01-01T00:00:00Z",
		"content": "You are {{client_id}} on P-Memory.",
	}, nil
}

func TestNativeInstructionRoutesHydrateAndSplitHistory(t *testing.T) {
	handler := scopedHandler(instructionFakeStore{})

	request := httptest.NewRequest(http.MethodGet, "/api/instructions/global-memory", nil)
	request.Header.Set("X-API-Key", "read-key")
	request.Header.Set("X-Client-Id", "codex-desktop")
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("get status = %d body=%s", recorder.Code, recorder.Body.String())
	}
	var doc map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &doc); err != nil {
		t.Fatal(err)
	}
	if doc["text"] != "You are codex-desktop on P-Memory." || doc["template"] != "You are {{client_id}} on P-Memory." {
		t.Fatalf("hydrated doc = %#v", doc)
	}
	if doc["client_id"] != "codex-desktop" || doc["default_loaded"] != true {
		t.Fatalf("doc metadata = %#v", doc)
	}

	request = httptest.NewRequest(http.MethodGet, "/api/instructions/custom-guide/history", nil)
	request.Header.Set("X-API-Key", "read-key")
	recorder = httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("history status = %d body=%s", recorder.Code, recorder.Body.String())
	}
	var history map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &history); err != nil {
		t.Fatal(err)
	}
	if history["doc_key"] != "custom-guide" {
		t.Fatalf("history doc_key = %v", history["doc_key"])
	}

	request = httptest.NewRequest(http.MethodPut, "/api/instructions/custom-guide",
		strings.NewReader(`{"content":"new content"}`))
	request.Header.Set("X-API-Key", "read-key")
	recorder = httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusForbidden {
		t.Fatalf("read-only instruction update status = %d", recorder.Code)
	}

	request = httptest.NewRequest(http.MethodPut, "/api/instructions/custom-guide",
		strings.NewReader(`{"content":"new content","reason":"test"}`))
	request.Header.Set("X-API-Key", "admin-key")
	recorder = httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	if recorder.Code != http.StatusOK {
		t.Fatalf("admin instruction update status = %d body=%s", recorder.Code, recorder.Body.String())
	}
}

func TestNativeAdminOnlyRoutes(t *testing.T) {
	handler := scopedHandler(fakeStore{})
	for _, path := range []string{"/api/clients", "/api/audit"} {
		request := httptest.NewRequest(http.MethodGet, path, nil)
		request.Header.Set("X-API-Key", "read-key")
		recorder := httptest.NewRecorder()
		handler.ServeHTTP(recorder, request)
		if recorder.Code != http.StatusForbidden {
			t.Fatalf("%s read status = %d", path, recorder.Code)
		}
		request = httptest.NewRequest(http.MethodGet, path, nil)
		request.Header.Set("X-API-Key", "admin-key")
		recorder = httptest.NewRecorder()
		handler.ServeHTTP(recorder, request)
		if recorder.Code != http.StatusOK {
			t.Fatalf("%s admin status = %d body=%s", path, recorder.Code, recorder.Body.String())
		}
	}
	for _, path := range []string{"/api/sources", "/api/conflicts", "/api/instructions"} {
		request := httptest.NewRequest(http.MethodGet, path, nil)
		request.Header.Set("X-API-Key", "read-key")
		recorder := httptest.NewRecorder()
		handler.ServeHTTP(recorder, request)
		if recorder.Code != http.StatusOK {
			t.Fatalf("%s status = %d body=%s", path, recorder.Code, recorder.Body.String())
		}
	}
}
