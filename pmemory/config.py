from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(value, minimum)


def _env_optional(name: str) -> str | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    return raw.strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    backup_dir: Path
    secrets_dir: Path
    logs_dir: Path
    run_dir: Path
    host: str
    port: int
    rate_read: int
    rate_write: int
    rate_admin: int
    rate_auth_fail: int
    rate_window_seconds: int
    max_body_bytes: int
    backup_retention: int
    backup_key_file: Path
    tls_certfile: str | None
    tls_keyfile: str | None
    library_name: str
    bootstrap_max_bytes: int
    vocabulary_max_bytes: int
    compact_index_max_bytes: int
    maintenance_enabled: bool
    maintenance_interval_seconds: int

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pmemory.sqlite3"

    @property
    def credentials_path(self) -> Path:
        return self.secrets_dir / "issued-keys.json"

    @property
    def static_dir(self) -> Path:
        return Path(__file__).resolve().parent / "static"

    def ensure_dirs(self) -> None:
        for directory in (self.data_dir, self.backup_dir, self.secrets_dir, self.logs_dir, self.run_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def with_overrides(self, **changes: object) -> "Settings":
        return replace(self, **changes)

    @classmethod
    def from_env(cls, root: Path | None = None) -> "Settings":
        root_path = (root or ROOT).resolve()
        _load_env_file(root_path / ".env")
        data_dir = Path(os.environ.get("PMEMORY_DATA_DIR", str(root_path / "data"))).resolve()
        backup_dir = Path(os.environ.get("PMEMORY_BACKUP_DIR", str(root_path / "backups"))).resolve()
        secrets_dir = Path(os.environ.get("PMEMORY_SECRETS_DIR", str(root_path / ".secrets"))).resolve()
        logs_dir = Path(os.environ.get("PMEMORY_LOGS_DIR", str(root_path / "logs"))).resolve()
        run_dir = Path(os.environ.get("PMEMORY_RUN_DIR", str(root_path / "run"))).resolve()
        backup_key_file = Path(os.environ.get("PMEMORY_BACKUP_KEY_FILE", str(secrets_dir / "backup.key"))).resolve()
        return cls(
            root=root_path,
            data_dir=data_dir,
            backup_dir=backup_dir,
            secrets_dir=secrets_dir,
            logs_dir=logs_dir,
            run_dir=run_dir,
            host=os.environ.get("PMEMORY_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("PMEMORY_PORT", 8787, 1),
            rate_read=_env_int("PMEMORY_RATE_READ", 180),
            rate_write=_env_int("PMEMORY_RATE_WRITE", 60),
            rate_admin=_env_int("PMEMORY_RATE_ADMIN", 120),
            rate_auth_fail=_env_int("PMEMORY_RATE_AUTH_FAIL", 30),
            rate_window_seconds=_env_int("PMEMORY_RATE_WINDOW_SECONDS", 60),
            max_body_bytes=_env_int("PMEMORY_MAX_BODY_BYTES", 4 * 1024 * 1024),
            backup_retention=_env_int("PMEMORY_BACKUP_RETENTION", 30),
            backup_key_file=backup_key_file,
            tls_certfile=_env_optional("PMEMORY_TLS_CERTFILE"),
            tls_keyfile=_env_optional("PMEMORY_TLS_KEYFILE"),
            library_name=os.environ.get("PMEMORY_LIBRARY_NAME", "Personal Memory Library").strip()
            or "Personal Memory Library",
            bootstrap_max_bytes=_env_int("PMEMORY_BOOTSTRAP_MAX_BYTES", 65536, 16384),
            vocabulary_max_bytes=_env_int("PMEMORY_VOCABULARY_MAX_BYTES", 16000, 2048),
            compact_index_max_bytes=_env_int("PMEMORY_COMPACT_INDEX_MAX_BYTES", 8000, 1024),
            maintenance_enabled=_env_bool("PMEMORY_MAINTENANCE_ENABLED", True),
            maintenance_interval_seconds=_env_int(
                "PMEMORY_MAINTENANCE_INTERVAL_SECONDS", 6 * 60 * 60, 60
            ),
        )
