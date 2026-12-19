from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "http://127.0.0.1:8787"
SHARED_KEY_NAME = "shared-ai"
DEFAULT_AI_SCOPES = ["admin"]
LEGACY_AI_KEY_NAMES = ("codex-desktop", "generic-ai", "claude-desktop", "second-ai")
START_MARKER = "<!-- P-MEMORY:GLOBAL:START -->"
END_MARKER = "<!-- P-MEMORY:GLOBAL:END -->"


def preset_for(client: str, home: Path | None = None) -> tuple[str, Path] | None:
    base = home or Path.home()
    codex_home = Path(os.environ.get("CODEX_HOME", str(base / ".codex"))).expanduser()
    dsh_home = Path(os.environ.get("DSH_HOME", str(base / ".dsh"))).expanduser()
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(base / ".claude"))).expanduser()
    presets = {
        "codex": ("codex-desktop", codex_home / "AGENTS.md"),
        "codex-desktop": ("codex-desktop", codex_home / "AGENTS.md"),
        "dsh": ("generic-ai", dsh_home / "AGENTS.md"),
        "generic-ai": ("generic-ai", dsh_home / "AGENTS.md"),
        "claude": ("claude-desktop", claude_home / "CLAUDE.md"),
        "claude-desktop": ("claude-desktop", claude_home / "CLAUDE.md"),
    }
    return presets.get(str(client or "").strip().lower())


