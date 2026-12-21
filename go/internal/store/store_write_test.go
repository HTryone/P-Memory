package store

import (
	"strings"
	"testing"
)

func writeIdentity() WriteIdentity {
	return WriteIdentity{ActorID: "test-key", ClientID: "test-client"}
}

func TestWriteStoreAddCandidateCreateAndSupersede(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()

	created, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "language_choice",
		Value: "选择 Go 作为迁移语言", Type: "INFERENCE", Confidence: 0.7, Reason: "test",
		AutoRegister: true, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	if created["candidate_status"] != "CREATED" {
		t.Fatalf("candidate_status = %v", created["candidate_status"])
	}
	memoryID := created["memory_id"]

	updated, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "language_choice",
		Value: "确定 Go 1.27", Type: "PREFERENCE", Confidence: 0.98, Reason: "stronger preference",
		AutoRegister: true, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	if updated["candidate_status"] != "AUTO_UPDATED" || updated["memory_id"] != memoryID {
		t.Fatalf("unexpected supersede result: %#v", updated)
	}
	if updated["candidate_status"] != "AUTO_UPDATED" {
		t.Fatalf("candidate_status = %v", updated["candidate_status"])
	}
	history, err := store.db.Query(`SELECT event FROM versions WHERE memory_id=? ORDER BY version`, memoryID)
	if err != nil {
		t.Fatal(err)
	}
	defer history.Close()
	events := make([]string, 0, 2)
	for history.Next() {
		var event string
		if err := history.Scan(&event); err != nil {
			t.Fatal(err)
		}
		events = append(events, event)
	}
	if len(events) < 2 || events[len(events)-1] != "SUPERSEDE" {
		t.Fatalf("events = %#v", events)
	}
}

func TestWriteStoreCloseoutAppend(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()
	request := CandidateRequest{
		Domain: "pmemory", Entity: "task", Category: "EVENTS", Key: "task_closeout_log",
		Value: "完成写入层测试", Type: "INFERENCE", Confidence: 0.8, Reason: "test",
		AutoRegister: true, Identity: identity, WorkspacePath: `D:\perca\pmemory`,
		WorkspaceKey: `d:\perca\pmemory`,
	}
	created, err := store.AddCandidate(request)
	if err != nil {
		t.Fatal(err)
	}
	if created["candidate_status"] != "CREATED" || created["log_entry_count"] != 1 {
		t.Fatalf("created closeout = %#v", created)
	}
	request.Value = "提交写入层"
	appended, err := store.AddCandidate(request)
	if err != nil {
		t.Fatal(err)
	}
	if appended["candidate_status"] != "APPENDED" || appended["log_entry_count"] != 2 {
		t.Fatalf("appended closeout = %#v", appended)
	}
	var count int
	if err := store.db.QueryRow(`SELECT COUNT(*) FROM closeout_entries WHERE memory_id=?`, created["memory_id"]).Scan(&count); err != nil {
		t.Fatal(err)
	}
	if count != 2 {
		t.Fatalf("closeout entry count = %d", count)
	}
	closeouts, err := store.ListCloseouts(Filter{Domain: "pmemory", Limit: 20}, "", "提交")
	if err != nil {
		t.Fatal(err)
	}
	if closeouts["count"] != 1 {
		t.Fatalf("closeout search = %#v", closeouts)
	}
}

func TestWriteStoreSourceAndConflict(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()
	sourceID, err := store.createSource(SourceRequest{
		Domain: "pmemory", Kind: "document", Title: "测试来源", Content: "some content",
		Metadata: map[string]any{"kind": "test"}, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	var redacted, title string
	if err := store.db.QueryRow(`SELECT title, redacted FROM sources WHERE source_id=?`, sourceID).Scan(&title, &redacted); err != nil {
		t.Fatal(err)
	}
	if title != "测试来源" || redacted != "0" {
		t.Fatalf("source = %q %q", title, redacted)
	}
	created, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "source_test",
		Value: "first", Type: "INFERENCE", Confidence: 0.6, AutoRegister: true, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	conflict, err := store.CreateConflict(ConflictRequest{
		MemoryID: strings.TrimSpace(created["memory_id"].(string)), ProposedValue: "second",
		Reason: "competing", ProposedDetail: map[string]any{"note": "x"},
		ProposedSources: []string{sourceID}, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	resolved, err := store.ResolveConflict(conflict["conflict_id"].(string), "accept", identity)
	if err != nil {
		t.Fatal(err)
	}
	if resolved["status"] != "RESOLVED" {
		t.Fatalf("resolved = %#v", resolved)
	}
	current, err := store.GetMemory(created["memory_id"].(string), false)
	if err != nil {
		t.Fatal(err)
	}
	if current["value"] != "second" {
		t.Fatalf("value = %v", current["value"])
	}
}

func TestWriteStoreTermProposalAndReview(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()
	term, err := store.ProposeTerm(TermRequest{
		Domain: "agents", Dimension: "key", Category: "TECHNICAL", CanonicalName: "agent_memory",
		Definition: "test", Reason: "test", DomainName: "Agents", AutoApprove: false, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	if term["status"] != "PENDING" {
		t.Fatalf("term status = %v", term["status"])
	}
	approved, err := store.ReviewTerm(term["term_id"].(string), "approve", "ok", identity)
	if err != nil {
		t.Fatal(err)
	}
	if approved["status"] != "ACTIVE" {
		t.Fatalf("approved status = %v", approved["status"])
	}
	_, err = store.AddCandidate(CandidateRequest{
		Domain: "agents", Entity: "agent", Category: "TECHNICAL", Key: "agent_memory",
		Value: "usable", Type: "INFERENCE", Confidence: 0.7, AutoRegister: true, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
}

func TestWriteStoreUpdateRestoreDelete(t *testing.T) {
	store := newTestStore(t)
	identity := writeIdentity()
	created, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "lifecycle",
		Value: "v1", Type: "INFERENCE", Confidence: 0.7, AutoRegister: true, Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	memoryID := created["memory_id"].(string)
	value := "v2"
	updated, err := store.UpdateMemory(memoryID, MemoryUpdate{
		Value: &value, Reason: "update", Identity: identity,
	})
	if err != nil {
		t.Fatal(err)
	}
	if updated["value"] != "v2" || updated["version"] != 2 {
		t.Fatalf("updated = %#v", updated)
	}
	restored, err := store.RestoreVersion(memoryID, 1, identity)
	if err != nil {
		t.Fatal(err)
	}
	if restored["value"] != "v1" || restored["version"] != 3 {
		t.Fatalf("restored = %#v", restored)
	}
	deleted, err := store.DeleteMemory(memoryID, false, "cleanup", identity)
	if err != nil {
		t.Fatal(err)
	}
	if deleted["status"] != "DELETED" {
		t.Fatalf("deleted = %#v", deleted)
	}
}

func TestWriteStoreReadOnlyRejectsWrite(t *testing.T) {
	store := newTestStore(t)
	store.readOnly = true
	_, err := store.AddCandidate(CandidateRequest{
		Domain: "pmemory", Entity: "pmemory", Category: "DECISIONS", Key: "readonly",
		Value: "blocked", Confidence: 0.7, Identity: writeIdentity(),
	})
	if err != ErrReadOnlyStore {
		t.Fatalf("err = %v", err)
	}
}
