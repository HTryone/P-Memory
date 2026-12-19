from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from pmemory.config import Settings
from pmemory.errors import UnauthorizedError
from pmemory.timeutil import now_iso


TOKEN_PREFIX = "pm_"
VALID_SCOPES = {
    "read",
    "write_candidate",
    "propose_term",
    "manage_memory",
    "manage_vocabulary",
    "admin",
}
SCOPE_GRANTS: dict[str, set[str]] = {
    "read": {"read"},
    "write_candidate": {"write_candidate", "propose_term", "read"},
    "propose_term": {"propose_term", "read"},
    "manage_memory": {"manage_memory", "read"},
    "manage_vocabulary": {"manage_vocabulary", "propose_term", "read"},
    "admin": set(VALID_SCOPES),
}


def _sha256(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Principal:
    key_id: str
    client_id: str
    label: str
    scopes: tuple[str, ...]

    def effective_scopes(self) -> list[str]:
        granted: set[str] = set()
        for scope in self.scopes:
            granted.update(SCOPE_GRANTS.get(scope, set()))
        return sorted(granted)

    def has(self, scope: str) -> bool:
        return scope in self.effective_scopes()


class BackupCipher:
    def __init__(self, key_file: Path) -> None:
        self.key_file = key_file

    def ensure_key(self) -> None:
        self.key_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.key_file.exists():
            key = Fernet.generate_key()
            self.key_file.write_bytes(key)
            self._set_private_permissions()

    def _set_private_permissions(self) -> None:
        try:
            import os

            os.chmod(self.key_file, 0o600)
        except OSError:
            pass

    def encrypt(self, payload: bytes) -> bytes:
        self.ensure_key()
        return Fernet(self.key_file.read_bytes()).encrypt(payload)

    def decrypt(self, payload: bytes) -> bytes:
        self.ensure_key()
        try:
            return Fernet(self.key_file.read_bytes()).decrypt(payload)
        except InvalidToken as exc:
            raise ValueError("Backup is corrupted or was encrypted with a different key.") from exc


class KeyManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._last_touch: dict[str, float] = {}

    def _load(self) -> dict:
        path = self.settings.credentials_path
        if not path.exists():
            return {"version": 1, "keys": {}}
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Issued-key file is unreadable.") from exc
        if not isinstance(document, dict) or not isinstance(document.get("keys"), dict):
            raise RuntimeError("Issued-key file has an invalid format.")
        return document

    def _save(self, document: dict) -> None:
        path = self.settings.credentials_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def _new_token() -> str:
        return TOKEN_PREFIX + secrets.token_urlsafe(32)

    def issue(self, label: str, scopes: list[str], client_id: str) -> tuple[str, dict]:
        clean_label = label.strip()
        if not clean_label:
            raise ValueError("label must not be empty.")
        clean_scopes = list(dict.fromkeys(scope.strip().lower() for scope in scopes))
        if not clean_scopes:
            clean_scopes = ["read"]
        invalid = [scope for scope in clean_scopes if scope not in VALID_SCOPES]
        if invalid:
            raise ValueError(f"Invalid scope(s): {', '.join(invalid)}")
        with self._lock:
            document = self._load()
            raw_key = self._new_token()
            key_hash = _sha256(raw_key)
            key_id = "key_" + secrets.token_hex(8)
            record = {
                "key_id": key_id,
                "label": clean_label,
                "client_id": client_id.strip() or "unspecified",
                "scopes": clean_scopes,
                "key_hash": key_hash,
                "created_at": now_iso(),
                "revoked_at": None,
                "last_used_at": None,
            }
            document["keys"][key_hash] = record
            self._save(document)
            self._last_touch[key_hash] = time.monotonic()
        return raw_key, {key: value for key, value in record.items() if key != "key_hash"}

    def authenticate(self, raw_key: str | None) -> Principal:
        if not raw_key or not isinstance(raw_key, str) or not raw_key.startswith(TOKEN_PREFIX):
            raise UnauthorizedError("A valid API key is required.")
        key_hash = _sha256(raw_key)
        with self._lock:
            document = self._load()
            record = document["keys"].get(key_hash)
            if not isinstance(record, dict) or record.get("revoked_at") is not None:
                raise UnauthorizedError("A valid API key is required.")
            scopes = tuple(record.get("scopes") or [])
            if not scopes or any(scope not in VALID_SCOPES for scope in scopes):
                raise UnauthorizedError("A valid API key is required.")
            now = time.monotonic()
            if now - self._last_touch.get(key_hash, 0.0) > 60.0:
                record["last_used_at"] = now_iso()
                self._save(document)
                self._last_touch[key_hash] = now
        return Principal(
            key_id=str(record.get("key_id") or key_hash[:16]),
            client_id=str(record.get("client_id") or "unspecified"),
            label=str(record.get("label") or ""),
            scopes=scopes,
        )

    def list_keys(self) -> list[dict]:
        with self._lock:
            document = self._load()
        return [
            {key: value for key, value in record.items() if key != "key_hash"}
            for record in document["keys"].values()
        ]

    def revoke(self, key_id: str) -> dict:
        with self._lock:
            document = self._load()
            for record in document["keys"].values():
                if record.get("key_id") == key_id:
                    if record.get("revoked_at") is None:
                        record["revoked_at"] = now_iso()
                        self._save(document)
                    return {key: value for key, value in record.items() if key != "key_hash"}
        from pmemory.errors import NotFoundError

        raise NotFoundError("API key not found.")

    def revoke_token(self, raw_key: str, *, client_id: str | None = None) -> dict | None:
        if not raw_key or not raw_key.startswith(TOKEN_PREFIX):
            return None
        key_hash = _sha256(raw_key)
        with self._lock:
            document = self._load()
            record = document["keys"].get(key_hash)
            if not isinstance(record, dict):
                return None
            if client_id is not None and record.get("client_id") != client_id:
                return None
            if record.get("revoked_at") is None:
                record["revoked_at"] = now_iso()
                self._save(document)
            return {key: value for key, value in record.items() if key != "key_hash"}


def hash_identifier(value: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode("utf-8")).digest()[:18]).decode("ascii").rstrip("=")


def constant_time_eq(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
