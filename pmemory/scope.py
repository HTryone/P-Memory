from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from pmemory.errors import AppError, ForbiddenError, ValidationError
from pmemory.store import DEFAULT_DOMAIN, expand_visible_domains, normalize_domain
from pmemory.workspace_paths import (
    decode_workspace_header,
    normalize_workspace_path,
    suggest_workspace_domain,
)


WORKSPACE_HEADER = "x-p-memory-workspace"
DOMAIN_HEADER = "x-p-memory-domain"


def _header(headers: Mapping[str, Any] | Any, name: str) -> str:
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    if value:
        return str(value).strip()
    try:
        items = headers.items()
    except AttributeError:
        return ""
    lowered = name.casefold()
    for key, item in items:
        if str(key).casefold() == lowered and item:
            return str(item).strip()
    return ""


@dataclass(frozen=True)
class DomainScope:
    state: str
    scope_domain: str | None
    visible_domains: tuple[str, ...] | None
    default_domain: str | None
    workspace_path: str | None = None
    workspace_key: str | None = None
    workspace_source: str | None = None
    binding_domain: str | None = None
    candidate_domain: str | None = None
    explicit_domain: str | None = None

    @classmethod
    def legacy(cls, domain_scope: str | None = None) -> "DomainScope":
        scope = normalize_domain(domain_scope) if domain_scope else None
        if scope:
            return cls(
                state="explicit",
                scope_domain=scope,
                visible_domains=tuple(expand_visible_domains(scope) or (DEFAULT_DOMAIN,)),
                default_domain=scope,
                explicit_domain=scope,
            )
        return cls(
            state="unscoped",
            scope_domain=None,
            visible_domains=None,
            default_domain=None,
        )

    @property
    def scoped(self) -> bool:
        return self.state in {"bound", "explicit"}

    @property
    def visible(self) -> list[str] | None:
        return list(self.visible_domains) if self.visible_domains is not None else None

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "workspace_path": self.workspace_path,
            "workspace_key": self.workspace_key,
            "workspace_source": self.workspace_source,
            "binding_domain": self.binding_domain,
            "candidate_domain": self.candidate_domain,
            "explicit_domain": self.explicit_domain,
            "visible_domains": self.visible,
            "default_write_domain": self.scope_domain,
            "write_requires_explicit_domain": self.state in {"unbound", "unscoped"},
        }

    def _details(self, *, require_bind: bool = False) -> dict[str, Any]:
        details: dict[str, Any] = {
            "state": self.state,
            "workspace_path": self.workspace_path,
            "binding_domain": self.binding_domain,
            "candidate_domain": self.candidate_domain,
            "visible_domains": self.visible,
        }
        if self.workspace_path:
            suggested = self.candidate_domain or suggest_workspace_domain(self.workspace_path)
            details["suggested_tool"] = "memory_bind_workspace"
            details["suggested_arguments"] = {
                "workspace": self.workspace_path,
                "domain": suggested,
                "domain_name": suggested,
                "domain_description": f"Workspace {self.workspace_path}",
                "reason": "Bind workspace to its business domain",
            }
        elif require_bind:
            details["suggested_header"] = "X-P-Memory-Workspace: <URL-encoded absolute workspace path>"
        return details

    def require_workspace_unbound(self) -> None:
        raise AppError(
            "WORKSPACE_UNBOUND",
            "This workspace is not bound to a business domain. Bind it before business reads or writes; "
            "only explicitly targeted general memories are available while unbound.",
            409,
            self._details(require_bind=True),
        )

    def require_scope(self) -> None:
        raise AppError(
            "DOMAIN_SCOPE_REQUIRED",
            "A workspace binding or explicit domain is required. Implicit writes to general are no longer allowed.",
            409,
            self._details(require_bind=True),
        )

    def read_filter(self, explicit_domain: Any = None) -> tuple[str | None, list[str] | None]:
        explicit = str(explicit_domain or "").strip()
        chosen = normalize_domain(explicit) if explicit else None
        if self.state == "unscoped":
            return chosen, None
        visible = list(self.visible_domains or (DEFAULT_DOMAIN,))
        if self.state == "unbound":
            if chosen is None:
                return None, [DEFAULT_DOMAIN]
            if chosen != DEFAULT_DOMAIN:
                self.require_workspace_unbound()
            return chosen, None
        if chosen:
            if chosen not in visible:
                raise self.forbidden(chosen)
            return chosen, None
        return None, visible

    def write_domain(self, explicit_domain: Any = None) -> str:
        explicit = str(explicit_domain or "").strip()
        chosen = normalize_domain(explicit) if explicit else None
        if self.state == "unscoped":
            if chosen is None:
                self.require_scope()
            return chosen
        if self.state == "unbound":
            if chosen == DEFAULT_DOMAIN:
                return DEFAULT_DOMAIN
            self.require_workspace_unbound()
        visible = list(self.visible_domains or (DEFAULT_DOMAIN,))
        target = chosen or self.scope_domain
        if target is None:
            self.require_scope()
        if target not in visible:
            raise self.forbidden(target)
        return target

    def propose_domain(self, explicit_domain: Any = None) -> str:
        explicit = str(explicit_domain or "").strip()
        chosen = normalize_domain(explicit) if explicit else None
        if self.state == "unscoped":
            if chosen is None:
                self.require_scope()
            return chosen
        if self.state == "unbound":
            if chosen == DEFAULT_DOMAIN:
                return DEFAULT_DOMAIN
            self.require_workspace_unbound()
        visible = list(self.visible_domains or (DEFAULT_DOMAIN,))
        target = chosen or self.scope_domain
        if target is None:
            self.require_scope()
        if target not in visible:
            if self.state == "bound":
                raise AppError(
                    "WORKSPACE_ALREADY_BOUND",
                    f"Workspace is already bound to '{self.binding_domain}'. Rebind it with "
                    "memory_bind_workspace before proposing another business domain.",
                    409,
                    self._details(),
                )
            raise self.forbidden(target)
        return target

    def can_see_domain(self, domain: str) -> bool:
        chosen = normalize_domain(domain)
        if self.state == "unscoped":
            return True
        if self.state == "unbound":
            return chosen == DEFAULT_DOMAIN
        return chosen in set(self.visible_domains or (DEFAULT_DOMAIN,))

    def assert_domain_visible(self, domain: str) -> None:
        if not self.can_see_domain(domain):
            raise self.forbidden(domain)

    def forbidden(self, domain: str) -> ForbiddenError:
        visible = list(self.visible_domains or (DEFAULT_DOMAIN,))
        return ForbiddenError(
            f"Domain '{domain}' is outside the current workspace scope. "
            f"Visible domains: {', '.join(visible)}."
        )


