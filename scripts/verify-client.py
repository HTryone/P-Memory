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


def load_key(client: str, key_file: Path) -> str:
    env_key = os.environ.get("PMEMORY_API_KEY", "").strip()
    if env_key:
        return env_key
    if not key_file.is_file():
        raise RuntimeError(f"Key file not found: {key_file}")
    prefix = f"{client}="
    for line in key_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(prefix):
            key = line[len(prefix):].strip()
            if key.startswith("pm_"):
                return key
    raise RuntimeError(
        f"No key named '{client}' in {key_file}. Issue one with: "
        f"python -m pmemory.cli key issue --label {client} --client-id {client} --scopes read write_candidate"
    )


def request(base: str, path: str, key: str, payload: dict | None = None) -> dict:
    data = None
    headers = {"X-API-Key": key, "X-Client-Id": "verify-client"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only P-Memory client integration check")
    parser.add_argument("--client", default="generic-ai", help="client name in .secrets/client-keys.txt")
    parser.add_argument("--key-file", default=str(ROOT / ".secrets" / "client-keys.txt"))
    parser.add_argument("--url", default=os.environ.get("PMEMORY_URL", DEFAULT_URL))
    parser.add_argument("--query", default="P-Memory", help="read-only search query")
    args = parser.parse_args()

    try:
        key = load_key(args.client, Path(args.key_file))
        with urllib.request.urlopen(args.url.rstrip("/") + "/healthz", timeout=10) as response:
            health = json.loads(response.read().decode("utf-8"))
        assert health.get("status") == "ok", "healthz is not ok"
        print(f"PASS healthz: {health.get('service')} {health.get('version')}")

        bootstrap = request(args.url, "/api/bootstrap", key)
        assert bootstrap["system"] == "P-Memory"
        assert bootstrap["onboarding"]["first_connect_checklist"], "onboarding checklist missing"
        assert bootstrap["onboarding"]["workflows"]["write_memory"], "write workflow missing"
        assert bootstrap["onboarding"]["workflows"].get("closeout_log"), "closeout log workflow missing"
        assert any(rule.startswith("CLOSEOUT LOG") for rule in bootstrap.get("read_rules") or []), "closeout log rule missing"
        assert "vocabulary" in bootstrap and "domains" in bootstrap["vocabulary"], "vocabulary missing"
        assert isinstance(bootstrap.get("compact_index"), list), "compact_index not default-loaded"
        assert bootstrap.get("compact_index_count") == len(bootstrap["compact_index"]), "compact_index count mismatch"
        assert bootstrap.get("compact_index_limit") == 100, "compact_index default limit mismatch"
        global_doc = bootstrap.get("global_instructions") or {}
        assert global_doc.get("doc_key") == "global-memory", "global_instructions missing"
        assert "memory_bootstrap" in str(global_doc.get("text") or ""), "global_instructions text invalid"
        assert "task_closeout_log" in str(global_doc.get("text") or ""), "closeout log missing from global instructions"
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
            f"PASS vocabulary: version={bootstrap['vocabulary']['version']} "
            f"domains={len(bootstrap['vocabulary']['domains'])} active_terms={len(bootstrap['vocabulary']['terms'])}"
        )
        can = bootstrap["permissions"]["can"]
        print(
            "PASS permissions: client_id={} scopes={} can={}".format(
                bootstrap["permissions"]["client_id"],
                ",".join(bootstrap["permissions"]["scopes"]) or "-",
                ",".join(name for name, allowed in can.items() if allowed) or "-",
            )
        )
        first_read = request(args.url, "/api/first-read?limit=5", key)
        assert isinstance(first_read["compact_index"], list)
        print(
            f"PASS first-read: compact_items={len(first_read['compact_index'])} "
            f"vocabulary_version={first_read.get('vocabulary_version')}"
        )
        instructions = request(args.url, "/api/instructions/client-onboarding", key)
        assert instructions.get("text") and instructions.get("doc_key") == "client-onboarding"
        print(f"PASS instruction-doc: doc_key={instructions['doc_key']} version={instructions.get('version')}")
        search = request(args.url, "/api/search", key, {"query": args.query, "limit": 1})
        assert "results" in search
        print(f"PASS search: strategy={search.get('strategy')} count={search.get('count')}")
        print("CLIENT CHECK PASS (read-only; no memories were written)")
        return 0
    except (AssertionError, RuntimeError, urllib.error.URLError, urllib.error.HTTPError, KeyError, json.JSONDecodeError) as exc:
        print(f"CLIENT CHECK FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
