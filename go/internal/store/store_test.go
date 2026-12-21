package store

import (
	"database/sql"
	"path/filepath"
	"testing"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

func newTestStore(t *testing.T) *Store {
	t.Helper()
	path := filepath.Join(t.TempDir(), "test.sqlite3")
	if err := CreateSchema(path); err != nil {
		t.Fatal(err)
	}
	store, err := Open(path, false)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	return store
}

func insertMemory(t *testing.T, store *Store, memoryID, domain, category, memoryType, key, value, tags, searchText string, importance float64) {
	t.Helper()
	insertMemoryWithEntity(t, store, memoryID, domain, "user", category, memoryType, key, value, tags, searchText, importance)
}

func insertMemoryWithEntity(t *testing.T, store *Store, memoryID, domain, entity, category, memoryType, key, value, tags, searchText string, importance float64) {
	t.Helper()
	fields := textindex.BuildSearchFields(key, entity, value, "", map[string]any{}, nil)
	_, err := store.db.Exec(`INSERT INTO memories
		(memory_id, domain, entity, category, key, value, value_norm, type, status, confidence,
		 importance, importance_base, created_at, updated_at, source_ids, tags, version,
		 checksum, compact_text, detail_json, search_text, search_key, search_entity,
		 search_tags, search_value_headline, search_value, search_detail)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', 1.0, ?, ?, '2026-01-01T00:00:00Z',
		 '2026-01-01T00:00:00Z', '[]', ?, 1, 'sha', ?, '{}', ?, ?, ?, ?, ?, ?, ?)`,
		memoryID, domain, entity, category, key, value, textindex.NormalizeValue(value), memoryType,
		importance, importance, tags, value, searchText,
		fields["key"], fields["entity"], fields["tags"], fields["value_headline"], fields["value"], fields["detail"])
	if err != nil {
		t.Fatal(err)
	}
}

func TestSearchMemoriesChineseBigramAndFilters(t *testing.T) {
	store := newTestStore(t)
	insertMemory(t, store, "mem_1", "pmemory", "PREFERENCES", "PREFERENCE", "go_migration", "语言改为 Go 迁移", `["go"]`, textindex.BuildIndexText("语言改为 Go 迁移", "go_migration"), 0.8)
	insertMemory(t, store, "mem_2", "general", "TECHNICAL", "FACT", "embedding", "向量模型暂时禁用", `["vector"]`, textindex.BuildIndexText("向量模型暂时禁用", "embedding"), 0.5)

	search, err := store.SearchMemories("语言", Filter{Domains: []string{"pmemory"}, Status: "ACTIVE", Limit: 20})
	if err != nil {
		t.Fatal(err)
	}
	if search.Count != 1 || search.Results[0]["memory_id"] != "mem_1" {
		t.Fatalf("unexpected search: %#v", search)
	}
	if search.Strategy != "all_terms" && search.Strategy != "any_term" && search.Strategy != "hybrid" {
		t.Fatalf("strategy = %q", search.Strategy)
	}
	if _, ok := search.Results[0]["score"]; !ok {
		t.Fatal("missing score")
	}
	if search.RankingVersion != "v3" {
		t.Fatalf("ranking_version = %q", search.RankingVersion)
	}
	if _, ok := search.Results[0]["matched_fields"]; !ok {
		t.Fatal("missing matched_fields")
	}
	if _, ok := search.Results[0]["coverage"]; !ok {
		t.Fatal("missing coverage")
	}

	byTag, err := store.SearchMemories("向量", Filter{Tag: "vector", Limit: 20})
	if err != nil {
		t.Fatal(err)
	}
	if byTag.Count != 1 || byTag.Results[0]["memory_id"] != "mem_2" {
		t.Fatalf("unexpected tag search: %#v", byTag)
	}
}

func TestListMemoriesAndGetMemory(t *testing.T) {
	store := newTestStore(t)
	insertMemory(t, store, "mem_1", "pmemory", "DECISIONS", "FACT", "language", "选择 Go", `["go"]`, textindex.BuildIndexText("选择 Go"), 0.7)

	list, err := store.ListMemories(Filter{Domain: "pmemory", Detail: true, Limit: 10})
	if err != nil {
		t.Fatal(err)
	}
	if len(list) != 1 || list[0]["key"] != "language" {
		t.Fatalf("list = %#v", list)
	}
	if _, ok := list[0]["detail"]; !ok {
		t.Fatal("detail missing")
	}
	got, err := store.GetMemory("mem_1", false)
	if err != nil {
		t.Fatal(err)
	}
	if got["value"] != "选择 Go" {
		t.Fatalf("value = %v", got["value"])
	}
	if _, err := store.GetMemory("missing", false); err == nil {
		t.Fatal("expected ErrNotFound")
	}
}

func TestCloseoutVocabularyInstructionAndHealth(t *testing.T) {
	store := newTestStore(t)
	insertMemory(t, store, "mem_1", "pmemory", "EVENTS", "INFERENCE", "task_closeout_log", "完成迁移", `["日志"]`, textindex.BuildIndexText("完成迁移"), 0.5)
	_, err := store.db.Exec(`INSERT INTO closeout_entries
		(entry_id, memory_id, domain, entry_index, logged_at, value, detail_json, type, client_id, created_at)
		VALUES ('log_1','mem_1','pmemory',1,'2026-01-01T00:00:00Z','完成迁移','{"status":"completed"}','INFERENCE','codex-desktop','2026-01-01T00:00:00Z')`)
	if err != nil {
		t.Fatal(err)
	}
	_, err = store.db.Exec(`INSERT INTO meta(key,value) VALUES ('schema_version','5'),('vocabulary_version','675'),('initialized_at','2026-01-01T00:00:00Z')`)
	if err != nil {
		t.Fatal(err)
	}
	_, err = store.db.Exec(`INSERT INTO vocab_domains(domain_id,name,description,status,created_at,updated_at) VALUES ('pmemory','P-Memory','','ACTIVE','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')`)
	if err != nil {
		t.Fatal(err)
	}
	_, err = store.db.Exec(`INSERT INTO vocab_terms(term_id,domain_id,dimension,category,canonical_name,normalized_name,status,version,created_at,updated_at) VALUES ('term_1','pmemory','key','EVENTS','task_closeout_log','task_closeout_log','ACTIVE',1,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')`)
	if err != nil {
		t.Fatal(err)
	}
	_, err = store.db.Exec(`INSERT INTO instruction_docs(doc_key,title,format,content,version,checksum,created_at,updated_at) VALUES ('global-memory','Global','markdown','body',8,'sha','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')`)
	if err != nil {
		t.Fatal(err)
	}

	closeouts, err := store.ListCloseouts(Filter{Domain: "pmemory", Limit: 20}, "", "迁移")
	if err != nil {
		t.Fatal(err)
	}
	if closeouts["count"] != 1 {
		t.Fatalf("closeouts = %#v", closeouts)
	}
	vocabulary, err := store.ListVocabulary([]string{"pmemory"}, "key", "ACTIVE", false, 0)
	if err != nil {
		t.Fatal(err)
	}
	if vocabulary["version"] != 675 {
		t.Fatalf("vocab version = %v", vocabulary["version"])
	}
	doc, err := store.GetInstruction("global-memory")
	if err != nil || doc["content"] != "body" {
		t.Fatalf("instruction = %#v err=%v", doc, err)
	}
	health := store.Health()
	if health["status"] != "healthy" || health["fts5"] != "ok" {
		t.Fatalf("health = %#v", health)
	}
	bootstrap, err := store.BootstrapRaw([]string{"pmemory"}, 100, 8000, 16000)
	if err != nil {
		t.Fatal(err)
	}
	if len(bootstrap["compact_index"].([]map[string]any)) != 1 {
		t.Fatalf("bootstrap compact = %#v", bootstrap["compact_index"])
	}
}

func TestOpenReadOnlyRejectsWrites(t *testing.T) {
	store := newTestStore(t)
	path := store.dbPath
	_ = store.Close()
	readOnly, err := Open(path, true)
	if err != nil {
		t.Fatal(err)
	}
	defer readOnly.Close()
	if _, err := readOnly.db.Exec(`INSERT INTO meta(key,value) VALUES ('x','y')`); err == nil {
		t.Fatal("read-only mode unexpectedly allowed a write")
	}
	var count int
	if err := readOnly.db.QueryRow(`SELECT COUNT(*) FROM memories`).Scan(&count); err != nil {
		t.Fatal(err)
	}
	_ = sql.ErrNoRows
}
