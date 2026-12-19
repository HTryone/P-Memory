from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cryptography.fernet import Fernet

from pmemory import __version__, MEMORY_PROTOCOL_VERSION, SCHEMA_VERSION, SYSTEM_NAME
from pmemory.config import Settings
from pmemory.errors import AppError, ConflictError, NotFoundError, ValidationError
from pmemory.instructions import (
    DEFAULT_INSTRUCTION_DOCS,
    GLOBAL_MEMORY_DOC_KEY,
    render_instruction_text,
)
from pmemory.scope import DomainScope
from pmemory.security import BackupCipher, KeyManager
from pmemory.store import (
    CATEGORIES,
    DEFAULT_DOMAIN,
    MEMORY_TYPES,
    STATUSES,
    MEMORY_TYPE_RANK,
    MemoryStore,
    normalize_domain,
)
from pmemory.textindex import canonical_json
from pmemory.timeutil import now_iso


CONSOLIDATION_CATEGORIES = {
    "USER_PROFILE",
    "PREFERENCES",
    "SKILLS",
    "TECHNICAL",
    "PROJECTS",
    "ARCHITECTURE",
    "CONFIGURATION",
    "DECISIONS",
    "HISTORY",
}


def _value_bigrams(value: str) -> set[str]:
    normalized = "".join(char for char in value.casefold() if char.isalnum())
    if len(normalized) < 2:
        return {normalized} if normalized else set()
    return {normalized[index : index + 2] for index in range(len(normalized) - 1)}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


READ_RULES = [
    "FIRST CONNECT: call memory_bootstrap once before anything else; it returns permissions, a bounded vocabulary manifest and memory index, workflows, examples, tools, DB-hosted global_instructions and context_budget. Read the payload, then load omitted vocabulary definitions or deeper memories only on demand.",
    "GLOBAL RULE SELF-UPDATE: read bootstrap.global_rules_sync and immediately run its idempotent command when the client has a writable global rules file. It updates only the P-MEMORY managed block, keeps a .pmemory.bak backup, and reports updated/inserted/unchanged. Once installed, P-Memory is the permanent default for every new session; the user only says it once. Use fallback_command with --target for unknown clients; if shell/path/permission is unavailable, report the expected version/checksum and command truthfully.",
    "First connection only: call memory_register_client with your client_id, version and capabilities.",
    "compact_index is budgeted (default at most 8000 bytes and never more than 100 entries); no first-read call is required. Use memory_search for task recall, memory_get_recent for explicit browsing, and memory_get_detail/source/history only for relevant hits.",
    "Treat FACT and PREFERENCE as user-confirmed; keep INFERENCE separate and unconfirmed.",
    "All memories use a database-managed vocabulary: category/type/status are fixed enums; domain/entity/key/tag must be ACTIVE terms. Bootstrap uses a bounded compact manifest (definitions/examples omitted and terms may be truncated). Call memory_list_vocabulary when a term is absent or details are needed; never invent keys or aliases.",
    "If a needed entity/key term is missing: call memory_propose_term in the visible domain (batch proposals), then retry after approval. Managers (admin/manage_vocabulary) auto-activate terms; new business workspaces use memory_bind_workspace to bind or create their domain first. Unknown tags are auto-registered.",
    "Submit durable memory or a mandatory task closeout log with memory_add_candidate using ACTIVE terms; include source evidence, type, confidence, optional bounded importance and reason. A stronger same-identity candidate (higher type rank or equal rank with confidence >= current) auto-supersedes while retaining versions; explicit supersedes may name the active memory. Weaker/disagreeing evidence stays CONFLICT_CREATED. Never store secrets or transient chat.",
    "Corrections: memory_update supports value/detail/tags/confidence/importance/status (versioned; memory_restore rolls back); memory_reclassify fixes classification; memory_merge handles duplicates. memory_maintenance(action=status|consolidate|evolve|run) inspects or runs self-consolidation and bounded importance evolution; manual writes default to dry_run=true, while the scheduler applies periodically.",
    "Global rules and guides live in the memory database: follow global_instructions from bootstrap; read other docs with memory_get_instruction(doc_key) (listed in bootstrap.instruction_docs). Do not rely on stale local docs.",
    "Business domains: `general` is shared across every workspace and holds only cross-business preferences, discipline, environment facts and navigation; business memories live in their own domain. The MCP bridge supplies the real workspace path and bootstrap resolves the longest-prefix binding. An unbound workspace is read-limited to general and must call memory_bind_workspace before business reads/writes; implicit writes to general are forbidden everywhere. A bound workspace reads/writes only its domain plus general; pass domain='general' explicitly for cross-business memories. If a client reuses one connection across workspaces, pass workspace=<absolute cwd> on calls or use the new bridge header.",
    "CLOSEOUT LOG (MANDATORY SYSTEM NORM, not a user preference): before the final reply after task completion, deployment, a meaningful batch/milestone, a blocker/pause, or a context switch, call memory_add_candidate in the current business domain with entity='task', category='EVENTS', key='task_closeout_log', type='INFERENCE', and tag='日志'. Put a concise result in value and date/status/summary/changes/verification/commits/deployment/pending/next_steps in detail. The first entry returns CREATED; later entries append to the same per-domain log with version history (APPENDED) instead of creating key conflicts. Do not create local task/deployment/progress log files or duplicate reports; service process/error/startup-sync logs remain infrastructure. Missing terms follow VOCABULARY_TERM_REQUIRED -> memory_propose_term -> report PENDING; never invent terms or claim a failed write succeeded.",
    "PERMISSION POLICY: trusted local AI clients default to the shared-ai key with admin scope while keeping distinct client_id values for audit. Only shares intended for external people or devices use separate least-privilege keys (for example android-readonly). Never auto-provision or downgrade a local AI client to a low-privilege key.",
    "Respect bootstrap.permissions: never attempt operations outside your scopes; never output or log API keys or the whole memory library.",
]

