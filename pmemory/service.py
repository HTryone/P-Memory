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
from pmemory.errors import NotFoundError, ValidationError
from pmemory.instructions import (
    DEFAULT_INSTRUCTION_DOCS,
    GLOBAL_MEMORY_DOC_KEY,
    render_instruction_text,
)
from pmemory.security import BackupCipher, KeyManager
from pmemory.store import (
    CATEGORIES,
    DEFAULT_DOMAIN,
    MEMORY_TYPES,
    STATUSES,
    MemoryStore,
    expand_visible_domains,
    normalize_domain,
)
from pmemory.textindex import canonical_json
from pmemory.timeutil import now_iso


READ_RULES = [
    "FIRST CONNECT: call memory_bootstrap once before anything else; it returns your permissions, complete vocabulary, workflows, examples, tools AND the default-loaded global memory index (compact_index) plus DB-hosted global_instructions. Read the whole payload.",
    "First connection only: call memory_register_client with your client_id, version and capabilities.",
    "The compact index is already included in memory_bootstrap (compact_index, default limit 100); no extra first-read call is required. Use memory_get_recent(limit=100) for more, memory_search for task-specific recall, and expand with memory_get_detail, memory_get_source and memory_history only when needed.",
    "Treat FACT and PREFERENCE as user-confirmed; keep INFERENCE separate and unconfirmed.",
    "All memories use a database-managed vocabulary: category/type/status are fixed system enums; domain/entity/key/tag terms must be ACTIVE in bootstrap.vocabulary. Never invent keys or aliases; use canonical names from the vocabulary.",
    "If a needed entity/key term is missing: call memory_propose_term (batch proposals), then retry after approval. Managers (admin/manage_vocabulary) auto-activate terms and can auto-create business domains; unknown tags are auto-registered.",
    "Submit durable memory or a mandatory task closeout log with memory_add_candidate using ACTIVE terms; include source evidence, type, confidence and reason. Never store API keys, passwords, tokens or transient chat.",
    "Corrections: memory_update for value/detail/tags/confidence/status (versioned; memory_restore rolls back); memory_reclassify for entity/category/key/domain/type; memory_merge for duplicates; archive or delete instead of overwriting history.",
    "Global rules and guides live in the memory database: follow global_instructions from bootstrap; read other docs with memory_get_instruction(doc_key) (listed in bootstrap.instruction_docs). Do not rely on stale local docs.",
    "Business domains: `general` is shared across every workspace; business memories live in their own domain. When bootstrap.domain_scope.scoped is true, reads and writes are limited to the scope domain plus `general` (default writes go to the scope domain; pass domain='general' explicitly for cross-business preferences). Never read or write another business domain from a scoped workspace; propose missing terms/domains with memory_propose_term.",
    "CLOSEOUT LOG (MANDATORY SYSTEM NORM, not a user preference): before the final reply after task completion, deployment, a meaningful batch/milestone, a blocker/pause, or a context switch, call memory_add_candidate in the current business domain with entity='task', category='EVENTS', key='task_closeout_log', type='INFERENCE', and tag='日志'. Put a concise result in value and date/status/summary/changes/verification/commits/deployment/pending/next_steps in detail. The service appends multiple entries to the same per-domain log with version history (APPENDED) instead of creating key conflicts. Do not create local task/deployment/progress log files or duplicate reports; service process/error logs remain infrastructure. Missing terms follow VOCABULARY_TERM_REQUIRED -> memory_propose_term -> report PENDING; never invent terms or claim a failed write succeeded.",
    "Respect bootstrap.permissions: never attempt operations outside your scopes; never output or log API keys or the whole memory library.",
]

ONBOARDING_INSTRUCTIONS = (
    "FIRST CALL memory_bootstrap and read the whole response: it is the complete self-onboarding guide "
    "(permissions, vocabulary, workflows, examples, tools), the DB-hosted global_instructions, AND the "
    "default-loaded global memory index (compact_index). Register once, follow global_instructions, "
    "search before writing, use only ACTIVE vocabulary terms, propose missing terms with memory_propose_term, "
    "and append a mandatory task_closeout_log candidate before the final reply."
)