def target_for(client: str, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    preset = preset_for(client)
    if preset is not None:
        return preset[1]
    raise RuntimeError(
        "Pass --target <path> for this client "
        "(presets: codex/codex-desktop, generic-ai/dsh, claude/claude-desktop)."
    )


def load_keys(key_file: Path, client_id: str) -> list[str]:
    keys: list[str] = []
    if key_file.is_file():
        prefix = f"{client_id}="
        for line in key_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(prefix):
                value = line[len(prefix):].strip()
                if value.startswith("pm_"):
                    keys.append(value)
    return keys


def load_key(key_file: Path, client_id: str, *, allow_env: bool = True) -> str:
    if allow_env:
        env_key = os.environ.get("PMEMORY_API_KEY", "").strip()
        if env_key:
            return env_key
    shared_keys = load_keys(key_file, SHARED_KEY_NAME)
    if shared_keys:
        return shared_keys[-1]
    keys = load_keys(key_file, client_id)
    if keys:
        return keys[-1]
    return ""


def _local_key_settings(key_file: Path):
    sys.path.insert(0, str(ROOT))
    from pmemory.config import Settings

    return Settings.from_env(ROOT).with_overrides(secrets_dir=key_file.parent)


def _assert_local_service_url(url: str, key_file: Path) -> None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    settings = _local_key_settings(key_file)
    expected_scheme = (
        "https" if settings.tls_certfile and settings.tls_keyfile else "http"
    )
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError(
            f"refusing to provision a local key for non-loopback URL: {url}"
        )
    if parsed.scheme != expected_scheme or port != int(settings.port):
        raise RuntimeError(
            f"refusing to provision a local key for URL {url}; "
            f"local P-Memory expects {expected_scheme}://loopback:{settings.port}"
        )


def _assert_default_key_file(key_file: Path) -> None:
    default_key_file = (ROOT / ".secrets" / "client-keys.txt").resolve()
    if key_file.resolve() != default_key_file:
        raise RuntimeError("--provision-key only supports the default production key file")


@contextlib.contextmanager
def _key_file_lock(key_file: Path):
    key_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = key_file.with_name(key_file.name + ".lock")
    handle = lock_path.open("a+b")
    locked = False
    try:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + 10
        while True:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError("timed out waiting for the local client key file lock") from exc
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _write_key_file_atomic(key_file: Path, lines: list[str]) -> None:
    key_file.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=key_file.name + ".", suffix=".tmp", dir=str(key_file.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, key_file)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def _replace_shared_key_row(key_file: Path, raw_key: str) -> list[str]:
    prefix = f"{SHARED_KEY_NAME}="
    with _key_file_lock(key_file):
        old_keys = load_keys(key_file, SHARED_KEY_NAME)
        lines = (
            key_file.read_text(encoding="utf-8").splitlines()
            if key_file.is_file()
            else []
        )
        updated_lines = [
            line for line in lines if not line.strip().startswith(prefix)
        ]
        updated_lines.append(f"{SHARED_KEY_NAME}={raw_key}")
        _write_key_file_atomic(key_file, updated_lines)
        return list(dict.fromkeys(old_keys))


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_file():
            try:
                shutil.copymode(path, temporary)
            except OSError:
                pass
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


CODEX_KEY_PATTERN = re.compile(
    r'(?m)^(?P<prefix>[ \t]*PMEMORY_API_KEY[ \t]*=[ \t]*)'
    r'(?P<quote>["\'])(?P<value>[^"\'\r\n]*)(?P=quote)'
    r'(?P<suffix>[ \t]*(?:#.*)?)(?P<eol>\r?)$'
)
YAML_KEY_PATTERN = re.compile(
    r'(?m)^(?P<prefix>[ \t]*PMEMORY_API_KEY[ \t]*:[ \t]*)'
    r'(?P<quote>["\']?)(?P<value>[^"\'\r\n \t]+)(?P=quote)'
    r'(?P<suffix>[ \t]*(?:#.*)?)(?P<eol>\r?)$'
)


def _replace_secret_setting(path: Path, pattern: re.Pattern[str], raw_key: str) -> bool:
    if not path.is_file():
        return False
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    existing = raw.decode("utf-8-sig")
    if "PMEMORY_API_KEY" not in existing:
        return False
    matches = list(pattern.finditer(existing))
    if not matches:
        raise RuntimeError(f"unsupported PMEMORY_API_KEY format in {path}; credential was not changed")

    def replace(match: re.Match[str]) -> str:
        quote = match.group("quote")
        return (
            match.group("prefix") + quote + raw_key + quote
            + match.group("suffix") + match.group("eol")
        )

    updated = pattern.sub(replace, existing)
    if updated == existing:
        return False
    _write_bytes_atomic(
        path,
        (b"\xef\xbb\xbf" if has_bom else b"") + updated.encode("utf-8"),
    )
    return True


def _sync_known_client_credentials(raw_key: str) -> list[str]:
    updated: list[str] = []
    codex = preset_for("codex-desktop")
    if codex is not None:
        codex_config = codex[1].parent / "config.toml"
        if _replace_secret_setting(codex_config, CODEX_KEY_PATTERN, raw_key):
            updated.append(str(codex_config))
    dsh = preset_for("generic-ai")
    if dsh is not None:
        dsh_credentials = dsh[1].parent / ".credentials.yaml"
        if _replace_secret_setting(dsh_credentials, YAML_KEY_PATTERN, raw_key):
            updated.append(str(dsh_credentials))
    return updated


def _known_credential_files() -> list[Path]:
    paths: list[Path] = []
    codex = preset_for("codex-desktop")
    if codex is not None:
        paths.append(codex[1].parent / "config.toml")
    dsh = preset_for("generic-ai")
    if dsh is not None:
        paths.append(dsh[1].parent / ".credentials.yaml")
    claude = preset_for("claude-desktop")
    if claude is not None:
        claude_home = claude[1].parent
        paths.extend([
            claude_home.parent / ".claude.json",
            claude_home / "settings.json",
            claude_home / "config.json",
            claude_home / "CLAUDE.md",
        ])
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        resolved = path.resolve()
        if resolved not in seen and resolved.is_file():
            unique.append(resolved)
            seen.add(resolved)
    return unique


def _credential_references(raw_key: str, paths: list[Path]) -> list[Path]:
    needle = raw_key.encode("utf-8")
    matches: list[Path] = []
    for path in paths:
        try:
            payload = path.read_bytes()
        except OSError as exc:
            raise RuntimeError(
                f"cannot inspect client credential file {path}; refusing to revoke legacy AI keys"
            ) from exc
        if needle in payload:
            matches.append(path)
    return matches


def _retire_legacy_ai_keys(key_file: Path) -> int:
    with _key_file_lock(key_file):
        lines = (
            key_file.read_text(encoding="utf-8").splitlines()
            if key_file.is_file()
            else []
        )
        legacy: list[tuple[str, str]] = []
        protected_tokens: set[str] = set()
        kept: list[str] = []
        for line in lines:
            stripped = line.strip()
            name, separator, raw_key = stripped.partition("=")
            raw_key = raw_key.strip()
            if separator and name in LEGACY_AI_KEY_NAMES:
                legacy.append((name, raw_key))
                continue
            kept.append(line)
            if separator and raw_key.startswith("pm_"):
                protected_tokens.add(raw_key)
        if not legacy:
            return 0

        for name, raw_key in legacy:
            if raw_key in protected_tokens:
                raise RuntimeError(
                    f"legacy AI key row '{name}' matches a protected key; "
                    "refusing to revoke or remove it"
                )
        credential_files = _known_credential_files()
        for name, raw_key in legacy:
            if not raw_key.startswith("pm_"):
                continue
            referenced = _credential_references(raw_key, credential_files)
            if referenced:
                raise RuntimeError(
                    f"legacy AI key row '{name}' is still referenced by "
                    f"{', '.join(str(path) for path in referenced)}; "
                    "refusing to revoke or remove it"
                )

        from pmemory.security import KeyManager

        key_manager = KeyManager(_local_key_settings(key_file))
        for name, raw_key in legacy:
            if not raw_key.startswith("pm_"):
                continue
            try:
                key_manager.revoke_token(raw_key)
            except Exception as exc:
                raise RuntimeError(
                    f"failed to revoke legacy AI key row '{name}'; key file was not changed"
                ) from exc
        _write_key_file_atomic(key_file, kept)
        return len(legacy)


def _is_managed_shared_key(key_file: Path, raw_key: str) -> bool:
    default_key_file = (ROOT / ".secrets" / "client-keys.txt").resolve()
    if key_file.resolve() != default_key_file:
        return False
    return raw_key in load_keys(key_file, SHARED_KEY_NAME)


def provision_local_key(
    client_id: str, key_file: Path, url: str
) -> tuple[str, str, dict]:
    _assert_default_key_file(key_file)
    _assert_local_service_url(url, key_file)
    from pmemory.security import KeyManager

    key_manager = KeyManager(_local_key_settings(key_file))
    raw_key, record = key_manager.issue(
        f"{SHARED_KEY_NAME}-auto", DEFAULT_AI_SCOPES, SHARED_KEY_NAME,
    )
    try:
        summary, bootstrap = fetch_bootstrap(url, raw_key, client_id)
    except Exception:
        try:
            key_manager.revoke(str(record["key_id"]))
        except Exception:
            pass
        raise
    try:
        old_shared_keys = _replace_shared_key_row(key_file, raw_key)
    except Exception:
        try:
            key_manager.revoke(str(record["key_id"]))
        except Exception:
            pass
        raise
    _sync_known_client_credentials(raw_key)
    _retire_legacy_ai_keys(key_file)
    for old_key in old_shared_keys:
        if old_key != raw_key:
            try:
                key_manager.revoke_token(old_key)
            except Exception as exc:
                raise RuntimeError("failed to revoke the previous shared-ai key") from exc
    return raw_key, summary, bootstrap


def fetch_bootstrap(url: str, key: str, client_id: str) -> tuple[str, dict]:
    with urllib.request.urlopen(url.rstrip("/") + "/healthz", timeout=10) as response:
        health = json.loads(response.read().decode("utf-8"))
    if health.get("status") != "ok":
        raise RuntimeError("P-Memory healthz is not ok")
    summary = f"healthz ok: {health.get('service')} {health.get('version')}"
    if not key:
        raise RuntimeError(
            "An API key is required to load DB-hosted global instructions into the global file. "
            "Provide PMEMORY_API_KEY or --key-file containing shared-ai "
            "(a legacy client-specific key remains supported for migration)."
        )
    request = urllib.request.Request(
        url.rstrip("/") + "/api/bootstrap",
        headers={"X-API-Key": key, "X-Client-Id": client_id},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        bootstrap = json.loads(response.read().decode("utf-8"))
    if not isinstance(bootstrap.get("compact_index"), list):
        raise RuntimeError("bootstrap did not return default-loaded compact_index")
    if not str((bootstrap.get("global_instructions") or {}).get("text") or "").strip():
        raise RuntimeError("bootstrap did not return global_instructions")
    summary = (
        summary
        + f", bootstrap ok: compact_index={bootstrap.get('compact_index_count')}"
        + f", global_instructions=v{(bootstrap.get('global_instructions') or {}).get('version')}"
        + f", instruction_docs={len(bootstrap.get('instruction_docs') or [])}"
    )
    return summary, bootstrap


def managed_block(global_doc: dict, client_id: str) -> str:
    checksum = str(global_doc.get("checksum") or "")[:12]
    header = (
        "<!-- P-MEMORY:GLOBAL:START -->\n"
        f"<!-- 由 P-Memory 记忆库自动生成：instruction_docs/{global_doc.get('doc_key')} "
        f"v{global_doc.get('version')} · sha256:{checksum or '-'} · 更新请重跑 "
        f"scripts\\install-client-instructions.py --self-update --client-id {client_id} -->\n"
    )
    return header + str(global_doc.get("text") or "").strip() + "\n<!-- P-MEMORY:GLOBAL:END -->"


def install(target: Path, block: str, *, dry_run: bool) -> str:
    raw = target.read_bytes() if target.is_file() else b""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    existing = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n") if raw else ""
    pattern = re.compile(
        rf"^{re.escape(START_MARKER)}\r?$.*?^{re.escape(END_MARKER)}\r?$",
        re.DOTALL | re.MULTILINE,
    )
    lines = existing.splitlines()
    start_lines = [index for index, line in enumerate(lines) if line.strip() == START_MARKER]
    end_lines = [index for index, line in enumerate(lines) if line.strip() == END_MARKER]
    if not start_lines and not end_lines:
        updated = (
            existing.rstrip("\n") + "\n\n" + block + "\n"
            if existing.strip()
            else block + "\n"
        )
        action = "inserted"
    elif (
        len(start_lines) == 1
        and len(end_lines) == 1
        and start_lines[0] < end_lines[0]
        and pattern.search(existing)
    ):
        updated = pattern.sub(lambda _match: block, existing, count=1)
        action = "updated"
    else:
        raise RuntimeError(
            "invalid P-MEMORY managed block markers: expected exactly one ordered "
            f"START/END pair in {target}; refusing to modify the file"
        )
    if updated == existing:
        return f"unchanged: {target}"
    if dry_run:
        return f"would be {action}: {target}"
    target.parent.mkdir(parents=True, exist_ok=True)
    if raw:
        backup = target.with_name(target.name + ".pmemory.bak")
        backup.write_bytes(raw)
    target.write_text(("\ufeff" if has_bom else "") + updated, encoding="utf-8")
    return f"{action}: {target}"


def install_for_client(
    target: Path,
    client_id: str,
    *,
    url: str,
    key_file: Path,
    dry_run: bool,
    allow_env_key: bool,
    provision_key: bool = False,
) -> tuple[str, dict]:
    shared_keys = load_keys(key_file, SHARED_KEY_NAME)
    env_key = os.environ.get("PMEMORY_API_KEY", "").strip() if allow_env_key else ""
    specific_keys = load_keys(key_file, client_id)
    key = env_key or (shared_keys[-1] if shared_keys else "") or (
        specific_keys[-1] if specific_keys else ""
    )
    summary = ""
    bootstrap: dict = {}
    if provision_key and not shared_keys and not env_key and not dry_run:
        key, summary, bootstrap = provision_local_key(client_id, key_file, url)
        print(f"PASS key: provisioned shared admin key for {client_id}")
    elif not key and provision_key:
        if dry_run:
            raise RuntimeError(
                f"no key for {client_id}; --provision-key is unavailable with --dry-run"
            )
        key, summary, bootstrap = provision_local_key(client_id, key_file, url)
        print(f"PASS key: provisioned shared admin key for {client_id}")
    else:
        try:
            summary, bootstrap = fetch_bootstrap(url, key, client_id)
        except urllib.error.HTTPError as exc:
            if exc.code != 401 or not provision_key or dry_run:
                raise
            key, summary, bootstrap = provision_local_key(client_id, key_file, url)
            print(f"PASS key: replaced invalid key with shared admin key for {client_id}")
    bootstrap_can = (bootstrap.get("permissions") or {}).get("can") or {}
    if (
        not dry_run
        and provision_key
        and _is_managed_shared_key(key_file, key)
        and not bool(bootstrap_can.get("admin"))
    ):
        key, summary, bootstrap = provision_local_key(client_id, key_file, url)
        print(f"PASS key: upgraded shared-ai to admin key for {client_id}")
    if not dry_run and _is_managed_shared_key(key_file, key):
        _sync_known_client_credentials(key)
        _retire_legacy_ai_keys(key_file)
    global_doc = bootstrap["global_instructions"]
    block = managed_block(global_doc, client_id)
    print("PASS verify:", summary)
    print(
        f"PASS install: {install(target, block, dry_run=dry_run)} "
        f"(embedded {global_doc.get('doc_key')} v{global_doc.get('version')}, "
        f"{len(global_doc.get('text') or '')} chars)"
    )
    return summary, bootstrap


def sync_known(
    *, url: str, key_file: Path, dry_run: bool, provision_key: bool,
) -> tuple[int, list[dict]]:
    results: list[dict] = []
    failures = 0
    seen: set[tuple[str, Path]] = set()
    for name in ("codex-desktop", "generic-ai", "claude-desktop"):
        preset = preset_for(name)
        if preset is None:
            continue
        client_id, target = preset
        identity = (client_id, target.resolve())
        if identity in seen:
            continue
        seen.add(identity)
        if not target.is_file() and not target.parent.is_dir():
            continue
        has_key = bool(load_key(key_file, client_id, allow_env=False))
        if not has_key and not provision_key:
            results.append({
                "client_id": client_id, "target": str(target),
                "status": "skipped", "reason": "no key in key file",
            })
            continue
        if not has_key and dry_run:
            results.append({
                "client_id": client_id, "target": str(target),
                "status": "skipped", "reason": "would provision key (disabled in dry-run)",
            })
            continue
        try:
            _, bootstrap = install_for_client(
                target, client_id, url=url, key_file=key_file,
                dry_run=dry_run, allow_env_key=False, provision_key=provision_key,
            )
            results.append({
                "client_id": client_id, "target": str(target),
                "status": "ok",
                "global_version": bootstrap["global_instructions"].get("version"),
            })
        except (AssertionError, RuntimeError, OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
            failures += 1
            results.append({
                "client_id": client_id, "target": str(target),
                "status": "failed", "reason": str(exc),
            })
    if not results:
        print("SKIP sync-known: no installed known client targets found")
    for item in results:
        suffix = f" reason={item['reason']}" if item.get("reason") else ""
        version = f" global_version={item['global_version']}" if item.get("global_version") is not None else ""
        print(f"{item['status'].upper()} client_id={item['client_id']} target={item['target']}{version}{suffix}")
    return (1 if failures else 0), results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install the P-Memory managed global-memory block into a client's global instruction file."
    )
    parser.add_argument("--client", help="Preset client target: codex, dsh, claude (or use --target)")
    parser.add_argument("--target", help="Explicit global instruction file path (e.g. AGENTS.md / CLAUDE.md)")
    parser.add_argument("--client-id", default="codex-desktop", help="Client id used for optional bootstrap verification")
    parser.add_argument("--url", default=os.environ.get("PMEMORY_URL", DEFAULT_URL))
    parser.add_argument("--key-file", default=str(ROOT / ".secrets" / "client-keys.txt"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--provision-key", action="store_true",
        help="Reuse or issue the shared local-AI admin key without printing it",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-update", action="store_true", help="Resolve the target from client-id and update its managed block")
    mode.add_argument("--sync-known", action="store_true", help="Automatically update all installed known client global files")
    args = parser.parse_args()

    try:
        if args.sync_known:
            if args.target:
                raise RuntimeError("--sync-known cannot be combined with --target")
            code, _ = sync_known(
                url=args.url, key_file=Path(args.key_file), dry_run=args.dry_run,
                provision_key=args.provision_key,
            )
            return code
        preset_name = args.client or (args.client_id if args.self_update else "codex")
        target = target_for(preset_name, args.target)
        install_for_client(
            target, args.client_id, url=args.url, key_file=Path(args.key_file),
            dry_run=args.dry_run, allow_env_key=True, provision_key=args.provision_key,
        )
        return 0
    except (AssertionError, RuntimeError, OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
        print(f"INSTALL FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
