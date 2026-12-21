package store

import (
	"crypto/sha256"
	"encoding/hex"
	"strings"
	"testing"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

const testSecretValue = "pm_abcdefghijklmnopqrstuvwxyz012345"

func insertSourceWithSecret(t *testing.T, store *Store, sourceID, domain, content string) {
	t.Helper()
	sum := sha256.Sum256([]byte(content))
	_, err := store.db.Exec(`INSERT INTO sources
		(source_id, domain, kind, title, client_id, actor_id, captured_at, redacted,
		 content, content_sha256, metadata)
		VALUES (?, ?, 'document', 'title', 'test', 'test', '2026-01-01T00:00:00Z', 1, ?, ?, '{}')`,
		sourceID, domain, content, hex.EncodeToString(sum[:]))
	if err != nil {
		t.Fatal(err)
	}
}

func insertCloseoutWithSecret(t *testing.T, store *Store, entryID, memoryID, domain, value string) {
	t.Helper()
	detail := `{"note":"has ` + testSecretValue + ` inside"}`
	searchText := textindex.BuildIndexText(value, detail)
	sum := sha256.Sum256([]byte(value))
	_, err := store.db.Exec(`INSERT INTO closeout_entries
		(entry_id, memory_id, domain, entry_index, logged_at, value, detail_json, type,
		 client_id, source_id, workspace_path, workspace_key, log_version, idempotency_key,
		 content_sha256, search_text, created_at)
		VALUES (?, ?, ?, 1, '2026-01-01T00:00:00Z', ?, ?, 'INFERENCE', 'test', NULL, NULL, NULL,
		 1, NULL, ?, ?, '2026-01-01T00:00:00Z')`,
		entryID, memoryID, domain, value, detail, hex.EncodeToString(sum[:]), searchText)
	if err != nil {
		t.Fatal(err)
	}
	_, err = store.db.Exec(`INSERT INTO closeout_entries_fts(entry_id, search_text) VALUES (?, ?)`,
		entryID, searchText)
	if err != nil {
		t.Fatal(err)
	}
}

func insertVersionWithSecret(t *testing.T, store *Store, versionID, memoryID, value string) {
	t.Helper()
	snapshot := canonicalJSON(map[string]any{
		"value":  value,
		"detail": map[string]any{"note": "has " + testSecretValue + " inside"},
	})
	sum := sha256.Sum256([]byte(snapshot))
	_, err := store.db.Exec(`INSERT INTO versions
		(version_id, memory_id, version, event, reason, snapshot, snapshot_sha256, created_at,
		 actor_id, client_id)
		VALUES (?, ?, 1, 'APPEND', '', ?, ?, '2026-01-01T00:00:00Z', 'test', 'test')`,
		versionID, memoryID, snapshot, hex.EncodeToString(sum[:]))
	if err != nil {
		t.Fatal(err)
	}
}

func countPlaintextOccurrences(t *testing.T, store *Store) int {
	t.Helper()
	checks := []string{
		`SELECT COUNT(*) FROM sources WHERE content LIKE '%` + testSecretValue + `%' OR title LIKE '%` + testSecretValue + `%'`,
		`SELECT COUNT(*) FROM closeout_entries WHERE value LIKE '%` + testSecretValue + `%' OR detail_json LIKE '%` + testSecretValue + `%'`,
		`SELECT COUNT(*) FROM closeout_entries_fts WHERE search_text LIKE '%` + testSecretValue + `%'`,
		`SELECT COUNT(*) FROM versions WHERE snapshot LIKE '%` + testSecretValue + `%'`,
	}
	total := 0
	for _, query := range checks {
		var count int
		if err := store.db.QueryRow(query).Scan(&count); err != nil {
			t.Fatal(err)
		}
		total += count
	}
	return total
}

func TestPurgeSecretsRedactsNonMemoryPayloads(t *testing.T) {
	store := newTestStore(t)
	insertMemory(t, store, "mem_test", "general", "EVENTS", "INFERENCE", "task_closeout_log",
		"log body", "[]", "log body", 0.5)
	insertSourceWithSecret(t, store, "src_test", "general", "document with "+testSecretValue)
	insertCloseoutWithSecret(t, store, "log_test", "mem_test", "general", "entry "+testSecretValue)
	insertVersionWithSecret(t, store, "ver_test", "mem_test", "snapshot "+testSecretValue)

	if got := countPlaintextOccurrences(t, store); got == 0 {
		t.Fatal("expected seeded plaintext before purge")
	}

	dryRun, err := store.PurgeSecrets(true, nil)
	if err != nil {
		t.Fatal(err)
	}
	if dryRun.SourcesPurged != 1 || dryRun.CloseoutsPurged != 1 || dryRun.VersionsPurged != 1 {
		t.Fatalf("dry-run counts wrong: %+v", dryRun)
	}
	if got := countPlaintextOccurrences(t, store); got == 0 {
		t.Fatal("dry-run must not modify stored plaintext")
	}

	result, err := store.PurgeSecrets(false, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.SourcesPurged != 1 || result.CloseoutsPurged != 1 || result.VersionsPurged != 1 {
		t.Fatalf("purge counts wrong: %+v", result)
	}
	if got := countPlaintextOccurrences(t, store); got != 0 {
		t.Fatalf("plaintext survived purge in %d places", got)
	}

	var content string
	if err := store.db.QueryRow(`SELECT content FROM sources WHERE source_id = 'src_test'`).Scan(&content); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(content, "[REDACTED]") {
		t.Fatalf("expected redaction marker, got %q", content)
	}
	if strings.Contains(content, testSecretValue) {
		t.Fatal("plaintext still present in source content")
	}
}

func TestPurgeSecretsSkipsCleanPayloads(t *testing.T) {
	store := newTestStore(t)
	insertSourceWithSecret(t, store, "src_clean", "general", "document without secrets")

	result, err := store.PurgeSecrets(false, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.SourcesPurged != 0 || result.CloseoutsPurged != 0 || result.VersionsPurged != 0 {
		t.Fatalf("expected no purges, got %+v", result)
	}
}

func TestPurgeSecretsRespectsDomainFilter(t *testing.T) {
	store := newTestStore(t)
	insertSourceWithSecret(t, store, "src_other", "relay", "document with "+testSecretValue)

	result, err := store.PurgeSecrets(false, []string{"general"})
	if err != nil {
		t.Fatal(err)
	}
	if result.SourcesPurged != 0 {
		t.Fatalf("domain filter not applied: %+v", result)
	}
	var content string
	if err := store.db.QueryRow(`SELECT content FROM sources WHERE source_id = 'src_other'`).Scan(&content); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(content, testSecretValue) {
		t.Fatal("out-of-domain source must not be modified")
	}
}
