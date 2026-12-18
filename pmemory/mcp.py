from __future__ import annotations

from typing import Any, Callable

from pmemory import MEMORY_PROTOCOL_VERSION, __version__, SYSTEM_NAME
from pmemory.errors import AppError
from pmemory.security import Principal, VALID_SCOPES
from pmemory.service import READ_RULES, TOOLS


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
        "memory_history": {
            "type": "object", "properties": {"memory_id": {"type": "string"}}, "required": ["memory_id"],
        },
        "memory_get_recent": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "category": {"type": "string"}, "tag": {"type": "string"},
            },
        },
        "memory_health": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    tools = []
    for tool in TOOLS:
        name = tool["name"]
        tools.append({
            "name": name,
            "description": tool["description"] + f" Permission: {tool['permission']}.",
            "inputSchema": schemas[name],
            "annotations": {
                "readOnlyHint": tool["permission"] == "READ",
                "destructiveHint": False,
                "idempotentHint": tool["permission"] == "READ",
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
    required_scope = (
        "write_candidate" if definition["permission"] == "WRITE_CANDIDATE"
        else str(definition["permission"]).lower()
    )
    actor = _principal(headers, service, required_scope)
    if rate_limit is not None:
        rate_limit(required_scope, actor.key_id)
    client_id = _client_id(headers, actor)
    store = service.store

    if name == "memory_bootstrap":
        return service.bootstrap(client_id)
    if name == "memory_register_client":
        return store.register_client(
            client_id=str(arguments.get("client_id") or client_id),
            client_version=str(arguments.get("client_version") or ""),
            capabilities=list(arguments.get("capabilities") or []),
        )
    if name == "memory_search":
        return store.search_memories(
            str(arguments.get("query") or ""),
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
            entity=str(arguments.get("entity") or ""), category=str(arguments.get("category") or ""),
            key=str(arguments.get("key") or ""), value=str(arguments.get("value") or ""),
            memory_type=str(arguments.get("type") or "INFERENCE"), detail=dict(arguments.get("detail") or {}),
            source_ids=list(arguments.get("source_ids") or []), tags=list(arguments.get("tags") or []),
            confidence=float(arguments.get("confidence", 0.7)),
            reason=str(arguments.get("reason") or "Candidate submitted through MCP"),
            actor_id=actor.key_id, client_id=client_id,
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
    if name == "memory_history":
        return store.history(str(arguments.get("memory_id") or ""))
    if name == "memory_get_recent":
        return store.list_memories(
            status="ACTIVE", limit=min(int(arguments.get("limit", 20)), 200), category=arguments.get("category"),
            tag=arguments.get("tag"), detail=False,
        )
    if name == "memory_health":
        return store.health()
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
                "instructions": " ".join(READ_RULES),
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