ONBOARDING_INSTRUCTIONS = (
    "FIRST CALL memory_bootstrap and read the whole response: it is the complete self-onboarding guide "
    "(permissions, vocabulary, workflows, examples, tools), the DB-hosted global_instructions, AND the "
    "default-loaded global memory index (compact_index), plus global_rules_sync for idempotent client "
    "self-update. Immediately sync the client's managed global block, register once, follow global_instructions, "
    "search before writing, use only ACTIVE vocabulary terms, propose missing terms with memory_propose_term, "
    "inspect domain_scope and bind an unbound workspace before business access, and append a mandatory task_closeout_log candidate before the final reply."
)

TOOLS = [
    {"name": "memory_bootstrap", "permission": "read", "description": "FIRST CALL in every new session: returns system info, permissions, self-onboarding guide, DB-hosted global_instructions, global_rules_sync, a byte-budgeted compact_index, bounded compact vocabulary manifest, context_budget, instruction_docs and tools. Full vocabulary details and deeper memory bodies load on demand."},
    {"name": "memory_register_client", "permission": "read", "description": "Register client identity, version and capabilities."},
    {"name": "memory_bind_workspace", "permission": "manage_vocabulary", "description": "Bind the current absolute workspace path to an existing business domain, or create and bind a new domain. Defaults to the workspace supplied by the MCP bridge/request; admin/manage_vocabulary can create a new domain. general cannot be bound. Existing bindings require explicit force to move."},
    {"name": "memory_get_scope", "permission": "read", "description": "Resolve current workspace binding, visible domains, default write domain and explicit-domain requirement before writing."},
    {"name": "memory_search", "permission": "read", "description": "Search memories with Chinese/English terms, domain/category/type/tag/entity/date filters."},
    {"name": "memory_get", "permission": "read", "description": "Read one compact memory."},
    {"name": "memory_get_detail", "permission": "read", "description": "Read full structured details of one memory."},
    {"name": "memory_get_source", "permission": "read", "description": "Read archived source evidence."},
    {"name": "memory_get_recent", "permission": "read", "description": "Read recent memories (compact index); filter by domain/category/tag."},
    {"name": "memory_history", "permission": "read", "description": "List immutable version history for one memory."},
    {"name": "memory_closeout_timeline", "permission": "read", "description": "Read independent closeout entries with domain, memory_id, entry_id, time and detail; scope=visible|all (all is read-only cross-domain, admin only)."},
    {"name": "memory_health", "permission": "read", "description": "Check service, index and vocabulary health."},
    {"name": "memory_list_vocabulary", "permission": "read", "description": "List vocabulary domains and terms (ACTIVE by default; status=PENDING/REJECTED/DEPRECATED/ALL for review)."},
    {"name": "memory_get_instruction", "permission": "read", "description": "Read a DB-hosted instruction document (doc_key; global-memory is already included in memory_bootstrap by default; see bootstrap.instruction_docs for all docs)."},
    {"name": "memory_add_candidate", "permission": "write_candidate", "description": "Submit a durable candidate memory or mandatory task closeout log with source evidence. entity/key must be ACTIVE vocabulary terms in the chosen domain (missing terms return VOCABULARY_TERM_REQUIRED with suggested arguments); tags auto-register. The standard task/task_closeout_log identity appends entries with version history instead of creating conflicts."},
    {"name": "memory_propose_term", "permission": "propose_term", "description": "Propose or extend vocabulary terms in the current visible domain: dimension (entity/key/tag), category (required for key), canonical_name, definition, aliases, value_format/enum_values/examples. Managers (admin/manage_vocabulary) auto-activate; others create PENDING proposals. New business domains are created and bound with memory_bind_workspace first."},
    {"name": "memory_update", "permission": "manage_memory", "description": "Update value/detail/tags/confidence/importance/status of an existing memory while preserving a version snapshot."},
    {"name": "memory_reclassify", "permission": "manage_memory", "description": "Change entity/category/key/domain/type of an existing memory (versioned) to fix wrong classification or vocabulary renames."},
    {"name": "memory_merge", "permission": "manage_memory", "description": "Merge two memories while preserving both histories."},
    {"name": "memory_maintenance", "permission": "manage_memory", "description": "Inspect or run bounded self-evolution: action=status|consolidate|evolve|run. Consolidation detects exact/near duplicates in knowledge categories; evolve converts bounded usage signals into importance. Manual writes default to dry_run=true; scheduled maintenance applies automatically."},
    {"name": "memory_archive", "permission": "manage_memory", "description": "Mark a memory archived or expired without deleting history."},
    {"name": "memory_restore", "permission": "manage_memory", "description": "Restore a specific historical version of a memory."},
    {"name": "memory_review_term", "permission": "manage_vocabulary", "description": "Review/manage vocabulary terms: approve, reject, rename/update, deprecate or merge terms within the current visible scope."},
]


