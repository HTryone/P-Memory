from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pmemory import __version__
from pmemory.config import Settings
from pmemory.security import VALID_SCOPES
from pmemory.service import MemoryService


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(prog="pmemory", description="P-Memory administration CLI")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="Initialize database and issue the first admin key")
    init.add_argument("--label", default="bootstrap-admin")

    key = subparsers.add_parser("key", help="Manage API keys")
    key_sub = key.add_subparsers(dest="key_command", required=True)
    issue = key_sub.add_parser("issue", help="Issue an API key")
    issue.add_argument("--label", required=True)
    issue.add_argument("--scopes", nargs="+", default=["read"], choices=sorted(VALID_SCOPES))
    issue.add_argument("--client-id", default="cli")
    revoke = key_sub.add_parser("revoke", help="Revoke an API key")
    revoke.add_argument("--key-id", required=True)
    rotate = key_sub.add_parser("rotate", help="Issue a replacement key and revoke the old one")
    rotate.add_argument("--key-id", required=True)
    key_sub.add_parser("list", help="List API key metadata")

    backup = subparsers.add_parser("backup", help="Manage encrypted backups")
    backup_sub = backup.add_subparsers(dest="backup_command", required=True)
    backup_sub.add_parser("create", help="Create an encrypted backup")
    verify = backup_sub.add_parser("verify", help="Verify a backup")
    verify.add_argument("--file", required=True)
    restore = backup_sub.add_parser("restore", help="Restore a backup with explicit overwrite confirmation")
    restore.add_argument("--file", required=True)
    restore.add_argument("--confirm-phrase", required=True)

    instruction = subparsers.add_parser("instruction", help="Manage DB-hosted instruction documents")
    instruction_sub = instruction.add_subparsers(dest="instruction_command", required=True)
    instruction_sub.add_parser("list", help="List instruction document metadata")
    show_doc = instruction_sub.add_parser("show", help="Show one instruction document")
    show_doc.add_argument("doc_key")
    set_doc = instruction_sub.add_parser("set", help="Create or update an instruction document")
    set_doc.add_argument("doc_key")
    set_source = set_doc.add_mutually_exclusive_group(required=True)
    set_source.add_argument("--file", help="Read content from a UTF-8 text/markdown file")
    set_source.add_argument("--content", help="Instruction content")
    set_doc.add_argument("--title")
    set_doc.add_argument("--format", choices=["markdown", "text"])
    set_doc.add_argument("--reason", default="Updated via CLI")
    history_doc = instruction_sub.add_parser("history", help="Show instruction document version history")
    history_doc.add_argument("doc_key")
    history_doc.add_argument("--include-content", action="store_true")

    doctor = subparsers.add_parser("doctor", help="Show service health")
    maintenance = subparsers.add_parser(
        "maintenance", help="Inspect or run periodic memory self-maintenance"
    )
    maintenance.add_argument(
        "action", choices=["status", "run", "consolidate", "evolve"], nargs="?", default="status"
    )
    maintenance.add_argument("--apply", action="store_true", help="Apply changes (default is dry-run)")
    maintenance.add_argument("--threshold", type=float, default=0.86)
    subparsers.add_parser("reindex", help="Rebuild the FTS5 keyword index")

    args = parser.parse_args()
    settings = Settings.from_env()
    service = MemoryService(settings)

    if args.command == "init":
        if service.keys.list_keys():
            _print({"status": "already_initialized", "keys": service.keys.list_keys()})
            return 0
        raw_key, record = service.keys.issue(args.label, ["read", "write_candidate", "admin"], "bootstrap")
        _print({"status": "initialized", "key": raw_key, "record": record, "database": str(settings.db_path)})
        return 0
    if args.command == "key":
        if args.key_command == "issue":
            raw_key, record = service.keys.issue(args.label, args.scopes, args.client_id)
            _print({"key": raw_key, "record": record})
        elif args.key_command == "revoke":
            _print(service.keys.revoke(args.key_id))
        elif args.key_command == "rotate":
            current = next(
                (item for item in service.keys.list_keys() if item.get("key_id") == args.key_id), None
            )
            if current is None:
                raise SystemExit("API key not found.")
            raw_key, record = service.keys.issue(
                current.get("label") or "rotated", list(current.get("scopes") or ["read"]),
                current.get("client_id") or "cli",
            )
            revoked = service.keys.revoke(args.key_id)
            _print({"key": raw_key, "record": record, "revoked": revoked})
        else:
            _print(service.keys.list_keys())
        return 0
    if args.command == "backup":
        if args.backup_command == "create":
            _print(service.export_backup())
        elif args.backup_command == "verify":
            _print(service.verify_backup(args.file))
        else:
            _print(service.restore_backup(args.file, confirm_phrase=args.confirm_phrase))
        return 0
    if args.command == "instruction":
        if args.instruction_command == "list":
            _print(service.store.list_instruction_docs(include_content=False))
        elif args.instruction_command == "show":
            _print(service.get_instruction(args.doc_key, "cli"))
        elif args.instruction_command == "set":
            content = Path(args.file).read_text(encoding="utf-8") if args.file else args.content
            _print(service.store.update_instruction_doc(
                args.doc_key, title=args.title, content=content, format=args.format,
                reason=args.reason, actor_id="cli", client_id="pmemory-cli",
            ))
        else:
            _print(service.store.instruction_history(args.doc_key, include_content=args.include_content))
        return 0
    if args.command == "doctor":
        _print(service.store.health())
        return 0
    if args.command == "maintenance":
        if args.action == "status":
            _print(service.maintenance_status())
        elif args.action == "consolidate":
            _print(service.consolidate(
                dry_run=not args.apply,
                threshold=args.threshold,
                actor_id="cli",
                client_id="pmemory-cli",
            ))
        elif args.action == "evolve":
            _print(service.evolve(
                dry_run=not args.apply,
                actor_id="cli",
                client_id="pmemory-cli",
            ))
        else:
            _print(service.run_maintenance(
                dry_run=not args.apply,
                threshold=args.threshold,
                actor_id="cli",
                client_id="pmemory-cli",
            ))
        return 0
    if args.command == "reindex":
        _print(service.store.rebuild_index())
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