def assert_memory_visible(store: Any, context: DomainScope, memory_id: str) -> None:
    if context.state == "unscoped":
        return
    memory = store.get_memory(memory_id, detail=False)
    context.assert_domain_visible(str(memory.get("domain") or ""))


def assert_source_visible(store: Any, context: DomainScope, source_id: str) -> None:
    if context.state == "unscoped":
        return
    domains = store.source_visibility_domains(source_id)
    if domains is None:
        return
    if not domains or not any(context.can_see_domain(domain) for domain in domains):
        raise ForbiddenError(f"Source '{source_id}' is outside the current workspace scope.")


def assert_sources_visible(
    store: Any,
    context: DomainScope,
    source_ids: Any,
) -> None:
    if context.state == "unscoped" or not source_ids:
        return
    for source_id in list(source_ids):
        assert_source_visible(store, context, str(source_id))


def resolve_scope(
    store: Any,
    headers: Mapping[str, Any] | Any,
    workspace_override: str | None = None,
) -> DomainScope:
    explicit_raw = _header(headers, DOMAIN_HEADER)
    explicit = normalize_domain(explicit_raw) if explicit_raw else None
    workspace_raw = str(workspace_override or "").strip()
    workspace_source: str | None = "tool_argument" if workspace_raw else None
    if not workspace_raw:
        workspace_header = _header(headers, WORKSPACE_HEADER)
        if workspace_header:
            workspace_raw = decode_workspace_header(workspace_header)
            workspace_source = "request_header"

    workspace_path: str | None = None
    workspace_key: str | None = None
    candidate: str | None = None
    binding: dict[str, Any] | None = None
    if workspace_raw:
        try:
            normalized = normalize_workspace_path(workspace_raw)
        except ValueError as exc:
            raise ValidationError(
                "workspace must be an absolute path (plain in tool arguments or URL-encoded in the header).",
                {"workspace": workspace_raw},
                code="WORKSPACE_INVALID",
            ) from exc
        workspace_path = str(normalized["path"])
        workspace_key = str(normalized["key"])
        candidate = suggest_workspace_domain(workspace_path)
        binding = store.find_workspace_binding(workspace_key)
        if binding is None and not explicit:
            existing_domains = {
                str(item["domain"]) for item in store.list_domains(include_pending=True)
            }
            candidate = suggest_workspace_domain(workspace_path, existing_domains)

    if explicit and binding and explicit != binding["domain"]:
        raise AppError(
            "WORKSPACE_DOMAIN_MISMATCH",
            f"Explicit domain '{explicit}' conflicts with workspace binding '{binding['domain']}'.",
            409,
            {
                "workspace_path": workspace_path,
                "explicit_domain": explicit,
                "binding_domain": binding["domain"],
            },
        )

    if binding:
        domain = str(binding["domain"])
        visible = tuple(expand_visible_domains(domain) or (DEFAULT_DOMAIN,))
        return DomainScope(
            state="bound",
            scope_domain=domain,
            visible_domains=visible,
            default_domain=domain,
            workspace_path=workspace_path,
            workspace_key=workspace_key,
            workspace_source=workspace_source,
            binding_domain=domain,
            candidate_domain=candidate,
            explicit_domain=explicit,
        )
    if explicit:
        visible = tuple(expand_visible_domains(explicit) or (DEFAULT_DOMAIN,))
        return DomainScope(
            state="explicit",
            scope_domain=explicit,
            visible_domains=visible,
            default_domain=explicit,
            workspace_path=workspace_path,
            workspace_key=workspace_key,
            workspace_source=workspace_source,
            candidate_domain=candidate,
            explicit_domain=explicit,
        )
    if workspace_path:
        return DomainScope(
            state="unbound",
            scope_domain=None,
            visible_domains=(DEFAULT_DOMAIN,),
            default_domain=None,
            workspace_path=workspace_path,
            workspace_key=workspace_key,
            workspace_source=workspace_source,
            candidate_domain=candidate,
        )
    return DomainScope(
        state="unscoped",
        scope_domain=None,
        visible_domains=None,
        default_domain=None,
    )
