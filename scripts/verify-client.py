from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "http://127.0.0.1:8787"
SHARED_KEY_NAME = "shared-ai"


def load_key(client: str, key_file: Path) -> str:
    return load_key_info(client, key_file)[0]


def load_key_info(
    client: str, key_file: Path, *, require_shared: bool = False
) -> tuple[str, str]:
    env_key = os.environ.get("PMEMORY_API_KEY", "").strip()
    if not key_file.is_file():
        if env_key and not require_shared:
            return env_key, "env"
        raise RuntimeError(f"Key file not found: {key_file}")
    matched_shared = ""
    matched_client = ""
    for line in key_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        name, separator, key = line.partition("=")
        if not separator or not key.strip().startswith("pm_"):
            continue
        if name == SHARED_KEY_NAME:
            matched_shared = key.strip()
        elif name == client:
            matched_client = key.strip()
    if require_shared and matched_shared:
        return matched_shared, SHARED_KEY_NAME
    if not require_shared:
        if env_key:
            return env_key, "env"
        if matched_shared:
            return matched_shared, SHARED_KEY_NAME
        if matched_client:
            return matched_client, f"legacy:{client}"
    raise RuntimeError(
        f"No shared-ai or '{client}' key in {key_file}. Run "
        "scripts\\install-client-instructions.py --sync-known --provision-key to provision the shared least-privilege key."
    )


