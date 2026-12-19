from __future__ import annotations

from typing import Any, Callable

from pmemory import MEMORY_PROTOCOL_VERSION, __version__, SYSTEM_NAME
from pmemory.errors import AppError, ForbiddenError
from pmemory.instructions import (
    CLIENT_ONBOARDING_DOC_KEY,
    GLOBAL_MEMORY_DOC_KEY,
    GLOBAL_MEMORY_INSTRUCTIONS,
    render_instruction_text,
)
from pmemory.scope import (
    DomainScope,
    assert_memory_visible,
    assert_source_visible,
    assert_sources_visible,
    resolve_scope,
)
from pmemory.security import Principal, VALID_SCOPES
from pmemory.service import ONBOARDING_INSTRUCTIONS, READ_RULES, TOOLS
from pmemory.store import CATEGORIES, MEMORY_TYPES, normalize_domain


PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOLS = {PROTOCOL_VERSION, "2025-03-26", "2024-11-05"}


def _text(content: str, *, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": content}], "isError": is_error}


def _json_text(payload: Any, *, is_error: bool = False) -> dict:
    import json

    return _text(json.dumps(payload, ensure_ascii=False, indent=2), is_error=is_error)


def _error(exc: AppError) -> dict:
    return _json_text({"error": {"code": exc.code, "message": exc.message, "details": exc.details}}, is_error=True)


def tool_definitions() -> list[dict]:
    schemas: dict[str, dict] = {
        "memory_bootstrap": {"type": "object", "properties": {}, "additionalProperties": False},
        "memory_register_client": {
            "type": "object",
            "properties": {
                "client_id": {"type": "string"}, "client_version": {"type": "string"},
                "capabilities": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["client_id"],
        },
        "memory_bind_workspace": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "domain": {"type": "string"},
                "domain_name": {"type": "string"},
                "domain_description": {"type": "string"},
                "force": {"type": "boolean", "default": False},
                "reason": {"type": "string"},
            },
            "required": ["domain"],
            "additionalProperties": False,
        },
        "memory_get_scope": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "memory_search": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "domain": {"type": "string"},
                "category": {"type": "string"}, "type": {"type": "string"},
                "status": {"type": "string"}, "entity": {"type": "string"}, "tag": {"type": "string"},
                "valid_from": {"type": "string"}, "valid_until": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "detail": {"type": "boolean"},
            },
            "required": ["query"],
        },
        "memory_get": {
            "type": "object", "properties": {"memory_id": {"type": "string"}}, "required": ["memory_id"],
        },
        "memory_get_detail": {
            "type": "object", "properties": {"memory_id": {"type": "string"}}, "required": ["memory_id"],
        },
        "memory_get_source": {
            "type": "object", "properties": {"source_id": {"type": "string"}}, "required": ["source_id"],
        },
        "memory_add_candidate": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "entity": {"type": "string"},
                "category": {
                    "type": "string",
                    "enum": list(CATEGORIES),
                    "description": "Fixed candidate/key attribute; key vocabulary must be bound to the same category.",
                },
                "key": {"type": "string"},
                "value": {"type": "string"},
                "type": {"type": "string", "enum": list(MEMORY_TYPES)},
                "detail": {"type": "object"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "importance": {"type": "number", "minimum": 0, "maximum": 1},
                "supersedes": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["entity", "category", "key", "value"],
        },
        "memory_update": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"}, "value": {"type": "string"}, "detail": {"type": "object"},
                "reason": {"type": "string"}, "status": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "importance": {"type": "number", "minimum": 0, "maximum": 1},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["memory_id", "reason"],
        },
        "memory_merge": {
            "type": "object",
            "properties": {
                "primary_id": {"type": "string"}, "duplicate_id": {"type": "string"}, "reason": {"type": "string"},
            },
            "required": ["primary_id", "duplicate_id"],
        },
        "memory_maintenance": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "consolidate", "evolve", "run"]},
                "dry_run": {"type": "boolean", "default": True},
                "threshold": {"type": "number", "minimum": 0.5, "maximum": 1.0},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "memory_archive": {
            "type": "object",
            "properties": {"memory_id": {"type": "string"}, "status": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["memory_id"],
        },
        "memory_restore": {
            "type": "object",
            "properties": {"memory_id": {"type": "string"}, "version": {"type": "integer"}},
            "required": ["memory_id", "version"],
        },
        "memory_reclassify": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"}, "domain": {"type": "string"},
                "entity": {"type": "string"}, "category": {"type": "string"}, "key": {"type": "string"},
                "type": {"type": "string"}, "reason": {"type": "string"},
            },
            "required": ["memory_id", "reason"],
        },
        "memory_history": {
            "type": "object", "properties": {"memory_id": {"type": "string"}}, "required": ["memory_id"],
        },
        "memory_closeout_timeline": {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": ["visible", "all"],
                    "default": "visible",
                    "description": "visible uses current workspace visibility; all is read-only cross-domain and requires admin.",
                },
                "domain": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                "before": {"type": "string", "description": "Return entries logged before this ISO timestamp."},
                "query": {"type": "string", "description": "Optional substring filter over entry value/detail."},
            },
        },
        "memory_get_recent": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "domain": {"type": "string"},
                "category": {"type": "string"}, "tag": {"type": "string"},
            },
        },
        "memory_get_instruction": {
            "type": "object",
            "properties": {"doc_key": {"type": "string"}},
            "required": ["doc_key"],
        },
        "memory_health": {"type": "object", "properties": {}, "additionalProperties": False},
        "memory_propose_term": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "domain_name": {"type": "string"},
                "domain_description": {"type": "string"},
                "dimension": {"type": "string", "enum": ["entity", "key", "tag"]},
                "category": {"type": "string"},
                "canonical_name": {"type": "string"},
                "definition": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "value_format": {"type": "string", "enum": ["text", "number", "integer", "boolean", "date", "datetime", "enum", "json"]},
                "enum_values": {"type": "array", "items": {"type": "string"}},
                "examples": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"},
            },
            "required": ["dimension", "canonical_name"],
        },
        "memory_list_vocabulary": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"}, "dimension": {"type": "string"},
                "category": {"type": "string"}, "status": {"type": "string"},
            },
        },
        "memory_review_term": {
            "type": "object",
            "properties": {
                "term_id": {"type": "string"},
                "action": {"type": "string", "enum": ["approve", "reject", "update", "deprecate", "merge"]},
                "reason": {"type": "string"},
                "new_name": {"type": "string"},
                "target_term_id": {"type": "string"},
                "definition": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "category": {"type": "string"},
                "value_format": {"type": "string"},
                "enum_values": {"type": "array", "items": {"type": "string"}},
                "examples": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["term_id", "action"],
        },
    }
    workspace_aware = {
        "memory_bootstrap",
        "memory_get_scope",
        "memory_search",
        "memory_get",
        "memory_get_detail",
        "memory_get_source",
        "memory_add_candidate",
        "memory_update",
        "memory_merge",
        "memory_maintenance",
        "memory_archive",
        "memory_restore",
        "memory_reclassify",
        "memory_history",
        "memory_closeout_timeline",
        "memory_get_recent",
        "memory_propose_term",
        "memory_list_vocabulary",
        "memory_review_term",
    }
    tools = []
    for tool in TOOLS:
        name = tool["name"]
        input_schema = schemas[name]
        if name in workspace_aware:
            properties = dict(input_schema.get("properties") or {})
            properties["workspace"] = {
                "type": "string",
                "description": (
                    "Optional absolute current-workspace path. Omit when the MCP bridge already sends "
                    "X-P-Memory-Workspace; use when one connection is shared across workspaces."
                ),
            }
            input_schema = {**input_schema, "properties": properties}
        tools.append({
            "name": name,
            "description": tool["description"] + f" Permission: {tool['permission']}.",
            "inputSchema": input_schema,
            "annotations": {
                "readOnlyHint": tool["permission"] == "read",
                "destructiveHint": False,
                "idempotentHint": tool["permission"] == "read",
                "openWorldHint": False,
            },
        })
    return tools