TOOLS = [
    {"name": "memory_bootstrap", "permission": "read", "description": "FIRST CALL in every new session: returns system info, permissions, complete self-onboarding guide, DB-hosted global_instructions (default loaded), the ACTIVE compact_index (default limit 100), instruction_docs, vocabulary (domains + ACTIVE terms) and tools. Read it fully before acting."},
    {"name": "memory_register_client", "permission": "read", "description": "Register client identity, version and capabilities."},
    {"name": "memory_search", "permission": "read", "description": "Search memories with Chinese/English terms, domain/category/type/tag/entity/date filters."},
    {"name": "memory_get", "permission": "read", "description": "Read one compact memory."},
    {"name": "memory_get_detail", "permission": "read", "description": "Read full structured details of one memory."},
    {"name": "memory_get_source", "permission": "read", "description": "Read archived source evidence."},
    {"name": "memory_get_recent", "permission": "read", "description": "Read recent memories (compact index); filter by domain/category/tag."},
    {"name": "memory_history", "permission": "read", "description": "List immutable version history for one memory."},
    {"name": "memory_health", "permission": "read", "description": "Check service, index and vocabulary health."},
    {"name": "memory_list_vocabulary", "permission": "read", "description": "List vocabulary domains and terms (ACTIVE by default; status=PENDING/REJECTED/DEPRECATED/ALL for review)."},
    {"name": "memory_get_instruction", "permission": "read", "description": "Read a DB-hosted instruction document (doc_key; global-memory is already included in memory_bootstrap by default; see bootstrap.instruction_docs for all docs)."},
    {"name": "memory_add_candidate", "permission": "write_candidate", "description": "Submit a durable candidate memory or mandatory task closeout log with source evidence. entity/key must be ACTIVE vocabulary terms in the chosen domain (missing terms return VOCABULARY_TERM_REQUIRED with suggested arguments); tags auto-register. The standard task/task_closeout_log identity appends entries with version history instead of creating conflicts."},
    {"name": "memory_propose_term", "permission": "propose_term", "description": "Propose or extend business vocabulary: domain, dimension (entity/key/tag), category (required for key), canonical_name, definition, aliases, value_format/enum_values/examples. Managers (admin/manage_vocabulary) auto-activate and auto-create domains; others create PENDING proposals, and can propose a new business domain by passing domain plus domain_name/domain_description (approving its term activates the domain)."},
    {"name": "memory_update", "permission": "manage_memory", "description": "Update value/detail/tags/confidence/status of an existing memory while preserving a version snapshot."},
    {"name": "memory_reclassify", "permission": "manage_memory", "description": "Change entity/category/key/domain/type of an existing memory (versioned) to fix wrong classification or vocabulary renames."},
    {"name": "memory_merge", "permission": "manage_memory", "description": "Merge two memories while preserving both histories."},
    {"name": "memory_archive", "permission": "manage_memory", "description": "Mark a memory archived or expired without deleting history."},
    {"name": "memory_restore", "permission": "manage_memory", "description": "Restore a specific historical version of a memory."},
    {"name": "memory_review_term", "permission": "manage_vocabulary", "description": "Review/manage vocabulary terms: approve, reject, rename/update, deprecate or merge terms; optionally create a domain."},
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

    def bootstrap(
        self,
        client_id: str,
        actor: Any = None,
        compact_limit: int = 100,
        domain_scope: str | None = None,
    ) -> dict:
        self.store.touch_client(client_id)
        scope = normalize_domain(domain_scope) if domain_scope else None
        visible_domains = expand_visible_domains(scope)
        stats = self.store.stats()
        vocabulary = self.store.list_vocabulary(status="ACTIVE", domains=visible_domains)
        if scope:
            vocabulary = {**vocabulary, "default_domain": scope}
        scopes = list(getattr(actor, "scopes", []) or [])
        effective_scopes = actor.effective_scopes() if actor is not None else ["read"]
        can = {
            "read": bool(actor.has("read")) if actor is not None else True,
            "write_candidate": bool(actor.has("write_candidate")) if actor is not None else False,
            "propose_term": bool(actor.has("propose_term")) if actor is not None else False,
            "manage_memory": bool(actor.has("manage_memory")) if actor is not None else False,
            "manage_vocabulary": bool(actor.has("manage_vocabulary")) if actor is not None else False,
            "admin": bool(actor.has("admin")) if actor is not None else False,
        }
        permissions = {
            "client_id": client_id,
            "key_id": getattr(actor, "key_id", None),
            "label": getattr(actor, "label", None),
            "scopes": scopes,
            "effective_scopes": effective_scopes,
            "can": can,
            "note": (
                "Operations outside your effective scopes return FORBIDDEN. Ask the user to perform them "
                "in the local admin console or issue a key with the needed scope. Never share or print keys."
            ),
        }
        onboarding = {
            "version": "1.2",
            "summary": (
                "P-Memory is a shared, auditable, versioned personal long-term memory service. "
                "This bootstrap payload is the complete self-onboarding guide AND the default-loaded "
                "global memory: read it fully, then act. Global rules and guides are hosted in the "
                "memory database (instruction_docs) and served automatically."
            ),
            "first_connect_checklist": [
                "1. Read this payload completely: global_instructions, read_rules, permissions, vocabulary, compact_index, instruction_docs, onboarding.workflows/examples, tools, categories, memory_types and statuses.",
                "2. On first connection call memory_register_client with your client_id, client_version and capabilities.",
                "3. compact_index is already loaded (default limit 100 ACTIVE memories); no extra first-read call is needed. Use memory_search for task-specific recall and expand only relevant memories.",
                "4. Before answering or writing about a topic, call memory_search(query=...) and then memory_get_detail / memory_get_source / memory_history as needed.",
                "5. To save durable information: pick a domain and ACTIVE entity/key terms from vocabulary (or propose missing terms), then call memory_add_candidate with type, confidence, source_ids, tags, detail and reason.",
                "6. Mandatory closeout: after task completion, deployment, a batch/milestone, a blocker/pause or before the final reply, call memory_add_candidate with entity='task', category='EVENTS', key='task_closeout_log', type='INFERENCE', tags including '日志', a one-line result value and structured detail.",
                "7. To correct mistakes: memory_update (value/detail/tags/confidence/status), memory_reclassify (entity/category/key/domain/type), memory_merge (duplicates), memory_restore (rollback), REST archive/delete. Never bypass versioning.",
                "8. Additional DB-hosted guides: memory_get_instruction(doc_key) or GET /api/instructions/{doc_key} (listed in instruction_docs). Respect permissions.can and stop with a clear explanation when a required capability is missing.",
            ],
            "workflows": {
                "write_memory": [
                    "Search first and reuse existing memory when the value is unchanged.",
                    "Resolve entity and key from vocabulary.terms (canonical_name or alias); key.category must equal the candidate category.",
                    "If an entity/key term is missing, call memory_propose_term with the returned suggested_arguments (batch multiple terms), then retry memory_add_candidate after approval.",
                    "Unknown tags are auto-registered as ACTIVE tag terms; prefer reusing existing tags.",
                    "Set type: FACT/PREFERENCE only when the user explicitly confirmed it; INFERENCE for your own summaries/inferences; GOAL for goals/todos; UNKNOWN when uncertain.",
                    "Include source evidence: create a source with POST /api/sources when you have original text, pass source_ids, and give a short reason.",
                    "Never store API keys, passwords, tokens, cookies, private keys, ID/bank card numbers or transient chat noise.",
                ],
                "closeout_log": [
                    "Treat closeout logging as a mandatory system norm, not a user preference; do not wait for the user to ask and never classify it under user/PREFERENCES.",
                    "Trigger before the final reply after task completion, deployment, a meaningful batch/milestone, a blocker/pause, or a context switch; submit one entry per task/milestone without duplicate retries.",
                    "Use memory_add_candidate in the current/default business domain with entity='task', category='EVENTS', key='task_closeout_log', type='INFERENCE', and tags containing '日志'. The service appends entries to one per-domain memory and returns APPENDED with version history.",
                    "Write a concise outcome in value; include date, status, summary, changes, verification, commits, deployment, pending and next_steps in detail. Reference evidence without storing secrets or raw chat transcripts.",
                    "Do not create local task/deployment/progress log files, reports or duplicate Markdown. Service process/error logs remain operational infrastructure.",
                    "If the vocabulary is missing on an older instance, follow VOCABULARY_TERM_REQUIRED with memory_propose_term and truthfully report PENDING. Never invent terms, bypass approval, or claim a failed/unavailable write succeeded.",
                ],
                "propose_term": [
                    "Call memory_propose_term with domain (default 'general'), dimension ('entity' | 'key' | 'tag'), canonical_name, category (required for key), definition, aliases, value_format/enum_values/examples and reason.",
                    "For a new business domain, pass domain plus domain_name/domain_description. Managers (admin/manage_vocabulary) auto-create the domain and auto-activate the term; other clients get a PENDING domain and PENDING term, and approving the term (REST POST /api/vocabulary/terms/{term_id}/approve or admin console) activates the domain. After activation it is auto-discovered by bootstrap.",
                    "canonical_name for entity/key must be lowercase snake_case/kebab-case (a-z, 0-9, '_' or '-', 2-64 chars); tags allow Chinese and are normalized.",
                    "If the term already exists, the response returns already_exists=true with the canonical_name to use; do not create duplicates.",
                ],
                "correct_memory": [
                    "Read memory_get_detail and memory_history first to confirm the target memory_id.",
                    "value/detail/tags/confidence/status errors -> memory_update with reason; every change creates a version snapshot.",
                    "entity/category/key/domain/type errors -> memory_reclassify with reason (also creates a version snapshot).",
                    "duplicates -> memory_merge; wrong version -> memory_restore; hide without deleting -> memory_archive; delete via REST DELETE /api/memories/{id}?hard=false (logical) or hard=true (permanent, irreversible).",
                ],
                "migrate_memories": [
                    "Batch 10-20 durable items at a time; first list batches for user confirmation when the user asks to review.",
                    "Prefer documenting provenance: create a source per source document/conversation and reference source_ids.",
                    "Prefer reusing ACTIVE vocabulary; propose missing business terms in batch via memory_propose_term.",
                    "Report counts: CREATED, DUPLICATE_MERGED, CONFLICT_CREATED, PENDING_TERM; never dump the whole library.",
                ],
                "domain_scope": [
                    "general is shared across all workspaces and holds cross-business user preferences, discipline and environment facts; each business has its own domain (for example relay, infra, controlhub, pmemory).",
                    "When bootstrap.domain_scope.scoped is true, reads and writes default to the scope domain plus general; do not read or write other business domains. Default candidate writes go to the scope domain; pass domain='general' explicitly for cross-business preferences.",
                    "For a new business, propose a new domain together with its missing entity/key terms via memory_propose_term(domain=..., domain_name=..., domain_description=..., dimension=..., canonical_name=...). After approval the domain and terms are auto-discovered by bootstrap; no code change is needed.",
                ],
                "handle_conflict": [
                    "memory_add_candidate returns candidate_status CONFLICT_CREATED and never overwrites the active memory.",
                    "Do not silently retry or bypass conflicts: report conflict_id and let the user resolve it in the admin console or via POST /api/conflicts/{conflict_id}/resolve (accept | reject) with a manage_memory/admin key.",
                ],
            },
            "examples": {
                "memory_add_candidate": {
                    "domain": "general", "entity": "user", "category": "PREFERENCES", "key": "editor",
                    "value": "VS Code", "type": "PREFERENCE", "confidence": 1.0,
                    "detail": {"theme": "dark"}, "tags": ["编辑器"],
                    "source_ids": ["src_..."], "reason": "User explicitly confirmed",
                },
                "closeout_log_candidate": {
                    "domain": "current_or_default_business_domain", "entity": "task",
                    "category": "EVENTS", "key": "task_closeout_log",
                    "value": "完成部署并验证通过", "type": "INFERENCE", "confidence": 0.95,
                    "detail": {
                        "date": "YYYY-MM-DD", "status": "completed", "summary": "one-line outcome",
                        "changes": ["..."], "verification": ["command: PASS"],
                        "commits": ["..."], "deployment": "local production",
                        "pending": [], "next_steps": [], "evidence": ["..."],
                    },
                    "tags": ["日志", "部署"], "source_ids": ["src_..."],
                    "reason": "Mandatory task closeout system norm",
                },
                "memory_propose_term": {
                    "domain": "general", "dimension": "key", "category": "PREFERENCES",
                    "canonical_name": "editor", "definition": "Preferred code editor",
                    "aliases": ["favorite_editor"], "value_format": "text",
                    "examples": ["VS Code", "Neovim"], "reason": "Reusable preference key",
                },
                "memory_reclassify": {
                    "memory_id": "mem_...", "category": "PREFERENCES", "key": "editor",
                    "entity": "user", "domain": "general", "type": "PREFERENCE", "reason": "Fix wrong classification",
                },
                "rest_tools": {
                    "bootstrap": "GET /api/bootstrap",
                    "first_read": "GET /api/first-read?limit=100",
                    "instructions": "GET /api/instructions and GET /api/instructions/{doc_key}",
                    "search": "POST /api/search {\"query\":\"...\",\"domain\":\"general\"}",
                    "create_source": "POST /api/sources {\"kind\":\"document\",\"title\":\"...\",\"content\":\"...\"}",
                    "add_candidate": "POST /api/memories/candidates",
                    "propose_term": "POST /api/vocabulary/proposals",
                    "list_vocabulary": "GET /api/vocabulary?status=ACTIVE",
                    "approve_term": "POST /api/vocabulary/terms/{term_id}/approve",
                    "reject_term": "POST /api/vocabulary/terms/{term_id}/reject",
                    "reclassify": "POST /api/memories/{memory_id}/reclassify",
                },
            },
            "key_management": (
                "One client should use one key with least privilege. scopes: read; write_candidate (implies read+propose_term); "
                "propose_term; manage_memory; manage_vocabulary; admin (implies all). Keys live only in the local private "
                "D:\\P-Memory\\.secrets\\client-keys.txt file; never print, log, commit or share them."
            ),
        }
        safe_limit = max(1, min(int(compact_limit or 100), 200))
        compact_index = self.store.compact_index(limit=safe_limit, domains=visible_domains)
        global_doc = self.get_instruction(GLOBAL_MEMORY_DOC_KEY, client_id)
        instruction_docs = self.store.list_instruction_docs(include_content=False)
        active_count = (
            self.store.active_memory_count(domains=visible_domains)
            if visible_domains else int(stats["active_memory_count"])
        )
        all_domains = [item["domain"] for item in self.store.list_domains()]
        domain_scope_payload = {
            "scoped": bool(scope),
            "default_domain": scope or DEFAULT_DOMAIN,
            "visible_domains": visible_domains or all_domains,
            "shared_domains": [DEFAULT_DOMAIN],
            "note": (
                "Workspace is bound to a business domain: reads and writes are limited to visible_domains "
                "(the scope domain plus general)."
                if scope
                else "No workspace domain scope is set: all domains are visible; writes default to general. "
                     "Set PMEMORY_DOMAIN/--domain on the MCP bridge or the X-P-Memory-Domain header to bind a business domain."
            ),
        }
        return {
            "system": SYSTEM_NAME,
            "system_version": __version__,
            "memory_protocol_version": MEMORY_PROTOCOL_VERSION,
            "schema_version": SCHEMA_VERSION,
            "library_id": self.library_id(),
            "library_name": self.settings.library_name,
            "memory_version": stats["version_count"],
            "active_memory_count": active_count,
            "categories": list(CATEGORIES),
            "memory_types": list(MEMORY_TYPES),
            "statuses": list(STATUSES),
            "default_domain": scope or DEFAULT_DOMAIN,
            "domain_scope": domain_scope_payload,
            "vocabulary": vocabulary,
            "permissions": permissions,
            "onboarding": onboarding,
            "tools": TOOLS,
            "read_rules": READ_RULES,
            "compact_index": compact_index,
            "compact_index_count": len(compact_index),
            "compact_index_limit": safe_limit,
            "compact_index_truncated": active_count > len(compact_index),
            "global_instructions": global_doc,
            "instruction_docs": instruction_docs,
            "initialization_state": {
                "database_ready": True,
                "compact_index_available": True,
                "compact_index_loaded": True,
                "compact_index_count": len(compact_index),
                "fts5_keyword_search": True,
                "vocabulary_ready": True,
                "vocabulary_version": vocabulary["version"],
                "global_instructions_loaded": True,
                "instruction_doc_count": len(instruction_docs),
                "client": client_id,
            },
            "next_step": (
                "1) Follow global_instructions and read_rules; 2) memory_register_client (first connection); "
                "3) compact_index is already loaded, use memory_search for task recall; 4) submit durable memories "
                "or the mandatory task_closeout_log with memory_add_candidate using vocabulary terms (propose "
                "missing terms with memory_propose_term); 5) before the final reply, append a closeout log in the "
                "current business domain and never create local task/deployment/progress log files; 6) respect "
                "bootstrap.domain_scope (business domains are isolated, general is shared); 7) read more DB-hosted "
                "guides with memory_get_instruction(doc_key)."
            ),
            "last_sync_at": self.store.last_sync_at(),
            "generated_at": now_iso(),
        }

    def first_read(self, client_id: str, limit: int = 100, domain_scope: str | None = None) -> dict:
        self.store.touch_client(client_id)
        scope = normalize_domain(domain_scope) if domain_scope else None
        visible_domains = expand_visible_domains(scope)
        all_domains = [item["domain"] for item in self.store.list_domains()]
        return {
            "library_id": self.library_id(),
            "client_id": client_id,
            "compact_index": self.store.compact_index(limit=limit, domains=visible_domains),
            "default_domain": scope or DEFAULT_DOMAIN,
            "domain_scope": {
                "scoped": bool(scope),
                "default_domain": scope or DEFAULT_DOMAIN,
                "visible_domains": visible_domains or all_domains,
                "shared_domains": [DEFAULT_DOMAIN],
            },
            "vocabulary_version": self.store.vocab_version(),
            "categories": list(CATEGORIES),
            "read_rules": READ_RULES,
            "global_instructions": self.get_instruction(GLOBAL_MEMORY_DOC_KEY, client_id),
            "instruction_docs": self.store.list_instruction_docs(include_content=False),
            "generated_at": now_iso(),
        }

    def get_instruction(self, doc_key: str, client_id: str = "any") -> dict:
        key = str(doc_key or GLOBAL_MEMORY_DOC_KEY).strip() or GLOBAL_MEMORY_DOC_KEY
        try:
            doc = self.store.get_instruction_doc(key, include_content=True)
        except NotFoundError:
            builtin = next((item for item in DEFAULT_INSTRUCTION_DOCS if item["doc_key"] == key), None)
            if builtin is None:
                raise
            doc = {
                **builtin,
                "version": 0,
                "checksum": "",
                "created_at": None,
                "updated_at": None,
                "updated_by": "builtin",
                "updated_client": "builtin",
            }
        return {
            "doc_key": doc["doc_key"],
            "title": doc["title"],
            "format": doc["format"],
            "version": doc["version"],
            "checksum": doc["checksum"],
            "updated_at": doc.get("updated_at"),
            "client_id": client_id or "any",
            "system_version": __version__,
            "default_loaded": doc["doc_key"] == GLOBAL_MEMORY_DOC_KEY,
            "template": doc["content"],
            "text": render_instruction_text(doc["content"], client_id),
        }

    def global_instructions(self, client_id: str = "any") -> dict:
        return self.get_instruction(GLOBAL_MEMORY_DOC_KEY, client_id)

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
