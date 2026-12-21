package store

import (
	"strings"
	"testing"
	"time"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

func TestInstructionDocsLifecycle(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()

	created, err := store.UpdateInstruction("custom-guide", map[string]any{
		"title": "Custom Guide", "content": "Hello {{client_id}}", "reason": "initial",
	}, identity)
	if err != nil {
		t.Fatal(err)
	}
	if created["created"] != true || created["changed"] != true || created["version"] != 1 {
		t.Fatalf("created = %#v", created)
	}
	docs, err := store.ListInstructionDocs(false)
	if err != nil {
		t.Fatal(err)
	}
	if len(docs) != 1 || docs[0]["title"] != "Custom Guide" {
		t.Fatalf("docs = %#v", docs)
	}
	if _, hasContent := docs[0]["content"]; hasContent {
		t.Fatal("list without content must omit content")
	}
	withContent, err := store.ListInstructionDocs(true)
	if err != nil || withContent[0]["content"] != "Hello {{client_id}}" {
		t.Fatalf("withContent = %#v err=%v", withContent, err)
	}

	same, err := store.UpdateInstruction("custom-guide", map[string]any{
		"title": "Custom Guide", "content": "Hello {{client_id}}", "format": "markdown",
	}, identity)
	if err != nil {
		t.Fatal(err)
	}
	if same["changed"] != false || same["created"] != false {
		t.Fatalf("same = %#v", same)
	}

	updated, err := store.UpdateInstruction("custom-guide", map[string]any{"content": "Updated text"}, identity)
	if err != nil {
		t.Fatal(err)
	}
	if updated["version"] != 2 || updated["changed"] != true || updated["created"] != false {
		t.Fatalf("updated = %#v", updated)
	}
	history, err := store.InstructionHistory("custom-guide", false)
	if err != nil {
		t.Fatal(err)
	}
	if len(history) != 2 || history[0]["version"] != 2 || history[1]["version"] != 1 {
		t.Fatalf("history = %#v", history)
	}
	if _, hasContent := history[0]["content"]; hasContent {
		t.Fatal("history without content must omit content")
	}
	fullHistory, err := store.InstructionHistory("custom-guide", true)
	if err != nil || fullHistory[0]["content"] != "Updated text" {
		t.Fatalf("fullHistory = %#v err=%v", fullHistory, err)
	}
	if _, err := store.InstructionHistory("missing-doc", false); err == nil {
		t.Fatal("expected missing doc error")
	}

	invalidCases := []struct {
		key     string
		payload map[string]any
	}{
		{"Bad Key", map[string]any{"content": "x"}},
		{"new-doc", map[string]any{}},
		{"new-doc", map[string]any{"content": "   "}},
		{"new-doc", map[string]any{"content": "x", "format": "html"}},
	}
	for _, item := range invalidCases {
		if _, err := store.UpdateInstruction(item.key, item.payload, identity); err == nil {
			t.Fatalf("expected validation error for %s %#v", item.key, item.payload)
		}
	}
	audit, err := store.ListAudit(50)
	if err != nil {
		t.Fatal(err)
	}
	actions := map[string]bool{}
	for _, entry := range audit {
		if detail, ok := entry["detail"].(map[string]any); ok && detail["checksum"] != nil {
			actions[strings.TrimSpace(strings.ToLower(entry["action"].(string)))] = true
		}
	}
	if !actions["instruction.create"] || !actions["instruction.update"] {
		t.Fatalf("audit actions = %#v", actions)
	}
}

func TestListSourcesConflictsClientsAudit(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()
	sourceA, err := store.createSource(SourceRequest{
		Domain: "pmemory", Kind: "document", Title: "A", Content: "content a",
		Metadata: map[string]any{}, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.createSource(SourceRequest{
		Domain: "general", Kind: "document", Title: "B", Content: "content b",
		Metadata: map[string]any{}, Identity: identity,
	}); err != nil {
		t.Fatal(err)
	}
	scoped, err := store.ListSources(100, []string{"pmemory"})
	if err != nil {
		t.Fatal(err)
	}
	if len(scoped) != 1 || scoped[0]["source_id"] != sourceA {
		t.Fatalf("scoped sources = %#v", scoped)
	}
	if _, hasContent := scoped[0]["content"]; hasContent {
		t.Fatal("list sources must not include content")
	}
	all, err := store.ListSources(100, nil)
	if err != nil || len(all) != 2 {
		t.Fatalf("all sources = %#v err=%v", all, err)
	}

	created, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "source_test",
		Value: "first", Type: "INFERENCE", Confidence: 0.6, AutoRegister: true, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	conflict, err := store.CreateConflict(ConflictRequest{
		MemoryID: created["memory_id"].(string), ProposedValue: "second", Reason: "test",
		ProposedDetail: map[string]any{}, ProposedSources: []string{}, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	conflicts, err := store.ListConflicts("OPEN", 100, []string{"pmemory"})
	if err != nil || len(conflicts) != 1 || conflicts[0]["conflict_id"] != conflict["conflict_id"] {
		t.Fatalf("conflicts = %#v err=%v", conflicts, err)
	}
	none, err := store.ListConflicts("OPEN", 100, []string{"general"})
	if err != nil || len(none) != 0 {
		t.Fatalf("general conflicts = %#v err=%v", none, err)
	}

	if _, err := store.RegisterClient("client-a", "1.0", []string{"read"}); err != nil {
		t.Fatal(err)
	}
	if _, err := store.RegisterClient("client-b", "1.0", []string{"read"}); err != nil {
		t.Fatal(err)
	}
	clients, err := store.ListClients()
	if err != nil || len(clients) != 2 {
		t.Fatalf("clients = %#v err=%v", clients, err)
	}
	audit, err := store.ListAudit(5000)
	if err != nil || len(audit) == 0 {
		t.Fatalf("audit = %#v err=%v", audit, err)
	}
	if _, ok := audit[0]["detail"].(map[string]any); !ok {
		t.Fatalf("audit detail not parsed: %#v", audit[0])
	}
}

func TestSearchV3FieldsCloseoutExclusionAndExpiry(t *testing.T) {
	store := newTestStore(t)
	insertMemory(t, store, "mem_plain", "pmemory", "DECISIONS", "FACT", "language", "语言改为 Go 迁移", `["go"]`,
		textindex.BuildIndexText("语言改为 Go 迁移", "language"), 0.8)
	insertMemoryWithEntity(t, store, "mem_closeout", "pmemory", "task", "EVENTS", "INFERENCE", "task_closeout_log",
		"完成 Go 迁移收尾", `["日志"]`, textindex.BuildIndexText("完成 Go 迁移收尾", "task_closeout_log"), 0.5)

	search, err := store.SearchMemories("迁移", Filter{Status: "ACTIVE", Limit: 20, ExcludeCloseouts: true})
	if err != nil {
		t.Fatal(err)
	}
	if search.Count != 1 || search.Results[0]["memory_id"] != "mem_plain" {
		t.Fatalf("default search must exclude closeout: %#v", search)
	}
	if search.RankingVersion != "v3" || search.Limit != 20 || search.HasMore {
		t.Fatalf("search meta = %#v", search)
	}
	result := search.Results[0]
	for _, field := range []string{"matched_fields", "coverage", "snippet", "ranking_version", "score", "match_strategy"} {
		if _, ok := result[field]; !ok {
			t.Fatalf("missing %s in %#v", field, result)
		}
	}
	if result["ranking_version"] != "v3" {
		t.Fatalf("result ranking version = %v", result["ranking_version"])
	}
	withCloseouts, err := store.SearchMemories("迁移", Filter{Status: "ACTIVE", Limit: 20})
	if err != nil {
		t.Fatal(err)
	}
	if withCloseouts.Count != 2 {
		t.Fatalf("include closeouts count = %d", withCloseouts.Count)
	}

	if _, err := store.db.Exec(`UPDATE memories SET valid_until = '2020-01-01T00:00:00.000Z' WHERE memory_id = 'mem_plain'`); err != nil {
		t.Fatal(err)
	}
	active, err := store.SearchMemories("迁移", Filter{Status: "ACTIVE", Limit: 20, ExcludeCloseouts: true})
	if err != nil || active.Count != 0 {
		t.Fatalf("expired search = %#v err=%v", active, err)
	}
	withExpired, err := store.SearchMemories("迁移", Filter{
		Status: "ACTIVE", Limit: 20, ExcludeCloseouts: true, IncludeExpired: true,
	})
	if err != nil || withExpired.Count != 1 {
		t.Fatalf("include expired search = %#v err=%v", withExpired, err)
	}
	future := time.Now().UTC().Add(24 * time.Hour).Format(time.RFC3339)
	if _, err := store.db.Exec(`UPDATE memories SET valid_until = '2030-01-01T00:00:00.000Z' WHERE memory_id = 'mem_plain'`); err != nil {
		t.Fatal(err)
	}
	asOf, err := store.SearchMemories("迁移", Filter{
		Status: "ACTIVE", Limit: 20, ExcludeCloseouts: true, AsOf: future,
	})
	if err != nil || asOf.Count != 1 {
		t.Fatalf("as_of search = %#v err=%v", asOf, err)
	}
	if _, err := store.SearchMemories("迁移", Filter{Status: "ACTIVE", AsOf: "not-a-time"}); err == nil {
		t.Fatal("expected invalid as_of error")
	}
}