def _principal(headers: Any, service: Any, required_scope: str) -> Principal:
    raw_key = headers.get("authorization", "").removeprefix("Bearer ").strip() or headers.get("x-api-key", "").strip()
    actor = service.keys.authenticate(raw_key)
    if not actor.has(required_scope):
        from pmemory.errors import ForbiddenError

        raise ForbiddenError(f"Scope '{required_scope}' is required for this operation.")
    return actor


def _client_id(headers: Any, actor: Principal) -> str:
    return str(headers.get("x-client-id", "")).strip() or actor.client_id


def _assert_memory_visible(store: Any, memory_id: str, context: DomainScope) -> None:
    assert_memory_visible(store, context, memory_id)


def _assert_source_visible(store: Any, source_id: str, context: DomainScope) -> None:
    assert_source_visible(store, context, source_id)


def _assert_term_visible(store: Any, term_id: str, context: DomainScope) -> None:
    if context.state == "unscoped":
        return
    term = store.get_term(term_id)
    context.assert_domain_visible(str(term["domain"]))


def call_tool(
    service: Any,
    name: str,
    arguments: dict,
    headers: Any,
    rate_limit: Callable[[str, str], None] | None = None,
) -> Any:
    definition = next((item for item in TOOLS if item["name"] == name), None)
    if definition is None:
        raise AppError("UNKNOWN_TOOL", f"Unknown tool: {name}", 404)
    required_scope = str(definition["permission"]).lower()
    actor = _principal(headers, service, required_scope)
    if rate_limit is not None:
        rate_limit(required_scope, actor.key_id)
    client_id = _client_id(headers, actor)
    store = service.store
    context = resolve_scope(store, headers, arguments.get("workspace"))

    if name == "memory_bootstrap":
        return service.bootstrap(client_id, actor, scope_context=context)
    if name == "memory_get_scope":
        return context.snapshot()
    if name == "memory_register_client":
        return store.register_client(
            client_id=str(arguments.get("client_id") or client_id),
            client_version=str(arguments.get("client_version") or ""),
            capabilities=list(arguments.get("capabilities") or []),
        )
    if name == "memory_bind_workspace":
        if not context.workspace_path:
            raise AppError(
                "WORKSPACE_REQUIRED",
                "memory_bind_workspace requires the current absolute workspace path.",
                409,
                {
                    "workspace": "Pass workspace=<absolute cwd> or use the MCP bridge/workspace header.",
                },
            )
        requested_domain = normalize_domain(str(arguments.get("domain") or ""))
        if context.explicit_domain and context.explicit_domain != requested_domain:
            raise AppError(
                "WORKSPACE_DOMAIN_MISMATCH",
                f"Explicit domain '{context.explicit_domain}' conflicts with requested binding '{requested_domain}'.",
                409,
            )
        return service.bind_workspace(
            context.workspace_path,
            requested_domain,
            domain_name=str(arguments.get("domain_name") or ""),
            domain_description=str(arguments.get("domain_description") or ""),
            force=bool(arguments.get("force", False)),
            reason=str(arguments.get("reason") or "Bound through MCP"),
            actor_id=actor.key_id,
            client_id=client_id,
        )
    if name == "memory_search":
        domain, domains = context.read_filter(arguments.get("domain"))
        return store.search_memories(
            str(arguments.get("query") or ""),
            domain=domain, domains=domains,
            category=arguments.get("category"), memory_type=arguments.get("type"),
            status=arguments.get("status", "ACTIVE"), entity=arguments.get("entity"),
            tag=arguments.get("tag"), valid_from=arguments.get("valid_from"),
            valid_until=arguments.get("valid_until"),
            limit=min(int(arguments.get("limit", 20)), 100),
            detail=bool(arguments.get("detail", False)),
            record_usage=True,
        )
    if name == "memory_get":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        result = store.get_memory(memory_id, detail=False)
        store.record_usage([memory_id])
        return result
    if name == "memory_get_detail":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        result = store.get_memory(memory_id, detail=True)
        store.record_usage([memory_id])
        return result
    if name == "memory_get_source":
        source_id = str(arguments.get("source_id") or "")
        _assert_source_visible(store, source_id, context)
        return store.get_source(source_id)
    if name == "memory_add_candidate":
        source_ids = list(arguments.get("source_ids") or [])
        assert_sources_visible(store, context, source_ids)
        if arguments.get("supersedes"):
            _assert_memory_visible(store, str(arguments["supersedes"]), context)
        result = store.add_candidate(
            domain=context.write_domain(arguments.get("domain")),
            entity=str(arguments.get("entity") or ""), category=str(arguments.get("category") or ""),
            key=str(arguments.get("key") or ""), value=str(arguments.get("value") or ""),
            memory_type=str(arguments.get("type") or "INFERENCE"), detail=dict(arguments.get("detail") or {}),
            source_ids=source_ids, tags=list(arguments.get("tags") or []),
            confidence=float(arguments.get("confidence", 0.7)),
            importance=arguments.get("importance"),
            supersedes=arguments.get("supersedes"),
            reason=str(arguments.get("reason") or "Candidate submitted through MCP"),
            actor_id=actor.key_id, client_id=client_id,
            auto_register_terms=actor.has("manage_vocabulary"),
            workspace_path=context.workspace_path,
            workspace_key=context.workspace_key,
        )
        result["scope"] = context.snapshot()
        return result
    if name == "memory_update":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        return store.update_memory(
            memory_id, value=arguments.get("value"),
            detail=arguments.get("detail"), reason=str(arguments.get("reason") or "MCP administrative update"),
            actor_id=actor.key_id, client_id=client_id, status=arguments.get("status"),
            confidence=arguments.get("confidence"), importance=arguments.get("importance"),
            tags=arguments.get("tags"),
        )
    if name == "memory_merge":
        primary_id = str(arguments.get("primary_id") or "")
        duplicate_id = str(arguments.get("duplicate_id") or "")
        _assert_memory_visible(store, primary_id, context)
        _assert_memory_visible(store, duplicate_id, context)
        return service.merge(
            primary_id, duplicate_id,
            reason=str(arguments.get("reason") or "MCP merge"), actor_id=actor.key_id, client_id=client_id,
        )
    if name == "memory_maintenance":
        action = str(arguments.get("action") or "status").strip().lower()
        domains = context.visible
        if action == "status":
            return service.maintenance_status(domains=domains)
        dry_run = bool(arguments.get("dry_run", True))
        threshold = float(arguments.get("threshold", 0.86))
        if action == "consolidate":
            return service.consolidate(
                dry_run=dry_run,
                threshold=threshold,
                domains=domains,
                actor_id=actor.key_id,
                client_id=client_id,
            )
        if action == "evolve":
            return service.evolve(
                dry_run=dry_run,
                domains=domains,
                actor_id=actor.key_id,
                client_id=client_id,
            )
        if action == "run":
            return service.run_maintenance(
                dry_run=dry_run,
                threshold=threshold,
                domains=domains,
                actor_id=actor.key_id,
                client_id=client_id,
            )
        raise AppError(
            "VALIDATION_ERROR",
            "action must be status, consolidate, evolve or run.",
            422,
        )
    if name == "memory_archive":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        return service.archive(
            memory_id, status=str(arguments.get("status") or "ARCHIVED"),
            reason=str(arguments.get("reason") or "MCP archive"), actor_id=actor.key_id, client_id=client_id,
        )
    if name == "memory_restore":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        return store.restore_version(
            memory_id, int(arguments.get("version", 0)), actor.key_id, client_id
        )
    if name == "memory_reclassify":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        requested_domain = arguments.get("domain")
        reclassify_domain = context.write_domain(requested_domain) if requested_domain else None
        return store.reclassify_memory(
            memory_id,
            entity=arguments.get("entity"), category=arguments.get("category"),
            key=arguments.get("key"), domain=reclassify_domain,
            memory_type=arguments.get("type"), reason=str(arguments.get("reason") or "MCP reclassify"),
            actor_id=actor.key_id, client_id=client_id,
            auto_register_terms=actor.has("manage_vocabulary"),
        )
    if name == "memory_history":
        memory_id = str(arguments.get("memory_id") or "")
        _assert_memory_visible(store, memory_id, context)
        return store.history(memory_id)
    if name == "memory_closeout_timeline":
        timeline_scope = str(arguments.get("scope") or "visible").strip().lower()
        if timeline_scope not in {"visible", "all"}:
            raise AppError("VALIDATION_ERROR", "scope must be visible or all.", 422)
        if timeline_scope == "all":
            if not actor.has("admin"):
                raise ForbiddenError(
                    "Cross-domain closeout timeline requires the admin scope; use scope=visible otherwise."
                )
            selected_domain = arguments.get("domain")
            domains = None
        else:
            selected_domain, domains = context.read_filter(arguments.get("domain"))
        result = store.list_closeout_entries(
            domain=selected_domain,
            domains=domains,
            limit=min(max(int(arguments.get("limit", 20)), 1), 200),
            before=arguments.get("before"),
            query=arguments.get("query"),
            detail=True,
        )
        result["scope_mode"] = timeline_scope
        result["read_only"] = True
        result["workspace_scope"] = context.snapshot()
        return result
    if name == "memory_get_recent":
        domain, domains = context.read_filter(arguments.get("domain"))
        return store.list_memories(
            status="ACTIVE", limit=min(int(arguments.get("limit", 100)), 200),
            domain=domain, domains=domains, category=arguments.get("category"),
            tag=arguments.get("tag"), detail=False,
        )
    if name == "memory_get_instruction":
        return service.get_instruction(str(arguments.get("doc_key") or "global-memory"), client_id)
    if name == "memory_health":
        return store.health()
    if name == "memory_propose_term":
        return store.propose_term(
            domain=context.propose_domain(arguments.get("domain")),
            dimension=str(arguments.get("dimension") or ""),
            canonical_name=str(arguments.get("canonical_name") or ""),
            category=arguments.get("category"),
            definition=str(arguments.get("definition") or ""),
            aliases=list(arguments.get("aliases") or []),
            value_format=str(arguments.get("value_format") or "text"),
            enum_values=list(arguments.get("enum_values") or []),
            examples=list(arguments.get("examples") or []),
            reason=str(arguments.get("reason") or "MCP vocabulary proposal"),
            domain_name=arguments.get("domain_name"),
            domain_description=str(arguments.get("domain_description") or ""),
            auto_approve=actor.has("manage_vocabulary"),
            actor_id=actor.key_id, client_id=client_id,
        )
    if name == "memory_list_vocabulary":
        if context.state == "unscoped":
            vocabulary_domain = arguments.get("domain")
            vocabulary_domains = None
        else:
            vocabulary_domain, vocabulary_domains = context.read_filter(arguments.get("domain"))
        return store.list_vocabulary(
            domain=vocabulary_domain, domains=vocabulary_domains, dimension=arguments.get("dimension"),
            status=str(arguments.get("status") or "ACTIVE"), category=arguments.get("category"),
        )
    if name == "memory_review_term":
        term_id = str(arguments.get("term_id") or "")
        _assert_term_visible(store, term_id, context)
        action = str(arguments.get("action") or "").strip().lower()
        reason = str(arguments.get("reason") or "")
        if action == "approve":
            return store.approve_term(term_id, actor_id=actor.key_id, client_id=client_id, reason=reason)
        if action == "reject":
            return store.reject_term(term_id, actor_id=actor.key_id, client_id=client_id, reason=reason)
        if action == "deprecate":
            return store.deprecate_term(term_id, reason=reason, actor_id=actor.key_id, client_id=client_id)
        if action == "merge":
            target_term_id = str(arguments.get("target_term_id") or "")
            _assert_term_visible(store, target_term_id, context)
            return store.merge_term(
                term_id, target_term_id, reason=reason,
                actor_id=actor.key_id, client_id=client_id,
            )
        if action == "update":
            changes: dict[str, Any] = {}
            for key in ("definition", "aliases", "category", "value_format", "enum_values", "examples"):
                if arguments.get(key) is not None:
                    changes[key] = arguments[key]
            if arguments.get("new_name") is not None:
                changes["canonical_name"] = arguments["new_name"]
            return store.update_term(
                term_id, changes=changes, reason=reason or "MCP term update",
                actor_id=actor.key_id, client_id=client_id,
            )
        raise AppError("VALIDATION_ERROR", "action must be approve, reject, update, deprecate or merge.", 422)
    raise AppError("UNKNOWN_TOOL", f"Unimplemented tool: {name}", 500)


