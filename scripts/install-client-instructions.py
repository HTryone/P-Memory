from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "http://127.0.0.1:8787"
START_MARKER = "<!-- P-MEMORY:GLOBAL:START -->"
END_MARKER = "<!-- P-MEMORY:GLOBAL:END -->"

def target_for(client: str, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    home = Path.home()
    if client == "codex":
        return home / ".codex" / "AGENTS.md"
    if client == "claude":
        return home / ".claude" / "CLAUDE.md"
    raise RuntimeError("Pass --target <path> for this client (presets: codex, claude).")


def load_key(key_file: Path, client_id: str) -> str:
    env_key = os.environ.get("PMEMORY_API_KEY", "").strip()
    if env_key:
        return env_key
    if key_file.is_file():
        prefix = f"{client_id}="
        for line in key_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(prefix):
                value = line[len(prefix):].strip()
                if value.startswith("pm_"):
                    return value
    return ""


def fetch_bootstrap(url: str, key: str, client_id: str) -> tuple[str, dict]:
    with urllib.request.urlopen(url.rstrip("/") + "/healthz", timeout=10) as response:
        health = json.loads(response.read().decode("utf-8"))
    if health.get("status") != "ok":
        raise RuntimeError("P-Memory healthz is not ok")
    summary = f"healthz ok: {health.get('service')} {health.get('version')}"
    if not key:
        raise RuntimeError(
            "A client key is required to load DB-hosted global instructions into the global file. "
            "Provide PMEMORY_API_KEY or --key-file with a matching client key."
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


def managed_block(global_doc: dict) -> str:
    header = (
        "<!-- P-MEMORY:GLOBAL:START -->\n"
        f"<!-- 由 P-Memory 记忆库自动生成：instruction_docs/{global_doc.get('doc_key')} "
        f"v{global_doc.get('version')} · 更新请重跑 scripts\\install-client-instructions.py -->\n"
    )
    return header + str(global_doc.get("text") or "").strip() + "\n<!-- P-MEMORY:GLOBAL:END -->"


def install(target: Path, block: str, *, dry_run: bool) -> str:
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    pattern = re.compile(
        re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER), re.DOTALL
    )
    if pattern.search(existing):
        updated = pattern.sub(lambda _match: block, existing, count=1)
        action = "updated"
    else:
        updated = (
            existing.rstrip("\n") + "\n\n" + block + "\n"
            if existing.strip()
            else block + "\n"
        )
        action = "inserted"
    if updated == existing:
        return f"unchanged: {target}"
    if dry_run:
        return f"would be {action}: {target}"
    target.parent.mkdir(parents=True, exist_ok=True)
    if existing:
        backup = target.with_name(target.name + ".pmemory.bak")
        backup.write_text(existing, encoding="utf-8")
    target.write_text(updated, encoding="utf-8")
    return f"{action}: {target}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install the P-Memory managed global-memory block into a client's global instruction file."
    )
    parser.add_argument("--client", default="codex", help="Preset client target: codex, claude (or use --target)")
    parser.add_argument("--target", help="Explicit global instruction file path (e.g. AGENTS.md / CLAUDE.md)")
    parser.add_argument("--client-id", default="codex-desktop", help="Client id used for optional bootstrap verification")
    parser.add_argument("--url", default=os.environ.get("PMEMORY_URL", DEFAULT_URL))
    parser.add_argument("--key-file", default=str(ROOT / ".secrets" / "client-keys.txt"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    try:
        target = target_for(args.client, args.target)
        key = load_key(Path(args.key_file), args.client_id)
        summary, bootstrap = fetch_bootstrap(args.url, key, args.client_id)
        global_doc = bootstrap["global_instructions"]
        block = managed_block(global_doc)
        print("PASS verify:", summary)
        print(
            f"PASS install: {install(target, block, dry_run=args.dry_run)} "
            f"(embedded {global_doc.get('doc_key')} v{global_doc.get('version')}, "
            f"{len(global_doc.get('text') or '')} chars)"
        )
        return 0
    except (AssertionError, RuntimeError, OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
        print(f"INSTALL FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