def request(
    base: str, path: str, key: str, client: str, payload: dict | None = None
) -> dict:
    data = None
    headers = {"X-API-Key": key, "X-Client-Id": client}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only P-Memory client integration check")
    parser.add_argument(
        "--client", default="generic-ai",
        help="audit client_id (and legacy key fallback); shared-ai is preferred",
    )
    parser.add_argument(
        "--require-shared-key", action="store_true",
        help="require the shared-ai entry from --key-file and reject environment/legacy keys",
    )
    parser.add_argument("--key-file", default=str(ROOT / ".secrets" / "client-keys.txt"))
    parser.add_argument("--url", default=os.environ.get("PMEMORY_URL", DEFAULT_URL))
    parser.add_argument("--query", default="P-Memory", help="read-only search query")
    args = parser.parse_args()

    try:
        key, key_source = load_key_info(
            args.client, Path(args.key_file), require_shared=args.require_shared_key
        )
        print(f"PASS key-source: {key_source}")
        with urllib.request.urlopen(args.url.rstrip("/") + "/healthz", timeout=10) as response:
            health = json.loads(response.read().decode("utf-8"))
        assert health.get("status") == "ok", "healthz is not ok"
        print(f"PASS healthz: {health.get('service')} {health.get('version')}")

        bootstrap = request(args.url, "/api/bootstrap", key, args.client)
        assert bootstrap["system"] == "P-Memory"
        permissions = bootstrap["permissions"]
        assert permissions["client_id"] == args.client, "audit client_id mismatch"
        if key_source == SHARED_KEY_NAME:
            can = permissions["can"]
            assert can["read"] and can["write_candidate"] and can["propose_term"], (
                "shared-ai key lacks required least-privilege scopes"
            )
            assert not any(
                can[name]
                for name in ("manage_memory", "manage_vocabulary", "admin")
            ), "shared-ai key has elevated scopes"
        assert bootstrap["onboarding"]["first_connect_checklist"], "onboarding checklist missing"
        assert bootstrap["onboarding"]["workflows"]["write_memory"], "write workflow missing"
        assert bootstrap["onboarding"]["workflows"].get("closeout_log"), "closeout log workflow missing"
        assert bootstrap["onboarding"]["workflows"].get("sync_global_rules"), "global rule sync workflow missing"
        assert any(rule.startswith("CLOSEOUT LOG") for rule in bootstrap.get("read_rules") or []), "closeout log rule missing"
        assert any(rule.startswith("GLOBAL RULE SELF-UPDATE") for rule in bootstrap.get("read_rules") or []), "global rule sync rule missing"
        assert "vocabulary" in bootstrap and "domains" in bootstrap["vocabulary"], "vocabulary missing"
        assert isinstance(bootstrap.get("compact_index"), list), "compact_index not default-loaded"
        assert bootstrap.get("compact_index_count") == len(bootstrap["compact_index"]), "compact_index count mismatch"
        assert bootstrap.get("compact_index_limit") == 100, "compact_index default limit mismatch"
        global_doc = bootstrap.get("global_instructions") or {}
        assert global_doc.get("doc_key") == "global-memory", "global_instructions missing"
        assert "memory_bootstrap" in str(global_doc.get("text") or ""), "global_instructions text invalid"
        assert "task_closeout_log" in str(global_doc.get("text") or ""), "closeout log missing from global instructions"
        sync = bootstrap.get("global_rules_sync") or {}
        assert sync.get("required") is True, "global_rules_sync missing"
        assert sync.get("version") == global_doc.get("version"), "global_rules_sync version mismatch"
        assert sync.get("checksum") == global_doc.get("checksum"), "global_rules_sync checksum mismatch"
        assert "--self-update" in str(sync.get("command") or ""), "global_rules_sync command missing"
        assert "--provision-key" in str(sync.get("command") or ""), "global_rules_sync provisioning missing"
        assert "--url" in str(sync.get("command") or ""), "global_rules_sync URL missing"
        assert "--key-file" in str(sync.get("command") or ""), "global_rules_sync key file missing"
        assert any(doc.get("doc_key") == "global-memory" for doc in bootstrap.get("instruction_docs") or []), "instruction_docs missing"
        assert len(bootstrap["tools"]) >= 19, "new tools missing"
        print(
            f"PASS bootstrap: version={bootstrap['system_version']} protocol={bootstrap['memory_protocol_version']} "
            f"schema={bootstrap['schema_version']} tools={len(bootstrap['tools'])}"
        )
        print(
            f"PASS default-memory: compact_index={bootstrap['compact_index_count']} "
            f"global_instructions=v{global_doc.get('version')} "
            f"instruction_docs={len(bootstrap['instruction_docs'])}"
        )
        print(
            f"PASS onboarding: checklist={len(bootstrap['onboarding']['first_connect_checklist'])} "
            f"version={bootstrap['onboarding']['version']} "
            f"workflows={','.join(sorted(bootstrap['onboarding']['workflows'].keys()))}"
        )
        print(
            f"PASS global-rules-sync: version={sync.get('version')} "
            f"checksum={str(sync.get('checksum') or '')[:12]} installer_exists={sync.get('installer_exists')}"
        )
        print(
            f"PASS vocabulary: version={bootstrap['vocabulary']['version']} "
            f"domains={len(bootstrap['vocabulary']['domains'])} active_terms={len(bootstrap['vocabulary']['terms'])}"
        )
        can = permissions["can"]
        print(
            "PASS permissions: client_id={} scopes={} can={}".format(
                bootstrap["permissions"]["client_id"],
                ",".join(bootstrap["permissions"]["scopes"]) or "-",
                ",".join(name for name, allowed in can.items() if allowed) or "-",
            )
        )
        first_read = request(args.url, "/api/first-read?limit=5", key, args.client)
        assert isinstance(first_read["compact_index"], list)
        print(
            f"PASS first-read: compact_items={len(first_read['compact_index'])} "
            f"vocabulary_version={first_read.get('vocabulary_version')}"
        )
        instructions = request(
            args.url, "/api/instructions/client-onboarding", key, args.client
        )
        assert instructions.get("text") and instructions.get("doc_key") == "client-onboarding"
        print(f"PASS instruction-doc: doc_key={instructions['doc_key']} version={instructions.get('version')}")
        search = request(
            args.url, "/api/search", key, args.client,
            {"query": args.query, "limit": 1},
        )
        assert "results" in search
        print(f"PASS search: strategy={search.get('strategy')} count={search.get('count')}")
        print("CLIENT CHECK PASS (read-only; no memories were written)")
        return 0
    except (AssertionError, RuntimeError, urllib.error.URLError, urllib.error.HTTPError, KeyError, json.JSONDecodeError) as exc:
        print(f"CLIENT CHECK FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
