from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pmemory import __version__, MEMORY_PROTOCOL_VERSION, SYSTEM_NAME
from pmemory.config import Settings
from pmemory.errors import (
    AppError,
    ConflictError,
    ForbiddenError,
    RateLimitError,
    UnauthorizedError,
    ValidationError,
)
from pmemory.scope import (
    DomainScope,
    assert_memory_visible,
    assert_source_visible,
    assert_sources_visible,
    resolve_scope,
)
from pmemory.security import Principal, VALID_SCOPES
from pmemory.service import MemoryService
from pmemory.store import CATEGORIES, MEMORY_TYPES
from pmemory.timeutil import now_iso, now_utc, parse_time
from pmemory.workspace_paths import encode_workspace_header


LOGGER = logging.getLogger("pmemory")


class CandidateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    entity: str = Field(..., description="ACTIVE vocabulary entity in the target domain.")
    category: str = Field(
        ...,
        description=(
            "Fixed memory category. This is a candidate/key attribute, not a vocabulary dimension; "
            "a key term must be bound to the same category."
        ),
        json_schema_extra={"enum": list(CATEGORIES)},
    )
    key: str = Field(..., description="ACTIVE vocabulary key in the target domain.")
    value: str = Field(..., min_length=1, description="Durable memory text or one-line closeout result.")
    domain: str | None = Field(
        None,
        description="Optional explicit domain; omitted writes use the workspace binding or fail when unscoped.",
    )
    workspace: str | None = Field(
        None,
        description="Optional absolute workspace path used for longest-prefix domain resolution.",
    )
    type: str = Field(
        "INFERENCE",
        description="Memory type; closeout task/task_closeout_log entries are always stored as INFERENCE.",
        json_schema_extra={"enum": list(MEMORY_TYPES)},
    )
    detail: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Structured details. For closeout logs include date, status, summary, changes, "
            "verification, commits, deployment, pending and next_steps."
        ),
    )
    source_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    confidence: float = Field(0.7, ge=0.0, le=1.0)
    importance: float | None = Field(None, ge=0.0, le=1.0)
    supersedes: str | None = Field(None, description="Optional active memory id to supersede.")
    reason: str | None = None


