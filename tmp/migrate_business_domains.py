from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pmemory.config import Settings
from pmemory.instructions import DEFAULT_INSTRUCTION_DOCS
from pmemory.store import MemoryStore, normalize_term_name


ACTOR_ID = "admin-domain-migration"
CLIENT_ID = "domain-migration"
DOMAIN_META = {
    "general": ("通用", "跨业务共享偏好、协作纪律、本机环境和工作区地图。"),
    "relay": ("中转业务", "GOST、CNIX-GZ1、中转线路、端口、链路和流量图。"),
    "infra": ("服务器调优", "SSS 主机调优、内核参数、zram、日志与回滚策略。"),
    "controlhub": ("3Hub 与财务", "3Hub/ControlHub、支付流水、财务口径、Google 表格与测试库。"),
    "pmemory": ("P-Memory 记忆库", "P-Memory 与 DSH 接入、记忆迁移进度和记忆库规则。"),
}
GENERAL_KEYS_PMEMORY = {
    "keep_local_docs_for_viewing",
    "memory_append_only",
    "memory_compress_over_30kb",
    "memory_db_rules_authoritative",
}
GENERAL_KEYS_CONTROLHUB = {
    "billing_amount_single_expense",
    "finance_sync_tables_docs_memory",
    "google_docs_means_two_sheets",
    "local_mariadb_118_for_3hub_tests",
}


def target_domain(row) -> str:
    entity = str(row["entity"] or "").lower()
    key = str(row["key"] or "").lower()
    tags = {str(tag).lower() for tag in json.loads(row["tags"] or "[]")}
    if entity in {"cnix-gz1"} or key.startswith("gost_") or key.startswith("relay_") or tags & {
        "gost", "中转", "链路", "流量图", "cnix", "端口",
    }:
        return "relay"
    if entity == "sss" or tags & {"调优", "zram", "journald", "conntrack", "systemd", "代理节点"}:
        return "infra"
    if key in GENERAL_KEYS_CONTROLHUB or key.startswith("finance_") or entity == "wujiedoc-ai" or tags & {
        "财务", "google", "3hub", "mariadb", "表格", "服务账号", "发展基金", "真实收入",
    }:
        return "controlhub"
    if entity in {"dsh", "generic-ai"} or key in GENERAL_KEYS_PMEMORY or key.startswith("memory_") or tags & {
        "p-memory", "memory", "dsh", "接入", "迁移", "记忆", "进度",
    }:
        return "pmemory"
    return "general"


def clone_term(store: MemoryStore, source_domain: str, target_domain: str, dimension: str, raw: str) -> None:
    normalized = normalize_term_name(dimension, raw)
    connection = store.connection()
    source = store._alias_row(connection, source_domain, dimension, normalized)
    if source is None or source["status"] != "ACTIVE":
        return
    if store._alias_row(connection, target_domain, dimension, source["canonical_name"]) is not None:
        return
    payload = store._term_payload(source)
    store.propose_term(
        domain=target_domain,
        dimension=dimension,
        canonical_name=payload["canonical_name"],
        category=payload.get("category") if dimension == "key" else None,
        definition=payload.get("definition") or "",
        aliases=list(payload.get("aliases") or []),
        value_format=payload.get("value_format") or "text",
        enum_values=list(payload.get("enum_values") or []),
        examples=list(payload.get("examples") or []),
        reason=f"Clone vocabulary term into business domain {target_domain}",
        domain_name=DOMAIN_META[target_domain][0],
        domain_description=DOMAIN_META[target_domain][1],
        auto_approve=True,
        actor_id=ACTOR_ID,
        client_id=CLIENT_ID,
    )


def sync_instruction_docs(store: MemoryStore) -> list[str]:
    changed: list[str] = []
    for doc in DEFAULT_INSTRUCTION_DOCS:
        current = store.get_instruction_doc(doc["doc_key"]) if hasattr(store, "get_instruction_doc") else None
        if current is not None and current.get("content") == doc["content"]:
            continue
        store.update_instruction_doc(
            doc["doc_key"],
            title=doc["title"],
            content=doc["content"],
            format=doc.get("format", "markdown"),
            reason="同步业务分域与作用域规范",
            actor_id=ACTOR_ID,
            client_id=CLIENT_ID,
        )
        changed.append(doc["doc_key"])
    return changed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    settings = Settings.from_env(root)
    store = MemoryStore(settings)

    rows = store.connection().execute(
        "SELECT * FROM memories WHERE status = 'ACTIVE' AND domain = 'general' ORDER BY memory_id"
    ).fetchall()
    assignments = [(row, target_domain(row)) for row in rows]
    moves = [(row, domain) for row, domain in assignments if domain != "general"]
    counts = Counter(domain for _, domain in assignments)
    print(json.dumps({
        "mode": "apply" if args.apply else "dry-run",
        "root": str(root),
        "active_general_memories": len(rows),
        "would_move": len(moves),
        "target_counts": dict(sorted(counts.items())),
        "already_classified": store.connection().execute(
            "SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE' AND domain <> 'general'"
        ).fetchone()[0],
    }, ensure_ascii=False, indent=2))
    if not args.apply:
        return 0

    for domain, (name, description) in DOMAIN_META.items():
        store.ensure_domain(
            domain, name=name, description=description, auto_create=True,
            actor_id=ACTOR_ID, client_id=CLIENT_ID,
        )

    moved = 0
    for row, domain in moves:
        clone_term(store, "general", domain, "entity", row["entity"])
        clone_term(store, "general", domain, "key", row["key"])
        for tag in json.loads(row["tags"] or "[]"):
            clone_term(store, "general", domain, "tag", str(tag))
        store.reclassify_memory(
            row["memory_id"],
            entity=row["entity"],
            category=row["category"],
            key=row["key"],
            domain=domain,
            memory_type=row["type"],
            reason=f"业务分域迁移：general -> {domain}",
            actor_id=ACTOR_ID,
            client_id=CLIENT_ID,
            auto_register_terms=True,
        )
        moved += 1

    changed_docs = sync_instruction_docs(store)
    final_counts = {
        row["domain"]: row["count"]
        for row in store.connection().execute(
            "SELECT domain, COUNT(*) AS count FROM memories WHERE status = 'ACTIVE' GROUP BY domain ORDER BY domain"
        ).fetchall()
    }
    term_counts = {
        row["domain_id"]: row["count"]
        for row in store.connection().execute(
            "SELECT domain_id, COUNT(*) AS count FROM vocab_terms GROUP BY domain_id ORDER BY domain_id"
        ).fetchall()
    }
    print(json.dumps({
        "moved": moved,
        "updated_instruction_docs": changed_docs,
        "final_memory_counts": final_counts,
        "final_vocab_term_counts": term_counts,
        "vocabulary_version": store.vocab_version(),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
