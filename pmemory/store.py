from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from pmemory.config import Settings
from pmemory.errors import AppError, ConflictError, NotFoundError, ValidationError
from pmemory.textindex import build_index_text, canonical_json, excerpt, normalize_tag, normalize_value
from pmemory.timeutil import normalize_time, now_iso
from pmemory.workspace_paths import normalize_workspace_path, workspace_is_within


CATEGORIES = [
    "USER_PROFILE", "PREFERENCES", "SKILLS", "DEVICES", "FINANCE", "TECHNICAL", "PROJECTS",
    "PROJECT_STATUS", "ARCHITECTURE", "CONFIGURATION", "DECISIONS", "HISTORY", "EPISODES",
    "EVENTS", "CONVERSATION_SUMMARIES", "COMPLETED_TASKS", "PENDING_TASKS",
]
MEMORY_TYPES = ["FACT", "PREFERENCE", "GOAL", "INFERENCE", "UNKNOWN"]
MEMORY_TYPE_RANK = {"UNKNOWN": 0, "INFERENCE": 1, "GOAL": 2, "PREFERENCE": 3, "FACT": 3}
STATUSES = ["ACTIVE", "SUPERSEDED", "EXPIRED", "ARCHIVED", "DELETED"]
DEFAULT_DOMAIN = "general"
DEFAULT_DOMAIN_NAME = "通用"
CLOSEOUT_LOG_ENTITY = "task"
CLOSEOUT_LOG_CATEGORY = "EVENTS"
CLOSEOUT_LOG_KEY = "task_closeout_log"
CLOSEOUT_LOG_TAG = "日志"
CORE_CLOSEOUT_TERMS = (
    ("entity", "", CLOSEOUT_LOG_ENTITY, "Canonical actor for task closeout and work logs."),
    ("key", CLOSEOUT_LOG_CATEGORY, CLOSEOUT_LOG_KEY, "Append-only task, deployment and progress closeout log."),
    ("tag", "", CLOSEOUT_LOG_TAG, "Task closeout and durable work log tag."),
)
CORE_CLOSEOUT_IDENTITIES = {
    ("entity", CLOSEOUT_LOG_ENTITY),
    ("key", CLOSEOUT_LOG_KEY),
    ("tag", CLOSEOUT_LOG_TAG),
}
DIMENSIONS = ["entity", "key", "tag"]
TERM_STATUSES = ["PENDING", "ACTIVE", "REJECTED", "DEPRECATED"]
VALUE_FORMATS = ["text", "number", "integer", "boolean", "date", "datetime", "enum", "json"]
DOMAIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
TERM_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
INSTRUCTION_DOC_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
INSTRUCTION_FORMATS = ["markdown", "text"]


def _is_core_closeout_term(row: sqlite3.Row) -> bool:
    return (
        str(row["dimension"]),
        str(row["canonical_name"]),
    ) in CORE_CLOSEOUT_IDENTITIES


SCHEMA_SQL = """
PRAGMA busy_timeout=10000;
PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;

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
    source_ids TEXT NOT NULL DEFAULT '[]',
    detail_ref TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    checksum TEXT NOT NULL,
    compact_text TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    search_text TEXT NOT NULL DEFAULT ''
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
    created_at TEXT NOT NULL,
    UNIQUE(memory_id, entry_index),
    FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_closeout_logged ON closeout_entries(logged_at DESC, entry_id DESC);
CREATE INDEX IF NOT EXISTS idx_closeout_domain_logged
    ON closeout_entries(domain, logged_at DESC, entry_id DESC);

CREATE INDEX IF NOT EXISTS idx_memories_type ON memories(type);
CREATE INDEX IF NOT EXISTS idx_memories_status ON memories(status);
CREATE INDEX IF NOT EXISTS idx_memories_category ON memories(category);
CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_memories_entity ON memories(entity);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    search_text,
    content='memories',
    content_rowid='rowid',
    tokenize="unicode61 remove_diacritics 2"
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memory_fts(rowid, search_text) VALUES (new.rowid, new.search_text);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, search_text) VALUES('delete', old.rowid, old.search_text);
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF search_text ON memories BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, search_text) VALUES('delete', old.rowid, old.search_text);
    INSERT INTO memory_fts(rowid, search_text) VALUES (new.rowid, new.search_text);
END;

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
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT,
    resolution TEXT,
    FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
);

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

CREATE UNIQUE INDEX IF NOT EXISTS idx_vocab_terms_name
    ON vocab_terms(domain_id, dimension, normalized_name);
CREATE INDEX IF NOT EXISTS idx_vocab_terms_status
    ON vocab_terms(domain_id, dimension, status);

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

CREATE INDEX IF NOT EXISTS idx_workspace_bindings_domain
    ON workspace_bindings(domain_id, active);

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
"""


def new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def normalize_domain(domain: str | None) -> str:
    cleaned = unicodedata.normalize("NFKC", str(domain or DEFAULT_DOMAIN)).strip().lower()
    if not DOMAIN_ID_RE.match(cleaned):
        raise ValidationError(
            "domain must be 2-40 characters: lowercase letters, digits, '_' or '-', starting with a letter."
        )
    return cleaned


def expand_visible_domains(domain_scope: str | None) -> list[str] | None:
    if not domain_scope:
        return None
    scoped = normalize_domain(domain_scope)
    if scoped == DEFAULT_DOMAIN:
        return [DEFAULT_DOMAIN]
    return [scoped, DEFAULT_DOMAIN]


def _normalize_domains(domains: Iterable[str] | None) -> list[str] | None:
    if not domains:
        return None
    normalized = list(dict.fromkeys(normalize_domain(item) for item in domains if str(item).strip()))
    return normalized or None


def normalize_term_name(dimension: str, raw: str) -> str:
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if dimension in {"entity", "key"}:
        text = text.lower()
        if not TERM_NAME_RE.match(text):
            raise ValidationError(
                f"{dimension} name must be lowercase snake_case/kebab-case (2-64 chars: a-z, 0-9, '_' or '-')."
            )
        return text
    normalized = normalize_tag(text)
    if not normalized or len(normalized) > 64:
        raise ValidationError("tag term must be 1-64 characters.")
    return normalized


class MemoryStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        settings.ensure_dirs()
        self._local = threading.local()
        self._shared_connections: list[sqlite3.Connection] = []
        self._shared_lock = threading.Lock()
        self._generation = 0
        self.initialize()

    def _new_connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.settings.db_path), timeout=10.0, check_same_thread=False, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def connection(self) -> sqlite3.Connection:
        generation = self._generation
        connection = getattr(self._local, "connection", None)
        if connection is not None and getattr(self._local, "generation", -1) == generation:
            try:
                connection.execute("SELECT 1")
                return connection
            except sqlite3.ProgrammingError:
                pass
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
        connection = self._new_connection()
        with self._shared_lock:
            self._shared_connections.append(connection)
        self._local.connection = connection
        self._local.generation = generation
        return connection

    def close_all_shared_connections(self) -> None:
        with self._shared_lock:
            connections = list(self._shared_connections)
            self._shared_connections = []
            self._generation += 1
        for connection in connections:
            try:
                if connection.in_transaction:
                    connection.commit()
                connection.close()
            except Exception:
                pass
        self._local.connection = None

    @contextmanager
    def isolated_connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._new_connection()
        try:
            yield connection
        finally:
            try:
                connection.close()
            except Exception:
                pass

    def release_thread_connection(self) -> None:
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            try:
                if connection.in_transaction:
                    connection.rollback()
            except Exception:
                pass
            try:
                connection.close()
            except Exception:
                pass
            with self._shared_lock:
                self._shared_connections = [item for item in self._shared_connections if item is not connection]
        self._local.connection = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connection()
        if connection.in_transaction:
            yield connection
            return
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()

    def initialize(self) -> None:
        connection = self.connection()
        connection.executescript(SCHEMA_SQL)
        connection.commit()
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(memories)").fetchall()}
        if "domain" not in columns:
            connection.execute("ALTER TABLE memories ADD COLUMN domain TEXT NOT NULL DEFAULT 'general'")
            connection.commit()
        source_columns = {row["name"] for row in connection.execute("PRAGMA table_info(sources)").fetchall()}
        if "domain" not in source_columns:
            connection.execute("ALTER TABLE sources ADD COLUMN domain TEXT")
            connection.commit()
        connection.execute(
            """UPDATE sources
               SET domain = (
                   SELECT CASE WHEN COUNT(DISTINCT m.domain) = 1 THEN MIN(m.domain) ELSE NULL END
                   FROM memories m
                   WHERE EXISTS (
                       SELECT 1 FROM json_each(m.source_ids) j WHERE j.value = sources.source_id
                   )
               )
               WHERE domain IS NULL"""
        )
        optional_columns = {
            "importance_base": "REAL",
            "auto_delta": "REAL NOT NULL DEFAULT 0.0",
            "hit_count": "INTEGER NOT NULL DEFAULT 0",
            "reinforced_hits": "INTEGER NOT NULL DEFAULT 0",
            "last_used_at": "TEXT",
            "importance_updated_at": "TEXT",
        }
        for name, definition in optional_columns.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE memories ADD COLUMN {name} {definition}")
        connection.execute(
            "UPDATE memories SET importance_base = importance WHERE importance_base IS NULL"
        )
        connection.execute(
            "UPDATE memories SET importance_updated_at = updated_at "
            "WHERE importance_updated_at IS NULL"
        )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_memories_domain ON memories(domain)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_sources_domain ON sources(domain)")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_importance "
            "ON memories(status, importance DESC, updated_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_used ON memories(last_used_at DESC)"
        )
        connection.commit()
        self._ensure_meta_defaults(connection)
        self._backfill_closeout_entries(connection)
        self._seed_vocabulary()
        self._seed_instruction_docs()

    def _ensure_meta_defaults(self, connection: sqlite3.Connection) -> None:
        defaults = {
            "schema_version": "5",
            "memory_protocol_version": "1.4",
            "system_name": "P-Memory",
            "initialized_at": now_iso(),
            "vocabulary_version": "1",
        }
        for key, value in defaults.items():
            connection.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (key, value))
        connection.execute(
            "UPDATE meta SET value = '5' WHERE key = 'schema_version' AND value IN ('1', '2', '3', '4', '')"
        )
        connection.execute(
            "UPDATE meta SET value = '1.4' "
            "WHERE key = 'memory_protocol_version' AND value IN ('1.0', '1.1', '1.2', '1.3', '')"
        )
        connection.commit()

    def get_meta(self, key: str) -> str | None:
        row = self.connection().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # ------------------------------------------------------------------
    # Vocabulary / controlled terms

    def vocab_version(self) -> int:
        raw = self.get_meta("vocabulary_version") or "1"
        try:
            return int(raw)
        except ValueError:
            return 1

    @staticmethod
    def _bump_vocab(connection: sqlite3.Connection) -> int:
        row = connection.execute("SELECT value FROM meta WHERE key = 'vocabulary_version'").fetchone()
        try:
            current = int(row["value"]) if row else 1
        except (TypeError, ValueError):
            current = 1
        next_value = current + 1
        connection.execute(
            "INSERT INTO meta(key, value) VALUES ('vocabulary_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(next_value),),
        )
        return next_value

    @staticmethod
    def _domain_payload(row: sqlite3.Row) -> dict:
        return {
            "domain": row["domain_id"],
            "name": row["name"],
            "description": row["description"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _term_payload(row: sqlite3.Row) -> dict:
        return {
            "term_id": row["term_id"],
            "domain": row["domain_id"],
            "dimension": row["dimension"],
            "category": row["category"] or None,
            "canonical_name": row["canonical_name"],
            "aliases": _loads(row["aliases"], []),
            "definition": row["definition"],
            "value_format": row["value_format"],
            "enum_values": _loads(row["enum_values"], []),
            "examples": _loads(row["examples"], []),
            "status": row["status"],
            "version": row["version"],
            "proposed_by": row["proposed_by"],
            "proposed_client": row["proposed_client"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "reviewed_by": row["reviewed_by"],
            "reviewed_at": row["reviewed_at"],
            "review_reason": row["review_reason"],
            "merged_into": row["merged_into"],
        }

    def _term_row(self, term_id: str) -> sqlite3.Row:
        row = self.connection().execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
        if row is None:
            raise NotFoundError("Vocabulary term not found.")
        return row

    def get_term(self, term_id: str) -> dict:
        return self._term_payload(self._term_row(term_id))

    def _alias_row(
        self, connection: sqlite3.Connection, domain: str, dimension: str, normalized: str
    ) -> sqlite3.Row | None:
        return connection.execute(
            """SELECT t.* FROM vocab_term_aliases a
               JOIN vocab_terms t ON t.term_id = a.term_id
               WHERE a.domain_id = ? AND a.dimension = ? AND a.alias_norm = ?""",
            (domain, dimension, normalized),
        ).fetchone()

    @staticmethod
    def _validate_term_options(
        value_format: str, enum_values: list[Any] | None, examples: list[Any] | None
    ) -> tuple[str, list[str], list[str]]:
        fmt = str(value_format or "text").strip().lower()
        if fmt not in VALUE_FORMATS:
            raise ValidationError(f"Unsupported value_format. Allowed: {', '.join(VALUE_FORMATS)}")
        cleaned_enum = [str(item).strip() for item in (enum_values or []) if str(item).strip()]
        if fmt == "enum" and not cleaned_enum:
            raise ValidationError("enum_values must contain at least one value when value_format is 'enum'.")
        if fmt != "enum":
            cleaned_enum = []
        cleaned_examples = [str(item).strip() for item in (examples or []) if str(item).strip()][:20]
        return fmt, cleaned_enum, cleaned_examples

    def _write_aliases(
        self,
        connection: sqlite3.Connection,
        *,
        term_id: str,
        domain: str,
        dimension: str,
        canonical_norm: str,
        aliases: list[str],
    ) -> None:
        names = list(dict.fromkeys([canonical_norm, *aliases]))
        for alias in names:
            existing = connection.execute(
                """SELECT a.term_id, t.canonical_name FROM vocab_term_aliases a
                   JOIN vocab_terms t ON t.term_id = a.term_id
                   WHERE a.domain_id = ? AND a.dimension = ? AND a.alias_norm = ? AND a.term_id <> ?""",
                (domain, dimension, alias, term_id),
            ).fetchone()
            if existing is not None:
                raise ConflictError(
                    f"Name or alias '{alias}' already belongs to term '{existing['canonical_name']}'.",
                    details={"term_id": existing["term_id"], "canonical_name": existing["canonical_name"]},
                    code="VOCABULARY_ALIAS_CONFLICT",
                )
        connection.execute("DELETE FROM vocab_term_aliases WHERE term_id = ?", (term_id,))
        for alias in names:
            connection.execute(
                """INSERT INTO vocab_term_aliases(domain_id, dimension, alias, alias_norm, term_id)
                   VALUES (?, ?, ?, ?, ?)""",
                (domain, dimension, alias, alias, term_id),
            )

    def _create_term_row(
        self,
        connection: sqlite3.Connection,
        *,
        domain: str,
        dimension: str,
        category: str,
        canonical_name: str,
        normalized_name: str,
        aliases: list[str],
        definition: str,
        value_format: str,
        enum_values: list[str],
        examples: list[str],
        status: str,
        actor_id: str,
        client_id: str,
        reason: str,
    ) -> sqlite3.Row:
        term_id = new_id("term_")
        timestamp = now_iso()
        connection.execute(
            """INSERT INTO vocab_terms
               (term_id, domain_id, dimension, category, canonical_name, normalized_name, aliases,
                definition, value_format, enum_values, examples, status, version, proposed_by,
                proposed_client, created_at, updated_at, reviewed_by, reviewed_at, review_reason)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)""",
            (
                term_id, domain, dimension, category, canonical_name, normalized_name, _json(aliases),
                definition, value_format, _json(enum_values), _json(examples), status, actor_id,
                client_id, timestamp, timestamp,
                actor_id if status == "ACTIVE" else None,
                timestamp if status == "ACTIVE" else None,
                reason if status == "ACTIVE" else "",
            ),
        )
        self._write_aliases(
            connection, term_id=term_id, domain=domain, dimension=dimension,
            canonical_norm=normalized_name, aliases=aliases,
        )
        self._bump_vocab(connection)
        self.audit(
            actor_id=actor_id, client_id=client_id,
            action="vocab.term.activate" if status == "ACTIVE" else "vocab.term.propose",
            resource_type="vocab_term", resource_id=term_id, result="success",
            status_code=201, connection=connection,
            detail={"domain": domain, "dimension": dimension, "canonical_name": canonical_name, "status": status},
        )
        return connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()

    def _ensure_closeout_log_terms(
        self,
        connection: sqlite3.Connection,
        domain: str,
        *,
        actor_id: str,
        client_id: str,
        reason: str,
    ) -> None:
        for dimension, category, canonical_name, definition in CORE_CLOSEOUT_TERMS:
            normalized = normalize_term_name(dimension, canonical_name)
            if self._alias_row(connection, domain, dimension, normalized) is not None:
                continue
            self._create_term_row(
                connection,
                domain=domain,
                dimension=dimension,
                category=category,
                canonical_name=normalized,
                normalized_name=normalized,
                aliases=[],
                definition=definition,
                value_format="text",
                enum_values=[],
                examples=[],
                status="ACTIVE",
                actor_id=actor_id,
                client_id=client_id,
                reason=reason,
            )

    def _reactivate_rejected(
        self, connection: sqlite3.Connection, row: sqlite3.Row, *, status: str,
        actor_id: str, client_id: str, reason: str,
    ) -> sqlite3.Row:
        timestamp = now_iso()
        connection.execute(
            """UPDATE vocab_terms SET status=?, version=version+1, updated_at=?, proposed_by=?,
               proposed_client=?, reviewed_by=?, reviewed_at=?, review_reason=?, merged_into=NULL
               WHERE term_id=?""",
            (
                status, timestamp, actor_id, client_id,
                actor_id if status == "ACTIVE" else None,
                timestamp if status == "ACTIVE" else None,
                reason if status == "ACTIVE" else "", row["term_id"],
            ),
        )
        self._bump_vocab(connection)
        self.audit(
            actor_id=actor_id, client_id=client_id,
            action="vocab.term.activate" if status == "ACTIVE" else "vocab.term.propose",
            resource_type="vocab_term", resource_id=row["term_id"], result="success",
            status_code=200, connection=connection,
            detail={"domain": row["domain_id"], "dimension": row["dimension"],
                    "canonical_name": row["canonical_name"], "status": status},
        )
        return self._term_row(row["term_id"])

    def ensure_domain(
        self, domain: str | None = None, *, name: str | None = None, description: str = "",
        auto_create: bool = False, actor_id: str, client_id: str,
    ) -> dict:
        domain_id = normalize_domain(domain)
        row = self.connection().execute(
            "SELECT * FROM vocab_domains WHERE domain_id = ?", (domain_id,)
        ).fetchone()
        if row is not None:
            if row["status"] != "ACTIVE":
                raise ValidationError(f"Vocabulary domain '{domain_id}' is not active.")
            return self._domain_payload(row)
        if not auto_create:
            raise AppError(
                "VOCABULARY_DOMAIN_REQUIRED",
                f"Vocabulary domain '{domain_id}' does not exist. Propose a term in this domain with "
                "domain_name/domain_description (a vocabulary manager auto-creates it), or create the domain first.",
                422,
                {"domain": domain_id, "suggested_tool": "memory_propose_term"},
            )
        timestamp = now_iso()
        with self.transaction() as connection:
            exists = connection.execute(
                "SELECT * FROM vocab_domains WHERE domain_id = ?", (domain_id,)
            ).fetchone()
            if exists is not None:
                return self._domain_payload(exists)
            connection.execute(
                """INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
                   VALUES (?, ?, ?, 'ACTIVE', ?, ?)""",
                (domain_id, str(name or domain_id).strip() or domain_id, str(description or "").strip(),
                 timestamp, timestamp),
            )
            self._ensure_closeout_log_terms(
                connection, domain_id, actor_id=actor_id, client_id=client_id,
                reason="Seed core task closeout log vocabulary for new domain",
            )
            self._bump_vocab(connection)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="vocab.domain.create",
                resource_type="vocab_domain", resource_id=domain_id, result="success",
                status_code=201, connection=connection,
                detail={"name": name or domain_id, "description": description},
            )
            created = connection.execute(
                "SELECT * FROM vocab_domains WHERE domain_id = ?", (domain_id,)
            ).fetchone()
        return self._domain_payload(created)

    def create_domain(
        self, domain_id: str, name: str = "", description: str = "",
        *, actor_id: str, client_id: str,
    ) -> dict:
        domain = normalize_domain(domain_id)
        existing = self.connection().execute(
            "SELECT * FROM vocab_domains WHERE domain_id = ?", (domain,)
        ).fetchone()
        if existing is not None:
            return {**self._domain_payload(existing), "already_exists": True}
        payload = self.ensure_domain(
            domain, name=name, description=description, auto_create=True,
            actor_id=actor_id, client_id=client_id,
        )
        return {**payload, "already_exists": False}

    def list_domains(self, *, include_archived: bool = False, include_pending: bool = False) -> list[dict]:
        if include_archived:
            rows = self.connection().execute(
                "SELECT * FROM vocab_domains ORDER BY domain_id"
            ).fetchall()
        elif include_pending:
            rows = self.connection().execute(
                "SELECT * FROM vocab_domains WHERE status IN ('ACTIVE', 'PENDING') ORDER BY domain_id"
            ).fetchall()
        else:
            rows = self.connection().execute(
                "SELECT * FROM vocab_domains WHERE status = 'ACTIVE' ORDER BY domain_id"
            ).fetchall()
        return [self._domain_payload(row) for row in rows]

    @staticmethod
    def _workspace_binding_payload(row: sqlite3.Row) -> dict:
        normalized_path = str(row["workspace_path"])
        separator = "\\" if (
            ":" in normalized_path[:3]
            or normalized_path.startswith("\\\\")
            or "\\" in normalized_path
        ) else "/"
        return {
            "workspace_key": row["workspace_key"],
            "workspace_path": normalized_path,
            "separator": separator,
            "domain": row["domain_id"],
            "active": bool(row["active"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "created_by": row["created_by"],
            "updated_by": row["updated_by"],
        }

    def find_workspace_binding(self, workspace_key: str) -> dict | None:
        rows = self.connection().execute(
            "SELECT * FROM workspace_bindings WHERE active = 1"
        ).fetchall()
        matches: list[tuple[int, sqlite3.Row]] = []
        for row in rows:
            base = self._workspace_binding_payload(row)
            if workspace_is_within(workspace_key, str(row["workspace_key"]), str(base["separator"])):
                matches.append((len(str(row["workspace_key"])), row))
        if not matches:
            return None
        matches.sort(key=lambda item: item[0], reverse=True)
        return self._workspace_binding_payload(matches[0][1])

    def list_workspace_bindings(self, *, include_inactive: bool = False) -> list[dict]:
        where = "" if include_inactive else " WHERE active = 1"
        rows = self.connection().execute(
            f"SELECT * FROM workspace_bindings{where} ORDER BY workspace_key"
        ).fetchall()
        return [self._workspace_binding_payload(row) for row in rows]

    def _workspace_binding_precondition(
        self,
        connection: sqlite3.Connection,
        workspace_path: str,
        domain: str,
        *,
        force: bool = False,
    ) -> tuple[dict[str, str | bool], str, sqlite3.Row | None]:
        try:
            normalized = normalize_workspace_path(workspace_path)
        except ValueError as exc:
            raise ValidationError(
                "workspace_path must be an absolute filesystem path.",
                {"workspace_path": workspace_path},
                code="WORKSPACE_INVALID",
            ) from exc
        domain_id = normalize_domain(domain)
        if domain_id == DEFAULT_DOMAIN:
            raise ValidationError(
                "A workspace cannot be bound to general; general remains the shared cross-business domain.",
                {"domain": domain_id},
                code="WORKSPACE_GENERAL_FORBIDDEN",
            )
        workspace_key = str(normalized["key"])
        current = connection.execute(
            "SELECT * FROM workspace_bindings WHERE workspace_key = ?",
            (workspace_key,),
        ).fetchone()
        if (
            current is not None
            and current["active"]
            and current["domain_id"] != domain_id
            and not force
        ):
            raise ConflictError(
                f"Workspace is already bound to '{current['domain_id']}'. "
                "Use force=true only for an intentional rebind.",
                {
                    "workspace_path": str(normalized["path"]),
                    "existing_domain": current["domain_id"],
                    "requested_domain": domain_id,
                },
                code="WORKSPACE_ALREADY_BOUND",
            )
        return normalized, domain_id, current

    def validate_workspace_binding(
        self,
        workspace_path: str,
        domain: str,
        *,
        force: bool = False,
    ) -> dict:
        normalized, domain_id, _current = self._workspace_binding_precondition(
            self.connection(), workspace_path, domain, force=force
        )
        return {"workspace": normalized, "domain": domain_id}

    def bind_workspace(
        self,
        workspace_path: str,
        domain: str,
        *,
        actor_id: str,
        client_id: str,
        force: bool = False,
        reason: str = "",
    ) -> dict:
        domain_row = self.connection().execute(
            "SELECT * FROM vocab_domains WHERE domain_id = ? AND status = 'ACTIVE'",
            (normalize_domain(domain),),
        ).fetchone()
        if domain_row is None:
            domain_id = normalize_domain(domain)
            raise ValidationError(
                f"Vocabulary domain '{domain_id}' is not active.",
                {"domain": domain_id, "suggested_tool": "create_domain"},
                code="WORKSPACE_DOMAIN_REQUIRED",
            )
        timestamp = now_iso()
        with self.transaction() as connection:
            normalized, domain_id, current = self._workspace_binding_precondition(
                connection, workspace_path, domain, force=force
            )
            workspace_key = str(normalized["key"])
            previous_domain = str(current["domain_id"]) if current is not None else None
            if current is None:
                connection.execute(
                    """INSERT INTO workspace_bindings
                       (workspace_key, workspace_path, domain_id, active, created_at, updated_at,
                        created_by, updated_by)
                       VALUES (?, ?, ?, 1, ?, ?, ?, ?)""",
                    (
                        workspace_key, str(normalized["path"]), domain_id, timestamp, timestamp,
                        actor_id, actor_id,
                    ),
                )
                action = "workspace.bind"
            else:
                connection.execute(
                    """UPDATE workspace_bindings
                       SET workspace_path=?, domain_id=?, active=1, updated_at=?, updated_by=?
                       WHERE workspace_key=?""",
                    (str(normalized["path"]), domain_id, timestamp, actor_id, workspace_key),
                )
                action = "workspace.rebind" if previous_domain and previous_domain != domain_id else "workspace.bind"
            self.audit(
                actor_id=actor_id,
                client_id=client_id,
                action=action,
                resource_type="workspace",
                resource_id=workspace_key,
                result="success",
                status_code=201,
                connection=connection,
                detail={
                    "workspace_path": str(normalized["path"]),
                    "previous_domain": previous_domain,
                    "domain": domain_id,
                    "force": bool(force),
                    "reason": reason,
                },
            )
            saved = connection.execute(
                "SELECT * FROM workspace_bindings WHERE workspace_key = ?",
                (workspace_key,),
            ).fetchone()
        payload = self._workspace_binding_payload(saved)
        payload["already_bound"] = bool(
            current is not None and current["active"] and current["domain_id"] == domain_id
        )
        payload["previous_domain"] = previous_domain
        return payload

    def unbind_workspace(
        self,
        workspace_path: str,
        *,
        actor_id: str,
        client_id: str,
        reason: str,
    ) -> dict:
        try:
            normalized = normalize_workspace_path(workspace_path)
        except ValueError as exc:
            raise ValidationError(
                "workspace_path must be an absolute filesystem path.",
                {"workspace_path": workspace_path},
                code="WORKSPACE_INVALID",
            ) from exc
        workspace_key = str(normalized["key"])
        timestamp = now_iso()
        with self.transaction() as connection:
            current = connection.execute(
                "SELECT * FROM workspace_bindings WHERE workspace_key = ?",
                (workspace_key,),
            ).fetchone()
            if current is None or not current["active"]:
                raise NotFoundError(
                    f"Active workspace binding not found for '{normalized['path']}'.",
                    code="WORKSPACE_NOT_BOUND",
                )
            connection.execute(
                "UPDATE workspace_bindings SET active=0, updated_at=?, updated_by=? WHERE workspace_key=?",
                (timestamp, actor_id, workspace_key),
            )
            self.audit(
                actor_id=actor_id,
                client_id=client_id,
                action="workspace.unbind",
                resource_type="workspace",
                resource_id=workspace_key,
                result="success",
                status_code=200,
                connection=connection,
                detail={
                    "workspace_path": str(normalized["path"]),
                    "previous_domain": current["domain_id"],
                    "reason": reason,
                },
            )
        return {
            "workspace_key": workspace_key,
            "workspace_path": str(normalized["path"]),
            "domain": current["domain_id"],
            "active": False,
        }

    def _resolve_term_row(
        self,
        domain: str,
        dimension: str,
        raw: str,
        *,
        auto_register: bool,
        actor_id: str,
        client_id: str,
        category: str | None = None,
        domain_name: str | None = None,
        domain_description: str = "",
    ) -> sqlite3.Row:
        normalized = normalize_term_name(dimension, raw)
        connection = self.connection()
        row = self._alias_row(connection, domain, dimension, normalized)
        if row is None:
            if not auto_register:
                suggested = {
                    "domain": domain, "dimension": dimension, "canonical_name": normalized,
                }
                raise AppError(
                    "VOCABULARY_TERM_REQUIRED",
                    f"{dimension} '{normalized}' is not an ACTIVE term in domain '{domain}'. "
                    "Call memory_propose_term with the suggested arguments; it becomes ACTIVE immediately "
                    "for vocabulary managers, otherwise an administrator must approve it before retrying.",
                    422,
                    {
                        "domain": domain, "dimension": dimension, "canonical_name": normalized,
                        "suggested_tool": "memory_propose_term", "suggested_arguments": suggested,
                    },
                )
            self.ensure_domain(
                domain, name=domain_name, description=domain_description, auto_create=True,
                actor_id=actor_id, client_id=client_id,
            )
            with self.transaction() as tx:
                row = self._alias_row(tx, domain, dimension, normalized)
                if row is None:
                    row = self._create_term_row(
                        tx, domain=domain, dimension=dimension,
                        category=(str(category or "").strip().upper() if dimension == "key" else ""),
                        canonical_name=normalized, normalized_name=normalized, aliases=[],
                        definition="", value_format="text", enum_values=[], examples=[],
                        status="ACTIVE", actor_id=actor_id, client_id=client_id,
                        reason="Auto-registered while writing a memory",
                    )
            return row
        if row["status"] == "REJECTED":
            if not auto_register:
                raise AppError(
                    "VOCABULARY_TERM_REQUIRED",
                    f"{dimension} '{normalized}' was rejected. Submit a revised term proposal.",
                    422,
                    {"domain": domain, "dimension": dimension, "canonical_name": normalized,
                     "status": "REJECTED", "term_id": row["term_id"], "suggested_tool": "memory_propose_term"},
                )
            with self.transaction() as tx:
                row = self._reactivate_rejected(
                    tx, row, status="ACTIVE", actor_id=actor_id, client_id=client_id,
                    reason="Reactivated while writing a memory",
                )
        if row["status"] == "DEPRECATED":
            if row["merged_into"]:
                return self._term_row(row["merged_into"])
            raise AppError(
                "VOCABULARY_TERM_DEPRECATED",
                f"{dimension} '{row['canonical_name']}' is deprecated. Use an active term or propose a replacement.",
                422,
                {"domain": domain, "dimension": dimension, "term_id": row["term_id"],
                 "canonical_name": row["canonical_name"]},
            )
        if row["status"] == "PENDING":
            raise AppError(
                "VOCABULARY_TERM_PENDING",
                f"{dimension} '{row['canonical_name']}' is pending vocabulary review. "
                "Ask an administrator/manager to approve it, then retry.",
                409,
                {"domain": domain, "dimension": dimension, "term_id": row["term_id"],
                 "canonical_name": row["canonical_name"], "status": "PENDING"},
            )
        return row

    def propose_term(
        self,
        *,
        domain: str | None = DEFAULT_DOMAIN,
        dimension: str,
        canonical_name: str,
        category: str | None = None,
        definition: str = "",
        aliases: list[Any] | None = None,
        value_format: str = "text",
        enum_values: list[Any] | None = None,
        examples: list[Any] | None = None,
        reason: str = "",
        domain_name: str | None = None,
        domain_description: str = "",
        auto_approve: bool = False,
        actor_id: str,
        client_id: str,
    ) -> dict:
        dimension = str(dimension or "").strip().lower()
        if dimension not in DIMENSIONS:
            raise ValidationError(f"dimension must be one of: {', '.join(DIMENSIONS)}")
        domain_id = normalize_domain(domain)
        normalized = normalize_term_name(dimension, canonical_name)
        clean_category = ""
        if dimension == "key":
            clean_category = str(category or "").strip().upper()
            if clean_category not in CATEGORIES:
                raise ValidationError("category is required for key terms and must be a supported category.")
        cleaned_aliases: list[str] = []
        for alias in aliases or []:
            normalized_alias = normalize_term_name(dimension, str(alias))
            if normalized_alias != normalized and normalized_alias not in cleaned_aliases:
                cleaned_aliases.append(normalized_alias)
        fmt, cleaned_enum, cleaned_examples = self._validate_term_options(value_format, enum_values, examples)
        definition = str(definition or "").strip()
        reason = str(reason or "").strip()
        status = "ACTIVE" if auto_approve else "PENDING"
        with self.transaction() as connection:
            domain_row = connection.execute(
                "SELECT * FROM vocab_domains WHERE domain_id = ?", (domain_id,)
            ).fetchone()
            domain_status = "ACTIVE"
            domain_proposed = False
            if domain_row is None:
                timestamp = now_iso()
                if auto_approve:
                    connection.execute(
                        """INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
                           VALUES (?, ?, ?, 'ACTIVE', ?, ?)""",
                        (domain_id, str(domain_name or domain_id).strip() or domain_id,
                         str(domain_description or "").strip(), timestamp, timestamp),
                    )
                    self._bump_vocab(connection)
                    self.audit(
                        actor_id=actor_id, client_id=client_id, action="vocab.domain.create",
                        resource_type="vocab_domain", resource_id=domain_id, result="success",
                        status_code=201, connection=connection,
                        detail={"name": domain_name or domain_id, "description": domain_description},
                    )
                else:
                    proposed_name = str(domain_name or "").strip()
                    proposed_description = str(domain_description or "").strip()
                    if not proposed_name and not proposed_description:
                        raise AppError(
                            "VOCABULARY_DOMAIN_REQUIRED",
                            f"Vocabulary domain '{domain_id}' does not exist. For a new business domain, "
                            "call memory_propose_term with domain_name and domain_description; the domain and "
                            "term enter PENDING and an administrator approves the term to activate the domain.",
                            422,
                            {"domain": domain_id, "suggested_tool": "memory_propose_term",
                             "suggested_arguments": {"domain": domain_id, "domain_name": domain_id,
                                                     "domain_description": proposed_description}},
                        )
                    connection.execute(
                        """INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
                           VALUES (?, ?, ?, 'PENDING', ?, ?)""",
                        (domain_id, proposed_name or domain_id, proposed_description, timestamp, timestamp),
                    )
                    self._bump_vocab(connection)
                    self.audit(
                        actor_id=actor_id, client_id=client_id, action="vocab.domain.propose",
                        resource_type="vocab_domain", resource_id=domain_id, result="success",
                        status_code=201, connection=connection,
                        detail={"name": proposed_name or domain_id, "description": proposed_description},
                    )
                    domain_proposed = True
                    domain_status = "PENDING"
                domain_row = connection.execute(
                    "SELECT * FROM vocab_domains WHERE domain_id = ?", (domain_id,)
                ).fetchone()
            elif domain_row["status"] == "PENDING":
                if auto_approve:
                    timestamp = now_iso()
                    connection.execute(
                        "UPDATE vocab_domains SET status='ACTIVE', updated_at=? WHERE domain_id=?",
                        (timestamp, domain_id),
                    )
                    self._bump_vocab(connection)
                    self.audit(
                        actor_id=actor_id, client_id=client_id, action="vocab.domain.approve",
                        resource_type="vocab_domain", resource_id=domain_id, result="success",
                        status_code=200, connection=connection,
                        detail={"reason": reason},
                    )
                    domain_status = "ACTIVE"
                else:
                    domain_status = "PENDING"
            elif domain_row["status"] != "ACTIVE":
                raise ValidationError(f"Vocabulary domain '{domain_id}' is not active.")

            if domain_status == "ACTIVE":
                self._ensure_closeout_log_terms(
                    connection, domain_id, actor_id=actor_id, client_id=client_id,
                    reason="Ensure core task closeout log vocabulary is active",
                )

            for alias in cleaned_aliases:
                clash = self._alias_row(connection, domain_id, dimension, alias)
                if clash is not None:
                    raise ConflictError(
                        f"Alias '{alias}' already belongs to term '{clash['canonical_name']}' "
                        f"({clash['term_id']}, status={clash['status']}). Use that term instead.",
                        details={"term_id": clash["term_id"], "canonical_name": clash["canonical_name"],
                                 "status": clash["status"], "domain": domain_id, "dimension": dimension},
                        code="VOCABULARY_ALIAS_CONFLICT",
                    )

            existing = self._alias_row(connection, domain_id, dimension, normalized)
            if existing is not None:
                if existing["status"] == "REJECTED":
                    timestamp = now_iso()
                    connection.execute(
                        """UPDATE vocab_terms SET category=?, canonical_name=?, normalized_name=?, aliases=?,
                           definition=?, value_format=?, enum_values=?, examples=?, status=?, version=version+1,
                           proposed_by=?, proposed_client=?, updated_at=?, reviewed_by=?, reviewed_at=?,
                           review_reason=?, merged_into=NULL
                           WHERE term_id=?""",
                        (
                            clean_category, normalized, normalized, _json(cleaned_aliases), definition, fmt,
                            _json(cleaned_enum), _json(cleaned_examples), status, actor_id, client_id,
                            timestamp, actor_id if auto_approve else None,
                            timestamp if auto_approve else None, reason if auto_approve else "",
                            existing["term_id"],
                        ),
                    )
                    self._write_aliases(
                        connection, term_id=existing["term_id"], domain=domain_id, dimension=dimension,
                        canonical_norm=normalized, aliases=cleaned_aliases,
                    )
                    self._bump_vocab(connection)
                    self.audit(
                        actor_id=actor_id, client_id=client_id,
                        action="vocab.term.activate" if auto_approve else "vocab.term.propose",
                        resource_type="vocab_term", resource_id=existing["term_id"], result="success",
                        status_code=200, connection=connection,
                        detail={"domain": domain_id, "dimension": dimension, "canonical_name": normalized,
                                "status": status},
                    )
                    row = connection.execute(
                        "SELECT * FROM vocab_terms WHERE term_id = ?", (existing["term_id"],)
                    ).fetchone()
                    return {**self._term_payload(row), "already_exists": False, "proposal_status": status}
                return {
                    **self._term_payload(existing),
                    "already_exists": True,
                    "proposal_status": existing["status"],
                    "guidance": (
                        f"Term already exists as '{existing['canonical_name']}' ({existing['status']}). "
                        "Use its canonical_name or one of its aliases instead of creating a duplicate."
                    ),
                }

            row = self._create_term_row(
                connection, domain=domain_id, dimension=dimension, category=clean_category,
                canonical_name=normalized, normalized_name=normalized, aliases=cleaned_aliases,
                definition=definition, value_format=fmt, enum_values=cleaned_enum,
                examples=cleaned_examples, status=status, actor_id=actor_id, client_id=client_id,
                reason=reason,
            )
        return {
            **self._term_payload(row),
            "already_exists": False,
            "proposal_status": status,
            "domain_status": domain_status,
            "domain_proposed": domain_proposed,
        }

    def list_vocabulary(
        self,
        *,
        domain: str | None = None,
        domains: list[str] | None = None,
        dimension: str | None = None,
        status: str = "ACTIVE",
        category: str | None = None,
        compact: bool = False,
        max_bytes: int | None = None,
    ) -> dict:
        clauses: list[str] = []
        params: list[Any] = []
        domain_filter = _normalize_domains(domains)
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            clauses.append(f"domain_id IN ({placeholders})")
            params.extend(domain_filter)
        elif domain:
            clauses.append("domain_id = ?")
            params.append(normalize_domain(domain))
        if dimension:
            dim = str(dimension).strip().lower()
            if dim not in DIMENSIONS:
                raise ValidationError(f"dimension must be one of: {', '.join(DIMENSIONS)}")
            clauses.append("dimension = ?")
            params.append(dim)
        status_value = str(status or "ACTIVE").strip().upper()
        if status_value != "ALL":
            if status_value not in TERM_STATUSES:
                raise ValidationError(f"status must be one of: {', '.join(TERM_STATUSES)} or ALL")
            clauses.append("status = ?")
            params.append(status_value)
        if category:
            clauses.append("category = ?")
            params.append(str(category).strip().upper())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        if compact:
            order = (
                "CASE WHEN dimension = 'entity' AND lower(canonical_name) IN ('user', 'task') THEN 0 "
                "WHEN dimension = 'entity' THEN 1 WHEN dimension = 'key' THEN 2 ELSE 3 END"
            )
        else:
            order = "domain_id, dimension, category, canonical_name"
        rows = self.connection().execute(
            f"SELECT * FROM vocab_terms{where} ORDER BY {order}",
            params,
        ).fetchall()
        connection = self.connection()
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            count_rows = connection.execute(
                f"SELECT status, COUNT(*) AS count FROM vocab_terms WHERE domain_id IN ({placeholders}) GROUP BY status",
                domain_filter,
            ).fetchall()
        else:
            count_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM vocab_terms GROUP BY status"
            ).fetchall()
        counts = {row["status"]: row["count"] for row in count_rows}
        domains_payload = self.list_domains(include_pending=status_value in {"PENDING", "ALL"})
        if domain_filter:
            domains_payload = [item for item in domains_payload if item["domain"] in domain_filter]
        if compact:
            terms: list[dict] = []
            used_bytes = 0
            for row in rows:
                item: dict[str, Any] = {
                    "domain": row["domain_id"],
                    "dimension": row["dimension"],
                    "canonical_name": row["canonical_name"],
                }
                if row["dimension"] == "key":
                    item["category"] = row["category"]
                aliases = _loads(row["aliases"], [])
                if aliases:
                    item["aliases"] = aliases
                if row["value_format"] != "text":
                    item["value_format"] = row["value_format"]
                    enum_values = _loads(row["enum_values"], [])
                    if enum_values:
                        item["enum_values"] = enum_values
                item_bytes = len(_json(item).encode("utf-8"))
                if max_bytes is not None and terms and used_bytes + item_bytes > max_bytes:
                    break
                terms.append(item)
                used_bytes += item_bytes
            terms_truncated = len(terms) < len(rows)
            compact_domains = [
                {
                    "domain": item["domain"],
                    "name": item["name"],
                    "description": item["description"],
                    "status": item["status"],
                }
                for item in domains_payload
            ]
            return {
                "version": self.vocab_version(),
                "default_domain": DEFAULT_DOMAIN,
                "value_formats": list(VALUE_FORMATS),
                "dimensions": list(DIMENSIONS),
                "domains": compact_domains,
                "terms": terms,
                "terms_count": len(rows),
                "terms_returned": len(terms),
                "terms_truncated": terms_truncated,
                "terms_bytes": used_bytes,
                "counts": counts,
                "details_omitted": True,
                "guidance": (
                    "Bootstrap carries a bounded selection of canonical names. If a term is absent or "
                    "its definition/examples are needed, call memory_list_vocabulary with domain, "
                    "dimension and category filters; the full endpoint is GET /api/vocabulary."
                ),
            }
        return {
            "version": self.vocab_version(),
            "default_domain": DEFAULT_DOMAIN,
            "value_formats": list(VALUE_FORMATS),
            "dimensions": list(DIMENSIONS),
            "categories": list(CATEGORIES),
            "category_note": (
                "category is a fixed candidate/key attribute and is not a vocabulary dimension; "
                "key terms still bind to one category."
            ),
            "domains": domains_payload,
            "terms": [self._term_payload(row) for row in rows],
            "counts": counts,
        }

    def approve_term(
        self, term_id: str, *, actor_id: str, client_id: str, reason: str = ""
    ) -> dict:
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
            if row is None:
                raise NotFoundError("Vocabulary term not found.")
            if row["status"] == "ACTIVE":
                return {**self._term_payload(row), "already_active": True}
            if row["status"] != "PENDING":
                raise ValidationError(f"Only PENDING terms can be approved (current: {row['status']}).")
            timestamp = now_iso()
            connection.execute(
                """UPDATE vocab_terms SET status='ACTIVE', version=version+1, updated_at=?,
                   reviewed_by=?, reviewed_at=?, review_reason=? WHERE term_id=?""",
                (timestamp, actor_id, timestamp, str(reason or "").strip(), term_id),
            )
            domain_row = connection.execute(
                "SELECT * FROM vocab_domains WHERE domain_id = ?", (row["domain_id"],)
            ).fetchone()
            domain_activated = bool(domain_row is not None and domain_row["status"] == "PENDING")
            if domain_activated:
                connection.execute(
                    "UPDATE vocab_domains SET status='ACTIVE', updated_at=? WHERE domain_id=?",
                    (timestamp, row["domain_id"]),
                )
                self.audit(
                    actor_id=actor_id, client_id=client_id, action="vocab.domain.approve",
                    resource_type="vocab_domain", resource_id=row["domain_id"], result="success",
                    status_code=200, connection=connection,
                    detail={"activated_by_term_id": term_id, "reason": reason},
                )
                self._ensure_closeout_log_terms(
                    connection, row["domain_id"], actor_id=actor_id, client_id=client_id,
                    reason="Seed core task closeout log vocabulary after domain activation",
                )
            self._bump_vocab(connection)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="vocab.term.approve",
                resource_type="vocab_term", resource_id=term_id, result="success",
                status_code=200, connection=connection,
                detail={"canonical_name": row["canonical_name"], "reason": reason},
            )
            updated = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
        payload = self._term_payload(updated)
        if domain_activated:
            payload["domain_activated"] = True
        return payload

    def reject_term(
        self, term_id: str, *, actor_id: str, client_id: str, reason: str = ""
    ) -> dict:
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
            if row is None:
                raise NotFoundError("Vocabulary term not found.")
            if row["status"] == "REJECTED":
                return {**self._term_payload(row), "already_rejected": True}
            if row["status"] != "PENDING":
                raise ValidationError(f"Only PENDING terms can be rejected (current: {row['status']}).")
            timestamp = now_iso()
            connection.execute(
                """UPDATE vocab_terms SET status='REJECTED', version=version+1, updated_at=?,
                   reviewed_by=?, reviewed_at=?, review_reason=? WHERE term_id=?""",
                (timestamp, actor_id, timestamp, str(reason or "").strip(), term_id),
            )
            domain_row = connection.execute(
                "SELECT * FROM vocab_domains WHERE domain_id = ?", (row["domain_id"],)
            ).fetchone()
            if domain_row is not None and domain_row["status"] == "PENDING":
                remaining = connection.execute(
                    "SELECT COUNT(*) FROM vocab_terms WHERE domain_id = ? AND status = 'PENDING'",
                    (row["domain_id"],),
                ).fetchone()[0]
                if int(remaining) == 0:
                    connection.execute(
                        "UPDATE vocab_domains SET status='REJECTED', updated_at=? WHERE domain_id=?",
                        (timestamp, row["domain_id"]),
                    )
                    self.audit(
                        actor_id=actor_id, client_id=client_id, action="vocab.domain.reject",
                        resource_type="vocab_domain", resource_id=row["domain_id"], result="success",
                        status_code=200, connection=connection,
                        detail={"reason": reason},
                    )
            self._bump_vocab(connection)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="vocab.term.reject",
                resource_type="vocab_term", resource_id=term_id, result="success",
                status_code=200, connection=connection,
                detail={"canonical_name": row["canonical_name"], "reason": reason},
            )
            updated = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
        return self._term_payload(updated)

    def update_term(
        self, term_id: str, *, changes: dict[str, Any], reason: str,
        actor_id: str, client_id: str,
    ) -> dict:
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
            if row is None:
                raise NotFoundError("Vocabulary term not found.")
            if row["status"] == "REJECTED":
                raise ValidationError("Rejected terms cannot be edited; submit a new proposal instead.")
            is_core_closeout = _is_core_closeout_term(row)
            dimension = row["dimension"]
            domain = row["domain_id"]
            old_canonical = row["canonical_name"]
            aliases = list(_loads(row["aliases"], []))
            canonical = old_canonical
            if changes.get("canonical_name") is not None:
                new_canonical = normalize_term_name(dimension, str(changes["canonical_name"]))
                if is_core_closeout and new_canonical != row["normalized_name"]:
                    raise ValidationError("Core closeout vocabulary terms cannot be renamed.")
                if new_canonical != row["normalized_name"]:
                    clash = self._alias_row(connection, domain, dimension, new_canonical)
                    if clash is not None and clash["term_id"] != term_id:
                        raise ConflictError(
                            f"Term name '{new_canonical}' already belongs to '{clash['canonical_name']}'.",
                            details={"term_id": clash["term_id"], "canonical_name": clash["canonical_name"]},
                            code="VOCABULARY_ALIAS_CONFLICT",
                        )
                    if row["normalized_name"] not in aliases:
                        aliases.append(row["normalized_name"])
                    canonical = new_canonical
            if changes.get("aliases") is not None:
                provided: list[str] = []
                for alias in changes["aliases"]:
                    normalized_alias = normalize_term_name(dimension, str(alias))
                    if normalized_alias != normalize_term_name(dimension, canonical) and normalized_alias not in provided:
                        provided.append(normalized_alias)
                if row["normalized_name"] not in provided and normalize_term_name(dimension, canonical) != row["normalized_name"]:
                    provided.append(row["normalized_name"])
                aliases = provided
            category = row["category"]
            if dimension == "key" and changes.get("category") is not None:
                category = str(changes["category"]).strip().upper()
                if category not in CATEGORIES:
                    raise ValidationError("Unsupported category for key term.")
                if is_core_closeout and category != CLOSEOUT_LOG_CATEGORY:
                    raise ValidationError(
                        "The core closeout key must remain bound to the EVENTS category."
                    )
            definition = (
                str(changes["definition"]).strip()
                if changes.get("definition") is not None else row["definition"]
            )
            fmt, enum_values, examples = self._validate_term_options(
                changes.get("value_format") if changes.get("value_format") is not None else row["value_format"],
                changes.get("enum_values") if changes.get("enum_values") is not None else _loads(row["enum_values"], []),
                changes.get("examples") if changes.get("examples") is not None else _loads(row["examples"], []),
            )
            if (
                is_core_closeout
                and dimension == "key"
                and changes.get("value_format") is not None
                and fmt != "text"
            ):
                raise ValidationError("The core closeout key value_format must remain text.")
            normalized = normalize_term_name(dimension, canonical)
            aliases = [alias for alias in aliases if alias != normalized]
            self._write_aliases(
                connection, term_id=term_id, domain=domain, dimension=dimension,
                canonical_norm=normalized, aliases=aliases,
            )
            timestamp = now_iso()
            connection.execute(
                """UPDATE vocab_terms SET canonical_name=?, normalized_name=?, aliases=?, category=?,
                   definition=?, value_format=?, enum_values=?, examples=?, version=version+1, updated_at=?
                   WHERE term_id=?""",
                (normalized, normalized, _json(aliases), category, definition, fmt,
                 _json(enum_values), _json(examples), timestamp, term_id),
            )
            self._bump_vocab(connection)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="vocab.term.update",
                resource_type="vocab_term", resource_id=term_id, result="success",
                status_code=200, connection=connection,
                detail={"old_canonical_name": old_canonical, "new_canonical_name": normalized,
                        "reason": reason},
            )
            updated = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
        payload = self._term_payload(updated)
        if normalize_term_name(dimension, old_canonical) != normalize_term_name(dimension, payload["canonical_name"]):
            self._rewrite_memories_for_term(
                payload, old_name=normalize_term_name(dimension, old_canonical), reason=reason,
                actor_id=actor_id, client_id=client_id,
            )
        return payload

    def deprecate_term(
        self, term_id: str, *, reason: str = "", actor_id: str, client_id: str
    ) -> dict:
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
            if row is None:
                raise NotFoundError("Vocabulary term not found.")
            if _is_core_closeout_term(row):
                raise ValidationError("Core closeout vocabulary terms cannot be deprecated.")
            if row["status"] == "DEPRECATED":
                return {**self._term_payload(row), "already_deprecated": True}
            timestamp = now_iso()
            connection.execute(
                "UPDATE vocab_terms SET status='DEPRECATED', version=version+1, updated_at=? WHERE term_id=?",
                (timestamp, term_id),
            )
            self._bump_vocab(connection)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="vocab.term.deprecate",
                resource_type="vocab_term", resource_id=term_id, result="success",
                status_code=200, connection=connection,
                detail={"canonical_name": row["canonical_name"], "reason": reason},
            )
            updated = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (term_id,)).fetchone()
        return self._term_payload(updated)

    def merge_term(
        self, source_term_id: str, target_term_id: str, *, reason: str = "",
        actor_id: str, client_id: str,
    ) -> dict:
        if source_term_id == target_term_id:
            raise ValidationError("Cannot merge a term with itself.")
        old_source_name = ""
        with self.transaction() as connection:
            source = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (source_term_id,)).fetchone()
            target = connection.execute("SELECT * FROM vocab_terms WHERE term_id = ?", (target_term_id,)).fetchone()
            if source is None or target is None:
                raise NotFoundError("Vocabulary term not found.")
            if _is_core_closeout_term(source):
                raise ValidationError("Core closeout vocabulary terms cannot be merged away.")
            if source["domain_id"] != target["domain_id"] or source["dimension"] != target["dimension"]:
                raise ValidationError("Terms can only be merged within the same domain and dimension.")
            if target["status"] != "ACTIVE":
                raise ValidationError("Target term must be ACTIVE.")
            if source["status"] == "DEPRECATED" and source["merged_into"] == target_term_id:
                return {**self._term_payload(source), "already_merged": True, "target": self._term_payload(target)}
            old_source_name = source["canonical_name"]
            combined_aliases = list(dict.fromkeys([
                *list(_loads(target["aliases"], [])),
                normalize_term_name(source["dimension"], source["canonical_name"]),
                *list(_loads(source["aliases"], [])),
            ]))
            combined_aliases = [
                alias for alias in combined_aliases
                if alias != normalize_term_name(target["dimension"], target["canonical_name"])
            ]
            connection.execute("DELETE FROM vocab_term_aliases WHERE term_id = ?", (source_term_id,))
            self._write_aliases(
                connection, term_id=target_term_id, domain=target["domain_id"],
                dimension=target["dimension"], canonical_norm=target["normalized_name"],
                aliases=combined_aliases,
            )
            timestamp = now_iso()
            connection.execute(
                "UPDATE vocab_terms SET aliases=?, version=version+1, updated_at=? WHERE term_id=?",
                (_json(combined_aliases), timestamp, target_term_id),
            )
            connection.execute(
                """UPDATE vocab_terms SET status='DEPRECATED', merged_into=?, version=version+1,
                   updated_at=? WHERE term_id=?""",
                (target_term_id, timestamp, source_term_id),
            )
            self._bump_vocab(connection)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="vocab.term.merge",
                resource_type="vocab_term", resource_id=source_term_id, result="success",
                status_code=200, connection=connection,
                detail={"source": source["canonical_name"], "target": target["canonical_name"],
                        "reason": reason},
            )
            updated_source = connection.execute(
                "SELECT * FROM vocab_terms WHERE term_id = ?", (source_term_id,)
            ).fetchone()
            updated_target = connection.execute(
                "SELECT * FROM vocab_terms WHERE term_id = ?", (target_term_id,)
            ).fetchone()
        target_payload = self._term_payload(updated_target)
        self._rewrite_memories_for_term(
            target_payload, old_name=normalize_term_name(target_payload["dimension"], old_source_name),
            reason=reason or "Vocabulary term merged", actor_id=actor_id, client_id=client_id,
        )
        return {**self._term_payload(updated_source), "target": target_payload}

    def _rewrite_memories_for_term(
        self, term: dict, *, old_name: str, reason: str, actor_id: str, client_id: str
    ) -> None:
        dimension = term["dimension"]
        domain = term["domain"]
        new_name = term["canonical_name"]
        if dimension == "entity":
            rows = self.connection().execute(
                "SELECT memory_id FROM memories WHERE domain = ? AND lower(entity) = ?",
                (domain, old_name),
            ).fetchall()
            for row in rows:
                self.reclassify_memory(
                    row["memory_id"], entity=new_name, reason=reason or "Vocabulary entity renamed",
                    actor_id=actor_id, client_id=client_id, auto_register_terms=False,
                )
        elif dimension == "key":
            rows = self.connection().execute(
                "SELECT memory_id FROM memories WHERE domain = ? AND category = ? AND lower(key) = ?",
                (domain, term["category"], old_name),
            ).fetchall()
            for row in rows:
                self.reclassify_memory(
                    row["memory_id"], key=new_name, reason=reason or "Vocabulary key renamed",
                    actor_id=actor_id, client_id=client_id, auto_register_terms=False,
                )
        elif dimension == "tag":
            rows = self.connection().execute(
                "SELECT memory_id, tags FROM memories WHERE domain = ?", (domain,)
            ).fetchall()
            for row in rows:
                tags = _loads(row["tags"], [])
                if old_name in tags:
                    new_tags = list(dict.fromkeys(new_name if tag == old_name else tag for tag in tags))
                    self.update_memory(
                        row["memory_id"], value=None, detail=None,
                        reason=reason or "Vocabulary tag renamed", actor_id=actor_id,
                        client_id=client_id, tags=new_tags,
                    )

    def _validate_value_format(self, term_payload: dict, value: str) -> None:
        fmt = str(term_payload.get("value_format") or "text")
        text = str(value or "").strip()
        if fmt in {"text", "any"}:
            return
        try:
            if fmt == "number":
                float(text)
            elif fmt == "integer":
                int(text)
            elif fmt == "boolean":
                if text.casefold() not in {"true", "false", "1", "0", "yes", "no", "是", "否"}:
                    raise ValueError
            elif fmt == "date":
                import datetime

                datetime.date.fromisoformat(text)
            elif fmt == "datetime":
                normalize_time(text, "value")
            elif fmt == "enum":
                allowed = term_payload.get("enum_values") or []
                if text not in allowed and normalize_value(text) not in {normalize_value(item) for item in allowed}:
                    raise ValueError
            elif fmt == "json":
                json.loads(text)
        except (ValueError, TypeError):
            raise ValidationError(
                f"value does not match vocabulary value_format '{fmt}' for key '{term_payload.get('canonical_name')}'.",
                details={"value_format": fmt, "enum_values": term_payload.get("enum_values") or [],
                         "examples": term_payload.get("examples") or []},
            ) from None

    def _seed_vocabulary(self) -> None:
        connection = self.connection()
        timestamp = now_iso()
        changed = False
        with self.transaction() as tx:
            existing_domain = tx.execute(
                "SELECT 1 FROM vocab_domains WHERE domain_id = ?", (DEFAULT_DOMAIN,)
            ).fetchone()
            if existing_domain is None:
                tx.execute(
                    """INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
                       VALUES (?, ?, ?, 'ACTIVE', ?, ?)""",
                    (DEFAULT_DOMAIN, DEFAULT_DOMAIN_NAME,
                     "Default shared domain for cross-project personal memories.", timestamp, timestamp),
                )
                changed = True
            # Always provide the core `user` entity in the default domain.
            rows_to_ensure: list[tuple[str, str, str, str, str]] = [
                (DEFAULT_DOMAIN, "entity", "", "user", "The human owner of this memory library."),
            ]
            active_domains = [
                DEFAULT_DOMAIN,
                *[
                    row["domain_id"]
                    for row in tx.execute(
                        "SELECT domain_id FROM vocab_domains WHERE status = 'ACTIVE' ORDER BY domain_id"
                    ).fetchall()
                ],
            ]
            for domain in dict.fromkeys(active_domains):
                for dimension, category, name, definition in CORE_CLOSEOUT_TERMS:
                    rows_to_ensure.append((domain, dimension, category, name, definition))
            for row in tx.execute(
                "SELECT DISTINCT domain, entity, category, key, tags FROM memories"
            ).fetchall():
                domain = row["domain"] or DEFAULT_DOMAIN
                rows_to_ensure.append((domain, "entity", "", str(row["entity"]).lower(), ""))
                rows_to_ensure.append((domain, "key", row["category"], str(row["key"]).lower(), ""))
                for tag in _loads(row["tags"], []):
                    normalized_tag = normalize_tag(str(tag))
                    if normalized_tag:
                        rows_to_ensure.append((domain, "tag", "", normalized_tag, ""))
            for domain, dimension, category, name, definition in rows_to_ensure:
                try:
                    normalized = normalize_term_name(dimension, name)
                except ValidationError:
                    continue
                if domain != DEFAULT_DOMAIN:
                    domain_exists = tx.execute(
                        "SELECT 1 FROM vocab_domains WHERE domain_id = ?", (domain,)
                    ).fetchone()
                    if domain_exists is None:
                        tx.execute(
                            """INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
                               VALUES (?, ?, '', 'ACTIVE', ?, ?)""",
                            (domain, domain, timestamp, timestamp),
                        )
                        changed = True
                existing = self._alias_row(tx, domain, dimension, normalized)
                if existing is not None:
                    continue
                term_id = new_id("term_")
                tx.execute(
                    """INSERT INTO vocab_terms
                       (term_id, domain_id, dimension, category, canonical_name, normalized_name, aliases,
                        definition, value_format, enum_values, examples, status, version, proposed_by,
                        proposed_client, created_at, updated_at, reviewed_by, reviewed_at, review_reason)
                       VALUES (?, ?, ?, ?, ?, ?, '[]', ?, 'text', '[]', '[]', 'ACTIVE', 1, 'system',
                               'legacy-migration', ?, ?, 'system', ?, 'Seeded from existing memories')""",
                    (term_id, domain, dimension, category, normalized, normalized, definition or "",
                     timestamp, timestamp, timestamp),
                )
                tx.execute(
                    """INSERT INTO vocab_term_aliases(domain_id, dimension, alias, alias_norm, term_id)
                       VALUES (?, ?, ?, ?, ?)""",
                    (domain, dimension, normalized, normalized, term_id),
                )
                changed = True
            if changed:
                self._bump_vocab(tx)

    # ------------------------------------------------------------------
    # DB-hosted instruction documents (global memory / onboarding / guides)

    @staticmethod
    def _instruction_doc_payload(row: sqlite3.Row, *, include_content: bool = True) -> dict:
        payload = {
            "doc_key": row["doc_key"],
            "title": row["title"],
            "format": row["format"],
            "version": row["version"],
            "checksum": row["checksum"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "updated_by": row["updated_by"],
            "updated_client": row["updated_client"],
        }
        if include_content:
            payload["content"] = row["content"]
        return payload

    def _seed_instruction_docs(self) -> None:
        from pmemory.instructions import DEFAULT_INSTRUCTION_DOCS

        timestamp = now_iso()
        with self.transaction() as connection:
            for doc in DEFAULT_INSTRUCTION_DOCS:
                existing = connection.execute(
                    "SELECT 1 FROM instruction_docs WHERE doc_key = ?", (doc["doc_key"],)
                ).fetchone()
                if existing is not None:
                    continue
                checksum = hashlib.sha256(doc["content"].encode("utf-8")).hexdigest()
                connection.execute(
                    """INSERT INTO instruction_docs
                       (doc_key, title, format, content, version, checksum, created_at, updated_at,
                        updated_by, updated_client)
                       VALUES (?, ?, ?, ?, 1, ?, ?, ?, 'system', 'system')""",
                    (doc["doc_key"], doc["title"], doc["format"], doc["content"], checksum, timestamp, timestamp),
                )
                connection.execute(
                    """INSERT OR IGNORE INTO instruction_doc_versions
                       (doc_key, version, title, format, content, checksum, reason, created_at, actor_id, client_id)
                       VALUES (?, 1, ?, ?, ?, ?, 'Seeded default instruction document', ?, 'system', 'system')""",
                    (doc["doc_key"], doc["title"], doc["format"], doc["content"], checksum, timestamp),
                )

    def list_instruction_docs(self, *, include_content: bool = False) -> list[dict]:
        rows = self.connection().execute(
            "SELECT * FROM instruction_docs ORDER BY doc_key"
        ).fetchall()
        return [self._instruction_doc_payload(row, include_content=include_content) for row in rows]

    def get_instruction_doc(self, doc_key: str, *, include_content: bool = True) -> dict:
        key = str(doc_key or "").strip()
        row = self.connection().execute(
            "SELECT * FROM instruction_docs WHERE doc_key = ?", (key,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Instruction document not found: {key or '(empty)'}")
        return self._instruction_doc_payload(row, include_content=include_content)

    def update_instruction_doc(
        self,
        doc_key: str,
        *,
        title: str | None = None,
        content: str | None = None,
        format: str | None = None,
        reason: str = "",
        actor_id: str,
        client_id: str,
    ) -> dict:
        key = str(doc_key or "").strip()
        if not INSTRUCTION_DOC_KEY_RE.match(key):
            raise ValidationError(
                "doc_key must be 2-64 characters: lowercase letters, digits, '_' or '-', starting with a letter."
            )
        clean_content: str | None = None
        if content is not None:
            clean_content = str(content)
            if not clean_content.strip():
                raise ValidationError("Instruction content must not be empty.")
            if len(clean_content) > 200_000:
                raise ValidationError("Instruction content is too large (max 200000 characters).")
        clean_format: str | None = None
        if format is not None:
            clean_format = str(format).strip().lower()
            if clean_format not in INSTRUCTION_FORMATS:
                raise ValidationError(f"format must be one of: {', '.join(INSTRUCTION_FORMATS)}")
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM instruction_docs WHERE doc_key = ?", (key,)
            ).fetchone()
            timestamp = now_iso()
            if row is None:
                if clean_content is None:
                    raise ValidationError("content is required when creating a new instruction document.")
                new_title = str(title).strip() if title is not None and str(title).strip() else key
                new_format = clean_format or "markdown"
                checksum = hashlib.sha256(clean_content.encode("utf-8")).hexdigest()
                connection.execute(
                    """INSERT INTO instruction_docs
                       (doc_key, title, format, content, version, checksum, created_at, updated_at,
                        updated_by, updated_client)
                       VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
                    (key, new_title, new_format, clean_content, checksum, timestamp, timestamp, actor_id, client_id),
                )
                connection.execute(
                    """INSERT INTO instruction_doc_versions
                       (doc_key, version, title, format, content, checksum, reason, created_at, actor_id, client_id)
                       VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (key, new_title, new_format, clean_content, checksum,
                     str(reason or "Created instruction document"), timestamp, actor_id, client_id),
                )
                self.audit(
                    actor_id=actor_id, client_id=client_id, action="instruction.create",
                    resource_type="instruction_doc", resource_id=key, result="success",
                    status_code=201, connection=connection,
                    detail={"version": 1, "checksum": checksum, "reason": reason},
                )
                created = connection.execute(
                    "SELECT * FROM instruction_docs WHERE doc_key = ?", (key,)
                ).fetchone()
                return {
                    **self._instruction_doc_payload(created), "changed": True, "created": True,
                }
            new_title = str(title).strip() if title is not None else row["title"]
            if not new_title:
                new_title = key
            new_content = clean_content if clean_content is not None else row["content"]
            new_format = clean_format or row["format"]
            if new_title == row["title"] and new_content == row["content"] and new_format == row["format"]:
                return {
                    **self._instruction_doc_payload(row), "changed": False, "created": False,
                }
            version = int(row["version"]) + 1
            checksum = hashlib.sha256(new_content.encode("utf-8")).hexdigest()
            connection.execute(
                """UPDATE instruction_docs
                   SET title = ?, format = ?, content = ?, version = ?, checksum = ?,
                       updated_at = ?, updated_by = ?, updated_client = ?
                   WHERE doc_key = ?""",
                (new_title, new_format, new_content, version, checksum,
                 timestamp, actor_id, client_id, key),
            )
            connection.execute(
                """INSERT INTO instruction_doc_versions
                   (doc_key, version, title, format, content, checksum, reason, created_at, actor_id, client_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (key, version, new_title, new_format, new_content, checksum,
                 str(reason or "Updated instruction document"), timestamp, actor_id, client_id),
            )
            self.audit(
                actor_id=actor_id, client_id=client_id, action="instruction.update",
                resource_type="instruction_doc", resource_id=key, result="success",
                status_code=200, connection=connection,
                detail={"version": version, "checksum": checksum, "reason": reason},
            )
            updated = connection.execute(
                "SELECT * FROM instruction_docs WHERE doc_key = ?", (key,)
            ).fetchone()
        return {**self._instruction_doc_payload(updated), "changed": True, "created": False}

    def instruction_history(self, doc_key: str, *, include_content: bool = False) -> list[dict]:
        key = str(doc_key or "").strip()
        self.get_instruction_doc(key, include_content=False)
        rows = self.connection().execute(
            "SELECT * FROM instruction_doc_versions WHERE doc_key = ? ORDER BY version DESC", (key,)
        ).fetchall()
        result = []
        for row in rows:
            item = {
                "doc_key": row["doc_key"], "version": row["version"], "title": row["title"],
                "format": row["format"], "checksum": row["checksum"], "reason": row["reason"],
                "created_at": row["created_at"], "actor_id": row["actor_id"], "client_id": row["client_id"],
            }
            if include_content:
                item["content"] = row["content"]
            result.append(item)
        return result

    def audit(
        self,
        *,
        actor_id: str,
        client_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        result: str,
        status_code: int,
        detail: Any = None,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        target = connection or self.connection()
        owns_transaction = target is not connection and not target.in_transaction
        if owns_transaction:
            target.execute("BEGIN IMMEDIATE")
        target.execute(
            """INSERT INTO audit_log
               (created_at, actor_id, client_id, action, resource_type, resource_id, result, status_code, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (now_iso(), actor_id, client_id, action, resource_type, resource_id, result, status_code, _json(detail or {})),
        )
        if owns_transaction:
            target.commit()

    def create_source(
        self,
        *,
        kind: str,
        title: str,
        content: str,
        client_id: str,
        actor_id: str,
        domain: str | None = DEFAULT_DOMAIN,
        metadata: dict | None = None,
        captured_at: str | None = None,
        redacted: bool = True,
    ) -> dict:
        import hashlib

        if kind not in {"conversation", "message", "document", "manual", "import"}:
            raise ValidationError("Unsupported source kind.")
        if not content.strip():
            raise ValidationError("Source content must not be empty.")
        domain_id = normalize_domain(domain) if domain is not None else None
        source_id = new_id("src_")
        captured = normalize_time(captured_at, "captured_at") if captured_at else now_iso()
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        record = {
            "source_id": source_id,
            "domain": domain_id,
            "kind": kind,
            "title": title.strip() or "Untitled source",
            "client_id": client_id,
            "actor_id": actor_id,
            "captured_at": captured,
            "redacted": redacted,
            "metadata": metadata or {},
            "content": content,
        }
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO sources
                   (source_id, domain, kind, title, content, client_id, actor_id, captured_at, redacted,
                    content_sha256, metadata)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    source_id, domain_id, kind, record["title"], content, client_id, actor_id, captured,
                    int(redacted), digest, _json(metadata or {}),
                ),
            )
            self.audit(
                actor_id=actor_id, client_id=client_id, action="source.create", resource_type="source",
                resource_id=source_id, result="success", status_code=201, connection=connection,
            )
        return record

    def get_source(self, source_id: str) -> dict:
        row = self.connection().execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        if row is None:
            raise NotFoundError("Source not found.")
        return {
            "source_id": row["source_id"], "domain": row["domain"], "kind": row["kind"],
            "title": row["title"],
            "content": row["content"], "client_id": row["client_id"], "actor_id": row["actor_id"],
            "captured_at": row["captured_at"], "redacted": bool(row["redacted"]),
            "content_sha256": row["content_sha256"], "metadata": _loads(row["metadata"], {}),
        }

    def list_sources(self, limit: int = 100, domains: list[str] | None = None) -> list[dict]:
        normalized = _normalize_domains(domains)
        if normalized:
            placeholders = ", ".join("?" for _ in normalized)
            rows = self.connection().execute(
                f"""SELECT s.source_id, s.domain, s.kind, s.title, s.client_id, s.captured_at,
                           s.content_sha256, s.redacted
                    FROM sources s
                    WHERE s.domain IN ({placeholders})
                       OR (
                           s.domain IS NULL AND EXISTS (
                               SELECT 1 FROM memories m
                               WHERE m.domain IN ({placeholders})
                                 AND EXISTS (
                                     SELECT 1 FROM json_each(m.source_ids) j
                                     WHERE j.value = s.source_id
                                 )
                           )
                       )
                    ORDER BY s.captured_at DESC LIMIT ?""",
                (*normalized, *normalized, limit),
            ).fetchall()
        else:
            rows = self.connection().execute(
                """SELECT source_id, domain, kind, title, client_id, captured_at,
                          content_sha256, redacted
                   FROM sources ORDER BY captured_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {
                "source_id": row["source_id"], "domain": row["domain"], "kind": row["kind"],
                "title": row["title"],
                "client_id": row["client_id"], "captured_at": row["captured_at"],
                "content_sha256": row["content_sha256"], "redacted": bool(row["redacted"]),
            }
            for row in rows
        ]

    def source_visibility_domains(self, source_id: str) -> list[str] | None:
        row = self.connection().execute(
            "SELECT domain FROM sources WHERE source_id = ?", (source_id,)
        ).fetchone()
        if row is None:
            return None
        if row["domain"]:
            return [str(row["domain"])]
        return [
            str(item["domain"])
            for item in self.connection().execute(
                """SELECT DISTINCT domain FROM memories
                   WHERE EXISTS (SELECT 1 FROM json_each(memories.source_ids) j WHERE j.value = ?)
                   ORDER BY domain""",
                (source_id,),
            ).fetchall()
        ]

    def _memory_payload(self, row: sqlite3.Row, *, detail: bool = False) -> dict:
        columns = row.keys()
        result = {
            "memory_id": row["memory_id"],
            "domain": row["domain"] if "domain" in columns else DEFAULT_DOMAIN,
            "entity": row["entity"],
            "category": row["category"],
            "key": row["key"],
            "value": row["value"],
            "type": row["type"],
            "status": row["status"],
            "confidence": row["confidence"],
            "importance": row["importance"],
            "importance_base": row["importance_base"] if row["importance_base"] is not None else row["importance"],
            "auto_delta": row["auto_delta"] if "auto_delta" in columns else 0.0,
            "hit_count": row["hit_count"] if "hit_count" in columns else 0,
            "reinforced_hits": row["reinforced_hits"] if "reinforced_hits" in columns else 0,
            "last_used_at": row["last_used_at"] if "last_used_at" in columns else None,
            "importance_updated_at": (
                row["importance_updated_at"] if "importance_updated_at" in columns else row["updated_at"]
            ),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "valid_from": row["valid_from"],
            "valid_until": row["valid_until"],
            "source_ids": _loads(row["source_ids"], []),
            "detail_ref": row["detail_ref"],
            "tags": _loads(row["tags"], []),
            "version": row["version"],
            "checksum": row["checksum"],
            "compact_text": row["compact_text"],
        }
        if detail:
            result["detail"] = _loads(row["detail_json"], {})
        return result

    def get_memory(self, memory_id: str, *, detail: bool = True) -> dict:
        row = self.connection().execute("SELECT * FROM memories WHERE memory_id = ?", (memory_id,)).fetchone()
        if row is None:
            raise NotFoundError("Memory not found.")
        return self._memory_payload(row, detail=detail)

    @staticmethod
    def _checksum(snapshot: dict) -> str:
        import hashlib

        return hashlib.sha256(canonical_json(snapshot).encode("utf-8")).hexdigest()

    def _ensure_terms_for_write(
        self,
        domain: str,
        entity: str,
        category: str,
        key: str,
        tags: list[str],
        *,
        actor_id: str,
        client_id: str,
        auto_register_terms: bool,
    ) -> tuple[sqlite3.Row, sqlite3.Row, list[str]]:
        entity_row = self._resolve_term_row(
            domain, "entity", entity, auto_register=auto_register_terms,
            actor_id=actor_id, client_id=client_id,
        )
        key_row = self._resolve_term_row(
            domain, "key", key, auto_register=auto_register_terms, category=category,
            actor_id=actor_id, client_id=client_id,
        )
        if key_row["category"] != category:
            raise AppError(
                "VOCABULARY_CATEGORY_MISMATCH",
                f"Key '{key_row['canonical_name']}' is registered under category '{key_row['category']}', "
                f"not '{category}'. Use the bound category or propose a distinct key.",
                422,
                {"domain": domain, "key": key_row["canonical_name"],
                 "bound_category": key_row["category"], "given_category": category,
                 "term_id": key_row["term_id"]},
            )
        tag_rows = [
            self._resolve_term_row(
                domain, "tag", str(tag), auto_register=True, actor_id=actor_id, client_id=client_id,
            )
            for tag in tags if str(tag).strip()
        ]
        return entity_row, key_row, list(dict.fromkeys(row["canonical_name"] for row in tag_rows))

    def add_memory(
        self,
        *,
        domain: str = DEFAULT_DOMAIN,
        entity: str,
        category: str,
        key: str,
        value: str,
        memory_type: str,
        status: str,
        confidence: float,
        importance: float,
        detail: dict,
        source_ids: list[str],
        tags: list[str],
        valid_from: str | None,
        valid_until: str | None,
        actor_id: str,
        client_id: str,
    ) -> dict:
        if category not in CATEGORIES:
            raise ValidationError(f"Unsupported category. Allowed: {', '.join(CATEGORIES)}")
        if memory_type not in MEMORY_TYPES:
            raise ValidationError("Unsupported memory type.")
        if status not in STATUSES:
            raise ValidationError("Unsupported status.")
        if not entity.strip() or not key.strip() or not value.strip():
            raise ValidationError("entity, key and value are required.")
        if not 0 <= confidence <= 1 or not 0 <= importance <= 1:
            raise ValidationError("confidence and importance must be between 0 and 1.")
        domain_id = normalize_domain(domain)
        tags = [normalize_tag(item) for item in tags if str(item).strip()]
        entity_row, key_row, canonical_tags = self._ensure_terms_for_write(
            domain_id, entity.strip(), category, key.strip(), tags,
            actor_id=actor_id, client_id=client_id, auto_register_terms=True,
        )
        entity = entity_row["canonical_name"]
        key = key_row["canonical_name"]
        tags = canonical_tags
        is_closeout_log = (
            entity == CLOSEOUT_LOG_ENTITY
            and category == CLOSEOUT_LOG_CATEGORY
            and key == CLOSEOUT_LOG_KEY
        )
        if is_closeout_log:
            memory_type = "INFERENCE"
            if CLOSEOUT_LOG_TAG not in tags:
                tag_row = self._resolve_term_row(
                    domain_id, "tag", CLOSEOUT_LOG_TAG, auto_register=True,
                    actor_id=actor_id, client_id=client_id,
                )
                tags.append(tag_row["canonical_name"])
        self._validate_value_format(self._term_payload(key_row), value.strip())
        for source_id in source_ids:
            if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                raise ValidationError(f"Unknown source_id: {source_id}")
        valid_from_norm = normalize_time(valid_from, "valid_from") if valid_from else None
        valid_until_norm = normalize_time(valid_until, "valid_until") if valid_until else None
        timestamp = now_iso()
        memory_id = new_id("mem_")
        compact = f"[{category}/{memory_type}] {key}: {excerpt(value)}"
        snapshot = {
            "memory_id": memory_id, "domain": domain_id, "entity": entity.strip(), "category": category, "key": key.strip(),
            "value": value.strip(), "type": memory_type, "status": status, "confidence": confidence,
            "importance": importance, "created_at": timestamp, "updated_at": timestamp,
            "importance_base": importance, "auto_delta": 0.0, "importance_updated_at": timestamp,
            "valid_from": valid_from_norm, "valid_until": valid_until_norm, "source_ids": source_ids,
            "tags": tags, "detail": detail, "version": 1,
        }
        checksum = self._checksum(snapshot)
        search_text = build_index_text(snapshot["key"], snapshot["value"], detail, tags, category)
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO memories
                   (memory_id, domain, entity, category, key, value, value_norm, type, status, confidence,
                    importance, importance_base, auto_delta, importance_updated_at,
                    created_at, updated_at, valid_from, valid_until, source_ids, detail_ref,
                    tags, version, checksum, compact_text, detail_json, search_text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    memory_id, domain_id, snapshot["entity"], category, key.strip(), value.strip(),
                    normalize_value(value), memory_type, status, confidence, importance,
                    importance, 0.0, timestamp,
                    timestamp, timestamp, valid_from_norm, valid_until_norm, _json(source_ids), None,
                    _json(tags), 1, checksum, compact, _json(detail), search_text,
                ),
            )
            self._insert_version(connection, snapshot, "ADD", "Initial memory", actor_id, client_id)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="memory.add", resource_type="memory",
                resource_id=memory_id, result="success", status_code=201, connection=connection,
            )
        return self.get_memory(memory_id)

    def _insert_version(
        self,
        connection: sqlite3.Connection,
        snapshot: dict,
        event: str,
        reason: str,
        actor_id: str,
        client_id: str,
    ) -> None:
        connection.execute(
            """INSERT INTO versions
               (version_id, memory_id, version, event, reason, snapshot, snapshot_sha256,
                created_at, actor_id, client_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id("ver_"), snapshot["memory_id"], snapshot["version"], event, reason,
                _json(snapshot), self._checksum(snapshot), snapshot.get("updated_at") or now_iso(),
                actor_id, client_id,
            ),
        )

    def update_memory(
        self,
        memory_id: str,
        *,
        value: str | None,
        detail: dict | None,
        reason: str,
        actor_id: str,
        client_id: str,
        status: str | None = None,
        confidence: float | None = None,
        importance: float | None = None,
        tags: list[str] | None = None,
        source_ids: list[str] | None = None,
        event: str = "UPDATE",
    ) -> dict:
        current = self.get_memory(memory_id)
        current_domain = current.get("domain", DEFAULT_DOMAIN)
        if status is not None and status not in STATUSES:
            raise ValidationError("Unsupported status.")
        if confidence is not None and not 0 <= confidence <= 1:
            raise ValidationError("confidence must be between 0 and 1.")
        if importance is not None and not 0 <= importance <= 1:
            raise ValidationError("importance must be between 0 and 1.")
        cleaned_tags = None
        if tags is not None:
            cleaned_tags = list(dict.fromkeys(
                self._resolve_term_row(
                    current_domain, "tag", str(item), auto_register=True,
                    actor_id=actor_id, client_id=client_id,
                )["canonical_name"]
                for item in tags if str(item).strip()
            ))
        if value is not None:
            key_row = self._alias_row(
                self.connection(), current_domain, "key", normalize_term_name("key", current["key"])
            )
            if key_row is not None and key_row["status"] == "ACTIVE":
                self._validate_value_format(self._term_payload(key_row), str(value))
        cleaned_sources = None
        if source_ids is not None:
            cleaned_sources = list(dict.fromkeys(source_ids))
            for source_id in cleaned_sources:
                if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                    raise ValidationError(f"Unknown source_id: {source_id}")
        if importance is not None:
            importance_base = float(importance)
            auto_delta = 0.0
            effective_importance = float(importance)
            importance_updated_at = now_iso()
        else:
            importance_base = float(current.get("importance_base", current["importance"]))
            auto_delta = float(current.get("auto_delta", 0.0))
            effective_importance = float(current["importance"])
            importance_updated_at = current.get("importance_updated_at") or now_iso()
        snapshot = {
            "memory_id": current["memory_id"], "domain": current_domain,
            "entity": current["entity"], "category": current["category"],
            "key": current["key"], "value": (value if value is not None else current["value"]).strip(),
            "type": current["type"], "status": status or current["status"],
            "confidence": confidence if confidence is not None else current["confidence"],
            "importance": effective_importance, "importance_base": importance_base,
            "auto_delta": auto_delta, "importance_updated_at": importance_updated_at,
            "created_at": current["created_at"],
            "updated_at": now_iso(), "valid_from": current["valid_from"], "valid_until": current["valid_until"],
            "source_ids": cleaned_sources if cleaned_sources is not None else current["source_ids"],
            "tags": cleaned_tags if cleaned_tags is not None else current["tags"],
            "detail": detail if detail is not None else current.get("detail", {}),
            "version": int(current["version"]) + 1,
        }
        if not snapshot["value"]:
            raise ValidationError("value must not be empty.")
        checksum = self._checksum(snapshot)
        compact = f"[{snapshot['category']}/{snapshot['type']}] {snapshot['key']}: {excerpt(snapshot['value'])}"
        search_text = build_index_text(snapshot["key"], snapshot["value"], snapshot["detail"], snapshot["tags"], snapshot["category"])
        with self.transaction() as connection:
            cursor = connection.execute(
                """UPDATE memories SET value=?, value_norm=?, status=?, confidence=?, source_ids=?, tags=?, version=?,
                   importance=?, importance_base=?, auto_delta=?, importance_updated_at=?,
                   checksum=?, updated_at=?, compact_text=?, detail_json=?, search_text=?
                   WHERE memory_id=? AND version=?""",
                (
                    snapshot["value"], normalize_value(snapshot["value"]), snapshot["status"],
                    snapshot["confidence"], _json(snapshot["source_ids"]), _json(snapshot["tags"]),
                    snapshot["version"], effective_importance, importance_base, auto_delta,
                    importance_updated_at, checksum,
                    snapshot["updated_at"], compact, _json(snapshot["detail"]), search_text,
                    memory_id, current["version"],
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictError("Memory was changed concurrently. Retry with fresh data.")
            self._insert_version(connection, snapshot, event, reason, actor_id, client_id)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="memory.update", resource_type="memory",
                resource_id=memory_id, result="success", status_code=200,
                detail={"version": snapshot["version"], "reason": reason}, connection=connection,
            )
        return self.get_memory(memory_id)

    def _backfill_closeout_entries(self, connection: sqlite3.Connection) -> None:
        rows = connection.execute(
            """SELECT memory_id, domain, value, type, source_ids, detail_json, updated_at
               FROM memories
               WHERE lower(entity) = lower(?) AND category = ? AND lower(key) = lower(?)""",
            (CLOSEOUT_LOG_ENTITY, CLOSEOUT_LOG_CATEGORY, CLOSEOUT_LOG_KEY),
        ).fetchall()
        for row in rows:
            detail = _loads(row["detail_json"], {})
            entries = detail.get("entries") if isinstance(detail, dict) else None
            if not isinstance(entries, list):
                entries = []
            if not entries:
                legacy_detail = {
                    key: value for key, value in (detail.items() if isinstance(detail, dict) else [])
                    if key != "entries"
                }
                entries = [{
                    "logged_at": row["updated_at"],
                    "value": row["value"],
                    "detail": legacy_detail,
                    "type": row["type"],
                    "client_id": "legacy",
                }]
            for entry_index, raw_entry in enumerate(entries, start=1):
                if not isinstance(raw_entry, dict):
                    continue
                entry_value = str(raw_entry.get("value") or "").strip()
                if not entry_value:
                    continue
                entry_detail = raw_entry.get("detail")
                if not isinstance(entry_detail, dict):
                    entry_detail = {}
                entry_domain = str(raw_entry.get("domain") or row["domain"])
                workspace_path = raw_entry.get("workspace_path")
                workspace_key = raw_entry.get("workspace_key")
                if workspace_path and not workspace_key:
                    try:
                        workspace_key = normalize_workspace_path(str(workspace_path))["key"]
                    except ValueError:
                        workspace_key = None
                log_version = raw_entry.get("log_version")
                try:
                    log_version = int(log_version) if log_version is not None else None
                except (TypeError, ValueError):
                    log_version = None
                self._insert_closeout_row(
                    connection,
                    memory_id=str(row["memory_id"]),
                    domain=entry_domain,
                    entry_index=entry_index,
                    entry={
                        "entry_id": str(raw_entry.get("entry_id") or new_id("log_")),
                        "logged_at": str(raw_entry.get("logged_at") or row["updated_at"]),
                        "value": entry_value,
                        "detail": entry_detail,
                        "type": str(raw_entry.get("type") or row["type"] or "INFERENCE"),
                        "client_id": str(raw_entry.get("client_id") or "legacy"),
                        "source_id": raw_entry.get("source_id"),
                        "workspace_path": str(workspace_path) if workspace_path else None,
                        "workspace_key": str(workspace_key) if workspace_key else None,
                    },
                    log_version=log_version,
                )
        connection.commit()

    @staticmethod
    def _closeout_entry_payload(row: sqlite3.Row, *, detail: bool = True) -> dict:
        item = {
            "entry_id": row["entry_id"],
            "domain": row["domain"],
            "memory_id": row["memory_id"],
            "entry_index": int(row["entry_index"]),
            "logged_at": row["logged_at"],
            "value": row["value"],
            "type": row["type"],
            "client_id": row["client_id"],
            "source_id": row["source_id"],
            "workspace_path": row["workspace_path"],
            "workspace_key": row["workspace_key"],
            "log_version": row["log_version"],
        }
        if "memory_status" in row.keys():
            item["memory_status"] = row["memory_status"]
        if "memory_version" in row.keys():
            item["memory_version"] = row["memory_version"]
        if detail:
            item["detail"] = _loads(row["detail_json"], {})
        return item

    def _insert_closeout_row(
        self,
        connection: sqlite3.Connection,
        *,
        memory_id: str,
        domain: str,
        entry_index: int,
        entry: dict,
        log_version: int | None,
    ) -> None:
        connection.execute(
            """INSERT INTO closeout_entries
               (entry_id, memory_id, domain, entry_index, logged_at, value, detail_json,
                type, client_id, source_id, workspace_path, workspace_key, log_version, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(memory_id, entry_index) DO NOTHING""",
            (
                str(entry.get("entry_id") or new_id("log_")),
                memory_id,
                normalize_domain(domain),
                entry_index,
                str(entry.get("logged_at") or now_iso()),
                str(entry.get("value") or ""),
                _json(entry.get("detail") or {}),
                str(entry.get("type") or "INFERENCE"),
                str(entry.get("client_id") or ""),
                entry.get("source_id"),
                entry.get("workspace_path"),
                entry.get("workspace_key"),
                log_version,
                now_iso(),
            ),
        )

    def _save_closeout_entry(
        self,
        *,
        memory_id: str,
        domain: str,
        entry_index: int,
        entry: dict,
        log_version: int | None,
    ) -> None:
        with self.transaction() as connection:
            self._insert_closeout_row(
                connection,
                memory_id=memory_id,
                domain=domain,
                entry_index=entry_index,
                entry=entry,
                log_version=log_version,
            )

    @staticmethod
    def _closeout_metadata(
        entry: dict,
        *,
        memory_id: str,
        domain: str,
        entry_index: int,
        entry_count: int,
        log_version: int,
    ) -> dict:
        return {
            "entry_id": str(entry.get("entry_id") or ""),
            "domain": domain,
            "memory_id": memory_id,
            "entry_index": entry_index,
            "entry_count": entry_count,
            "log_version": log_version,
            "logged_at": entry.get("logged_at"),
            "workspace_path": entry.get("workspace_path"),
            "workspace_key": entry.get("workspace_key"),
        }

    def add_candidate(
        self,
        *,
        domain: str | None = DEFAULT_DOMAIN,
        entity: str,
        category: str,
        key: str,
        value: str,
        memory_type: str,
        detail: dict,
        source_ids: list[str],
        tags: list[str],
        confidence: float,
        reason: str,
        actor_id: str,
        client_id: str,
        auto_register_terms: bool = True,
        importance: float | None = None,
        supersedes: str | None = None,
        workspace_path: str | None = None,
        workspace_key: str | None = None,
    ) -> dict:
        domain_id = normalize_domain(domain)
        if category not in CATEGORIES:
            raise ValidationError(f"Unsupported category. Allowed: {', '.join(CATEGORIES)}")
        if memory_type not in MEMORY_TYPES:
            raise ValidationError("Unsupported memory type.")
        if not entity.strip() or not key.strip() or not value.strip():
            raise ValidationError("entity, key and value are required.")
        if not 0 <= confidence <= 1:
            raise ValidationError("confidence must be between 0 and 1.")
        if importance is not None and not 0 <= importance <= 1:
            raise ValidationError("importance must be between 0 and 1.")
        entity_row, key_row, canonical_tags = self._ensure_terms_for_write(
            domain_id, entity.strip(), category, key.strip(),
            [str(item) for item in tags if str(item).strip()],
            actor_id=actor_id, client_id=client_id, auto_register_terms=auto_register_terms,
        )
        entity = entity_row["canonical_name"]
        key = key_row["canonical_name"]
        tags = canonical_tags
        is_closeout_log = (
            entity == CLOSEOUT_LOG_ENTITY
            and category == CLOSEOUT_LOG_CATEGORY
            and key == CLOSEOUT_LOG_KEY
        )
        if is_closeout_log:
            memory_type = "INFERENCE"
            if CLOSEOUT_LOG_TAG not in tags:
                tag_row = self._resolve_term_row(
                    domain_id, "tag", CLOSEOUT_LOG_TAG, auto_register=True,
                    actor_id=actor_id, client_id=client_id,
                )
                tags.append(tag_row["canonical_name"])
        self._validate_value_format(self._term_payload(key_row), value.strip())
        for source_id in source_ids:
            if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                raise ValidationError(f"Unknown source_id: {source_id}")
        if memory_type == "FACT" and confidence < 0.95:
            memory_type = "INFERENCE"
        snapshot = {
            "domain": domain_id, "entity": entity, "category": category, "key": key, "value": value,
            "memory_type": memory_type, "detail": detail, "source_ids": source_ids,
            "tags": tags, "confidence": confidence, "importance": importance, "reason": reason,
        }
        source_content = canonical_json(snapshot)
        source = self.create_source(
            kind="message", title=f"Candidate: {key}", content=source_content,
            client_id=client_id, actor_id=actor_id, domain=domain_id,
            metadata={"candidate": True},
        )
        source_ids = list(dict.fromkeys([*source_ids, source["source_id"]]))
        existing_rows = self.connection().execute(
            """SELECT * FROM memories
               WHERE status = 'ACTIVE' AND domain = ? AND lower(entity) = lower(?)
                 AND category = ? AND lower(key) = lower(?)
               ORDER BY updated_at DESC""",
            (domain_id, entity.strip(), category, key.strip()),
        ).fetchall()
        if is_closeout_log:
            entry = {
                "entry_id": new_id("log_"),
                "domain": domain_id,
                "logged_at": now_iso(),
                "value": value.strip(),
                "detail": dict(detail or {}),
                "type": memory_type,
                "client_id": client_id,
                "source_id": source["source_id"],
                "workspace_path": workspace_path,
                "workspace_key": workspace_key,
            }
            if existing_rows:
                existing_row = existing_rows[0]
                existing = self._memory_payload(existing_row, detail=True)
                existing_detail = dict(existing.get("detail") or {})
                entries = existing_detail.get("entries")
                entries = list(entries) if isinstance(entries, list) else []
                if not entries:
                    legacy_detail = {k: v for k, v in existing_detail.items() if k != "entries"}
                    if existing.get("value") or legacy_detail:
                        entries.append({
                            "entry_id": new_id("log_"),
                            "domain": existing.get("domain") or domain_id,
                            "logged_at": existing.get("updated_at"),
                            "value": existing.get("value") or "",
                            "detail": legacy_detail,
                            "type": existing.get("type"),
                            "client_id": "legacy",
                            "source_ids": existing.get("source_ids") or [],
                        })
                expected_version = int(existing.get("version") or 0) + 1
                entry["log_version"] = expected_version
                entries.append(entry)
                merged_tags = list(dict.fromkeys([*existing.get("tags", []), *tags]))
                merged_sources = list(dict.fromkeys([*existing.get("source_ids", []), *source_ids]))
                updated = self.update_memory(
                    existing["memory_id"],
                    value=value.strip(),
                    detail={
                        "log_type": "task_closeout",
                        "entry_count": len(entries),
                        "entries": entries,
                    },
                    reason=f"Task closeout log append: {reason}",
                    actor_id=actor_id,
                    client_id=client_id,
                    confidence=confidence,
                    tags=merged_tags,
                    source_ids=merged_sources,
                    event="APPEND",
                )
                self._save_closeout_entry(
                    memory_id=existing["memory_id"],
                    domain=domain_id,
                    entry_index=len(entries),
                    entry=entry,
                    log_version=int(updated["version"]),
                )
                updated["candidate_status"] = "APPENDED"
                updated["merged_source_id"] = source["source_id"]
                updated["log_entry_count"] = len(entries)
                updated["closeout"] = self._closeout_metadata(
                    entry,
                    memory_id=existing["memory_id"],
                    domain=domain_id,
                    entry_index=len(entries),
                    entry_count=len(entries),
                    log_version=int(updated["version"]),
                )
                return updated
            entry["log_version"] = 1
            detail = {
                "log_type": "task_closeout",
                "entry_count": 1,
                "entries": [entry],
            }
            created = self.add_memory(
                domain=domain_id, entity=entity, category=category, key=key, value=value,
                memory_type=memory_type, status="ACTIVE", confidence=confidence,
                importance=min(0.45, confidence), detail=detail, source_ids=source_ids,
                tags=tags, valid_from=None, valid_until=None,
                actor_id=actor_id, client_id=client_id,
            )
            self._save_closeout_entry(
                memory_id=created["memory_id"],
                domain=domain_id,
                entry_index=1,
                entry=entry,
                log_version=int(created["version"]),
            )
            created["candidate_status"] = "CREATED"
            created["merged_source_id"] = source["source_id"]
            created["log_entry_count"] = 1
            created["closeout"] = self._closeout_metadata(
                entry,
                memory_id=created["memory_id"],
                domain=domain_id,
                entry_index=1,
                entry_count=1,
                log_version=int(created["version"]),
            )
            return created
        normalized_value = normalize_value(value)
        duplicate = next((row for row in existing_rows if normalize_value(row["value"]) == normalized_value), None)
        if duplicate is not None:
            existing = self._memory_payload(duplicate, detail=True)
            merged_detail = {**dict(detail or {}), **dict(existing.get("detail") or {})}
            merged_tags = list(dict.fromkeys([*existing["tags"], *[normalize_tag(item) for item in tags if str(item).strip()]]))
            merged_sources = list(dict.fromkeys([*existing["source_ids"], *source_ids]))
            updated = self.update_memory(
                existing["memory_id"], value=existing["value"], detail=merged_detail,
                reason=f"Duplicate candidate merged: {reason}", actor_id=actor_id, client_id=client_id,
                importance=importance, tags=merged_tags, source_ids=merged_sources, event="MERGE_SOURCE",
            )
            updated["candidate_status"] = "DUPLICATE_MERGED"
            updated["merged_source_id"] = source["source_id"]
            return updated
        explicit_supersede = False
        if supersedes:
            target_id = str(supersedes)
            if not any(row["memory_id"] == target_id for row in existing_rows):
                raise ValidationError(
                    "supersedes must reference the ACTIVE memory with the same domain, entity, category and key."
                )
            explicit_supersede = True
        if existing_rows:
            target = self._memory_payload(existing_rows[0], detail=False)
            stronger = (
                MEMORY_TYPE_RANK[memory_type] > MEMORY_TYPE_RANK[target["type"]]
                or (
                    MEMORY_TYPE_RANK[memory_type] == MEMORY_TYPE_RANK[target["type"]]
                    and confidence >= float(target["confidence"])
                )
            )
            if explicit_supersede or stronger:
                existing = self._memory_payload(existing_rows[0], detail=True)
                merged_detail = {
                    **dict(existing.get("detail") or {}),
                    **dict(detail or {}),
                    "superseded_version": existing["version"],
                }
                updated = self.update_memory(
                    existing["memory_id"],
                    value=value.strip(),
                    detail=merged_detail,
                    reason=f"Auto-superseded by stronger candidate: {reason}"
                    if not explicit_supersede else f"Explicit supersede: {reason}",
                    actor_id=actor_id,
                    client_id=client_id,
                    confidence=confidence,
                    importance=importance,
                    tags=list(dict.fromkeys([*existing["tags"], *tags])),
                    source_ids=list(dict.fromkeys([*existing["source_ids"], *source_ids])),
                    event="SUPERSEDE",
                )
                updated["candidate_status"] = "AUTO_UPDATED"
                updated["merged_source_id"] = source["source_id"]
                updated["previous_version"] = existing["version"]
                updated["previous_value"] = existing["value"]
                return updated
            conflict = self.create_conflict(
                target["memory_id"], value, reason or "Candidate differs from active memory",
                dict(detail or {}), source_ids, actor_id=actor_id, client_id=client_id,
            )
            return {
                "status": "CONFLICT",
                "candidate_status": "CONFLICT_CREATED",
                "memory_id": target["memory_id"],
                "source_id": source["source_id"],
                "conflict": conflict,
            }
        created = self.add_memory(
            domain=domain_id, entity=entity, category=category, key=key, value=value, memory_type=memory_type,
            status="ACTIVE", confidence=confidence,
            importance=(float(importance) if importance is not None else min(0.7, confidence)),
            detail=detail,
            source_ids=source_ids, tags=tags, valid_from=None, valid_until=None,
            actor_id=actor_id, client_id=client_id,
        )
        created["candidate_status"] = "CREATED"
        created["merged_source_id"] = source["source_id"]
        return created

    def history(self, memory_id: str) -> list[dict]:
        self.get_memory(memory_id, detail=False)
        rows = self.connection().execute(
            """SELECT version_id, version, event, reason, snapshot, snapshot_sha256, created_at, actor_id, client_id
               FROM versions WHERE memory_id = ? ORDER BY version ASC""",
            (memory_id,),
        ).fetchall()
        return [
            {
                "version_id": row["version_id"], "version": row["version"], "event": row["event"],
                "reason": row["reason"], "snapshot": _loads(row["snapshot"], {}),
                "snapshot_sha256": row["snapshot_sha256"], "created_at": row["created_at"],
                "actor_id": row["actor_id"], "client_id": row["client_id"],
            }
            for row in rows
        ]

    def restore_version(self, memory_id: str, version: int, actor_id: str, client_id: str) -> dict:
        row = self.connection().execute(
            "SELECT snapshot FROM versions WHERE memory_id = ? AND version = ?", (memory_id, version)
        ).fetchone()
        if row is None:
            raise NotFoundError("Requested version not found.")
        snapshot = _loads(row["snapshot"], {})
        return self.update_memory(
            memory_id,
            value=snapshot.get("value"),
            detail=snapshot.get("detail"),
            reason=f"Restored version {version}",
            actor_id=actor_id,
            client_id=client_id,
            status=snapshot.get("status"),
            confidence=snapshot.get("confidence"),
            importance=snapshot.get("importance_base", snapshot.get("importance")),
            tags=snapshot.get("tags"),
            source_ids=snapshot.get("source_ids"),
            event="RESTORE",
        )

    def reclassify_memory(
        self,
        memory_id: str,
        *,
        entity: str | None = None,
        category: str | None = None,
        key: str | None = None,
        domain: str | None = None,
        memory_type: str | None = None,
        reason: str,
        actor_id: str,
        client_id: str,
        auto_register_terms: bool = False,
    ) -> dict:
        current = self.get_memory(memory_id, detail=True)
        domain_id = normalize_domain(domain or current.get("domain") or DEFAULT_DOMAIN)
        new_category = str(category if category is not None else current["category"]).strip().upper()
        if new_category not in CATEGORIES:
            raise ValidationError(f"Unsupported category. Allowed: {', '.join(CATEGORIES)}")
        new_type = str(memory_type if memory_type is not None else current["type"]).strip().upper()
        if new_type not in MEMORY_TYPES:
            raise ValidationError("Unsupported memory type.")
        new_entity = str(entity if entity is not None else current["entity"]).strip()
        new_key = str(key if key is not None else current["key"]).strip()
        if not new_entity or not new_key:
            raise ValidationError("entity and key must not be empty.")
        entity_row, key_row, canonical_tags = self._ensure_terms_for_write(
            domain_id, new_entity, new_category, new_key, list(current["tags"]),
            actor_id=actor_id, client_id=client_id, auto_register_terms=auto_register_terms,
        )
        self._validate_value_format(self._term_payload(key_row), current["value"])
        snapshot = {
            "memory_id": current["memory_id"],
            "domain": domain_id,
            "entity": entity_row["canonical_name"],
            "category": new_category,
            "key": key_row["canonical_name"],
            "value": current["value"],
            "type": new_type,
            "status": current["status"],
            "confidence": current["confidence"],
            "importance": current["importance"],
            "importance_base": current.get("importance_base", current["importance"]),
            "auto_delta": current.get("auto_delta", 0.0),
            "importance_updated_at": current.get("importance_updated_at", current["updated_at"]),
            "created_at": current["created_at"],
            "updated_at": now_iso(),
            "valid_from": current["valid_from"],
            "valid_until": current["valid_until"],
            "source_ids": list(current["source_ids"]),
            "tags": canonical_tags,
            "detail": current.get("detail", {}),
            "version": int(current["version"]) + 1,
        }
        checksum = self._checksum(snapshot)
        compact = (
            f"[{snapshot['category']}/{snapshot['type']}] {snapshot['key']}: {excerpt(snapshot['value'])}"
        )
        search_text = build_index_text(
            snapshot["key"], snapshot["value"], snapshot["detail"], snapshot["tags"], snapshot["category"]
        )
        with self.transaction() as connection:
            cursor = connection.execute(
                """UPDATE memories SET domain=?, entity=?, category=?, key=?, type=?, tags=?, version=?,
                   checksum=?, updated_at=?, compact_text=?, detail_json=?, search_text=?
                   WHERE memory_id=? AND version=?""",
                (
                    snapshot["domain"], snapshot["entity"], snapshot["category"], snapshot["key"],
                    snapshot["type"], _json(snapshot["tags"]), snapshot["version"], checksum,
                    snapshot["updated_at"], compact, _json(snapshot["detail"]), search_text,
                    memory_id, current["version"],
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictError("Memory was changed concurrently. Retry with fresh data.")
            self._refresh_source_domains(connection, snapshot["source_ids"])
            self._insert_version(connection, snapshot, "RECLASSIFY", reason, actor_id, client_id)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="memory.reclassify",
                resource_type="memory", resource_id=memory_id, result="success", status_code=200,
                detail={
                    "version": snapshot["version"],
                    "before": {"domain": current.get("domain"), "entity": current["entity"],
                               "category": current["category"], "key": current["key"], "type": current["type"]},
                    "after": {"domain": snapshot["domain"], "entity": snapshot["entity"],
                              "category": snapshot["category"], "key": snapshot["key"],
                              "type": snapshot["type"]},
                    "reason": reason,
                },
                connection=connection,
            )
        return self.get_memory(memory_id)

    def _refresh_source_domains(
        self,
        connection: sqlite3.Connection,
        source_ids: list[str],
    ) -> None:
        for source_id in list(dict.fromkeys(source_ids)):
            connection.execute(
                """UPDATE sources
                   SET domain = (
                       SELECT CASE WHEN COUNT(DISTINCT m.domain) = 1 THEN MIN(m.domain) ELSE NULL END
                       FROM memories m
                       WHERE EXISTS (
                           SELECT 1 FROM json_each(m.source_ids) j WHERE j.value = ?
                       )
                   )
                   WHERE source_id = ?""",
                (source_id, source_id),
            )

    def delete_memory(
        self,
        memory_id: str,
        *,
        hard: bool = False,
        purge_sources: bool = False,
        reason: str = "",
        actor_id: str,
        client_id: str,
    ) -> dict:
        current = self.get_memory(memory_id, detail=True)
        reason = reason or ("Permanent delete requested" if hard else "Administrative delete")
        if not hard:
            result = self.update_memory(
                memory_id, value=None, detail=None, reason=reason, actor_id=actor_id,
                client_id=client_id, status="DELETED", event="DELETE",
            )
            result["deleted"] = True
            result["hard"] = False
            return result
        candidate_sources: set[str] = set(current["source_ids"])
        for row in self.connection().execute(
            "SELECT snapshot FROM versions WHERE memory_id = ?", (memory_id,)
        ).fetchall():
            snapshot = _loads(row["snapshot"], {})
            candidate_sources.update(snapshot.get("source_ids") or [])
            candidate_sources.update(snapshot.get("proposed_sources") or [])
        for row in self.connection().execute(
            "SELECT proposed_sources FROM conflicts WHERE memory_id = ?", (memory_id,)
        ).fetchall():
            candidate_sources.update(_loads(row["proposed_sources"], []))
        purged: list[str] = []
        with self.transaction() as connection:
            connection.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
            if purge_sources:
                remaining = connection.execute("SELECT memory_id, source_ids FROM memories").fetchall()
                for source_id in sorted(candidate_sources):
                    if any(source_id in _loads(row["source_ids"], []) for row in remaining):
                        continue
                    quoted = f'%"{source_id}"%'
                    if connection.execute("SELECT 1 FROM versions WHERE snapshot LIKE ? LIMIT 1", (quoted,)).fetchone():
                        continue
                    if connection.execute(
                        "SELECT 1 FROM conflicts WHERE proposed_sources LIKE ? LIMIT 1", (quoted,)
                    ).fetchone():
                        continue
                    cursor = connection.execute("DELETE FROM sources WHERE source_id = ?", (source_id,))
                    if cursor.rowcount:
                        purged.append(source_id)
            self.audit(
                actor_id=actor_id, client_id=client_id, action="memory.purge", resource_type="memory",
                resource_id=memory_id, result="success", status_code=200,
                detail={"reason": reason, "purged_sources": purged}, connection=connection,
            )
        return {
            "deleted": True, "hard": True, "memory_id": memory_id,
            "purged_sources": purged, "reason": reason,
        }

    def batch_update(
        self,
        memory_ids: list[str],
        *,
        patch: dict[str, Any],
        reason: str,
        actor_id: str,
        client_id: str,
    ) -> dict:
        if not memory_ids:
            raise ValidationError("memory_ids must not be empty.")
        if len(memory_ids) > 200:
            raise ValidationError("A batch may contain at most 200 memories.")
        allowed = {"value", "detail", "status", "confidence", "importance", "tags"}
        unknown = set(patch) - allowed
        if unknown:
            raise ValidationError(f"Unsupported batch patch field(s): {', '.join(sorted(unknown))}")
        if not patch:
            raise ValidationError("patch must not be empty.")
        updated: list[dict] = []
        errors: list[dict] = []
        for memory_id in dict.fromkeys(memory_ids):
            try:
                updated.append(
                    self.update_memory(
                        memory_id,
                        value=patch.get("value"),
                        detail=patch.get("detail"),
                        reason=reason or "Administrative batch update",
                        actor_id=actor_id,
                        client_id=client_id,
                        status=patch.get("status"),
                        confidence=patch.get("confidence"),
                        importance=patch.get("importance"),
                        tags=patch.get("tags"),
                        event="BATCH_UPDATE",
                    )
                )
            except AppError as exc:
                errors.append({"memory_id": memory_id, "code": exc.code, "message": exc.message})
        return {
            "updated_count": len(updated), "error_count": len(errors),
            "updated": updated, "errors": errors,
        }

    def create_conflict(
        self,
        memory_id: str,
        proposed_value: str,
        reason: str,
        proposed_detail: dict,
        proposed_sources: list[str],
        *,
        actor_id: str = "system",
        client_id: str = "system",
    ) -> dict:
        self.get_memory(memory_id, detail=False)
        if not proposed_value.strip():
            raise ValidationError("proposed_value must not be empty.")
        for source_id in proposed_sources:
            if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                raise ValidationError(f"Unknown source_id: {source_id}")
        conflict_id = new_id("cf_")
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO conflicts
                   (conflict_id, memory_id, proposed_value, proposed_detail, proposed_sources, reason, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (conflict_id, memory_id, proposed_value, _json(proposed_detail), _json(proposed_sources), reason, now_iso()),
            )
            self.audit(
                actor_id=actor_id, client_id=client_id, action="conflict.create", resource_type="conflict",
                resource_id=conflict_id, result="success", status_code=201,
                detail={"memory_id": memory_id}, connection=connection,
            )
        return self.get_conflict(conflict_id)

    def get_conflict(self, conflict_id: str) -> dict:
        row = self.connection().execute("SELECT * FROM conflicts WHERE conflict_id = ?", (conflict_id,)).fetchone()
        if row is None:
            raise NotFoundError("Conflict not found.")
        return {
            "conflict_id": row["conflict_id"], "memory_id": row["memory_id"],
            "proposed_value": row["proposed_value"], "proposed_detail": _loads(row["proposed_detail"], {}),
            "proposed_sources": _loads(row["proposed_sources"], []), "reason": row["reason"],
            "status": row["status"], "created_at": row["created_at"], "resolved_at": row["resolved_at"],
            "resolved_by": row["resolved_by"], "resolution": row["resolution"],
        }

    def resolve_conflict(
        self,
        conflict_id: str,
        *,
        resolution: str,
        actor_id: str,
        client_id: str = "system",
    ) -> dict:
        conflict = self.get_conflict(conflict_id)
        if conflict["status"] != "OPEN":
            raise ConflictError("Conflict is already resolved.")
        if resolution not in {"accept", "reject"}:
            raise ValidationError("resolution must be accept or reject.")
        applied = None
        if resolution == "accept":
            current = self.get_memory(conflict["memory_id"], detail=True)
            proposed_detail = conflict["proposed_detail"]
            detail = (
                {**dict(current.get("detail") or {}), **dict(proposed_detail)}
                if isinstance(proposed_detail, dict) and proposed_detail
                else current.get("detail") or {}
            )
            source_ids = list(dict.fromkeys([*current["source_ids"], *conflict["proposed_sources"]]))
            applied = self.update_memory(
                conflict["memory_id"], value=conflict["proposed_value"], detail=detail,
                reason=f"Conflict {conflict_id} accepted: {conflict['reason']}",
                actor_id=actor_id, client_id=client_id, source_ids=source_ids, event="CONFLICT_ACCEPT",
            )
        with self.transaction() as connection:
            connection.execute(
                """UPDATE conflicts SET status=?, resolved_at=?, resolved_by=?, resolution=?
                   WHERE conflict_id=?""",
                ("RESOLVED" if resolution == "accept" else "REJECTED", now_iso(), actor_id, resolution, conflict_id),
            )
            self.audit(
                actor_id=actor_id, client_id=client_id, action="conflict.resolve", resource_type="conflict",
                resource_id=conflict_id, result="success", status_code=200,
                detail={"resolution": resolution, "memory_id": conflict["memory_id"]}, connection=connection,
            )
        result = self.get_conflict(conflict_id)
        if applied is not None:
            result["applied_memory"] = applied
        return result

    def list_conflicts(
        self,
        status: str = "OPEN",
        limit: int = 100,
        domains: list[str] | None = None,
    ) -> list[dict]:
        normalized = _normalize_domains(domains)
        if normalized:
            placeholders = ", ".join("?" for _ in normalized)
            rows = self.connection().execute(
                f"""SELECT c.conflict_id
                    FROM conflicts c JOIN memories m ON m.memory_id = c.memory_id
                    WHERE c.status = ? AND m.domain IN ({placeholders})
                    ORDER BY c.created_at DESC LIMIT ?""",
                (status, *normalized, limit),
            ).fetchall()
        else:
            rows = self.connection().execute(
                "SELECT conflict_id FROM conflicts WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [self.get_conflict(row["conflict_id"]) for row in rows]

    def register_client(self, client_id: str, client_version: str, capabilities: list[str]) -> dict:
        if not client_id.strip():
            raise ValidationError("client_id must not be empty.")
        timestamp = now_iso()
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM clients WHERE client_id = ?", (client_id,)).fetchone()
            if row is None:
                connection.execute(
                    """INSERT INTO clients (client_id, client_version, capabilities, first_seen_at, last_seen_at, registered)
                       VALUES (?, ?, ?, ?, ?, 1)""",
                    (client_id, client_version.strip(), _json(capabilities), timestamp, timestamp),
                )
            else:
                connection.execute(
                    """UPDATE clients SET client_version=?, capabilities=?, last_seen_at=?, registered=1
                       WHERE client_id=?""",
                    (client_version.strip(), _json(capabilities), timestamp, client_id),
                )
        return self.get_client(client_id)

    def touch_client(self, client_id: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO clients (client_id, client_version, capabilities, first_seen_at, last_seen_at, registered)
                   VALUES (?, '', '[]', ?, ?, 0)
                   ON CONFLICT(client_id) DO UPDATE SET last_seen_at=excluded.last_seen_at,
                   bootstrap_count=clients.bootstrap_count+1""",
                (client_id, now_iso(), now_iso()),
            )

    def get_client(self, client_id: str) -> dict:
        row = self.connection().execute("SELECT * FROM clients WHERE client_id = ?", (client_id,)).fetchone()
        if row is None:
            raise NotFoundError("Client not found.")
        return {
            "client_id": row["client_id"], "client_version": row["client_version"],
            "capabilities": _loads(row["capabilities"], []), "first_seen_at": row["first_seen_at"],
            "last_seen_at": row["last_seen_at"], "bootstrap_count": row["bootstrap_count"],
            "registered": bool(row["registered"]),
        }

    def list_clients(self) -> list[dict]:
        rows = self.connection().execute("SELECT client_id FROM clients ORDER BY last_seen_at DESC").fetchall()
        return [self.get_client(row["client_id"]) for row in rows]

    def list_memories(
        self,
        *,
        domain: str | None = None,
        domains: list[str] | None = None,
        category: str | None = None,
        memory_type: str | None = None,
        status: str | None = None,
        entity: str | None = None,
        tag: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        limit: int = 100,
        detail: bool = False,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        domain_filter = _normalize_domains(domains)
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            clauses.append(f"domain IN ({placeholders})")
            params.extend(domain_filter)
        elif domain:
            clauses.append("domain = ?")
            params.append(normalize_domain(domain))
        if category:
            clauses.append("category = ?")
            params.append(category)
        if memory_type:
            clauses.append("type = ?")
            params.append(memory_type)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if entity:
            clauses.append("entity = ?")
            params.append(entity)
        if tag:
            clauses.append("EXISTS (SELECT 1 FROM json_each(memories.tags) WHERE value = ?)")
            params.append(normalize_tag(tag))
        if valid_from:
            clauses.append("(valid_from IS NULL OR valid_from >= ?)")
            params.append(normalize_time(valid_from, "valid_from"))
        if valid_until:
            clauses.append("(valid_until IS NULL OR valid_until <= ?)")
            params.append(normalize_time(valid_until, "valid_until"))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.connection().execute(
            f"SELECT * FROM memories{where} ORDER BY updated_at DESC LIMIT ?", (*params, limit)
        ).fetchall()
        return [self._memory_payload(row, detail=detail) for row in rows]

    def list_closeout_entries(
        self,
        *,
        domain: str | None = None,
        domains: list[str] | None = None,
        limit: int = 20,
        before: str | None = None,
        query: str | None = None,
        detail: bool = True,
    ) -> dict:
        bounded_limit = max(1, min(int(limit), 200))
        clauses: list[str] = []
        params: list[Any] = []
        domain_filter = _normalize_domains(domains)
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            clauses.append(f"ce.domain IN ({placeholders})")
            params.extend(domain_filter)
        elif domain:
            clauses.append("ce.domain = ?")
            params.append(normalize_domain(domain))
        if before:
            clauses.append("ce.logged_at < ?")
            params.append(normalize_time(before, "before"))
        normalized_query = str(query or "").strip().lower()
        if normalized_query:
            escaped = (
                normalized_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            clauses.append(
                "(lower(ce.value) LIKE ? ESCAPE '\\' OR lower(ce.detail_json) LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.connection().execute(
            f"""SELECT ce.*, m.status AS memory_status, m.version AS memory_version
                FROM closeout_entries ce
                JOIN memories m ON m.memory_id = ce.memory_id
                {where}
                ORDER BY ce.logged_at DESC, ce.entry_index DESC, ce.entry_id DESC
                LIMIT ?""",
            (*params, bounded_limit + 1),
        ).fetchall()
        has_more = len(rows) > bounded_limit
        selected = rows[:bounded_limit]
        entries = [self._closeout_entry_payload(row, detail=detail) for row in selected]
        return {
            "count": len(entries),
            "limit": bounded_limit,
            "has_more": has_more,
            "next_before": selected[-1]["logged_at"] if has_more and selected else None,
            "entries": entries,
        }

    def active_memory_count(self, *, domains: list[str] | None = None) -> int:
        domain_filter = _normalize_domains(domains)
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            row = self.connection().execute(
                f"SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE' AND domain IN ({placeholders})",
                domain_filter,
            ).fetchone()
        else:
            row = self.connection().execute(
                "SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE'"
            ).fetchone()
        return int(row[0])

    def compact_index(
        self,
        *,
        limit: int = 500,
        domains: list[str] | None = None,
        max_bytes: int | None = None,
    ) -> list[dict]:
        domain_filter = _normalize_domains(domains)
        params: list[Any] = []
        where = "WHERE status = 'ACTIVE'"
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            where += f" AND domain IN ({placeholders})"
            params.extend(domain_filter)
        rows = self.connection().execute(
            f"""SELECT memory_id, domain, entity, category, key, value, type, status, confidence, importance,
                      compact_text, updated_at, version, tags
               FROM memories {where}
               ORDER BY importance DESC, updated_at DESC LIMIT ?""",
            (*params, limit),
        ).fetchall()
        result: list[dict] = []
        used_bytes = 0
        for row in rows:
            item = {
                "memory_id": row["memory_id"],
                "domain": row["domain"],
                "category": row["category"],
                "key": row["key"],
                "type": row["type"],
                "importance": row["importance"],
                "compact_text": (
                    f"[{row['category']}/{row['type']}] {row['key']}: "
                    f"{excerpt(row['value'], 64)}"
                ),
                "updated_at": row["updated_at"],
            }
            item_bytes = len(_json(item).encode("utf-8"))
            if max_bytes is not None and result and used_bytes + item_bytes > max_bytes:
                break
            result.append(item)
            used_bytes += item_bytes
        return result

    def search_memories(
        self,
        query: str,
        *,
        domain: str | None = None,
        domains: list[str] | None = None,
        category: str | None = None,
        memory_type: str | None = None,
        status: str | None = None,
        entity: str | None = None,
        tag: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        limit: int = 20,
        detail: bool = False,
        record_usage: bool = False,
    ) -> dict:
        query = query.strip()
        if not query:
            raise ValidationError("query must not be empty.")
        from pmemory.textindex import fts_all_terms, fts_any_term, normalize_value, query_units

        exact_expression, units = fts_all_terms(query)
        broad_expression, _ = fts_any_term(query)
        filters: list[str] = []
        params: list[Any] = []
        domain_filter = _normalize_domains(domains)
        if domain_filter:
            placeholders = ", ".join("?" for _ in domain_filter)
            filters.append(f"m.domain IN ({placeholders})")
            params.extend(domain_filter)
        elif domain:
            filters.append("m.domain = ?")
            params.append(normalize_domain(domain))
        for column, value in (("category", category), ("type", memory_type), ("status", status), ("entity", entity)):
            if value:
                filters.append(f"m.{column} = ?")
                params.append(value)
        if tag:
            filters.append("EXISTS (SELECT 1 FROM json_each(m.tags) WHERE value = ?)")
            params.append(normalize_tag(tag))
        if valid_from:
            filters.append("(m.valid_from IS NULL OR m.valid_from >= ?)")
            params.append(normalize_time(valid_from, "valid_from"))
        if valid_until:
            filters.append("(m.valid_until IS NULL OR m.valid_until <= ?)")
            params.append(normalize_time(valid_until, "valid_until"))
        filter_sql = " AND " + " AND ".join(filters) if filters else ""
        connection = self.connection()
        rows: list[sqlite3.Row] = []
        strategy = "none"
        for expression, mode in ((exact_expression, "all_terms"), (broad_expression, "any_term")):
            if not expression:
                continue
            sql = f"""
                SELECT m.*, bm25(memory_fts) AS raw_score
                FROM memory_fts
                JOIN memories m ON m.rowid = memory_fts.rowid
                WHERE memory_fts MATCH ?{filter_sql}
                ORDER BY raw_score ASC, m.importance DESC
                LIMIT ?
            """
            try:
                rows = connection.execute(sql, (expression, *params, limit)).fetchall()
            except sqlite3.OperationalError:
                continue
            if rows:
                strategy = mode
                break
        scored: list[tuple[float, sqlite3.Row]] = []
        normalized_query = normalize_value(query)
        for row in rows:
            rank_score = 1.0 / (1.0 + max(0.0, -float(row["raw_score"])))
            exact_bonus = 0.2 if normalize_value(row["key"]) == normalized_query else 0.0
            value_bonus = 0.08 if normalized_query and normalized_query in normalize_value(row["value"]) else 0.0
            scored.append((min(1.0, rank_score + exact_bonus + value_bonus + float(row["importance"]) * 0.05), row))
        scored.sort(key=lambda item: item[0], reverse=True)
        results = []
        for score, row in scored[:limit]:
            item = self._memory_payload(row, detail=detail)
            item["score"] = round(score, 6)
            item["match_strategy"] = strategy
            results.append(item)
        if record_usage and results:
            self.record_usage([item["memory_id"] for item in results])
        return {
            "query": query,
            "strategy": strategy,
            "units": [{"kind": kind, "term": term} for kind, term in units],
            "count": len(results),
            "results": results,
        }

    def record_usage(self, memory_ids: list[str]) -> int:
        ids = list(dict.fromkeys(str(item) for item in memory_ids if str(item).strip()))
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        timestamp = now_iso()
        with self.transaction() as connection:
            cursor = connection.execute(
                f"""UPDATE memories
                    SET hit_count = hit_count + 1,
                        reinforced_hits = reinforced_hits + 1,
                        last_used_at = ?
                    WHERE memory_id IN ({placeholders}) AND status = 'ACTIVE'""",
                (timestamp, *ids),
            )
            return int(cursor.rowcount)

    def evolve_importance(
        self,
        *,
        dry_run: bool = True,
        domains: Iterable[str] | None = None,
        actor_id: str = "system",
        client_id: str = "maintenance",
    ) -> dict:
        from datetime import timedelta

        from pmemory.timeutil import parse_time

        now = parse_time(now_iso())
        where = "status = 'ACTIVE'"
        params: list[Any] = []
        normalized_domains = _normalize_domains(domains)
        if normalized_domains:
            placeholders = ", ".join("?" for _ in normalized_domains)
            where += f" AND domain IN ({placeholders})"
            params.extend(normalized_domains)
        rows = self.connection().execute(
            f"""SELECT memory_id, domain, key, importance, importance_base, auto_delta,
                      reinforced_hits, last_used_at, importance_updated_at, updated_at
               FROM memories WHERE {where}""",
            tuple(params),
        ).fetchall()
        adjustments: list[dict] = []
        reinforced_count = 0
        decayed_count = 0
        with self.transaction() as connection:
            for row in rows:
                base = float(row["importance_base"] if row["importance_base"] is not None else row["importance"])
                old_delta = float(row["auto_delta"] or 0.0)
                delta = old_delta
                reinforced = int(row["reinforced_hits"] or 0)
                last_used = parse_time(row["last_used_at"]) if row["last_used_at"] else None
                importance_updated = parse_time(
                    row["importance_updated_at"] or row["updated_at"]
                )
                changed = False
                reason_parts: list[str] = []
                if reinforced > 0:
                    delta = min(0.15, delta + min(0.10, reinforced * 0.02))
                    reinforced_count += 1
                    reason_parts.append("reinforced")
                    changed = True
                    importance_updated = now
                else:
                    activity = last_used or parse_time(row["updated_at"])
                    if now - activity >= timedelta(days=30) and now - importance_updated >= timedelta(days=7):
                        steps = min(4, max(1, int((now - importance_updated).days / 7)))
                        delta = max(-0.12, delta - steps * 0.005)
                        decayed_count += 1
                        reason_parts.append("decayed")
                        changed = True
                        importance_updated = now
                effective = round(max(0.0, min(1.0, base + delta)), 6)
                if not changed and effective == float(row["importance"]):
                    continue
                adjustment = {
                    "memory_id": row["memory_id"],
                    "domain": row["domain"],
                    "key": row["key"],
                    "before": row["importance"],
                    "after": effective,
                    "base": base,
                    "auto_delta": round(delta, 6),
                    "reasons": reason_parts or ["recomputed"],
                }
                adjustments.append(adjustment)
                if not dry_run:
                    connection.execute(
                        """UPDATE memories
                           SET importance = ?, auto_delta = ?, reinforced_hits = 0,
                               importance_updated_at = ?
                           WHERE memory_id = ?""",
                        (
                            effective,
                            adjustment["auto_delta"],
                            importance_updated.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                            row["memory_id"],
                        ),
                    )
            if not dry_run and adjustments:
                self.audit(
                    actor_id=actor_id,
                    client_id=client_id,
                    action="memory.evolve_importance",
                    resource_type="maintenance",
                    resource_id="importance",
                    result="success",
                    status_code=200,
                    detail={
                        "adjusted": len(adjustments),
                        "reinforced": reinforced_count,
                        "decayed": decayed_count,
                    },
                    connection=connection,
                )
        return {
            "dry_run": dry_run,
            "scanned": len(rows),
            "adjusted_count": len(adjustments),
            "reinforced_count": reinforced_count,
            "decayed_count": decayed_count,
            "adjustments": adjustments[:50],
        }

    def stats(self) -> dict:
        connection = self.connection()
        return {
            "memory_count": connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
            "active_memory_count": connection.execute("SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE'").fetchone()[0],
            "source_count": connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
            "version_count": connection.execute("SELECT COUNT(*) FROM versions").fetchone()[0],
            "client_count": connection.execute("SELECT COUNT(*) FROM clients").fetchone()[0],
            "open_conflicts": connection.execute("SELECT COUNT(*) FROM conflicts WHERE status = 'OPEN'").fetchone()[0],
            "audit_count": connection.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0],
            "vocabulary_version": self.vocab_version(),
            "vocab_term_count": connection.execute("SELECT COUNT(*) FROM vocab_terms").fetchone()[0],
            "vocab_active_count": connection.execute(
                "SELECT COUNT(*) FROM vocab_terms WHERE status = 'ACTIVE'"
            ).fetchone()[0],
            "vocab_pending_count": connection.execute(
                "SELECT COUNT(*) FROM vocab_terms WHERE status = 'PENDING'"
            ).fetchone()[0],
            "instruction_doc_count": connection.execute(
                "SELECT COUNT(*) FROM instruction_docs"
            ).fetchone()[0],
        }

    def last_sync_at(self) -> str | None:
        row = self.connection().execute("SELECT MAX(updated_at) AS value FROM memories").fetchone()
        if row is not None and row["value"]:
            return str(row["value"])
        return self.get_meta("initialized_at")

    def rebuild_index(self, *, actor_id: str = "system", client_id: str = "system") -> dict:
        with self.transaction() as connection:
            connection.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
            self.audit(
                actor_id=actor_id, client_id=client_id, action="index.rebuild", resource_type="index",
                resource_id="memory_fts", result="success", status_code=200, connection=connection,
            )
        return self.health()

    def list_audit(self, *, limit: int = 200) -> list[dict]:
        rows = self.connection().execute(
            """SELECT created_at, actor_id, client_id, action, resource_type, resource_id,
                      result, status_code, detail FROM audit_log ORDER BY audit_id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [
            {
                "created_at": row["created_at"], "actor_id": row["actor_id"],
                "client_id": row["client_id"], "action": row["action"],
                "resource_type": row["resource_type"], "resource_id": row["resource_id"],
                "result": row["result"], "status_code": row["status_code"],
                "detail": _loads(row["detail"], {}),
            }
            for row in rows
        ]

    def health(self) -> dict:
        connection = self.connection()
        memory_count = connection.execute("SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE'").fetchone()[0]
        source_count = connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        version_count = connection.execute("SELECT COUNT(*) FROM versions").fetchone()[0]
        try:
            connection.execute("INSERT INTO memory_fts(memory_fts) VALUES('integrity-check')")
            fts_status = "ok"
        except sqlite3.DatabaseError as exc:
            fts_status = f"error: {exc}"
        return {
            "status": "healthy" if fts_status == "ok" else "degraded",
            "database": str(self.settings.db_path),
            "memory_count": memory_count,
            "source_count": source_count,
            "version_count": version_count,
            "fts5": fts_status,
            "schema_version": self.get_meta("schema_version"),
            "vocabulary_version": self.vocab_version(),
            "initialized_at": self.get_meta("initialized_at"),
            "stats": self.stats(),
        }

