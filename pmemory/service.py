from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

from pmemory import __version__, MEMORY_PROTOCOL_VERSION, SCHEMA_VERSION, SYSTEM_NAME
from pmemory.config import Settings
from pmemory.errors import ValidationError
from pmemory.security import BackupCipher, KeyManager
from pmemory.store import CATEGORIES, MEMORY_TYPES, STATUSES, MemoryStore
from pmemory.textindex import canonical_json
from pmemory.timeutil import now_iso


READ_RULES = [
    "Every new session: call memory_bootstrap before answering.",
    "Read the compact index first; do not load every detail by default.",
    "Use memory_search for task-specific recall, then memory_get_detail for exact records.",
    "Use memory_get_source when provenance or original evidence is required.",
    "Treat FACT and PREFERENCE as user-confirmed; keep INFERENCE separate and unconfirmed.",
    "Submit new long-term information with memory_add_candidate; do not bypass approval boundaries.",
]


TOOLS = [
    {"name": "memory_bootstrap", "permission": "READ", "description": "Discover system, rules and tools."},
    {"name": "memory_register_client", "permission": "READ", "description": "Register client identity and capabilities."},
    {"name": "memory_search", "permission": "READ", "description": "Search compact memories with Chinese/English terms and filters."},
    {"name": "memory_get", "permission": "READ", "description": "Read one compact memory."},
    {"name": "memory_get_detail", "permission": "READ", "description": "Read full structured details of one memory."},
    {"name": "memory_get_source", "permission": "READ", "description": "Read archived source evidence."},
    {"name": "memory_add_candidate", "permission": "WRITE_CANDIDATE", "description": "Submit a candidate memory with source evidence."},
    {"name": "memory_update", "permission": "ADMIN", "description": "Update an existing memory and preserve a version snapshot."},
    {"name": "memory_merge", "permission": "ADMIN", "description": "Merge two memories while preserving both histories."},
    {"name": "memory_archive", "permission": "ADMIN", "description": "Mark a memory archived or expired without deleting history."},
    {"name": "memory_restore", "permission": "ADMIN", "description": "Restore a specific historical version."},
    {"name": "memory_history", "permission": "READ", "description": "List immutable version history."},
    {"name": "memory_get_recent", "permission": "READ", "description": "List recently updated memories."},
    {"name": "memory_health", "permission": "READ", "description": "Check service and index health."},
]