def configure_logging(settings: Settings) -> None:
    settings.ensure_dirs()
    handler = logging.FileHandler(settings.logs_dir / "pmemory.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [handler]


class RateLimiter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(self, bucket: str, identity: str, limit: int) -> None:
        now = time.monotonic()
        key = (bucket, identity)
        queue = self._buckets[key]
        while queue and queue[0] <= now - self.settings.rate_window_seconds:
            queue.popleft()
        if len(queue) >= limit:
            raise RateLimitError(self.settings.rate_window_seconds)
        queue.append(now)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings)
    service = MemoryService(settings)
    limiter = RateLimiter(settings)
    limits = {
        "read": settings.rate_read,
        "write_candidate": settings.rate_write,
        "propose_term": settings.rate_write,
        "manage_memory": settings.rate_admin,
        "manage_vocabulary": settings.rate_admin,
        "admin": settings.rate_admin,
    }
    maintenance_stop = threading.Event()

    def maintenance_delay() -> float:
        interval = float(settings.maintenance_interval_seconds)
        last_run = service.store.get_meta("maintenance_last_run")
        if not last_run:
            return interval
        try:
            elapsed = (now_utc() - parse_time(last_run)).total_seconds()
        except AppError:
            return interval
        return max(0.0, interval - elapsed)

    def maintenance_loop() -> None:
        while not maintenance_stop.is_set():
            delay = maintenance_delay()
            if delay > 0 and maintenance_stop.wait(delay):
                return
            if maintenance_stop.is_set():
                return
            try:
                report = service.run_maintenance(
                    dry_run=False,
                    actor_id="system",
                    client_id="maintenance-scheduler",
                )
                LOGGER.info(
                    "P-Memory maintenance complete: merged=%s adjusted=%s",
                    report["consolidation"]["merged_count"],
                    report["evolution"]["adjusted_count"],
                )
            except ConflictError:
                LOGGER.info("P-Memory maintenance skipped: another run is active")
                if maintenance_stop.wait(5.0):
                    return
            except Exception:
                LOGGER.exception("P-Memory periodic maintenance failed")
                if maintenance_stop.wait(min(300.0, float(settings.maintenance_interval_seconds))):
                    return

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        LOGGER.info("P-Memory starting: version=%s db=%s", __version__, settings.db_path)
        maintenance_thread: threading.Thread | None = None
        if settings.maintenance_enabled:
            maintenance_thread = threading.Thread(
                target=maintenance_loop,
                name="pmemory-maintenance",
                daemon=True,
            )
            maintenance_thread.start()
        yield
        maintenance_stop.set()
        if maintenance_thread is not None:
            maintenance_thread.join(timeout=3.0)
        LOGGER.info("P-Memory stopping")

    app = FastAPI(
        title="P-Memory API",
        description="Auditable, cross-AI personal long-term memory service.",
        version=__version__,
        lifespan=lifespan,
    )

    def error_response(exc: AppError, request: Request) -> JSONResponse:
        try:
            service.store.audit(
                actor_id=getattr(request.state, "actor_id", "anonymous"),
                client_id=getattr(request.state, "client_id", request.headers.get("x-client-id", "unknown")),
                action=f"{request.method.lower()}:{request.url.path}",
                resource_type="http",
                resource_id=request.url.path,
                result="error",
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            )
        except Exception:
            LOGGER.exception("Failed to record error audit entry")
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
            headers=exc.headers,
        )

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        return error_response(exc, request)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "VALIDATION_ERROR", "message": "Invalid request.", "details": exc.errors()}},
        )

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable):
        started = time.monotonic()
        request.state.actor_id = "anonymous"
        identity = request.headers.get("x-forwarded-for", request.client.host if request.client else "unknown")
        request.state.rate_identity = identity.split(",")[0].strip()
        try:
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
                await parse_body(request)
            if len(await request.body()) > settings.max_body_bytes:
                raise ValidationError("Request body is too large.")
            response = await call_next(request)
        except AppError as exc:
            response = error_response(exc, request)
        except Exception as exc:
            LOGGER.exception("Unhandled request error")
            response = JSONResponse(
                status_code=500,
                content={"error": {"code": "INTERNAL_ERROR", "message": "Internal server error.", "details": None}},
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-PMemory-Version"] = __version__
        elapsed = round((time.monotonic() - started) * 1000, 2)
        response.headers["X-Response-Time-Ms"] = str(elapsed)
        context = getattr(request.state, "scope_context", None)
        if context is not None:
            response.headers["X-P-Memory-Scope-State"] = context.state
            if context.binding_domain:
                response.headers["X-P-Memory-Workspace-Binding"] = context.binding_domain
            if context.scope_domain:
                response.headers["X-P-Memory-Write-Domain"] = context.scope_domain
            if context.visible:
                response.headers["X-P-Memory-Visible-Domains"] = ",".join(context.visible)
            if context.workspace_path:
                response.headers["X-P-Memory-Workspace"] = encode_workspace_header(context.workspace_path)
        return response

    def principal(request: Request, scope: str = "read") -> Principal:
        raw_key = (
            request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            or request.headers.get("x-api-key", "").strip()
        )
        try:
            found = service.keys.authenticate(raw_key)
        except AppError:
            limiter.check("auth_fail", getattr(request.state, "rate_identity", "unknown"), settings.rate_auth_fail)
            raise
        if not found.has(scope):
            raise ForbiddenError(f"Scope '{scope}' is required for this operation.")
        limiter.check(scope, found.key_id, limits[scope])
        request.state.actor_id = found.key_id
        request.state.client_id = request.headers.get("x-client-id", found.client_id)
        return found


    def require_read(request: Request) -> Principal:
        return cached_principal(request, "read")

    def require_write_candidate(request: Request) -> Principal:
        return cached_principal(request, "write_candidate")

    def require_admin(request: Request) -> Principal:
        return cached_principal(request, "admin")

    def require_propose_term(request: Request) -> Principal:
        return cached_principal(request, "propose_term")

    def require_manage_memory(request: Request) -> Principal:
        return cached_principal(request, "manage_memory")

    def require_manage_vocabulary(request: Request) -> Principal:
        return cached_principal(request, "manage_vocabulary")

    def cached_principal(request: Request, scope: str) -> Principal:
        existing = getattr(request.state, "principal", None)
        if existing is not None:
            if not existing.has(scope):
                raise ForbiddenError(f"Scope '{scope}' is required for this operation.")
            return existing
        found = principal(request, scope)
        request.state.principal = found
        return found

    def body(request: Request) -> dict:
        return request.state.json_body

    async def parse_body(request: Request) -> None:
        raw = await request.body()
        if not raw:
            request.state.json_body = {}
            return
        if len(raw) > settings.max_body_bytes:
            raise ValidationError("Request body too large.")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError("Request body must be valid JSON.") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("Request body must be a JSON object.")
        request.state.json_body = parsed

    def client(request: Request, actor: Principal) -> str:
        explicit = str(request.headers.get("x-client-id", "")).strip()
        return explicit or actor.client_id

    def request_scope(request: Request, workspace: str | None = None) -> DomainScope:
        context = resolve_scope(service.store, request.headers, workspace)
        request.state.scope_context = context
        return context

    def _read_filters(
        request: Request,
        explicit_domain: Any,
        workspace: str | None = None,
    ) -> tuple[str | None, list[str] | None]:
        return request_scope(request, workspace).read_filter(explicit_domain)

    def _write_domain(request: Request, explicit_domain: Any, workspace: str | None = None) -> str:
        return request_scope(request, workspace).write_domain(explicit_domain)

    def _propose_domain(request: Request, explicit_domain: Any, workspace: str | None = None) -> str:
        return request_scope(request, workspace).propose_domain(explicit_domain)

    def _assert_memory_visible(
        request: Request,
        memory_id: str,
        workspace: str | None = None,
    ) -> None:
        assert_memory_visible(service.store, request_scope(request, workspace), memory_id)

    def _assert_source_visible(
        request: Request,
        source_id: str,
        workspace: str | None = None,
    ) -> None:
        assert_source_visible(service.store, request_scope(request, workspace), source_id)

    def _noop(_request: Request) -> None:
        return None

    app.state.service = service
    app.state.settings = settings

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "service": SYSTEM_NAME, "version": __version__}

    @app.get("/api/health")
    def health(_actor: Principal = Depends(require_read)):
        return service.store.health()

    @app.get("/api/bootstrap")
    def bootstrap(
        request: Request,
        compact_limit: int = 100,
        workspace: str | None = None,
        actor: Principal = Depends(require_read),
    ):
        return service.bootstrap(
            client(request, actor), actor, compact_limit=compact_limit,
            scope_context=request_scope(request, workspace),
            service_url=str(request.base_url).rstrip("/"),
        )

    @app.get("/api/scope")
    def get_scope(
        request: Request,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        return request_scope(request, workspace).snapshot()

    @app.get("/api/first-read")
    def first_read(
        request: Request,
        limit: int = 100,
        workspace: str | None = None,
        actor: Principal = Depends(require_read),
    ):
        return service.first_read(
            client(request, actor),
            limit,
            scope_context=request_scope(request, workspace),
        )

    @app.get("/api/workspaces")
    def list_workspaces(
        include_inactive: bool = False,
        _actor: Principal = Depends(require_manage_vocabulary),
    ):
        bindings = service.workspace_bindings(include_inactive=include_inactive)
        return {"count": len(bindings), "bindings": bindings}

    @app.post("/api/workspaces/bind")
    def bind_workspace(request: Request, actor: Principal = Depends(require_manage_vocabulary)):
        payload = body(request)
        workspace = str(payload.get("workspace") or "").strip()
        if not workspace:
            raise ValidationError("workspace is required.")
        return service.bind_workspace(
            workspace,
            str(payload.get("domain") or ""),
            domain_name=str(payload.get("domain_name") or payload.get("name") or ""),
            domain_description=str(payload.get("domain_description") or payload.get("description") or ""),
            force=bool(payload.get("force", False)),
            reason=str(payload.get("reason") or "Bound through REST"),
            actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    @app.post("/api/workspaces/unbind")
    def unbind_workspace(request: Request, actor: Principal = Depends(require_manage_vocabulary)):
        payload = body(request)
        workspace = str(payload.get("workspace") or "").strip()
        if not workspace:
            raise ValidationError("workspace is required.")
        return service.unbind_workspace(
            workspace,
            reason=str(payload.get("reason") or "Unbound via REST"),
            actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    def maintenance_domains(request: Request, workspace: str | None = None) -> list[str] | None:
        return request_scope(request, workspace).visible

    @app.get("/api/maintenance/status")
    def maintenance_status(
        request: Request,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        return service.maintenance_status(domains=maintenance_domains(request, workspace))

    @app.post("/api/maintenance/run")
    def run_maintenance(
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        return service.run_maintenance(
            dry_run=bool(payload.get("dry_run", True)),
            threshold=float(payload.get("threshold", 0.86)),
            domains=maintenance_domains(request, payload.get("workspace")),
            actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    @app.post("/api/maintenance/consolidate")
    def consolidate_memories(
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        return service.consolidate(
            dry_run=bool(payload.get("dry_run", True)),
            threshold=float(payload.get("threshold", 0.86)),
            domains=maintenance_domains(request, payload.get("workspace")),
            actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    @app.post("/api/maintenance/evolve")
    def evolve_memories(
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        return service.evolve(
            dry_run=bool(payload.get("dry_run", True)),
            domains=maintenance_domains(request, payload.get("workspace")),
            actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    @app.get("/api/instructions")
    def list_instructions(_actor: Principal = Depends(require_read)):
        docs = service.store.list_instruction_docs(include_content=False)
        return {"count": len(docs), "docs": docs}

    @app.get("/api/instructions/{doc_key}")
    def get_instruction(
        doc_key: str,
        request: Request,
        actor: Principal = Depends(require_read),
    ):
        return service.get_instruction(doc_key, client(request, actor))

    @app.put("/api/instructions/{doc_key}")
    def update_instruction(
        doc_key: str,
        request: Request,
        actor: Principal = Depends(require_admin),
    ):
        payload = body(request)
        return service.store.update_instruction_doc(
            doc_key,
            title=payload.get("title"),
            content=payload.get("content"),
            format=payload.get("format"),
            reason=str(payload.get("reason") or "Updated via REST"),
            actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    @app.get("/api/instructions/{doc_key}/history")
    def get_instruction_history(
        doc_key: str,
        include_content: bool = False,
        _actor: Principal = Depends(require_read),
    ):
        return {
            "doc_key": doc_key,
            "versions": service.store.instruction_history(doc_key, include_content=include_content),
        }

    @app.post("/api/clients/register")
    def register_client(request: Request, actor: Principal = Depends(require_read)):
        payload = body(request)
        result = service.store.register_client(
            client_id=str(payload.get("client_id") or client(request, actor)),
            client_version=str(payload.get("client_version") or ""),
            capabilities=list(payload.get("capabilities") or []),
        )
        service.store.audit(
            actor_id=actor.key_id, client_id=result["client_id"], action="client.register",
            resource_type="client", resource_id=result["client_id"], result="success", status_code=200,
        )
        return result

    @app.post("/api/memories/candidates")
    def add_candidate(
        payload: CandidateRequest,
        request: Request,
        actor: Principal = Depends(require_write_candidate),
    ):
        required = {
            "entity": payload.entity,
            "category": payload.category,
            "key": payload.key,
            "value": payload.value,
        }
        missing = [item for item, value in required.items() if not value]
        if missing:
            raise ValidationError(f"Missing required fields: {', '.join(missing)}")
        context = request_scope(request, payload.workspace)
        assert_sources_visible(service.store, context, payload.source_ids)
        if payload.supersedes:
            _assert_memory_visible(request, payload.supersedes, payload.workspace)
        result = service.store.add_candidate(
            domain=context.write_domain(payload.domain),
            entity=payload.entity, category=payload.category, key=payload.key,
            value=payload.value, memory_type=str(payload.type or "INFERENCE"),
            detail=dict(payload.detail or {}), source_ids=list(payload.source_ids or []),
            tags=list(payload.tags or []), confidence=float(payload.confidence),
            importance=payload.importance,
            supersedes=payload.supersedes,
            reason=str(payload.reason or "Candidate submitted by AI client"),
            actor_id=actor.key_id, client_id=client(request, actor),
            auto_register_terms=actor.has("manage_vocabulary"),
            workspace_path=context.workspace_path,
            workspace_key=context.workspace_key,
        )
        result["scope"] = context.snapshot()
        return result

    @app.post("/api/search")
    def search(request: Request, actor: Principal = Depends(require_read)):
        payload = body(request)
        domain, domains = _read_filters(request, payload.get("domain"), payload.get("workspace"))
        return service.store.search_memories(
            str(payload.get("query") or ""),
            domain=domain, domains=domains,
            category=payload.get("category"),
            memory_type=payload.get("type"),
            status=payload.get("status", "ACTIVE"),
            entity=payload.get("entity"),
            tag=payload.get("tag"),
            valid_from=payload.get("valid_from"),
            valid_until=payload.get("valid_until"),
            limit=min(int(payload.get("limit", 20)), 100),
            detail=bool(payload.get("detail", False)),
            record_usage=True,
        )

    @app.get("/api/memories")
    def list_memories(
        request: Request,
        domain: str | None = None,
        category: str | None = None,
        type: str | None = None,
        status: str | None = None,
        entity: str | None = None,
        tag: str | None = None,
        limit: int = 100,
        detail: bool = False,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        domain, domains = _read_filters(request, domain, workspace)
        return service.store.list_memories(
            domain=domain, domains=domains, category=category, memory_type=type, status=status,
            entity=entity, tag=tag,
            limit=min(limit, 500), detail=detail,
        )

    @app.get("/api/closeouts")
    def list_closeouts(
        request: Request,
        scope: Literal["visible", "all"] = "visible",
        domain: str | None = None,
        limit: int = 20,
        before: str | None = None,
        q: str | None = None,
        workspace: str | None = None,
        actor: Principal = Depends(require_read),
    ):
        context = request_scope(request, workspace)
        if scope == "all":
            if not actor.has("admin"):
                raise ForbiddenError(
                    "Cross-domain closeout timeline requires the admin scope; use scope=visible otherwise."
                )
            selected_domain = domain
            domains = None
        else:
            selected_domain, domains = context.read_filter(domain)
        result = service.store.list_closeout_entries(
            domain=selected_domain,
            domains=domains,
            limit=min(max(limit, 1), 200),
            before=before,
            query=q,
            detail=True,
        )
        result["scope_mode"] = scope
        result["read_only"] = True
        result["workspace_scope"] = context.snapshot()
        if scope == "all":
            service.store.audit(
                actor_id=actor.key_id,
                client_id=client(request, actor),
                action="closeout.timeline",
                resource_type="closeout",
                resource_id="all",
                result="success",
                status_code=200,
                detail={"scope": "all", "domain": selected_domain},
            )
        return result

    @app.get("/api/memories/{memory_id}")
    def get_memory(
        memory_id: str,
        request: Request,
        detail: bool = False,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        _assert_memory_visible(request, memory_id, workspace)
        result = service.store.get_memory(memory_id, detail=detail)
        service.store.record_usage([memory_id])
        return result

    @app.get("/api/memories/{memory_id}/detail")
    def get_memory_detail(
        memory_id: str,
        request: Request,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        _assert_memory_visible(request, memory_id, workspace)
        result = service.store.get_memory(memory_id, detail=True)
        service.store.record_usage([memory_id])
        return result

    @app.get("/api/memories/{memory_id}/history")
    def memory_history(
        memory_id: str,
        request: Request,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        _assert_memory_visible(request, memory_id, workspace)
        return service.store.history(memory_id)

    @app.get("/api/sources/{source_id}")
    def get_source(
        source_id: str,
        request: Request,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        _assert_source_visible(request, source_id, workspace)
        return service.store.get_source(source_id)

    @app.post("/api/sources")
    def create_source(request: Request, actor: Principal = Depends(require_write_candidate)):
        payload = body(request)
        domain = _write_domain(
            request, payload.get("domain"), payload.get("workspace")
        )
        return service.store.create_source(
            kind=str(payload.get("kind") or "message"), title=str(payload.get("title") or ""),
            content=str(payload.get("content") or ""), client_id=client(request, actor),
            domain=domain,
            actor_id=actor.key_id, metadata=dict(payload.get("metadata") or {}),
            captured_at=payload.get("captured_at"), redacted=bool(payload.get("redacted", True)),
        )

    @app.get("/api/sources")
    def list_sources(
        request: Request,
        limit: int = 100,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        context = request_scope(request, workspace)
        return service.store.list_sources(
            limit=min(max(limit, 1), 500),
            domains=context.visible,
        )

    @app.get("/api/vocabulary")
    def get_vocabulary(
        request: Request,
        domain: str | None = None,
        dimension: str | None = None,
        status: str = "ACTIVE",
        category: str | None = None,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        domain, domains = _read_filters(request, domain, workspace)
        return service.store.list_vocabulary(
            domain=domain, domains=domains, dimension=dimension, status=status, category=category
        )

    @app.get("/api/vocabulary/proposals")
    def list_vocabulary_proposals(
        request: Request,
        status: str = "PENDING",
        domain: str | None = None,
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        domain, domains = _read_filters(request, domain, workspace)
        return service.store.list_vocabulary(domain=domain, domains=domains, status=status)

    @app.post("/api/vocabulary/domains")
    def create_vocabulary_domain(request: Request, actor: Principal = Depends(require_manage_vocabulary)):
        payload = body(request)
        return service.store.create_domain(
            str(payload.get("domain") or payload.get("domain_id") or ""),
            name=str(payload.get("name") or ""),
            description=str(payload.get("description") or ""),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/vocabulary/proposals")
    def propose_vocabulary_term(request: Request, actor: Principal = Depends(require_propose_term)):
        payload = body(request)
        return service.store.propose_term(
            domain=_propose_domain(request, payload.get("domain"), payload.get("workspace")),
            dimension=str(payload.get("dimension") or ""),
            canonical_name=str(payload.get("canonical_name") or ""),
            category=payload.get("category"),
            definition=str(payload.get("definition") or ""),
            aliases=list(payload.get("aliases") or []),
            value_format=str(payload.get("value_format") or "text"),
            enum_values=list(payload.get("enum_values") or []),
            examples=list(payload.get("examples") or []),
            reason=str(payload.get("reason") or "REST vocabulary proposal"),
            domain_name=payload.get("domain_name"),
            domain_description=str(payload.get("domain_description") or ""),
            auto_approve=actor.has("manage_vocabulary"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/vocabulary/terms/{term_id}/approve")
    def approve_vocabulary_term(
        term_id: str, request: Request, actor: Principal = Depends(require_manage_vocabulary)
    ):
        payload = body(request)
        context = request_scope(request, payload.get("workspace"))
        if context.state != "unscoped":
            context.assert_domain_visible(str(service.store.get_term(term_id)["domain"]))
        return service.store.approve_term(
            term_id, actor_id=actor.key_id, client_id=client(request, actor),
            reason=str(payload.get("reason") or "Approved via REST"),
        )

    @app.post("/api/vocabulary/terms/{term_id}/reject")
    def reject_vocabulary_term(
        term_id: str, request: Request, actor: Principal = Depends(require_manage_vocabulary)
    ):
        payload = body(request)
        context = request_scope(request, payload.get("workspace"))
        if context.state != "unscoped":
            context.assert_domain_visible(str(service.store.get_term(term_id)["domain"]))
        return service.store.reject_term(
            term_id, actor_id=actor.key_id, client_id=client(request, actor),
            reason=str(payload.get("reason") or "Rejected via REST"),
        )

    @app.patch("/api/vocabulary/terms/{term_id}")
    def update_vocabulary_term(
        term_id: str, request: Request, actor: Principal = Depends(require_manage_vocabulary)
    ):
        payload = body(request)
        context = request_scope(request, payload.get("workspace"))
        if context.state != "unscoped":
            context.assert_domain_visible(str(service.store.get_term(term_id)["domain"]))
        changes: dict[str, Any] = {}
        if payload.get("canonical_name") is not None:
            changes["canonical_name"] = payload["canonical_name"]
        if payload.get("new_name") is not None:
            changes["canonical_name"] = payload["new_name"]
        for key in ("definition", "aliases", "category", "value_format", "enum_values", "examples"):
            if payload.get(key) is not None:
                changes[key] = payload[key]
        return service.store.update_term(
            term_id, changes=changes, reason=str(payload.get("reason") or "Updated via REST"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/vocabulary/terms/{term_id}/deprecate")
    def deprecate_vocabulary_term(
        term_id: str, request: Request, actor: Principal = Depends(require_manage_vocabulary)
    ):
        payload = body(request)
        context = request_scope(request, payload.get("workspace"))
        if context.state != "unscoped":
            context.assert_domain_visible(str(service.store.get_term(term_id)["domain"]))
        return service.store.deprecate_term(
            term_id, reason=str(payload.get("reason") or "Deprecated via REST"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/vocabulary/terms/{term_id}/merge")
    def merge_vocabulary_term(
        term_id: str, request: Request, actor: Principal = Depends(require_manage_vocabulary)
    ):
        payload = body(request)
        context = request_scope(request, payload.get("workspace"))
        target_term_id = str(payload.get("target_term_id") or payload.get("target") or "")
        if context.state != "unscoped":
            context.assert_domain_visible(str(service.store.get_term(term_id)["domain"]))
            context.assert_domain_visible(str(service.store.get_term(target_term_id)["domain"]))
        return service.store.merge_term(
            term_id, target_term_id,
            reason=str(payload.get("reason") or "Merged via REST"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.put("/api/memories/{memory_id}")
    def update_memory(
        memory_id: str,
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        _assert_memory_visible(request, memory_id, payload.get("workspace"))
        return service.store.update_memory(
            memory_id,
            value=payload.get("value"),
            detail=payload.get("detail"),
            reason=str(payload.get("reason") or "Administrative update"),
            actor_id=actor.key_id, client_id=client(request, actor),
            status=payload.get("status"), confidence=payload.get("confidence"),
            importance=payload.get("importance"), tags=payload.get("tags"),
        )

    @app.post("/api/memories/{memory_id}/restore")
    def restore_memory(
        memory_id: str,
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        _assert_memory_visible(request, memory_id, payload.get("workspace"))
        version = int(payload.get("version", 0))
        return service.store.restore_version(memory_id, version, actor.key_id, client(request, actor))

    @app.post("/api/memories/{memory_id}/reclassify")
    def reclassify_memory(
        memory_id: str,
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        workspace = payload.get("workspace")
        _assert_memory_visible(request, memory_id, workspace)
        reclassify_domain = (
            _write_domain(request, payload.get("domain"), workspace)
            if payload.get("domain") else None
        )
        return service.store.reclassify_memory(
            memory_id,
            entity=payload.get("entity"), category=payload.get("category"), key=payload.get("key"),
            domain=reclassify_domain, memory_type=payload.get("type"),
            reason=str(payload.get("reason") or "Administrative reclassify"),
            actor_id=actor.key_id, client_id=client(request, actor),
            auto_register_terms=actor.has("manage_vocabulary"),
        )

    @app.post("/api/memories/merge")
    def merge_memory(request: Request, actor: Principal = Depends(require_manage_memory)):
        payload = body(request)
        workspace = payload.get("workspace")
        _assert_memory_visible(request, str(payload.get("primary_id") or ""), workspace)
        _assert_memory_visible(request, str(payload.get("duplicate_id") or ""), workspace)
        return service.merge(
            str(payload.get("primary_id") or ""), str(payload.get("duplicate_id") or ""),
            reason=str(payload.get("reason") or "Administrative merge"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/memories/{memory_id}/archive")
    def archive_memory(
        memory_id: str,
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        _assert_memory_visible(request, memory_id, payload.get("workspace"))
        return service.archive(
            memory_id, status=str(payload.get("status") or "ARCHIVED"),
            reason=str(payload.get("reason") or "Administrative archive"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/conflicts")
    def create_conflict(request: Request, actor: Principal = Depends(require_write_candidate)):
        payload = body(request)
        context = request_scope(request, payload.get("workspace"))
        _assert_memory_visible(
            request,
            str(payload.get("memory_id") or ""),
            payload.get("workspace"),
        )
        assert_sources_visible(
            service.store,
            context,
            payload.get("proposed_sources") or [],
        )
        return service.store.create_conflict(
            str(payload.get("memory_id") or ""), str(payload.get("proposed_value") or ""),
            str(payload.get("reason") or ""), dict(payload.get("proposed_detail") or {}),
            list(payload.get("proposed_sources") or []),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.get("/api/conflicts")
    def list_conflicts(
        request: Request,
        status: str = "OPEN",
        workspace: str | None = None,
        _actor: Principal = Depends(require_read),
    ):
        context = request_scope(request, workspace)
        return service.store.list_conflicts(
            status=status,
            domains=context.visible,
        )

    @app.post("/api/conflicts/{conflict_id}/resolve")
    def resolve_conflict(
        conflict_id: str,
        request: Request,
        actor: Principal = Depends(require_manage_memory),
    ):
        payload = body(request)
        conflict = service.store.get_conflict(conflict_id)
        workspace = payload.get("workspace")
        _assert_memory_visible(
            request,
            str(conflict["memory_id"]),
            workspace,
        )
        assert_sources_visible(
            service.store,
            request_scope(request, workspace),
            conflict.get("proposed_sources") or [],
        )
        return service.store.resolve_conflict(
            conflict_id, resolution=str(payload.get("resolution") or ""), actor_id=actor.key_id,
            client_id=client(request, actor),
        )

    @app.delete("/api/memories/{memory_id}")
    def delete_memory(
        memory_id: str,
        request: Request,
        hard: bool = False,
        purge_sources: bool = False,
        reason: str = "",
        workspace: str | None = None,
        actor: Principal = Depends(require_manage_memory),
    ):
        _assert_memory_visible(request, memory_id, workspace)
        return service.store.delete_memory(
            memory_id, hard=hard, purge_sources=purge_sources, reason=reason,
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/memories/batch")
    def batch_update_memories(request: Request, actor: Principal = Depends(require_manage_memory)):
        payload = body(request)
        ids = payload.get("memory_ids") or payload.get("ids") or []
        if not isinstance(ids, list):
            raise ValidationError("memory_ids must be an array.")
        patch = payload.get("patch") or {}
        if not isinstance(patch, dict):
            raise ValidationError("patch must be an object.")
        workspace = payload.get("workspace")
        for memory_id in ids:
            _assert_memory_visible(request, str(memory_id), workspace)
        return service.store.batch_update(
            [str(item) for item in ids], patch=patch,
            reason=str(payload.get("reason") or "Administrative batch update"),
            actor_id=actor.key_id, client_id=client(request, actor),
        )

    @app.post("/api/admin/reindex")
    def reindex(request: Request, actor: Principal = Depends(require_admin)):
        return service.store.rebuild_index(actor_id=actor.key_id, client_id=client(request, actor))

    @app.get("/api/clients")
    def list_clients(_actor: Principal = Depends(require_admin)):
        return service.store.list_clients()

    @app.get("/api/audit")
    def list_audit(
        limit: int = 200,
        _actor: Principal = Depends(require_admin),
    ):
        return service.store.list_audit(limit=min(limit, 1000))

    @app.get("/api/keys")
    def list_keys(_actor: Principal = Depends(require_admin)):
        return service.keys.list_keys()

    @app.post("/api/keys")
    def issue_key(request: Request, actor: Principal = Depends(require_admin)):
        payload = body(request)
        raw_key, record = service.keys.issue(
            label=str(payload.get("label") or "Unlabeled key"),
            scopes=list(payload.get("scopes") or ["read"]),
            client_id=str(payload.get("client_id") or client(request, actor)),
        )
        service.store.audit(
            actor_id=actor.key_id, client_id=record["client_id"], action="key.issue", resource_type="key",
            resource_id=record["key_id"], result="success", status_code=201,
        )
        return {"key": raw_key, "record": record}

    @app.delete("/api/keys/{key_id}")
    def revoke_key(
        key_id: str,
        actor: Principal = Depends(require_admin),
    ):
        record = service.keys.revoke(key_id)
        service.store.audit(
            actor_id=actor.key_id, client_id=actor.client_id, action="key.revoke", resource_type="key",
            resource_id=key_id, result="success", status_code=200,
        )
        return record

    @app.post("/api/backup")
    def backup(_actor: Principal = Depends(require_admin)):
        return service.export_backup()

    @app.get("/api/backups")
    def list_backups(_actor: Principal = Depends(require_admin)):
        files = sorted(settings.backup_dir.glob("pmemory-*.sqlite3.enc"), key=lambda path: path.stat().st_mtime, reverse=True)
        return [
            {"file": str(path), "size": path.stat().st_size, "created_at": path.stat().st_mtime}
            for path in files
        ]

    @app.post("/api/backup/verify")
    def verify_backup(request: Request, actor: Principal = Depends(require_admin)):
        return service.verify_backup(str(body(request).get("file") or ""))

    @app.post("/api/backup/restore")
    def restore_backup(request: Request, actor: Principal = Depends(require_admin)):
        payload = body(request)
        result = service.restore_backup(
            str(payload.get("file") or ""), confirm_phrase=str(payload.get("confirm_phrase") or "")
        )
        service.store.audit(
            actor_id=actor.key_id, client_id=actor.client_id, action="backup.restore", resource_type="database",
            resource_id=settings.db_path.name, result="success", status_code=200, detail=result,
        )
        return result

    @app.get("/api/protocol")
    def protocol(_actor: Principal = Depends(require_read)):
        return {
            "system": SYSTEM_NAME, "version": __version__, "protocol_version": MEMORY_PROTOCOL_VERSION,
            "tools": service.bootstrap("protocol-inspection", compact_limit=1)["tools"],
        }

    @app.get("/mcp")
    def mcp_info():
        return {
            "name": "pmemory", "version": __version__, "protocol_version": MEMORY_PROTOCOL_VERSION,
            "transports": ["streamable-http"], "endpoints": ["/mcp", "/mcp/messages"],
            "stdio": "python -m pmemory.mcp_stdio",
        }

    @app.post("/mcp")
    @app.post("/mcp/messages")
    async def mcp_messages(request: Request):
        try:
            message = json.loads((await request.body()).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JSONResponse(status_code=400, content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        from pmemory.mcp import handle_message

        response = handle_message(
            service, message, request.headers,
            rate_limit=lambda scope, key_id: limiter.check(scope, key_id, limits[scope]),
        )
        if response is None:
            return JSONResponse(status_code=202, content={})
        return JSONResponse(content=response)

    return app