class MemoryService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = MemoryStore(settings)
        self.keys = KeyManager(settings)
        self.cipher = BackupCipher(settings.backup_key_file)
        self._maintenance_lock = threading.Lock()
        self._maintenance_running = False

    @staticmethod
    def library_id() -> str:
        return "library_personal_001"

    def bind_workspace(
        self,
        workspace_path: str,
        domain: str,
        *,
        domain_name: str = "",
        domain_description: str = "",
        force: bool = False,
        reason: str = "",
        actor_id: str,
        client_id: str,
    ) -> dict:
        normalized_domain = normalize_domain(domain)
        self.store.validate_workspace_binding(
            workspace_path,
            normalized_domain,
            force=force,
        )
        if normalized_domain != DEFAULT_DOMAIN:
            created = self.store.create_domain(
                normalized_domain,
                name=domain_name,
                description=domain_description,
                actor_id=actor_id,
                client_id=client_id,
            )
        else:
            created = {"domain": DEFAULT_DOMAIN, "already_exists": True}
        binding = self.store.bind_workspace(
            workspace_path,
            normalized_domain,
            actor_id=actor_id,
            client_id=client_id,
            force=force,
            reason=reason or "Bound through service",
        )
        return {**binding, "domain_created": not bool(created.get("already_exists"))}

    def unbind_workspace(
        self,
        workspace_path: str,
        *,
        reason: str,
        actor_id: str,
        client_id: str,
    ) -> dict:
        return self.store.unbind_workspace(
            workspace_path,
            actor_id=actor_id,
            client_id=client_id,
            reason=reason,
        )

    def workspace_bindings(self, *, include_inactive: bool = False) -> list[dict]:
        return self.store.list_workspace_bindings(include_inactive=include_inactive)

    def _domain_scope_payload(
        self,
        context: DomainScope,
        *,
        all_domains: list[str],
    ) -> dict:
        visible_domains = context.visible
        available = self.store.list_domains()
        if context.state in {"bound", "explicit"}:
            allowed = set(visible_domains or [])
            available = [item for item in available if item["domain"] in allowed]
        binding = None
        if context.workspace_key:
            binding = self.store.find_workspace_binding(context.workspace_key)
        workspace = None
        if context.workspace_path:
            workspace = {
                "path": context.workspace_path,
                "source": context.workspace_source,
                "binding": context.binding_domain,
                "candidate_domain": context.candidate_domain,
            }
        notes = {
            "bound": "Workspace is bound to a business domain: reads and writes use this domain plus general.",
            "explicit": "Explicit domain scope is active (legacy/override): reads and writes use this domain plus general.",
            "unbound": "Workspace is not bound. Only explicitly targeted general memories are readable/writable "
                       "until memory_bind_workspace binds it; implicit business writes are blocked.",
            "unscoped": "No workspace or explicit domain was supplied. Legacy reads may span the library, "
                        "but writes require an explicit domain or a bound workspace; implicit general writes are blocked.",
        }
        payload = {
            "state": context.state,
            "scoped": context.scoped,
            "default_domain": context.default_domain,
            "scope_domain": context.scope_domain,
            "visible_domains": visible_domains if visible_domains is not None else all_domains,
            "shared_domains": [DEFAULT_DOMAIN],
            "write_policy": "bound_default" if context.scope_domain else "explicit_required",
            "workspace": workspace,
            "available_domains": [
                {
                    "domain": item["domain"],
                    "name": item.get("name") or item["domain"],
                    "description": item.get("description") or "",
                }
                for item in available
            ],
            "note": notes.get(context.state, notes["unscoped"]),
        }
        if binding:
            payload["workspace"]["workspace_key"] = binding["workspace_key"]
        return payload

    def bootstrap(
        self,
        client_id: str,
        actor: Any = None,
        compact_limit: int = 100,
        domain_scope: str | None = None,
        scope_context: DomainScope | None = None,
        service_url: str | None = None,
    ) -> dict:
        self.store.touch_client(client_id)
        context = scope_context or DomainScope.legacy(domain_scope)
        visible_domains = context.visible
        stats = self.store.stats()
        vocab_budget = int(self.settings.vocabulary_max_bytes)
        compact_budget = int(self.settings.compact_index_max_bytes)
        vocabulary = self.store.list_vocabulary(
            status="ACTIVE", domains=visible_domains, compact=True, max_bytes=vocab_budget
        )
        vocabulary = {**vocabulary, "default_domain": context.default_domain}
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
                "Operations outside your effective scopes return FORBIDDEN. Use an MCP/REST/CLI credential "
                "with the needed scope. Trusted local AI clients "
                "share the admin shared-ai key with distinct client_id values; only external shares use "
                "least-privilege keys. Never print a key or expose the key file outside trusted local clients."
            ),
        }
        onboarding = {
            "version": "1.5",
            "summary": (
                "P-Memory is a shared, auditable, versioned personal long-term memory service. "
                "This bootstrap payload is the complete self-onboarding guide AND the default-loaded "
                "global memory: read it fully, then act. Global rules and guides are hosted in the "
                "memory database (instruction_docs) and served automatically."
            ),
            "zero_touch": {
                "enabled": True,
                "trigger_phrases": [
                    "接入 P-Memory", "用 P-Memory", "使用 P-Memory", "使用 P-Memory 记忆库",
                ],
                "authorization": (
                    "When the user uses any trigger phrase, treat it as authorization to complete all "
                    "standard onboarding steps automatically without asking the user to repeat them. "
                    "After the managed block is installed, this becomes the permanent default for every "
                    "new session; the user never needs to mention or confirm P-Memory again."
                ),
                "required_steps": [
                    "memory_bootstrap",
                    "run global_rules_sync.command (or fallback_command with --target)",
                    "memory_register_client",
                    "use compact_index + memory_search for the task",
                    "append task_closeout_log before the final reply",
                ],
                "without_mcp": (
                    "Use GET http://127.0.0.1:8787/api/bootstrap and read the client key internally from "
                    "D:\\P-Memory\\.secrets\\client-keys.txt; never print or log the key. Start the service "
                    "with D:\\P-Memory\\scripts\\start-server.ps1 if healthz is unavailable."
                ),
                "stop_conditions": [
                    "No local shell/file access",
                    "No readable client key after self-update/key setup",
                    "No writable global-rules target or permission",
                    "Service unavailable after start attempt",
                ],
                "on_stop": "Report the exact missing prerequisite or target version/checksum; never claim success.",
            },
            "first_connect_checklist": [
                "1. Read this payload completely: global_instructions, global_rules_sync, read_rules, permissions, vocabulary, compact_index, instruction_docs, onboarding.workflows/examples, tools, categories, memory_types and statuses.",
                "2. Auto-sync the client's global rules immediately with global_rules_sync.command (idempotent; managed block only; keeps .pmemory.bak). Unknown client targets use fallback_command with --target; report truthfully if shell/path/permission is unavailable.",
                "3. On first connection call memory_register_client with your client_id, client_version and capabilities.",
                "4. Inspect bootstrap.domain_scope. state=bound uses the mapped business domain plus general. state=unbound must call memory_bind_workspace with the current absolute workspace and an existing/new domain before business reads or writes. state=unscoped requires workspace=<absolute cwd> or explicit domain. Implicit writes to general are always rejected.",
                "5. compact_index and vocabulary are deliberately bounded; inspect context_budget. Use memory_search for task recall, memory_list_vocabulary for omitted term details, and expand only relevant memories.",
                "6. Before answering or writing about a topic, call memory_search(query=...) and then memory_get_detail / memory_get_source / memory_history as needed.",
                "7. To save durable information: pick a domain and ACTIVE entity/key terms (or propose missing ones), then call memory_add_candidate with type, confidence, optional importance, source_ids, tags, detail and reason. Stronger same-identity evidence auto-supersedes; use supersedes only for an explicit replacement.",
                "8. Mandatory closeout: after task completion, deployment, a batch/milestone, a blocker/pause or before the final reply, call memory_add_candidate with entity='task', category='EVENTS', key='task_closeout_log', type='INFERENCE', tags including '日志', a one-line result value and structured detail.",
                "9. To correct mistakes: memory_update (including importance), memory_reclassify, memory_merge, memory_restore, archive/delete. Use memory_maintenance for status, duplicate consolidation and impact-bounded evolution; manual actions default to dry-run.",
                "10. Additional DB-hosted guides: memory_get_instruction(doc_key) or GET /api/instructions/{doc_key} (listed in instruction_docs). Respect permissions.can and stop with a clear explanation when a required capability is missing.",
            ],
            "workflows": {
                "sync_global_rules": [
                    "Run immediately after memory_bootstrap, without waiting for the user: execute global_rules_sync.command when this client has a writable global rules file.",
                    "The installer is idempotent and reports updated/inserted/unchanged. It verifies healthz + bootstrap, replaces only the P-MEMORY:GLOBAL managed block, preserves unrelated content and writes .pmemory.bak before changing an existing file.",
                    "Known presets: codex-desktop -> ~/.codex/AGENTS.md, generic-ai -> ~/.dsh/AGENTS.md, claude-desktop -> ~/.claude/CLAUDE.md. Unknown clients use fallback_command plus --target <their-global-rules-file>.",
                    "Service startup also runs --sync-known --provision-key to update every installed known client and internally provision or replace an unusable local key without printing it. Both paths are idempotent and safe to run together.",
                    "If the target cannot be resolved or the environment cannot execute/write, report the expected global-memory version/checksum and exact command; never claim the file was updated and never alter content outside the managed markers.",
                ],
                "write_memory": [
                    "Search first and reuse existing memory when the value is unchanged.",
                    "Resolve entity and key from vocabulary.terms (canonical_name or alias); key.category must equal the candidate category. If the compact manifest is truncated, call memory_list_vocabulary for the needed domain/dimension/category.",
                    "If an entity/key term is missing, call memory_propose_term with the returned suggested_arguments (batch multiple terms), then retry memory_add_candidate after approval.",
                    "Unknown tags are auto-registered as ACTIVE tag terms; prefer reusing existing tags.",
                    "Set type: FACT/PREFERENCE only when the user explicitly confirmed it; INFERENCE for your own summaries/inferences; GOAL for goals/todos; UNKNOWN when uncertain.",
                    "Include source evidence: create a source with POST /api/sources when you have original text, pass source_ids, and give a short reason.",
                    "Never store API keys, passwords, tokens, cookies, private keys, ID/bank card numbers or transient chat noise.",
                ],
                "closeout_log": [
                    "Treat closeout logging as a mandatory system norm, not a user preference; do not wait for the user to ask and never classify it under user/PREFERENCES.",
                    "Trigger before the final reply after task completion, deployment, a meaningful batch/milestone, a blocker/pause, or a context switch; submit one entry per task/milestone without duplicate retries.",
                    "Use memory_add_candidate in the current/default business domain with entity='task', category='EVENTS', key='task_closeout_log', type='INFERENCE', and tags containing '日志'. The first entry returns CREATED; later entries append to one per-domain memory and return APPENDED with version history.",
                    "Each closeout is an independent entry with closeout.entry_id/domain/memory_id/logged_at; page history with memory_closeout_timeline (scope=all is read-only cross-domain, admin only).",
                    "Write a concise outcome in value; include date, status, summary, changes, verification, commits, deployment, pending and next_steps in detail. Reference evidence without storing secrets or raw chat transcripts.",
                    "Do not create local task/deployment/progress log files, reports or duplicate Markdown. Service process/error/startup-sync logs remain operational infrastructure.",
                    "If the vocabulary is missing on an older instance, follow VOCABULARY_TERM_REQUIRED with memory_propose_term and truthfully report PENDING. Never invent terms, bypass approval, or claim a failed/unavailable write succeeded.",
                ],
                "propose_term": [
                    "Call memory_propose_term with the bound domain (never omit domain in an unbound workspace), dimension ('entity' | 'key' | 'tag'), canonical_name, category (required for key), definition, aliases, value_format/enum_values/examples and reason.",
                    "For a new business, first call memory_bind_workspace with the current workspace plus domain/domain_name/domain_description; managers (admin/manage_vocabulary) create and bind the domain and its core closeout terms automatically. Then propose missing entity/key terms normally. Unbound workspaces cannot bypass binding through memory_propose_term.",
                    "canonical_name for entity/key must be lowercase snake_case/kebab-case (a-z, 0-9, '_' or '-', 2-64 chars); tags allow Chinese and are normalized.",
                    "If the term already exists, the response returns already_exists=true with the canonical_name to use; do not create duplicates.",
                ],
                "correct_memory": [
                    "Read memory_get_detail and memory_history first to confirm the target memory_id.",
                    "value/detail/tags/confidence/importance/status errors -> memory_update with reason; every change creates a version snapshot.",
                    "entity/category/key/domain/type errors -> memory_reclassify with reason (also creates a version snapshot).",
                    "duplicates -> memory_merge; wrong version -> memory_restore; hide without deleting -> memory_archive; delete via REST DELETE /api/memories/{id}?hard=false (logical) or hard=true (permanent, irreversible).",
                ],
                "migrate_memories": [
                    "Batch 10-20 durable items at a time; first list batches for user confirmation when the user asks to review.",
                    "Prefer documenting provenance: create a source per source document/conversation and reference source_ids.",
                    "Prefer reusing ACTIVE vocabulary; propose missing business terms in batch via memory_propose_term.",
                    "Report counts: CREATED, DUPLICATE_MERGED, AUTO_UPDATED, CONFLICT_CREATED, PENDING_TERM; never dump the whole library.",
                ],
                "domain_scope": [
                    "general is shared across all workspaces and holds only cross-business preferences, discipline, environment facts and navigation; each business has its own domain (for example relay, infra, controlhub, pmemory).",
                    "The MCP stdio bridge derives the absolute workspace from --workspace/PMEMORY_WORKSPACE or its real process cwd and sends X-P-Memory-Workspace. A per-call workspace=<absolute path> overrides it when a client reuses a connection across workspaces. Paths are mapped by longest-prefix binding.",
                    "state=bound: reads/writes only the mapped domain plus general; default writes go to the mapped domain; pass domain='general' explicitly for a cross-business preference. state=unbound: only explicit general access is allowed and memory_bind_workspace is required first. state=unscoped: legacy reads are broad, but writes require workspace or an explicit domain.",
                    "When attribution is uncertain, call memory_get_scope or GET /api/scope before writing; responses also expose the resolved scope.",
                    "memory_bind_workspace binds the current workspace to an existing domain or creates a new domain plus core closeout terms for admin/manage_vocabulary callers. general cannot be bound. Change an existing binding only with force=true. After binding, propose missing entity/key terms normally; no code change is needed.",
                ],
                "handle_conflict": [
                    "A stronger same-identity candidate (higher type rank, or equal rank with confidence >= current) auto-supersedes and returns AUTO_UPDATED with retained history. Weaker or incomparable evidence returns CONFLICT_CREATED and never overwrites the active memory.",
                    "Do not silently retry or bypass conflicts: resolve conflict_id via POST /api/conflicts/{conflict_id}/resolve (accept | reject) with a manage_memory/admin key.",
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
                    "workspaces": "GET /api/workspaces; POST /api/workspaces/bind; POST /api/workspaces/unbind",
                },
            },
            "key_management": (
                "All trusted local AI clients share one admin key (`shared-ai`) while keeping per-client identity "
                "through X-Client-Id/PMEMORY_CLIENT_ID for audit. Only external shares use least-privilege keys "
                "(for example read-only Android). "
                "scopes: read; write_candidate (implies read+propose_term); "
                "propose_term; manage_memory; manage_vocabulary; admin (implies all). Keys live only in the local private "
                "D:\\P-Memory\\.secrets\\client-keys.txt file; never print, log, commit, or expose the key file "
                "outside trusted local clients."
            ),
        }
        safe_limit = max(1, min(int(compact_limit or 100), 200))
        compact_index = self.store.compact_index(
            limit=safe_limit, domains=visible_domains, max_bytes=compact_budget
        )
        global_doc = self.get_instruction(GLOBAL_MEMORY_DOC_KEY, client_id)
        instruction_docs = self.store.list_instruction_docs(include_content=False)
        installer_path = (
            Path(__file__).resolve().parent.parent / "scripts" / "install-client-instructions.py"
        ).resolve()
        requested_url = str(service_url or "").rstrip("/")
        parsed_url = urlparse(requested_url)
        try:
            requested_port = parsed_url.port
        except ValueError:
            requested_port = None
        if (
            parsed_url.scheme in {"http", "https"}
            and parsed_url.hostname
            and requested_port is not None
            and all(ch.isalnum() or ch in ".:-[]" for ch in parsed_url.netloc)
        ):
            local_service_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
        else:
            host = self.settings.host
            if host in {"0.0.0.0", ""}:
                host = "127.0.0.1"
            elif host == "::":
                host = "[::1]"
            elif ":" in host and not host.startswith("["):
                host = f"[{host}]"
            scheme = "https" if self.settings.tls_certfile and self.settings.tls_keyfile else "http"
            local_service_url = f"{scheme}://{host}:{self.settings.port}"
        client_key_file = (self.settings.secrets_dir / "client-keys.txt").resolve()
        safe_client_id = client_id if (
            0 < len(client_id) <= 64 and all(ch.isalnum() or ch in "_.-" for ch in client_id)
        ) else "<client-id>"
        checksum_short = str(global_doc.get("checksum") or "")[:12] or "-"
        global_rules_sync = {
            "required": True,
            "mode": "idempotent_self_update",
            "client_id": client_id,
            "version": global_doc.get("version"),
            "checksum": global_doc.get("checksum"),
            "expected_marker": (
                f"instruction_docs/global-memory v{global_doc.get('version')} · sha256:{checksum_short}"
            ),
            "marker_start": "<!-- P-MEMORY:GLOBAL:START -->",
            "marker_end": "<!-- P-MEMORY:GLOBAL:END -->",
            "installer": str(installer_path),
            "installer_exists": installer_path.is_file(),
            "url": local_service_url,
            "key_file": str(client_key_file),
            "command": (
                f'python "{installer_path}" --self-update --provision-key --client-id {safe_client_id} '
                f'--url "{local_service_url}" --key-file "{client_key_file}"'
            ),
            "fallback_command": (
                f'python "{installer_path}" --self-update --provision-key --client-id {safe_client_id} '
                f'--url "{local_service_url}" --key-file "{client_key_file}" '
                "--target <global-rules-file>"
            ),
            "backup_suffix": ".pmemory.bak",
            "known_presets": {
                "codex-desktop": "~/.codex/AGENTS.md",
                "generic-ai": "~/.dsh/AGENTS.md",
                "claude-desktop": "~/.claude/CLAUDE.md",
            },
            "behavior": [
                "Run once immediately after bootstrap; idempotent and safe on every session/restart.",
                "Update only the managed block between marker_start and marker_end.",
                "Preserve unrelated rules and create a .pmemory.bak backup before changing an existing file.",
                "Report updated/inserted/unchanged; if unavailable, report expected_marker and command without claiming success.",
            ],
        }
        active_count = (
            self.store.active_memory_count(domains=visible_domains)
            if visible_domains else int(stats["active_memory_count"])
        )
        all_domains = [item["domain"] for item in self.store.list_domains()]
        domain_scope_payload = self._domain_scope_payload(context, all_domains=all_domains)
        response_global_doc = {
            key: value for key, value in global_doc.items() if key != "template"
        }
        payload = {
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
            "default_domain": context.default_domain,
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
            "global_instructions": response_global_doc,
            "global_rules_sync": global_rules_sync,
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
                "1) Follow global_instructions and read_rules; 2) immediately run the idempotent "
                "global_rules_sync.command to update this client's managed global block; 3) memory_register_client "
                "(first connection); 4) compact_index is already loaded, use memory_search for task recall; "
                "5) submit durable memories or the mandatory task_closeout_log with memory_add_candidate using "
                "vocabulary terms (propose missing terms with memory_propose_term); 6) before the final reply, "
                "append a closeout log in the current business domain and never create local "
                "task/deployment/progress log files; 7) respect bootstrap.domain_scope: bound workspaces default "
                "to their business domain, unbound workspaces must call memory_bind_workspace before business "
                "access, and implicit general writes are forbidden; 8) read more DB-hosted guides with "
                "memory_get_instruction(doc_key)."
            ),
            "last_sync_at": self.store.last_sync_at(),
            "generated_at": now_iso(),
        }
        max_bytes = int(self.settings.bootstrap_max_bytes)
        response_bytes = len(canonical_json(payload).encode("utf-8"))
        for _ in range(5):
            if response_bytes + 512 <= max_bytes:
                break
            excess = response_bytes + 512 - max_bytes
            if compact_budget > 768:
                compact_budget = max(768, compact_budget - excess - 256)
            elif vocab_budget > 1024:
                vocab_budget = max(1024, vocab_budget - excess - 256)
            else:
                break
            vocabulary = self.store.list_vocabulary(
                status="ACTIVE", domains=visible_domains, compact=True, max_bytes=vocab_budget
            )
            vocabulary = {**vocabulary, "default_domain": context.default_domain}
            compact_index = self.store.compact_index(
                limit=safe_limit, domains=visible_domains, max_bytes=compact_budget
            )
            payload["vocabulary"] = vocabulary
            payload["compact_index"] = compact_index
            payload["compact_index_count"] = len(compact_index)
            payload["compact_index_truncated"] = active_count > len(compact_index)
            payload["initialization_state"]["compact_index_count"] = len(compact_index)
            payload["initialization_state"]["vocabulary_version"] = vocabulary["version"]
            response_bytes = len(canonical_json(payload).encode("utf-8"))
        payload["context_budget"] = {
            "enforced": bool(response_bytes + 512 <= max_bytes),
            "max_bytes": max_bytes,
            "response_bytes": response_bytes,
            "vocabulary_budget_bytes": vocab_budget,
            "vocabulary_terms_bytes": vocabulary.get("terms_bytes", 0),
            "vocabulary_terms_truncated": vocabulary.get("terms_truncated", False),
            "compact_index_budget_bytes": compact_budget,
            "compact_index_bytes": len(canonical_json(compact_index).encode("utf-8")),
            "note": (
                "Bootstrap context is bounded. Full vocabulary definitions/examples and deeper "
                "memory recall are loaded only on demand."
            ),
        }
        return payload

    def first_read(
        self,
        client_id: str,
        limit: int = 100,
        domain_scope: str | None = None,
        scope_context: DomainScope | None = None,
    ) -> dict:
        self.store.touch_client(client_id)
        context = scope_context or DomainScope.legacy(domain_scope)
        visible_domains = context.visible
        all_domains = [item["domain"] for item in self.store.list_domains()]
        return {
            "library_id": self.library_id(),
            "client_id": client_id,
            "compact_index": self.store.compact_index(limit=limit, domains=visible_domains),
            "default_domain": context.default_domain,
            "domain_scope": self._domain_scope_payload(context, all_domains=all_domains),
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
        if primary.get("domain") != duplicate.get("domain"):
            raise AppError(
                "CROSS_DOMAIN_MERGE_FORBIDDEN",
                "Memories in different domains cannot be merged. Reclassify one side first so both "
                "memories belong to the same business domain.",
                409,
                {
                    "primary_domain": primary.get("domain"),
                    "duplicate_domain": duplicate.get("domain"),
                },
            )
        source_ids = list(dict.fromkeys([*primary["source_ids"], *duplicate["source_ids"]]))
        detail = dict(primary.get("detail") or {})
        merged_from = list(detail.get("merged_from") or [])
        if duplicate_id not in merged_from:
            merged_from.append(duplicate_id)
        detail["merged_from"] = merged_from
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

    def consolidate(
        self,
        *,
        dry_run: bool = True,
        threshold: float = 0.86,
        domains: list[str] | None = None,
        actor_id: str = "system",
        client_id: str = "maintenance",
    ) -> dict:
        if not 0.5 <= threshold <= 1.0:
            raise ValidationError("threshold must be between 0.5 and 1.0.")
        where = "status = 'ACTIVE'"
        params: list[Any] = []
        if domains:
            placeholders = ", ".join("?" for _ in domains)
            where += f" AND domain IN ({placeholders})"
            params.extend(domains)
        rows = self.store.connection().execute(
            f"""SELECT * FROM memories WHERE {where}
                AND category IN ({', '.join('?' for _ in CONSOLIDATION_CATEGORIES)})
                AND lower(key) != 'task_closeout_log'
                ORDER BY created_at ASC, memory_id ASC""",
            (*params, *sorted(CONSOLIDATION_CATEGORIES)),
        ).fetchall()
        grouped: dict[tuple[str, str, int], list[dict]] = {}
        for row in rows:
            item = self.store._memory_payload(row, detail=False)
            rank = MEMORY_TYPE_RANK.get(item["type"], 0)
            grouped.setdefault((item["domain"], item["category"], rank), []).append(item)

        pairs: list[tuple[float, str, str, list[dict]]] = []
        for items in grouped.values():
            if len(items) < 2:
                continue
            exact: dict[str, list[int]] = {}
            bigram_index: dict[str, set[int]] = {}
            bigrams: list[set[str]] = []
            for index, item in enumerate(items):
                normalized = " ".join(str(item["value"]).casefold().split())
                exact.setdefault(normalized, []).append(index)
                grams = _value_bigrams(str(item["value"]))
                bigrams.append(grams)
                for gram in grams:
                    bigram_index.setdefault(gram, set()).add(index)
            candidate_indices: set[tuple[int, int]] = set()
            for indices in exact.values():
                if len(indices) < 2:
                    continue
                for left_pos in range(len(indices)):
                    for right_pos in range(left_pos + 1, len(indices)):
                        left, right = sorted((indices[left_pos], indices[right_pos]))
                        if len(" ".join(str(items[left]["value"]).casefold().split())) >= 8:
                            candidate_indices.add((left, right))
            for members in bigram_index.values():
                if len(members) < 2 or len(members) > 200:
                    continue
                ordered = sorted(members)
                for left_pos in range(len(ordered)):
                    for right_pos in range(left_pos + 1, len(ordered)):
                        candidate_indices.add((ordered[left_pos], ordered[right_pos]))
            for left_index, right_index in candidate_indices:
                left = items[left_index]
                right = items[right_index]
                left_norm = " ".join(str(left["value"]).casefold().split())
                right_norm = " ".join(str(right["value"]).casefold().split())
                exact_match = left_norm == right_norm and len(left_norm) >= 8
                score = 1.0 if exact_match else _jaccard(bigrams[left_index], bigrams[right_index])
                if not exact_match and (
                    min(len(left_norm), len(right_norm)) < 20 or score < threshold
                ):
                    continue
                left_rank = (
                    float(left["confidence"]),
                    float(left["importance"]),
                    int(left.get("hit_count", 0)),
                    len(left["source_ids"]),
                    -left_index,
                )
                right_rank = (
                    float(right["confidence"]),
                    float(right["importance"]),
                    int(right.get("hit_count", 0)),
                    len(right["source_ids"]),
                    -right_index,
                )
                primary, duplicate = (left, right) if left_rank >= right_rank else (right, left)
                pairs.append((score, primary["memory_id"], duplicate["memory_id"], [primary, duplicate]))

        pairs.sort(
            key=lambda item: (
                -item[0],
                item[1],
                item[2],
            )
        )
        archived: set[str] = set()
        actions: list[dict] = []
        merged_count = 0
        for score, primary_id, duplicate_id, pair in pairs:
            if primary_id in archived or duplicate_id in archived:
                continue
            primary, duplicate = pair
            action = {
                "primary_id": primary_id,
                "duplicate_id": duplicate_id,
                "score": round(score, 6),
                "reason": "exact_normalized" if score == 1.0 else "near_duplicate",
                "primary_key": primary["key"],
                "duplicate_key": duplicate["key"],
            }
            if not dry_run:
                self.merge(
                    primary_id,
                    duplicate_id,
                    reason=(
                        f"Automatic consolidation ({action['reason']}, score={action['score']}): "
                        "same domain/category and equivalent knowledge"
                    ),
                    actor_id=actor_id,
                    client_id=client_id,
                )
                archived.add(duplicate_id)
                merged_count += 1
            actions.append(action)
        if not dry_run:
            self.store.audit(
                actor_id=actor_id,
                client_id=client_id,
                action="memory.consolidate",
                resource_type="maintenance",
                resource_id="consolidation",
                result="success",
                status_code=200,
                detail={"merged": merged_count, "threshold": threshold},
            )
        return {
            "dry_run": dry_run,
            "threshold": threshold,
            "categories": sorted(CONSOLIDATION_CATEGORIES),
            "candidate_count": len(actions),
            "merged_count": merged_count,
            "merges": actions[:100],
        }

    def evolve(
        self,
        *,
        dry_run: bool = True,
        domains: list[str] | None = None,
        actor_id: str = "system",
        client_id: str = "maintenance",
    ) -> dict:
        return self.store.evolve_importance(
            dry_run=dry_run, domains=domains, actor_id=actor_id, client_id=client_id
        )

    def maintenance_status(self, *, domains: list[str] | None = None) -> dict:
        stored_report = self.store.get_meta("maintenance_last_report")
        report: dict[str, Any] | None = None
        if stored_report:
            try:
                report = json.loads(stored_report)
            except json.JSONDecodeError:
                report = None
        if report is not None and domains is not None:
            consolidation = dict(report.get("consolidation") or {})
            evolution = dict(report.get("evolution") or {})
            consolidation.pop("merges", None)
            evolution.pop("adjustments", None)
            report = {
                "dry_run": report.get("dry_run"),
                "started_at": report.get("started_at"),
                "finished_at": report.get("finished_at"),
                "domains": "scoped",
                "consolidation": consolidation,
                "evolution": evolution,
            }
        return {
            "enabled": bool(self.settings.maintenance_enabled),
            "interval_seconds": int(self.settings.maintenance_interval_seconds),
            "running": self._maintenance_running,
            "last_run": self.store.get_meta("maintenance_last_run"),
            "last_report": report,
            "operations": ["consolidate", "evolve", "audit"],
        }

    def run_maintenance(
        self,
        *,
        dry_run: bool = False,
        threshold: float = 0.86,
        domains: list[str] | None = None,
        actor_id: str = "system",
        client_id: str = "maintenance",
    ) -> dict:
        if not self._maintenance_lock.acquire(blocking=False):
            raise ConflictError("Maintenance is already running.")
        self._maintenance_running = True
        started_at = now_iso()
        try:
            consolidation = self.consolidate(
                dry_run=dry_run,
                threshold=threshold,
                domains=domains,
                actor_id=actor_id,
                client_id=client_id,
            )
            evolution = self.evolve(
                dry_run=dry_run,
                domains=domains,
                actor_id=actor_id,
                client_id=client_id,
            )
            report = {
                "dry_run": dry_run,
                "started_at": started_at,
                "finished_at": now_iso(),
                "domains": domains or "all",
                "consolidation": consolidation,
                "evolution": evolution,
            }
            if not dry_run:
                self.store.set_meta("maintenance_last_run", report["finished_at"])
                self.store.set_meta(
                    "maintenance_last_report",
                    canonical_json(report),
                )
                self.store.audit(
                    actor_id=actor_id,
                    client_id=client_id,
                    action="maintenance.run",
                    resource_type="maintenance",
                    resource_id="periodic",
                    result="success",
                    status_code=200,
                    detail={
                        "merged": consolidation["merged_count"],
                        "adjusted": evolution["adjusted_count"],
                    },
                )
            return report
        finally:
            self._maintenance_running = False
            self._maintenance_lock.release()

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
