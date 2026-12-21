package store

const schemaSQL = `
PRAGMA busy_timeout=10000;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY,
    domain TEXT NOT NULL DEFAULT 'general',
    entity TEXT NOT NULL DEFAULT 'user',
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    importance REAL NOT NULL DEFAULT 0.5,
    importance_base REAL NOT NULL DEFAULT 0.5,
    auto_delta REAL NOT NULL DEFAULT 0.0,
    hit_count INTEGER NOT NULL DEFAULT 0,
    reinforced_hits INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    importance_updated_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    valid_from TEXT,
    valid_until TEXT,
    observed_at TEXT,
    effective_at TEXT,
    source_ids TEXT NOT NULL DEFAULT '[]',
    detail_ref TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    checksum TEXT NOT NULL,
    compact_text TEXT NOT NULL,
    headline TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    search_text TEXT NOT NULL DEFAULT '',
    search_key TEXT NOT NULL DEFAULT '',
    search_entity TEXT NOT NULL DEFAULT '',
    search_tags TEXT NOT NULL DEFAULT '',
    search_value_headline TEXT NOT NULL DEFAULT '',
    search_value TEXT NOT NULL DEFAULT '',
    search_detail TEXT NOT NULL DEFAULT '',
    semantic_hash TEXT NOT NULL DEFAULT '',
    semantic_version INTEGER NOT NULL DEFAULT 1,
    impression_count INTEGER NOT NULL DEFAULT 0,
    opened_count INTEGER NOT NULL DEFAULT 0,
    reused_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS closeout_entries (
    entry_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    entry_index INTEGER NOT NULL,
    logged_at TEXT NOT NULL,
    value TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    type TEXT NOT NULL DEFAULT 'INFERENCE',
    client_id TEXT NOT NULL DEFAULT '',
    source_id TEXT,
    workspace_path TEXT,
    workspace_key TEXT,
    log_version INTEGER,
    idempotency_key TEXT,
    content_sha256 TEXT NOT NULL DEFAULT '',
    search_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(memory_id, entry_index),
    FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_closeout_logged ON closeout_entries(logged_at DESC, entry_id DESC);
CREATE INDEX IF NOT EXISTS idx_closeout_domain_logged ON closeout_entries(domain, logged_at DESC, entry_id DESC);
CREATE INDEX IF NOT EXISTS idx_closeout_cursor ON closeout_entries(logged_at DESC, entry_index DESC, entry_id DESC);
CREATE INDEX IF NOT EXISTS idx_memories_type ON memories(type);
CREATE INDEX IF NOT EXISTS idx_memories_status ON memories(status);
CREATE INDEX IF NOT EXISTS idx_memories_category ON memories(category);
CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_memories_entity ON memories(entity);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    search_key,
    search_entity,
    search_tags,
    search_value_headline,
    search_value,
    search_detail,
    content='memories',
    content_rowid='rowid',
    tokenize="unicode61 remove_diacritics 2"
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memory_fts(
        rowid, search_key, search_entity, search_tags,
        search_value_headline, search_value, search_detail
    ) VALUES (
        new.rowid, new.search_key, new.search_entity, new.search_tags,
        new.search_value_headline, new.search_value, new.search_detail
    );
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memory_fts(
        memory_fts, rowid, search_key, search_entity, search_tags,
        search_value_headline, search_value, search_detail
    ) VALUES (
        'delete', old.rowid, old.search_key, old.search_entity, old.search_tags,
        old.search_value_headline, old.search_value, old.search_detail
    );
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF
    search_key, search_entity, search_tags, search_value_headline, search_value, search_detail
ON memories BEGIN
    INSERT INTO memory_fts(
        memory_fts, rowid, search_key, search_entity, search_tags,
        search_value_headline, search_value, search_detail
    ) VALUES (
        'delete', old.rowid, old.search_key, old.search_entity, old.search_tags,
        old.search_value_headline, old.search_value, old.search_detail
    );
    INSERT INTO memory_fts(
        rowid, search_key, search_entity, search_tags,
        search_value_headline, search_value, search_detail
    ) VALUES (
        new.rowid, new.search_key, new.search_entity, new.search_tags,
        new.search_value_headline, new.search_value, new.search_detail
    );
END;
CREATE VIRTUAL TABLE IF NOT EXISTS closeout_entries_fts USING fts5(
    entry_id UNINDEXED,
    search_text,
    tokenize="unicode61 remove_diacritics 2"
);
CREATE TABLE IF NOT EXISTS versions (
    version_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    event TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    snapshot TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    UNIQUE(memory_id, version),
    FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_versions_memory ON versions(memory_id, version DESC);
CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    domain TEXT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    client_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    redacted INTEGER NOT NULL DEFAULT 1,
    content TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS conflicts (
    conflict_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    proposed_value TEXT NOT NULL,
    proposed_detail TEXT NOT NULL DEFAULT '{}',
    proposed_sources TEXT NOT NULL DEFAULT '[]',
    proposed_type TEXT NOT NULL DEFAULT 'INFERENCE',
    proposed_confidence REAL,
    proposed_importance REAL,
    proposed_tags TEXT NOT NULL DEFAULT '[]',
    base_version INTEGER NOT NULL DEFAULT 1,
    base_semantic_hash TEXT NOT NULL DEFAULT '',
    candidate_fingerprint TEXT NOT NULL DEFAULT '',
    evidence_count INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT,
    resolution TEXT,
    FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS evolution_ledger (
    adjustment_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    before_value REAL NOT NULL,
    after_value REAL NOT NULL,
    importance_base REAL NOT NULL,
    auto_delta REAL NOT NULL,
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evolution_memory ON evolution_ledger(memory_id, created_at DESC);
CREATE TABLE IF NOT EXISTS usage_events (
    event_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    event_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(memory_id, kind, event_key)
);
CREATE TABLE IF NOT EXISTS credentials (
    secret_id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    entity TEXT NOT NULL,
    key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL,
    ciphertext BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rotated_at TEXT,
    deleted_at TEXT,
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credentials_domain ON credentials(domain, status, updated_at DESC);
CREATE TABLE IF NOT EXISTS clients (
    client_id TEXT PRIMARY KEY,
    client_version TEXT NOT NULL DEFAULT '',
    capabilities TEXT NOT NULL DEFAULT '[]',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    bootstrap_count INTEGER NOT NULL DEFAULT 0,
    registered INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    result TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_resource ON audit_log(resource_type, resource_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_active_identity
    ON memories(domain, lower(entity), category, lower(key))
    WHERE status = 'ACTIVE';
CREATE UNIQUE INDEX IF NOT EXISTS idx_conflicts_open_fingerprint
    ON conflicts(memory_id, candidate_fingerprint)
    WHERE status = 'OPEN' AND candidate_fingerprint != '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_closeout_idempotency
    ON closeout_entries(memory_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_closeout_domain_idempotency
    ON closeout_entries(domain, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS vocab_domains (
    domain_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vocab_terms (
    term_id TEXT PRIMARY KEY,
    domain_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    canonical_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    definition TEXT NOT NULL DEFAULT '',
    value_format TEXT NOT NULL DEFAULT 'text',
    enum_values TEXT NOT NULL DEFAULT '[]',
    examples TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'PENDING',
    version INTEGER NOT NULL DEFAULT 1,
    proposed_by TEXT NOT NULL DEFAULT '',
    proposed_client TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    reviewed_by TEXT,
    reviewed_at TEXT,
    review_reason TEXT NOT NULL DEFAULT '',
    merged_into TEXT,
    FOREIGN KEY(domain_id) REFERENCES vocab_domains(domain_id),
    FOREIGN KEY(merged_into) REFERENCES vocab_terms(term_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_vocab_terms_name ON vocab_terms(domain_id, dimension, normalized_name);
CREATE INDEX IF NOT EXISTS idx_vocab_terms_status ON vocab_terms(domain_id, dimension, status);
CREATE TABLE IF NOT EXISTS vocab_term_aliases (
    domain_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    alias TEXT NOT NULL,
    alias_norm TEXT NOT NULL,
    term_id TEXT NOT NULL,
    PRIMARY KEY(domain_id, dimension, alias_norm),
    FOREIGN KEY(term_id) REFERENCES vocab_terms(term_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_vocab_alias_term ON vocab_term_aliases(term_id);
CREATE TABLE IF NOT EXISTS workspace_bindings (
    workspace_key TEXT PRIMARY KEY,
    workspace_path TEXT NOT NULL,
    domain_id TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    FOREIGN KEY(domain_id) REFERENCES vocab_domains(domain_id)
);
CREATE INDEX IF NOT EXISTS idx_workspace_bindings_domain ON workspace_bindings(domain_id, active);
CREATE TABLE IF NOT EXISTS instruction_docs (
    doc_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'markdown',
    content TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    checksum TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_client TEXT NOT NULL DEFAULT 'system'
);
CREATE TABLE IF NOT EXISTS instruction_doc_versions (
    doc_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    format TEXT NOT NULL,
    content TEXT NOT NULL,
    checksum TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    PRIMARY KEY(doc_key, version),
    FOREIGN KEY(doc_key) REFERENCES instruction_docs(doc_key) ON DELETE CASCADE
);
`
