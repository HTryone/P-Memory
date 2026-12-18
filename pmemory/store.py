from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from pmemory.config import Settings
from pmemory.errors import AppError, ConflictError, NotFoundError, ValidationError
from pmemory.textindex import build_index_text, canonical_json, excerpt, normalize_tag, normalize_value
from pmemory.timeutil import normalize_time, now_iso


CATEGORIES = [
    "USER_PROFILE", "PREFERENCES", "SKILLS", "DEVICES", "FINANCE", "TECHNICAL", "PROJECTS",
    "PROJECT_STATUS", "ARCHITECTURE", "CONFIGURATION", "DECISIONS", "HISTORY", "EPISODES",
    "EVENTS", "CONVERSATION_SUMMARIES", "COMPLETED_TASKS", "PENDING_TASKS",
]
MEMORY_TYPES = ["FACT", "PREFERENCE", "GOAL", "INFERENCE", "UNKNOWN"]
STATUSES = ["ACTIVE", "SUPERSEDED", "EXPIRED", "ARCHIVED", "DELETED"]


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
    entity TEXT NOT NULL DEFAULT 'user',
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    importance REAL NOT NULL DEFAULT 0.5,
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
        self._ensure_meta_defaults(connection)

    def _ensure_meta_defaults(self, connection: sqlite3.Connection) -> None:
        defaults = {
            "schema_version": "1",
            "memory_protocol_version": "1.0",
            "system_name": "P-Memory",
            "initialized_at": now_iso(),
        }
        for key, value in defaults.items():
            connection.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (key, value))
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
        metadata: dict | None = None,
        captured_at: str | None = None,
        redacted: bool = True,
    ) -> dict:
        import hashlib

        if kind not in {"conversation", "message", "document", "manual", "import"}:
            raise ValidationError("Unsupported source kind.")
        if not content.strip():
            raise ValidationError("Source content must not be empty.")
        source_id = new_id("src_")
        captured = normalize_time(captured_at, "captured_at") if captured_at else now_iso()
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        record = {
            "source_id": source_id,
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
                   (source_id, kind, title, content, client_id, actor_id, captured_at, redacted, content_sha256, metadata)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    source_id, kind, record["title"], content, client_id, actor_id, captured,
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
            "source_id": row["source_id"], "kind": row["kind"], "title": row["title"],
            "content": row["content"], "client_id": row["client_id"], "actor_id": row["actor_id"],
            "captured_at": row["captured_at"], "redacted": bool(row["redacted"]),
            "content_sha256": row["content_sha256"], "metadata": _loads(row["metadata"], {}),
        }

    def list_sources(self, limit: int = 100) -> list[dict]:
        rows = self.connection().execute(
            """SELECT source_id, kind, title, client_id, captured_at, content_sha256, redacted
               FROM sources ORDER BY captured_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [
            {
                "source_id": row["source_id"], "kind": row["kind"], "title": row["title"],
                "client_id": row["client_id"], "captured_at": row["captured_at"],
                "content_sha256": row["content_sha256"], "redacted": bool(row["redacted"]),
            }
            for row in rows
        ]

    def _memory_payload(self, row: sqlite3.Row, *, detail: bool = False) -> dict:
        result = {
            "memory_id": row["memory_id"],
            "entity": row["entity"],
            "category": row["category"],
            "key": row["key"],
            "value": row["value"],
            "type": row["type"],
            "status": row["status"],
            "confidence": row["confidence"],
            "importance": row["importance"],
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

    def add_memory(
        self,
        *,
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
        tags = [normalize_tag(item) for item in tags if str(item).strip()]
        for source_id in source_ids:
            if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                raise ValidationError(f"Unknown source_id: {source_id}")
        valid_from_norm = normalize_time(valid_from, "valid_from") if valid_from else None
        valid_until_norm = normalize_time(valid_until, "valid_until") if valid_until else None
        timestamp = now_iso()
        memory_id = new_id("mem_")
        compact = f"[{category}/{memory_type}] {key}: {excerpt(value)}"
        snapshot = {
            "memory_id": memory_id, "entity": entity.strip(), "category": category, "key": key.strip(),
            "value": value.strip(), "type": memory_type, "status": status, "confidence": confidence,
            "importance": importance, "created_at": timestamp, "updated_at": timestamp,
            "valid_from": valid_from_norm, "valid_until": valid_until_norm, "source_ids": source_ids,
            "tags": tags, "detail": detail, "version": 1,
        }
        checksum = self._checksum(snapshot)
        search_text = build_index_text(snapshot["key"], snapshot["value"], detail, tags, category)
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO memories
                   (memory_id, entity, category, key, value, value_norm, type, status, confidence,
                    importance, created_at, updated_at, valid_from, valid_until, source_ids, detail_ref,
                    tags, version, checksum, compact_text, detail_json, search_text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    memory_id, snapshot["entity"], category, key.strip(), value.strip(),
                    normalize_value(value), memory_type, status, confidence, importance,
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
        tags: list[str] | None = None,
        source_ids: list[str] | None = None,
        event: str = "UPDATE",
    ) -> dict:
        current = self.get_memory(memory_id)
        if status is not None and status not in STATUSES:
            raise ValidationError("Unsupported status.")
        if confidence is not None and not 0 <= confidence <= 1:
            raise ValidationError("confidence must be between 0 and 1.")
        cleaned_tags = None
        if tags is not None:
            cleaned_tags = [normalize_tag(item) for item in tags if str(item).strip()]
        cleaned_sources = None
        if source_ids is not None:
            cleaned_sources = list(dict.fromkeys(source_ids))
            for source_id in cleaned_sources:
                if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                    raise ValidationError(f"Unknown source_id: {source_id}")
        snapshot = {
            "memory_id": current["memory_id"], "entity": current["entity"], "category": current["category"],
            "key": current["key"], "value": (value if value is not None else current["value"]).strip(),
            "type": current["type"], "status": status or current["status"],
            "confidence": confidence if confidence is not None else current["confidence"],
            "importance": current["importance"], "created_at": current["created_at"],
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
                   checksum=?, updated_at=?, compact_text=?, detail_json=?, search_text=?
                   WHERE memory_id=? AND version=?""",
                (
                    snapshot["value"], normalize_value(snapshot["value"]), snapshot["status"],
                    snapshot["confidence"], _json(snapshot["source_ids"]), _json(snapshot["tags"]),
                    snapshot["version"], checksum,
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

    def add_candidate(
        self,
        *,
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
    ) -> dict:
        if category not in CATEGORIES:
            raise ValidationError(f"Unsupported category. Allowed: {', '.join(CATEGORIES)}")
        if memory_type not in MEMORY_TYPES:
            raise ValidationError("Unsupported memory type.")
        if not entity.strip() or not key.strip() or not value.strip():
            raise ValidationError("entity, key and value are required.")
        if not 0 <= confidence <= 1:
            raise ValidationError("confidence must be between 0 and 1.")
        for source_id in source_ids:
            if self.connection().execute("SELECT 1 FROM sources WHERE source_id = ?", (source_id,)).fetchone() is None:
                raise ValidationError(f"Unknown source_id: {source_id}")
        if memory_type == "FACT" and confidence < 0.95:
            memory_type = "INFERENCE"
        snapshot = {
            "entity": entity, "category": category, "key": key, "value": value,
            "memory_type": memory_type, "detail": detail, "source_ids": source_ids,
            "tags": tags, "confidence": confidence, "reason": reason,
        }
        source_content = canonical_json(snapshot)
        source = self.create_source(
            kind="message", title=f"Candidate: {key}", content=source_content,
            client_id=client_id, actor_id=actor_id, metadata={"candidate": True},
        )
        source_ids = list(dict.fromkeys([*source_ids, source["source_id"]]))
        existing_rows = self.connection().execute(
            """SELECT * FROM memories
               WHERE status = 'ACTIVE' AND lower(entity) = lower(?) AND category = ? AND lower(key) = lower(?)
               ORDER BY updated_at DESC""",
            (entity.strip(), category, key.strip()),
        ).fetchall()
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
                tags=merged_tags, source_ids=merged_sources, event="MERGE_SOURCE",
            )
            updated["candidate_status"] = "DUPLICATE_MERGED"
            updated["merged_source_id"] = source["source_id"]
            return updated
        if existing_rows:
            target = self._memory_payload(existing_rows[0], detail=False)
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
            entity=entity, category=category, key=key, value=value, memory_type=memory_type,
            status="ACTIVE", confidence=confidence, importance=min(0.7, confidence), detail=detail,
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
            tags=snapshot.get("tags"),
            source_ids=snapshot.get("source_ids"),
            event="RESTORE",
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
        allowed = {"value", "detail", "status", "confidence", "tags"}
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

    def list_conflicts(self, status: str = "OPEN", limit: int = 100) -> list[dict]:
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

    def compact_index(self, *, limit: int = 500) -> list[dict]:
        rows = self.connection().execute(
            """SELECT memory_id, entity, category, key, type, status, confidence, importance,
                      compact_text, updated_at, version, tags
               FROM memories WHERE status = 'ACTIVE'
               ORDER BY importance DESC, updated_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [
            {
                "memory_id": row["memory_id"], "entity": row["entity"], "category": row["category"],
                "key": row["key"], "type": row["type"], "status": row["status"],
                "confidence": row["confidence"], "importance": row["importance"],
                "compact_text": row["compact_text"], "updated_at": row["updated_at"],
                "version": row["version"], "tags": _loads(row["tags"], []),
            }
            for row in rows
        ]

    def search_memories(
        self,
        query: str,
        *,
        category: str | None = None,
        memory_type: str | None = None,
        status: str | None = None,
        entity: str | None = None,
        tag: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        limit: int = 20,
        detail: bool = False,
    ) -> dict:
        query = query.strip()
        if not query:
            raise ValidationError("query must not be empty.")
        from pmemory.textindex import fts_all_terms, fts_any_term, normalize_value, query_units

        exact_expression, units = fts_all_terms(query)
        broad_expression, _ = fts_any_term(query)
        filters: list[str] = []
        params: list[Any] = []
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
        return {
            "query": query,
            "strategy": strategy,
            "units": [{"kind": kind, "term": term} for kind, term in units],
            "count": len(results),
            "results": results,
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
            "initialized_at": self.get_meta("initialized_at"),
            "stats": self.stats(),
        }

