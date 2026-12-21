package store

import (
	"testing"
)

func TestOpsCreateAndGetSource(t *testing.T) {
	store := newTestStore(t)
	created, err := store.CreateSource(SourceRequest{
		Domain: "pmemory", Kind: "document", Title: "Design", Content: "SQLite is authoritative.",
		Redacted: true, Identity: writeIdentity(),
	})
	if err != nil {
		t.Fatal(err)
	}
	if created["source_id"] == "" || created["content_sha256"] == "" || created["redacted"] != true {
		t.Fatalf("unexpected source: %#v", created)
	}
	got, err := store.GetSource(created["source_id"].(string))
	if err != nil {
		t.Fatal(err)
	}
	if got["content"] != "SQLite is authoritative." {
		t.Fatalf("source content = %v", got["content"])
	}
	if _, err := store.CreateSource(SourceRequest{Domain: "pmemory", Kind: "invalid", Content: "x", Identity: writeIdentity()}); err == nil {
		t.Fatal("expected invalid kind to fail")
	}
}

func TestOpsCreateDomainSeedsCoreTermsAndIsIdempotent(t *testing.T) {
	store := newTestStore(t)
	args := map[string]any{
		"domain": "newbiz", "name": "New Business", "description": "Test domain",
		"actor_id": "test-key", "client_id": "test-client",
	}
	first, err := store.CreateDomain(args)
	if err != nil {
		t.Fatal(err)
	}
	if first["already_exists"] != false {
		t.Fatalf("first create = %#v", first)
	}
	vocabulary, err := store.ListVocabulary([]string{"newbiz"}, "", "ACTIVE", false, 0)
	if err != nil {
		t.Fatal(err)
	}
	terms := vocabulary["terms"].([]map[string]any)
	names := map[string]bool{}
	for _, term := range terms {
		names[term["canonical_name"].(string)] = true
	}
	for _, required := range []string{"task", "task_closeout_log", "日志"} {
		if !names[required] {
			t.Fatalf("missing seeded term %q in %#v", required, names)
		}
	}
	second, err := store.CreateDomain(args)
	if err != nil {
		t.Fatal(err)
	}
	if second["already_exists"] != true {
		t.Fatalf("second create = %#v", second)
	}
	if _, err := store.CreateDomain(map[string]any{"actor_id": "test-key"}); err == nil {
		t.Fatal("expected empty domain to fail")
	}
}

func TestOpsBatchUpdateAndHistory(t *testing.T) {
	store := newTestStore(t)
	if _, err := store.CreateDomain(map[string]any{
		"domain": "pmemory", "actor_id": "test-key", "client_id": "test-client",
	}); err != nil {
		t.Fatal(err)
	}
	created, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "language_choice",
		Value: "Go", Type: "INFERENCE", Confidence: 0.7, AutoRegister: true, Identity: writeIdentity(),
	})
	if err != nil {
		t.Fatal(err)
	}
	memoryID := created["memory_id"].(string)
	result, err := store.BatchUpdate(map[string]any{
		"memory_ids": []any{memoryID},
		"patch": map[string]any{
			"importance": 0.9, "tags": []any{"migration", "go"},
		},
		"reason": "batch test", "actor_id": "test-key", "client_id": "test-client",
	})
	if err != nil {
		t.Fatal(err)
	}
	if result["updated_count"] != 1 || result["error_count"] != 0 {
		t.Fatalf("batch result = %#v", result)
	}
	updated, err := store.GetMemory(memoryID, true)
	if err != nil {
		t.Fatal(err)
	}
	if updated["importance"] != 0.9 {
		t.Fatalf("importance = %v", updated["importance"])
	}
	history, err := store.History(memoryID)
	if err != nil {
		t.Fatal(err)
	}
	if len(history) != 2 || history[1]["event"] != "BATCH_UPDATE" {
		t.Fatalf("history = %#v", history)
	}
}

func TestOpsUpdateAndMergeTermRewriteMemories(t *testing.T) {
	store := newTestStore(t)
	if _, err := store.CreateDomain(map[string]any{
		"domain": "pmemory", "actor_id": "test-key", "client_id": "test-client",
	}); err != nil {
		t.Fatal(err)
	}
	term, err := store.ProposeTerm(TermRequest{
		Domain: "pmemory", Dimension: "key", Category: "DECISIONS", CanonicalName: "lang",
		AutoApprove: true, Identity: writeIdentity(),
	})
	if err != nil {
		t.Fatal(err)
	}
	termID := term["term_id"].(string)
	created, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "lang",
		Value: "Go", Type: "INFERENCE", Confidence: 0.7, AutoRegister: true, Identity: writeIdentity(),
	})
	if err != nil {
		t.Fatal(err)
	}
	memoryID := created["memory_id"].(string)
	renamed, err := store.UpdateTerm(termID, map[string]any{
		"canonical_name": "language", "definition": "Primary implementation language",
	}, "rename key", writeIdentity())
	if err != nil {
		t.Fatal(err)
	}
	if renamed["canonical_name"] != "language" {
		t.Fatalf("renamed = %#v", renamed)
	}
	renamedMemory, err := store.GetMemory(memoryID, true)
	if err != nil {
		t.Fatal(err)
	}
	if renamedMemory["key"] != "language" {
		t.Fatalf("memory key = %v", renamedMemory["key"])
	}
	second, err := store.ProposeTerm(TermRequest{
		Domain: "pmemory", Dimension: "key", Category: "DECISIONS", CanonicalName: "language_choice",
		AutoApprove: true, Identity: writeIdentity(),
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "language_choice",
		Value: "Go 1.27", Type: "INFERENCE", Confidence: 0.7, AutoRegister: true, Identity: writeIdentity(),
	}); err != nil {
		t.Fatal(err)
	}
	merged, err := store.MergeTerm(second["term_id"].(string), termID, "deduplicate", writeIdentity())
	if err != nil {
		t.Fatal(err)
	}
	if merged["status"] != "DEPRECATED" || merged["merged_into"] != termID {
		t.Fatalf("merged = %#v", merged)
	}
	count, err := store.db.Query(`SELECT COUNT(*) FROM memories WHERE key = 'language_choice'`)
	if err != nil {
		t.Fatal(err)
	}
	defer count.Close()
	count.Next()
	var remaining int
	if err := count.Scan(&remaining); err != nil {
		t.Fatal(err)
	}
	if remaining != 0 {
		t.Fatalf("remaining memories with source key = %d", remaining)
	}
}

func TestOpsRebuildIndex(t *testing.T) {
	store := newTestStore(t)
	if _, err := store.CreateDomain(map[string]any{
		"domain": "pmemory", "actor_id": "test-key", "client_id": "test-client",
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "go_migration",
		Value: "Go migration uses SQLite FTS5", Type: "INFERENCE", Confidence: 0.8,
		AutoRegister: true, Identity: writeIdentity(),
	}); err != nil {
		t.Fatal(err)
	}
	health, err := store.RebuildIndex(map[string]any{"actor_id": "test-key", "client_id": "test-client"})
	if err != nil {
		t.Fatal(err)
	}
	if health["fts5"] != "ok" {
		t.Fatalf("health = %#v", health)
	}
	search, err := store.SearchMemories("SQLite", Filter{Limit: 10})
	if err != nil {
		t.Fatal(err)
	}
	if search.Count != 1 {
		t.Fatalf("search count = %d", search.Count)
	}
}
