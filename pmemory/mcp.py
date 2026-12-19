from __future__ import annotations

from typing import Any, Callable

from pmemory import MEMORY_PROTOCOL_VERSION, __version__, SYSTEM_NAME
from pmemory.errors import AppError
from pmemory.instructions import GLOBAL_MEMORY_INSTRUCTIONS, render_instruction_text
from pmemory.security import Principal, VALID_SCOPES
from pmemory.service import ONBOARDING_INSTRUCTIONS, READ_RULES, TOOLS
from pmemory.store import DEFAULT_DOMAIN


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
                "entity": {"type": "string"}, "category": {"type": "string"}, "key": {"type": "string"},
                "value": {"type": "string"}, "type": {"type": "string"}, "detail": {"type": "object"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1}, "reason": {"type": "string"},
            },
            "required": ["entity", "category", "key", "value"],
        },
        "memory_update": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"}, "value": {"type": "string"}, "detail": {"type": "object"},
                "reason": {"type": "string"}, "status": {"type": "string"},
                "confidence": {"type": "number"}, "tags": {"type": "array", "items": {"type": "string"}},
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
    tools = []
    for tool in TOOLS:
        name = tool["name"]
        tools.append({
            "name": name,
            "description": tool["description"] + f" Permission: {tool['permission']}.",
            "inputSchema": schemas[name],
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

    if name == "memory_bootstrap":
        return service.bootstrap(client_id, actor)
    if name == "memory_register_client":
        return store.register_client(
            client_id=str(arguments.get("client_id") or client_id),
            client_version=str(arguments.get("client_version") or ""),
            capabilities=list(arguments.get("capabilities") or []),
        )
    if name == "memory_search":
        return store.search_memories(
            str(arguments.get("query") or ""),
            domain=arguments.get("domain"),
            category=arguments.get("category"), memory_type=arguments.get("type"),
            status=arguments.get("status", "ACTIVE"), entity=arguments.get("entity"),
            tag=arguments.get("tag"), valid_from=arguments.get("valid_from"),
            valid_until=arguments.get("valid_until"),
            limit=min(int(arguments.get("limit", 20)), 100), detail=bool(arguments.get("detail", False)),
        )
    if name == "memory_get":
        return store.get_memory(str(arguments.get("memory_id") or ""), detail=False)
    if name == "memory_get_detail":
        return store.get_memory(str(arguments.get("memory_id") or ""), detail=True)
    if name == "memory_get_source":
        return store.get_source(str(arguments.get("source_id") or ""))
    if name == "memory_add_candidate":
        return store.add_candidate(
            domain=str(arguments.get("domain") or DEFAULT_DOMAIN),
            entity=str(arguments.get("entity") or ""), category=str(arguments.get("category") or ""),
            key=str(arguments.get("key") or ""), value=str(arguments.get("value") or ""),
            memory_type=str(arguments.get("type") or "INFERENCE"), detail=dict(arguments.get("detail") or {}),
            source_ids=list(arguments.get("source_ids") or []), tags=list(arguments.get("tags") or []),
            confidence=float(arguments.get("confidence", 0.7)),
            reason=str(arguments.get("reason") or "Candidate submitted through MCP"),
            actor_id=actor.key_id, client_id=client_id,
            auto_register_terms=actor.has("manage_vocabulary"),
        )
    if name == "memory_update":
        return store.update_memory(
            str(arguments.get("memory_id") or ""), value=arguments.get("value"),
            detail=arguments.get("detail"), reason=str(arguments.get("reason") or "MCP administrative update"),
            actor_id=actor.key_id, client_id=client_id, status=arguments.get("status"),
            confidence=arguments.get("confidence"), tags=arguments.get("tags"),
        )
    if name == "memory_merge":
        return service.merge(
            str(arguments.get("primary_id") or ""), str(arguments.get("duplicate_id") or ""),
            reason=str(arguments.get("reason") or "MCP merge"), actor_id=actor.key_id, client_id=client_id,
        )
    if name == "memory_archive":
        return service.archive(
            str(arguments.get("memory_id") or ""), status=str(arguments.get("status") or "ARCHIVED"),
            reason=str(arguments.get("reason") or "MCP archive"), actor_id=actor.key_id, client_id=client_id,
        )
    if name == "memory_restore":
        return store.restore_version(
            str(arguments.get("memory_id") or ""), int(arguments.get("version", 0)), actor.key_id, client_id
        )
    if name == "memory_reclassify":
        return store.reclassify_memory(
            str(arguments.get("memory_id") or ""),
            entity=arguments.get("entity"), category=arguments.get("category"),
            key=arguments.get("key"), domain=arguments.get("domain"),
            memory_type=arguments.get("type"), reason=str(arguments.get("reason") or "MCP reclassify"),
            actor_id=actor.key_id, client_id=client_id,
            auto_register_terms=actor.has("manage_vocabulary"),
        )
    if name == "memory_history":
        return store.history(str(arguments.get("memory_id") or ""))
    if name == "memory_get_recent":
        return store.list_memories(
            status="ACTIVE", limit=min(int(arguments.get("limit", 100)), 200),
            domain=arguments.get("domain"), category=arguments.get("category"),
            tag=arguments.get("tag"), detail=False,
        )
    if name == "memory_get_instruction":
        return service.get_instruction(str(arguments.get("doc_key") or "global-memory"), client_id)
    if name == "memory_health":
        return store.health()
    if name == "memory_propose_term":
        return store.propose_term(
            domain=arguments.get("domain") or DEFAULT_DOMAIN,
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
        return store.list_vocabulary(
            domain=arguments.get("domain"), dimension=arguments.get("dimension"),
            status=str(arguments.get("status") or "ACTIVE"), category=arguments.get("category"),
        )
    if name == "memory_review_term":
        term_id = str(arguments.get("term_id") or "")
        action = str(arguments.get("action") or "").strip().lower()
        reason = str(arguments.get("reason") or "")
        if action == "approve":
            return store.approve_term(term_id, actor_id=actor.key_id, client_id=client_id, reason=reason)
        if action == "reject":
            return store.reject_term(term_id, actor_id=actor.key_id, client_id=client_id, reason=reason)
        if action == "deprecate":
            return store.deprecate_term(term_id, reason=reason, actor_id=actor.key_id, client_id=client_id)
        if action == "merge":
            return store.merge_term(
                term_id, str(arguments.get("target_term_id") or ""), reason=reason,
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
        return {
            "jsonrpc": "2.0", "id": request_id,
            "result": {
                "protocolVersion": selected,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "pmemory", "version": __version__, "title": SYSTEM_NAME},
                "instructions": (
                    render_instruction_text(GLOBAL_MEMORY_INSTRUCTIONS, "any")
                    + "\n\n" + ONBOARDING_INSTRUCTIONS + " " + " ".join(READ_RULES)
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