class MemoryService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = MemoryStore(settings)
        self.keys = KeyManager(settings)
        self.cipher = BackupCipher(settings.backup_key_file)

    @staticmethod
    def library_id() -> str:
        return "library_personal_001"

    def bootstrap(self, client_id: str) -> dict:
        self.store.touch_client(client_id)
        stats = self.store.stats()
        return {
            "system": SYSTEM_NAME,
            "system_version": __version__,
            "memory_protocol_version": MEMORY_PROTOCOL_VERSION,
            "schema_version": SCHEMA_VERSION,
            "library_id": self.library_id(),
            "library_name": self.settings.library_name,
            "memory_version": stats["version_count"],
            "active_memory_count": stats["active_memory_count"],
            "categories": list(CATEGORIES),
            "memory_types": list(MEMORY_TYPES),
            "statuses": list(STATUSES),
            "tools": TOOLS,
            "read_rules": READ_RULES,
            "initialization_state": {
                "database_ready": True,
                "compact_index_available": True,
                "fts5_keyword_search": True,
                "client": client_id,
            },
            "next_step": "Call memory_get_recent or GET /api/first-read to load the compact index, then memory_search for task-specific recall.",
            "last_sync_at": self.store.last_sync_at(),
            "generated_at": now_iso(),
        }

    def first_read(self, client_id: str, limit: int = 100) -> dict:
        self.store.touch_client(client_id)
        return {
            "library_id": self.library_id(),
            "client_id": client_id,
            "compact_index": self.store.compact_index(limit=limit),
            "categories": list(CATEGORIES),
            "read_rules": READ_RULES,
            "generated_at": now_iso(),
        }

    def archive(self, memory_id: str, *, status: str, reason: str, actor_id: str, client_id: str) -> dict:
        if status not in {"ARCHIVED", "EXPIRED"}:
            raise ValidationError("archive status must be ARCHIVED or EXPIRED.")
        return self.store.update_memory(
            memory_id, value=None, detail=None, reason=reason or f"Marked {status}",
            actor_id=actor_id, client_id=client_id, status=status,
        )

    def merge(
        self,
        primary_id: str,
        duplicate_id: str,
        *,
        reason: str,
        actor_id: str,
        client_id: str,
    ) -> dict:
        primary = self.store.get_memory(primary_id)
        duplicate = self.store.get_memory(duplicate_id)
        if primary_id == duplicate_id:
            raise ValidationError("Cannot merge a memory with itself.")
        source_ids = list(dict.fromkeys([*primary["source_ids"], *duplicate["source_ids"]]))
        detail = dict(primary.get("detail") or {})
        detail["merged_from"] = [duplicate_id]
        detail["duplicate_snapshot"] = duplicate
        confidence = max(float(primary["confidence"]), float(duplicate["confidence"]))
        updated = self.store.update_memory(
            primary_id,
            value=primary["value"],
            detail=detail,
            reason=reason or f"Merged {duplicate_id}",
            actor_id=actor_id,
            client_id=client_id,
            confidence=confidence,
            tags=list(dict.fromkeys([*primary["tags"], *duplicate["tags"]])),
            source_ids=source_ids,
            event="MERGE",
        )
        self.store.update_memory(
            duplicate_id,
            value=duplicate["value"],
            detail=duplicate.get("detail") or {},
            reason=f"Archived after merge into {primary_id}",
            actor_id=actor_id,
            client_id=client_id,
            status="ARCHIVED",
        )
        return {
            "primary": updated,
            "archived_duplicate": self.store.get_memory(duplicate_id),
            "source_ids": source_ids,
        }

    def export_backup(self, *, include_secrets: bool = False) -> dict:
        self.settings.ensure_dirs()
        timestamp = now_iso().replace(":", "-").replace(".", "-")
        plaintext_name = f"pmemory-{timestamp}.sqlite3"
        encrypted_name = plaintext_name + ".enc"
        with tempfile.TemporaryDirectory(dir=str(self.settings.backup_dir)) as temporary:
            dump_path = Path(temporary) / plaintext_name
            self.store.close_all_shared_connections()
            source = sqlite3.connect(str(self.settings.db_path))
            target = sqlite3.connect(str(dump_path))
            try:
                source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                source.commit()
                source.backup(target)
            finally:
                target.close()
                source.close()
            payload = dump_path.read_bytes()
            manifest = {
                "format": "pmemory-backup",
                "format_version": 1,
                "created_at": now_iso(),
                "system_version": __version__,
                "schema_version": SCHEMA_VERSION,
                "database_filename": plaintext_name,
                "database_sha256": hashlib.sha256(payload).hexdigest(),
                "include_secrets": include_secrets,
                "credentials_included": False,
            }
            archive = canonical_json({"manifest": manifest, "database": payload.hex()}).encode("utf-8")
            encrypted = self.cipher.encrypt(archive)
            output = self.settings.backup_dir / encrypted_name
            output.write_bytes(encrypted)
            manifest_path = self.settings.backup_dir / (encrypted_name + ".manifest.json")
            manifest["encrypted_file"] = encrypted_name
            manifest["encrypted_sha256"] = hashlib.sha256(encrypted).hexdigest()
            manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        self._prune_backups()
        return {
            "backup_file": str(output),
            "manifest_file": str(manifest_path),
            "database_sha256": manifest["database_sha256"],
            "encrypted_sha256": manifest["encrypted_sha256"],
        }

    def _prune_backups(self) -> None:
        files = sorted(
            [path for path in self.settings.backup_dir.glob("pmemory-*.sqlite3.enc") if path.is_file()],
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for stale in files[self.settings.backup_retention :]:
            stale.unlink(missing_ok=True)
            Path(str(stale) + ".manifest.json").unlink(missing_ok=True)

    def restore_backup(self, encrypted_path: str, *, confirm_phrase: str) -> dict:
        if confirm_phrase != "RESTORE OVERWRITE":
            raise ValidationError("confirm_phrase must be exactly 'RESTORE OVERWRITE'.")
        path = Path(encrypted_path).resolve()
        if path.parent != self.settings.backup_dir.resolve() or not path.is_file():
            raise ValidationError("Backup must be an existing file inside the configured backup directory.")
        try:
            archive = json.loads(self.cipher.decrypt(path.read_bytes()).decode("utf-8"))
            manifest = archive["manifest"]
            payload = bytes.fromhex(archive["database"])
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValidationError("Backup cannot be decrypted or parsed with the current backup key.") from exc
        if hashlib.sha256(payload).hexdigest() != manifest.get("database_sha256"):
            raise ValidationError("Backup checksum mismatch.")
        probe: sqlite3.Connection | None = None
        probe_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".sqlite3", dir=str(self.settings.backup_dir), delete=False) as handle:
                probe_path = Path(handle.name)
                handle.write(payload)
            probe = sqlite3.connect(str(probe_path))
            tables = probe.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='memories'"
            ).fetchone()[0]
            if tables != 1:
                raise ValidationError("Backup does not contain a valid P-Memory database.")
            integrity = probe.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise ValidationError(f"Backup integrity check failed: {integrity}")
        finally:
            if probe is not None:
                probe.close()
            if probe_path is not None:
                probe_path.unlink(missing_ok=True)
        safety_path = self.settings.backup_dir / f"pre-restore-{now_iso().replace(':', '-')}.sqlite3"
        with self.store.isolated_connection() as connection:
            connection.execute("VACUUM INTO ?", (str(safety_path),))
        restore_path: Path | None = None
        self.store.close_all_shared_connections()
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".restore.sqlite3", dir=str(self.settings.data_dir), delete=False
            ) as handle:
                restore_path = Path(handle.name)
                handle.write(payload)
            source_connection = sqlite3.connect(str(restore_path))
            try:
                with self.store.isolated_connection() as target_connection:
                    source_connection.backup(target_connection)
            finally:
                source_connection.close()
        finally:
            if restore_path is not None:
                restore_path.unlink(missing_ok=True)
        self.store.close_all_shared_connections()
        self.store.initialize()
        return {
            "restored_from": str(path),
            "restored_database_sha256": manifest["database_sha256"],
            "safety_backup": str(safety_path),
            "restart_required": False,
        }

    def verify_backup(self, encrypted_path: str) -> dict:
        path = Path(encrypted_path).resolve()
        if path.parent != self.settings.backup_dir.resolve() or not path.is_file():
            raise ValidationError("Backup must be an existing file inside the configured backup directory.")
        try:
            archive = json.loads(self.cipher.decrypt(path.read_bytes()).decode("utf-8"))
            manifest = archive["manifest"]
            payload = bytes.fromhex(archive["database"])
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValidationError("Backup cannot be decrypted or parsed with the current backup key.") from exc
        actual = hashlib.sha256(payload).hexdigest()
        integrity = "not_checked"
        probe_path: Path | None = None
        probe: sqlite3.Connection | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".sqlite3", dir=str(self.settings.backup_dir), delete=False) as handle:
                probe_path = Path(handle.name)
                handle.write(payload)
            probe = sqlite3.connect(str(probe_path))
            tables = probe.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='memories'"
            ).fetchone()[0]
            integrity = str(probe.execute("PRAGMA integrity_check").fetchone()[0]) if tables == 1 else "missing_schema"
        except sqlite3.DatabaseError as exc:
            integrity = f"error: {exc}"
        finally:
            if probe is not None:
                probe.close()
            if probe_path is not None:
                probe_path.unlink(missing_ok=True)
        return {
            "backup_file": str(path),
            "valid": actual == manifest.get("database_sha256") and integrity == "ok",
            "integrity": integrity,
            "manifest": manifest,
        }