def handle_message(
    service: Any,
    message: Any,
    headers: Any,
    rate_limit: Callable[[str, str], None] | None = None,
) -> dict | None:
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    request_id = message.get("id")
    method = message.get("method")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        params = message.get("params") or {}
        requested = params.get("protocolVersion")
        selected = str(requested) if requested in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION
        try:
            global_instructions = str(
                (service.get_instruction(GLOBAL_MEMORY_DOC_KEY, "any") or {}).get("text") or ""
            ).strip()
        except Exception:
            global_instructions = ""
        try:
            onboarding_instructions = str(
                (service.get_instruction(CLIENT_ONBOARDING_DOC_KEY, "any") or {}).get("text") or ""
            ).strip()
        except Exception:
            onboarding_instructions = ""
        context = resolve_scope(service.store, headers)
        if context.state == "bound":
            scope_notes = (
                f"\n\n当前工作区已绑定业务域 {context.binding_domain}（可见域："
                f"{', '.join(context.visible or [])}）。业务默认写入 {context.binding_domain}；"
                "跨业务偏好显式传 domain='general'，不要访问其他业务域。写前可调用 memory_get_scope 复核；"
                "需要查看其它域的任务日志时调用 memory_closeout_timeline(scope='all')（只读且需 admin）。"
            )
        elif context.state == "explicit":
            scope_notes = (
                f"\n\n当前请求显式绑定业务域 {context.scope_domain}（兼容/覆盖模式，可见域："
                f"{', '.join(context.visible or [])}）。写入默认落入 {context.scope_domain}。"
            )
        elif context.state == "unbound":
            scope_notes = (
                f"\n\n当前工作区 {context.workspace_path} 尚未绑定业务域。只能显式读写 general；"
                "业务读写前先调用 memory_bind_workspace 绑定已有域或创建新域，"
                f"候选域名为 {context.candidate_domain}。"
            )
        else:
            scope_notes = (
                "\n\n当前请求没有工作区或显式域作用域。旧客户端可只读全库，但任何写入都必须显式传 "
                "domain 或在工具参数/请求头提供绝对 workspace 路径；禁止隐式写入 general。"
            )
        return {
            "jsonrpc": "2.0", "id": request_id,
            "result": {
                "protocolVersion": selected,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "pmemory", "version": __version__, "title": SYSTEM_NAME},
                "instructions": (
                    (global_instructions or render_instruction_text(GLOBAL_MEMORY_INSTRUCTIONS, "any"))
                    + "\n\n" + (onboarding_instructions or ONBOARDING_INSTRUCTIONS)
                    + " " + " ".join(READ_RULES) + scope_notes
                ),
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}} if request_id is not None else None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tool_definitions()}}
    if method == "tools/call":
        params = message.get("params") or {}
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        try:
            result = call_tool(service, name, arguments, headers, rate_limit=rate_limit)
            return {"jsonrpc": "2.0", "id": request_id, "result": _json_text(result)}
        except AppError as exc:
            return {"jsonrpc": "2.0", "id": request_id, "result": _error(exc)}
        except Exception as exc:
            return {
                "jsonrpc": "2.0", "id": request_id,
                "result": _json_text(
                    {"error": {"code": "TOOL_FAILED", "message": f"{type(exc).__name__}: {exc}"}},
                    is_error=True,
                ),
            }
    if request_id is None:
        return None
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
