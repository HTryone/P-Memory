from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import uvicorn

from pmemory.app import create_app
from pmemory.config import Settings
from pmemory.errors import AppError, NotFoundError, UnauthorizedError, ValidationError
from pmemory.service import MemoryService
from pmemory.workspace_paths import (
    decode_workspace_header,
    encode_workspace_header,
    normalize_workspace_path,
    suggest_workspace_domain,
    workspace_is_within,
)
from pmemory import __version__


ROOT = Path(__file__).resolve().parent.parent


def isolated_settings() -> Settings:
    temporary = Path(tempfile.mkdtemp(prefix="pmemory-test-"))
    return Settings.from_env(ROOT).with_overrides(
        root=temporary,
        data_dir=temporary / "data",
        backup_dir=temporary / "backups",
        secrets_dir=temporary / ".secrets",
        logs_dir=temporary / "logs",
        run_dir=temporary / "run",
        host="127.0.0.1",
    )


def launch_server(app) -> tuple[uvicorn.Server, threading.Thread, str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, f"http://127.0.0.1:{port}"


def test_direct_store_and_fts() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    source = service.store.create_source(
        kind="conversation", title="原始证据", content="用户明确说：我的远程桌面设备是 LineageOS 24。",
        client_id="test-client", actor_id="test-actor",
    )
    memory = service.store.add_memory(
        entity="user", category="DEVICES", key="device_rom", value="LineageOS 24",
        memory_type="FACT", status="ACTIVE", confidence=1.0, importance=0.8,
        detail={"raw": "远程桌面 ROM", "confirmed": True}, source_ids=[source["source_id"]],
        tags=["设备"], valid_from=None, valid_until=None, actor_id="test-actor", client_id="test-client",
    )
    assert memory["version"] == 1
    result = service.store.search_memories("LineageOS 设备 ROM", detail=True)
    assert result["count"] >= 1
    assert result["results"][0]["memory_id"] == memory["memory_id"]
    chinese = service.store.search_memories("远程桌面")
    assert chinese["count"] >= 1
    updated = service.store.update_memory(
        memory["memory_id"], value="LineageOS 25", detail={"raw": "已升级"},
        reason="用户纠正", actor_id="test-actor", client_id="test-client",
    )
    assert updated["version"] == 2
    history = service.store.history(memory["memory_id"])
    assert [item["version"] for item in history] == [1, 2]
    assert service.store.get_source(source["source_id"])["content"].startswith("用户明确说")
    restored = service.store.restore_version(memory["memory_id"], 1, "test-actor", "test-client")
    assert restored["value"] == "LineageOS 24"
    assert restored["version"] == 3
    assert service.store.health()["status"] == "healthy"


def test_http_auth_search_backup_restore() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, admin_record = service.keys.issue("admin", ["read", "write_candidate", "admin"], "test-admin")
    raw_read, _ = service.keys.issue("reader", ["read"], "test-reader")
    app = create_app(settings)

    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    headers = {"X-API-Key": raw_admin, "X-Client-Id": "http-test-client"}

    with httpx.Client(base_url=base, timeout=10.0) as client:
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.get("/").status_code == 404
        assert client.get("/static/admin.html").status_code == 404
        unauthorized = client.get("/api/health")
        assert unauthorized.status_code == 401
        bootstrap_response = client.get("/api/bootstrap", headers=headers)
        assert bootstrap_response.status_code == 200
        bootstrap = bootstrap_response.json()
        assert len(bootstrap["tools"]) == 23
        assert isinstance(bootstrap["compact_index"], list)
        assert bootstrap["global_instructions"]["doc_key"] == "global-memory"
        assert "memory_bootstrap" in bootstrap["global_instructions"]["text"]
        assert "任务收尾与日志（强制）" in bootstrap["global_instructions"]["text"]
        assert bootstrap["onboarding"]["first_connect_checklist"]
        assert bootstrap["onboarding"]["version"] == "1.5"
        assert bootstrap["onboarding"]["workflows"]["closeout_log"]
        assert bootstrap["onboarding"]["workflows"]["sync_global_rules"]
        assert any(rule.startswith("CLOSEOUT LOG") for rule in bootstrap["read_rules"])
        assert any(rule.startswith("GLOBAL RULE SELF-UPDATE") for rule in bootstrap["read_rules"])
        assert "全局规则自动更新" in bootstrap["global_instructions"]["text"]
        assert bootstrap["global_rules_sync"]["required"] is True
        assert bootstrap["global_rules_sync"]["version"] == bootstrap["global_instructions"]["version"]
        assert "--self-update" in bootstrap["global_rules_sync"]["command"]
        assert "--provision-key" in bootstrap["global_rules_sync"]["command"]
        assert f'--url "{base}"' in bootstrap["global_rules_sync"]["command"]
        assert "--key-file" in bootstrap["global_rules_sync"]["command"]
        assert bootstrap["vocabulary"]["default_domain"] is None
        assert {
            ("entity", "task"), ("key", "task_closeout_log"), ("tag", "日志")
        } <= {
            (term["dimension"], term["canonical_name"])
            for term in bootstrap["vocabulary"]["terms"]
            if term["domain"] == "general"
        }
        assert bootstrap["permissions"]["can"]["admin"] is True

        source = client.post(
            "/api/sources", headers=headers,
            json={
                "domain": "general", "kind": "conversation", "title": "证据",
                "content": "用户要求记住：常驻城市是上海，中文关键词检索必须准确。",
            },
        ).json()
        candidate = client.post(
            "/api/memories/candidates", headers=headers,
            json={
                "domain": "general", "entity": "user", "category": "USER_PROFILE",
                "key": "city", "value": "上海",
                "type": "FACT", "confidence": 1.0, "source_ids": [source["source_id"]], "tags": ["城市"],
            },
        ).json()
        memory_id = candidate["memory_id"]

        search = client.post(
            "/api/search", headers=headers,
            json={"query": "用户的常驻城市是哪里？", "limit": 10},
        ).json()
        assert search["count"] >= 1
        assert search["results"][0]["memory_id"] == memory_id

        detail = client.get(f"/api/memories/{memory_id}/detail", headers=headers).json()
        assert len(detail["source_ids"]) >= 1
        archived = client.get(f"/api/sources/{detail['source_ids'][0]}", headers=headers).json()
        assert "上海" in archived["content"]

        forbidden = client.put(
            f"/api/memories/{memory_id}", headers={"X-API-Key": raw_read},
            json={"value": "北京", "reason": "非法覆盖测试"},
        )
        assert forbidden.status_code == 403

        updated = client.put(
            f"/api/memories/{memory_id}", headers=headers,
            json={"value": "杭州市", "reason": "用户迁居纠正"},
        ).json()
        assert updated["version"] == 2
        history = client.get(f"/api/memories/{memory_id}/history", headers=headers).json()
        assert len(history) == 2

        conflict = client.post(
            "/api/conflicts", headers=headers,
            json={"memory_id": memory_id, "proposed_value": "苏州", "reason": "发现冲突"},
        ).json()
        assert client.get("/api/conflicts", headers=headers).json()[0]["conflict_id"] == conflict["conflict_id"]

        initialize = client.post(
            "/mcp/messages", headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        ).json()
        assert initialize["result"]["serverInfo"]["name"] == "pmemory"
        tools = client.post(
            "/mcp/messages", headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ).json()
        assert len(tools["result"]["tools"]) == 23
        mcp_search = client.post(
            "/mcp/messages", headers=headers,
            json={
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "memory_search", "arguments": {"query": "上海 城市"}},
            },
        ).json()
        assert "error" not in mcp_search
        assert mcp_search["result"]["isError"] is False

        backup = client.post("/api/backup", headers=headers, json={}).json()
        verify = client.post(
            "/api/backup/verify", headers=headers, json={"file": backup["backup_file"]}
        ).json()
        assert verify["valid"] is True

        restore_response = client.post(
            "/api/backup/restore", headers=headers,
            json={"file": backup["backup_file"], "confirm_phrase": "RESTORE OVERWRITE"},
        )
        assert restore_response.status_code == 200, restore_response.text
        restore = restore_response.json()
        assert restore["restored_database_sha256"] == backup["database_sha256"]
        after_response = client.get(f"/api/memories/{memory_id}", headers=headers)
        after = after_response.json()
        assert after_response.status_code == 200, after_response.text
        assert after["value"] == "杭州市"
        assert admin_record["key_id"]

    server.should_exit = True
    thread.join(timeout=5)


def test_candidate_dedupe_conflict_and_resolution() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    extra_source = store.create_source(
        kind="conversation", title="原始对话", content="用户明确说自己使用 VS Code，并偏好深色主题。",
        client_id="client-a", actor_id="actor-a",
    )
    first = store.add_candidate(
        entity="user", category="PREFERENCES", key="editor", value="VS Code",
        memory_type="PREFERENCE", detail={"theme": "dark"}, source_ids=[extra_source["source_id"]],
        tags=["工具"], confidence=1.0, reason="用户明确说明", actor_id="actor-a", client_id="client-a",
    )
    assert first["candidate_status"] == "CREATED"
    assert extra_source["source_id"] in first["source_ids"]
    assert len(first["source_ids"]) == 2

    duplicate = store.add_candidate(
        entity="user", category="PREFERENCES", key="editor", value="VS Code",
        memory_type="PREFERENCE", detail={"font_size": 14}, source_ids=[],
        tags=["编辑器"], confidence=1.0, reason="再次确认", actor_id="actor-b", client_id="client-b",
    )
    assert duplicate["candidate_status"] == "DUPLICATE_MERGED"
    assert duplicate["memory_id"] == first["memory_id"]
    assert duplicate["version"] == 2
    assert len(duplicate["source_ids"]) == 3
    assert duplicate["detail"]["theme"] == "dark"
    assert duplicate["detail"]["font_size"] == 14
    assert set(duplicate["tags"]) == {"工具", "编辑器"}

    conflict = store.add_candidate(
        entity="user", category="PREFERENCES", key="editor", value="JetBrains",
        memory_type="FACT", detail={"why": "用户说改用 JetBrains"}, source_ids=[],
        tags=["工具"], confidence=0.99, reason="与现有记忆冲突", actor_id="actor-b", client_id="client-b",
    )
    assert conflict["status"] == "CONFLICT"
    assert conflict["candidate_status"] == "CONFLICT_CREATED"
    assert conflict["memory_id"] == first["memory_id"]
    assert store.get_memory(first["memory_id"])["value"] == "VS Code"

    rejected = store.resolve_conflict(
        conflict["conflict"]["conflict_id"], resolution="reject", actor_id="admin", client_id="ui",
    )
    assert rejected["status"] == "REJECTED"
    assert store.get_memory(first["memory_id"])["value"] == "VS Code"

    conflict2 = store.add_candidate(
        entity="user", category="PREFERENCES", key="editor", value="JetBrains",
        memory_type="FACT", detail={"why": "用户明确纠正"}, source_ids=[],
        tags=["工具"], confidence=0.99, reason="用户明确纠正", actor_id="actor-b", client_id="client-b",
    )
    accepted = store.resolve_conflict(
        conflict2["conflict"]["conflict_id"], resolution="accept", actor_id="admin", client_id="ui",
    )
    assert accepted["status"] == "RESOLVED"
    memory = store.get_memory(first["memory_id"])
    assert memory["value"] == "JetBrains"
    assert memory["version"] == 3
    assert memory["detail"]["theme"] == "dark"
    assert memory["detail"]["why"] == "用户明确纠正"
    assert len(memory["source_ids"]) == 4
    events = [item["event"] for item in store.history(first["memory_id"])]
    assert events == ["ADD", "MERGE_SOURCE", "CONFLICT_ACCEPT"]

    low_confidence = store.add_candidate(
        entity="user", category="PREFERENCES", key="drink", value="tea",
        memory_type="FACT", detail={}, source_ids=[], tags=[], confidence=0.5,
        reason="低置信度推断", actor_id="actor-b", client_id="client-b",
    )
    assert low_confidence["type"] == "INFERENCE"


def test_closeout_log_appends_without_conflicts() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    bootstrap = service.bootstrap("closeout-test")
    workflow = " ".join(bootstrap["onboarding"]["workflows"]["closeout_log"])
    for expected in [
        "task_closeout_log", "APPENDED", "日志", "INFERENCE",
        "memory_propose_term", "PENDING", "local task/deployment/progress log files",
    ]:
        assert expected in workflow
    assert "系统运行规范" in bootstrap["global_instructions"]["text"]
    assert "不是用户偏好" in bootstrap["global_instructions"]["text"]
    assert "不另建本地任务" in bootstrap["global_instructions"]["text"]

    first = store.add_candidate(
        domain="general", entity="task", category="EVENTS", key="task_closeout_log",
        value="第一项收尾日志：规范已补齐", memory_type="FACT", confidence=0.96,
        detail={"date": "2026-12-19", "status": "completed", "verification": ["test pass"]},
        source_ids=[], tags=["部署"], reason="任务收尾系统规范",
        actor_id="closeout-actor", client_id="closeout-client",
    )
    assert first["candidate_status"] == "CREATED"
    assert first["type"] == "INFERENCE"
    assert "日志" in first["tags"]
    assert first["detail"]["entry_count"] == 1
    assert len(first["detail"]["entries"]) == 1
    assert first["closeout"]["domain"] == "general"
    assert first["closeout"]["memory_id"] == first["memory_id"]
    assert first["closeout"]["entry_index"] == 1
    assert first["closeout"]["logged_at"]

    second = store.add_candidate(
        domain="general", entity="task", category="EVENTS", key="task_closeout_log",
        value="第二项收尾日志：部署已验收", memory_type="INFERENCE", confidence=0.95,
        detail={"date": "2026-12-19", "status": "completed", "verification": ["e2e pass"]},
        source_ids=[], tags=["进度"], reason="任务收尾系统规范",
        actor_id="closeout-actor", client_id="closeout-client",
    )
    assert second["candidate_status"] == "APPENDED"
    assert second["memory_id"] == first["memory_id"]
    assert second["version"] == 2
    assert second["log_entry_count"] == 2
    assert second["detail"]["entry_count"] == 2
    assert second["closeout"]["domain"] == "general"
    assert second["closeout"]["memory_id"] == first["memory_id"]
    assert second["closeout"]["entry_index"] == 2
    assert second["closeout"]["log_version"] == second["version"]
    assert [entry["value"] for entry in second["detail"]["entries"]] == [
        "第一项收尾日志：规范已补齐", "第二项收尾日志：部署已验收",
    ]
    assert store.stats()["active_memory_count"] == 1
    assert store.stats()["open_conflicts"] == 0
    assert [item["event"] for item in store.history(first["memory_id"])] == ["ADD", "APPEND"]
    search = store.search_memories("第一项收尾日志", limit=10)
    assert search["count"] == 1 and search["results"][0]["memory_id"] == first["memory_id"]
    timeline = store.list_closeout_entries(domain="general", limit=10)
    assert timeline["count"] == 2 and timeline["has_more"] is False
    assert [entry["value"] for entry in timeline["entries"]] == [
        "第二项收尾日志：部署已验收", "第一项收尾日志：规范已补齐",
    ]
    assert {entry["domain"] for entry in timeline["entries"]} == {"general"}
    assert {entry["memory_id"] for entry in timeline["entries"]} == {first["memory_id"]}
    assert all(entry["entry_id"] and entry["logged_at"] for entry in timeline["entries"])
    store.connection().execute("DELETE FROM closeout_entries")
    store.connection().commit()
    store.initialize()
    backfilled = store.list_closeout_entries(domain="general", limit=10)
    assert backfilled["count"] == 2
    assert [entry["value"] for entry in backfilled["entries"]] == [
        "第二项收尾日志：部署已验收", "第一项收尾日志：规范已补齐",
    ]

    store.ensure_domain(
        "newlogdomain", name="新日志域", description="验证新业务域自动获得核心日志词条",
        auto_create=True, actor_id="closeout-actor", client_id="closeout-client",
    )
    new_terms = {
        (term["dimension"], term["canonical_name"])
        for term in store.list_vocabulary(status="ACTIVE", domain="newlogdomain")["terms"]
    }
    assert {("entity", "task"), ("key", "task_closeout_log"), ("tag", "日志")} <= new_terms
    general_terms = {
        (term["dimension"], term["canonical_name"]): term
        for term in store.list_vocabulary(status="ACTIVE", domain="general")["terms"]
    }
    core_log_key = general_terms[("key", "task_closeout_log")]
    _expect_code(
        "VALIDATION_ERROR",
        lambda: store.deprecate_term(
            core_log_key["term_id"], reason="must remain core",
            actor_id="test-actor", client_id="test-client",
        ),
    )
    _expect_code(
        "VALIDATION_ERROR",
        lambda: store.update_term(
            core_log_key["term_id"], changes={"canonical_name": "renamed_log"},
            reason="must remain core", actor_id="test-actor", client_id="test-client",
        ),
    )


def test_closeout_timeline_http_scope_and_openapi_schema() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue(
        "timeline-admin", ["read", "write_candidate", "manage_vocabulary", "admin"], "timeline-admin"
    )
    raw_reader, _ = service.keys.issue("timeline-reader", ["read"], "timeline-reader")
    app = create_app(settings)
    server, thread, base = launch_server(app)
    headers = {"X-API-Key": raw_admin, "X-Client-Id": "timeline-client"}
    reader_headers = {"X-API-Key": raw_reader, "X-Client-Id": "timeline-reader"}
    alpha = r"C:\P-Memory-Timeline\alpha"
    beta = r"C:\P-Memory-Timeline\beta"
    try:
        with httpx.Client(base_url=base, timeout=10.0) as client:
            for workspace, domain in ((alpha, "alpha"), (beta, "beta")):
                bound = client.post(
                    "/api/workspaces/bind",
                    headers=headers,
                    json={
                        "workspace": workspace,
                        "domain": domain,
                        "domain_name": domain,
                        "domain_description": f"{domain} timeline test",
                    },
                )
                assert bound.status_code == 200
            first = client.post(
                "/api/memories/candidates",
                headers=headers,
                json={
                    "workspace": alpha,
                    "entity": "task",
                    "category": "EVENTS",
                    "key": "task_closeout_log",
                    "value": "alpha 第一条任务",
                    "detail": {"status": "completed", "date": "2026-12-19"},
                    "tags": ["日志"],
                },
            )
            assert first.status_code == 200
            first_payload = first.json()
            assert first_payload["scope"]["binding_domain"] == "alpha"
            assert first_payload["scope"]["default_write_domain"] == "alpha"
            assert first_payload["closeout"]["domain"] == "alpha"
            assert first_payload["closeout"]["memory_id"] == first_payload["memory_id"]
            assert first_payload["closeout"]["logged_at"]
            assert first.headers["x-p-memory-workspace-binding"] == "alpha"
            assert first.headers["x-p-memory-write-domain"] == "alpha"

            second = client.post(
                "/api/memories/candidates",
                headers=headers,
                json={
                    "workspace": beta,
                    "entity": "task",
                    "category": "EVENTS",
                    "key": "task_closeout_log",
                    "value": "beta 第一条任务",
                    "detail": {"status": "completed", "date": "2026-12-19"},
                    "tags": ["日志"],
                },
            )
            assert second.status_code == 200
            assert second.json()["closeout"]["domain"] == "beta"

            resolved = client.get("/api/scope", headers=headers, params={"workspace": alpha}).json()
            assert resolved["workspace_path"] == alpha
            assert resolved["binding_domain"] == "alpha"
            assert resolved["default_write_domain"] == "alpha"

            visible = client.get(
                "/api/closeouts", headers=reader_headers, params={"workspace": alpha, "limit": 20}
            )
            assert visible.status_code == 200
            visible_payload = visible.json()
            assert visible_payload["scope_mode"] == "visible"
            assert visible_payload["read_only"] is True
            assert {entry["domain"] for entry in visible_payload["entries"]} == {"alpha"}

            forbidden = client.get(
                "/api/closeouts", headers=reader_headers, params={"scope": "all", "limit": 20}
            )
            assert forbidden.status_code == 403
            timeline = client.get(
                "/api/closeouts", headers=headers, params={"scope": "all", "limit": 20}
            )
            assert timeline.status_code == 200
            timeline_payload = timeline.json()
            assert timeline_payload["scope_mode"] == "all"
            assert timeline_payload["count"] == 2
            assert {entry["domain"] for entry in timeline_payload["entries"]} == {"alpha", "beta"}
            for entry in timeline_payload["entries"]:
                assert entry["memory_id"] and entry["entry_id"]
                assert entry["logged_at"] and entry["log_version"] == 1
            paged = client.get(
                "/api/closeouts",
                headers=headers,
                params={"scope": "all", "limit": 1},
            ).json()
            assert paged["count"] == 1 and paged["has_more"] is True and paged["next_before"]

            def mcp_call(name: str, arguments: dict) -> tuple[bool, object]:
                response = client.post(
                    "/mcp/messages",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                )
                assert response.status_code == 200, response.text
                result = response.json()["result"]
                return bool(result.get("isError")), json.loads(result["content"][0]["text"])

            mcp_error, mcp_scope = mcp_call("memory_get_scope", {"workspace": alpha})
            assert mcp_error is False and mcp_scope["binding_domain"] == "alpha"
            mcp_error, mcp_timeline = mcp_call(
                "memory_closeout_timeline",
                {"scope": "all", "limit": 20},
            )
            assert mcp_error is False
            assert mcp_timeline["count"] == 2
            assert {entry["domain"] for entry in mcp_timeline["entries"]} == {"alpha", "beta"}

            openapi = client.get("/openapi.json").json()
            request_body = openapi["paths"]["/api/memories/candidates"]["post"]["requestBody"]
            schema_ref = request_body["content"]["application/json"]["schema"]["$ref"]
            schema_name = schema_ref.rsplit("/", 1)[-1]
            candidate_schema = openapi["components"]["schemas"][schema_name]
            assert "USER_PROFILE" in candidate_schema["properties"]["category"]["enum"]
            assert "EVENTS" in candidate_schema["properties"]["category"]["enum"]
            assert "/api/closeouts" in openapi["paths"]
            assert "/api/scope" in openapi["paths"]
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_merge_delete_batch_and_reindex() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    first_source = store.create_source(
        kind="conversation", title="来源一", content="用户使用 Python 开发。",
        client_id="client-a", actor_id="actor-a",
    )
    second_source = store.create_source(
        kind="conversation", title="来源二", content="用户使用 Python 3 开发工具。",
        client_id="client-b", actor_id="actor-b",
    )
    first = store.add_memory(
        entity="user", category="TECHNICAL", key="language", value="Python", memory_type="FACT",
        status="ACTIVE", confidence=1.0, importance=0.6, detail={"note": "主语言"},
        source_ids=[first_source["source_id"]], tags=["Dev"], valid_from=None, valid_until=None,
        actor_id="actor-a", client_id="client-a",
    )
    second = store.add_memory(
        entity="user", category="TECHNICAL", key="language_copy", value="Python 3", memory_type="FACT",
        status="ACTIVE", confidence=0.9, importance=0.4, detail={"extra": True},
        source_ids=[second_source["source_id"]], tags=["coding"], valid_from=None, valid_until=None,
        actor_id="actor-b", client_id="client-b",
    )
    merged = service.merge(
        first["memory_id"], second["memory_id"], reason="合并重复语言记忆",
        actor_id="admin", client_id="ui",
    )
    assert set(merged["primary"]["source_ids"]) == {first_source["source_id"], second_source["source_id"]}
    assert merged["primary"]["detail"]["merged_from"] == [second["memory_id"]]
    assert "dev" in merged["primary"]["tags"] and "coding" in merged["primary"]["tags"]
    assert merged["archived_duplicate"]["status"] == "ARCHIVED"
    assert [item["event"] for item in store.history(second["memory_id"])][-1] == "UPDATE"

    restored = store.restore_version(second["memory_id"], 1, "admin", "ui")
    assert restored["status"] == "ACTIVE"
    assert restored["value"] == "Python 3"

    soft_deleted = store.delete_memory(
        second["memory_id"], hard=False, reason="用户要求删除", actor_id="admin", client_id="ui",
    )
    assert soft_deleted["status"] == "DELETED"
    assert soft_deleted["deleted"] is True
    assert store.search_memories("Python", status="ACTIVE")["count"] == 1

    third_source = store.create_source(
        kind="manual", title="待彻底删除", content="彻底删除测试来源",
        client_id="admin", actor_id="admin",
    )
    third = store.add_memory(
        entity="user", category="EPISODES", key="temp_secret", value="TempSecretKeyword",
        memory_type="FACT", status="ACTIVE", confidence=1.0, importance=0.5, detail={},
        source_ids=[third_source["source_id"]], tags=[], valid_from=None, valid_until=None,
        actor_id="admin", client_id="ui",
    )
    fourth = store.add_memory(
        entity="user", category="PENDING_TASKS", key="task_a", value="整理备份",
        memory_type="GOAL", status="ACTIVE", confidence=0.8, importance=0.5, detail={},
        source_ids=[], tags=[], valid_from=None, valid_until=None, actor_id="admin", client_id="ui",
    )
    fifth = store.add_memory(
        entity="user", category="PENDING_TASKS", key="task_b", value="检查索引",
        memory_type="GOAL", status="ACTIVE", confidence=0.8, importance=0.5, detail={},
        source_ids=[], tags=[], valid_from=None, valid_until=None, actor_id="admin", client_id="ui",
    )
    batch = store.batch_update(
        [fourth["memory_id"], fifth["memory_id"], "mem_missing"],
        patch={"tags": ["Batch Tag"], "confidence": 0.9}, reason="批量整理",
        actor_id="admin", client_id="ui",
    )
    assert batch["updated_count"] == 2
    assert batch["error_count"] == 1
    assert all(item["tags"] == ["batch-tag"] and item["confidence"] == 0.9 for item in batch["updated"])

    health = store.rebuild_index(actor_id="admin", client_id="ui")
    assert health["status"] == "healthy" and health["fts5"] == "ok"
    assert store.search_memories("Python 主语言")["count"] >= 1
    assert store.search_memories("TempSecretKeyword")["count"] == 1

    purged = store.delete_memory(
        third["memory_id"], hard=True, purge_sources=True, reason="用户要求物理删除",
        actor_id="admin", client_id="ui",
    )
    assert purged["hard"] is True
    assert third_source["source_id"] in purged["purged_sources"]
    assert store.search_memories("TempSecretKeyword")["count"] == 0
    for loader, argument in ((store.get_memory, third["memory_id"]), (store.get_source, third_source["source_id"])):
        try:
            loader(argument)
            raise AssertionError("resource should have been purged")
        except NotFoundError:
            pass


def test_rate_limit_and_request_validation() -> None:
    settings = isolated_settings().with_overrides(
        rate_read=2, rate_write=2, rate_admin=2, rate_auth_fail=2, rate_window_seconds=60,
    )
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue("admin", ["read", "write_candidate", "admin"], "test-admin")
    app = create_app(settings)
    server, thread, base = launch_server(app)
    headers = {"X-API-Key": raw_admin, "X-Client-Id": "rate-limit-client"}
    try:
        with httpx.Client(base_url=base, timeout=10.0) as client:
            malformed = client.post("/api/sources", headers=headers, content="{not-json")
            assert malformed.status_code == 422, malformed.text
            assert malformed.json()["error"]["code"] == "VALIDATION_ERROR"
            assert client.get("/api/health", headers=headers).status_code == 200
            assert client.get("/api/health", headers=headers).status_code == 200
            limited = client.get("/api/health", headers=headers)
            assert limited.status_code == 429, limited.text
            assert limited.json()["error"]["code"] == "RATE_LIMITED"
            assert limited.headers.get("Retry-After") == "60"
            assert client.get("/api/health", headers={"X-API-Key": "pm_invalid"}).status_code == 401
            assert client.get("/api/health", headers={"X-API-Key": "pm_invalid"}).status_code == 401
            assert client.get("/api/health", headers={"X-API-Key": "pm_invalid"}).status_code == 429
            mcp_parse = client.post("/mcp/messages", content="{not-json")
            assert mcp_parse.status_code == 400
            assert mcp_parse.json()["error"]["code"] == -32700
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_mcp_stdio_two_clients_and_permissions() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue("admin", ["read", "write_candidate", "admin"], "admin-client")
    raw_a, record_a = service.keys.issue("ai-a", ["read", "write_candidate"], "ai-client-a")
    raw_b, _ = service.keys.issue("ai-b", ["read", "write_candidate"], "ai-client-b")
    raw_read, _ = service.keys.issue("reader", ["read"], "reader-client")
    app = create_app(settings)
    server, thread, base = launch_server(app)
    processes: list[subprocess.Popen] = []

    def spawn(api_key: str, client_id: str) -> subprocess.Popen:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONIOENCODING"] = "utf-8"
        env["PMEMORY_URL"] = base
        env["PMEMORY_API_KEY"] = api_key
        env["PMEMORY_CLIENT_ID"] = client_id
        process = subprocess.Popen(
            [sys.executable, "-m", "pmemory.mcp_stdio"],
            cwd=str(ROOT), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        processes.append(process)
        return process

    def rpc(process: subprocess.Popen, payload: dict) -> dict:
        process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
        assert line, process.stderr.read()
        return json.loads(line)

    def tool_result(response: dict) -> tuple[bool, object]:
        result = response["result"]
        payload = json.loads(result["content"][0]["text"])
        return bool(result.get("isError")), payload

    try:
        client_a = spawn(raw_a, "ai-client-a")
        client_b = spawn(raw_b, "ai-client-b")
        client_reader = spawn(raw_read, "reader-client")

        initialized = rpc(client_a, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test-a", "version": "1.0"}},
        })
        assert initialized["result"]["serverInfo"]["name"] == "pmemory"
        tools = rpc(client_a, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert len(tools["result"]["tools"]) == 23
        bootstrap = rpc(client_a, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "memory_bootstrap", "arguments": {}},
        })
        is_error, bootstrap_payload = tool_result(bootstrap)
        assert is_error is False and bootstrap_payload["system"] == "P-Memory"
        assert len(bootstrap_payload["tools"]) == 23
        assert bootstrap_payload["onboarding"]["workflows"]["write_memory"]
        assert bootstrap_payload["onboarding"]["workflows"]["closeout_log"]
        assert bootstrap_payload["onboarding"]["workflows"]["sync_global_rules"]
        assert any(rule.startswith("CLOSEOUT LOG") for rule in bootstrap_payload["read_rules"])
        assert any(rule.startswith("GLOBAL RULE SELF-UPDATE") for rule in bootstrap_payload["read_rules"])
        assert bootstrap_payload["global_rules_sync"]["required"] is True
        assert bootstrap_payload["vocabulary"]["default_domain"] is None
        assert isinstance(bootstrap_payload["compact_index"], list)
        assert bootstrap_payload["global_instructions"]["text"].count("ai-client-a") >= 1
        instruction_error, instruction_doc = tool_result(rpc(client_a, {
            "jsonrpc": "2.0", "id": 23, "method": "tools/call",
            "params": {"name": "memory_get_instruction", "arguments": {"doc_key": "client-onboarding"}},
        }))
        assert instruction_error is False and instruction_doc["doc_key"] == "client-onboarding"
        registered_a = rpc(client_a, {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "memory_register_client", "arguments": {
                "client_id": "ai-client-a", "client_version": "1.0", "capabilities": ["tools"],
            }},
        })
        assert tool_result(registered_a)[0] is False
        candidate_response = rpc(client_a, {
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "memory_add_candidate", "arguments": {
                "domain": "general", "entity": "user", "category": "DEVICES", "key": "tablet_os",
                "value": "Redmi Pad SE 红米平板", "type": "FACT", "confidence": 1.0,
                "detail": {"note": "用户明确说明的设备"}, "tags": ["设备"], "reason": "用户明确说明",
            }},
        })
        error_flag, candidate = tool_result(candidate_response)
        assert error_flag is True and candidate["error"]["code"] == "VOCABULARY_TERM_REQUIRED"
        assert candidate["error"]["details"]["suggested_tool"] == "memory_propose_term"
        proposal_response = rpc(client_a, {
            "jsonrpc": "2.0", "id": 21, "method": "tools/call",
            "params": {"name": "memory_propose_term", "arguments": {
                "domain": "general", "dimension": "key", "category": "DEVICES",
                "canonical_name": "tablet_os", "definition": "Tablet operating system",
                "aliases": ["tablet_firmware"], "value_format": "text",
                "examples": ["Redmi Pad SE"], "reason": "AI needs a reusable device key",
            }},
        })
        proposal_error, proposal = tool_result(proposal_response)
        assert proposal_error is False and proposal["status"] == "PENDING"
        assert proposal["canonical_name"] == "tablet_os"
        admin_headers = {"X-API-Key": raw_admin, "X-Client-Id": "admin-client"}
        with httpx.Client(base_url=base, timeout=10.0) as review_client:
            approved = review_client.post(
                f"/api/vocabulary/terms/{proposal['term_id']}/approve",
                headers=admin_headers, json={"reason": "approved in test"},
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["status"] == "ACTIVE"
        candidate_response = rpc(client_a, {
            "jsonrpc": "2.0", "id": 22, "method": "tools/call",
            "params": {"name": "memory_add_candidate", "arguments": {
                "domain": "general", "entity": "user", "category": "DEVICES", "key": "tablet_firmware",
                "value": "Redmi Pad SE 红米平板", "type": "FACT", "confidence": 1.0,
                "detail": {"note": "用户明确说明的设备"}, "tags": ["设备"], "reason": "用户明确说明",
            }},
        })
        error_flag, candidate = tool_result(candidate_response)
        assert error_flag is False and candidate["candidate_status"] == "CREATED"
        assert candidate["key"] == "tablet_os"
        memory_id = candidate["memory_id"]

        initialized_b = rpc(client_b, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test-b", "version": "1.0"}},
        })
        assert initialized_b["result"]["serverInfo"]["name"] == "pmemory"
        rpc(client_b, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "memory_register_client", "arguments": {
                "client_id": "ai-client-b", "client_version": "2.0", "capabilities": ["tools", "resources"],
            }},
        })
        search_response = rpc(client_b, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "memory_search", "arguments": {"query": "红米平板设备"}},
        })
        search_error, search_payload = tool_result(search_response)
        assert search_error is False
        assert search_payload["count"] >= 1
        assert search_payload["results"][0]["memory_id"] == memory_id
        recent_response = rpc(client_b, {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "memory_get_recent", "arguments": {"limit": 10}},
        })
        recent_error, recent = tool_result(recent_response)
        assert recent_error is False and recent[0]["memory_id"] == memory_id

        denied_write = rpc(client_reader, {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "memory_add_candidate", "arguments": {
                "entity": "user", "category": "DEVICES", "key": "x", "value": "y",
            }},
        })
        denied_error, denied_payload = tool_result(denied_write)
        assert denied_error is True and denied_payload["error"]["code"] == "FORBIDDEN"
        allowed_read = rpc(client_reader, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "memory_search", "arguments": {"query": "红米平板"}},
        })
        allowed_error, allowed_payload = tool_result(allowed_read)
        assert allowed_error is False and allowed_payload["count"] >= 1

        with httpx.Client(base_url=base, timeout=10.0) as client:
            clients = client.get("/api/clients", headers=admin_headers).json()
            client_ids = {item["client_id"]: item for item in clients}
            assert client_ids["ai-client-a"]["registered"] is True
            assert client_ids["ai-client-b"]["registered"] is True
            assert client_ids["ai-client-b"]["capabilities"] == ["tools", "resources"]
            revoked = client.delete(f"/api/keys/{record_a['key_id']}", headers=admin_headers)
            assert revoked.status_code == 200
        revoked_call = rpc(client_a, {
            "jsonrpc": "2.0", "id": 6, "method": "tools/call",
            "params": {"name": "memory_health", "arguments": {}},
        })
        revoked_error, revoked_payload = tool_result(revoked_call)
        assert revoked_error is True and revoked_payload["error"]["code"] == "UNAUTHORIZED"
    finally:
        for process in processes:
            try:
                if process.stdin:
                    process.stdin.close()
                process.wait(timeout=5)
            except Exception:
                process.kill()
        server.should_exit = True
        thread.join(timeout=5)


def test_business_domain_scope_and_new_domain_flow() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue("admin", ["read", "write_candidate", "admin"], "admin-client")
    raw_scoped, _ = service.keys.issue("relay-agent", ["read", "write_candidate"], "relay-agent")
    raw_new, _ = service.keys.issue("payment-agent", ["read", "write_candidate"], "payment-agent")
    app = create_app(settings)
    server, thread, base = launch_server(app)
    try:
        admin_headers = {"X-API-Key": raw_admin, "X-Client-Id": "admin-client"}
        scoped_headers = {
            "X-API-Key": raw_scoped, "X-Client-Id": "relay-agent", "X-P-Memory-Domain": "relay",
        }
        new_headers = {
            "X-API-Key": raw_new, "X-Client-Id": "payment-agent", "X-P-Memory-Domain": "payment",
        }
        with httpx.Client(base_url=base, timeout=10.0) as client:
            for domain, name in (
                ("relay", "中转业务"), ("infra", "服务器调优"),
            ):
                created = client.post(
                    "/api/vocabulary/domains", headers=admin_headers,
                    json={"domain": domain, "name": name, "description": f"{name} domain"},
                )
                assert created.status_code == 200, created.text
            for domain, dimension, name, category in (
                ("general", "entity", "user", None),
                ("general", "key", "shared_note", "PREFERENCES"),
                ("general", "key", "shared_note_2", "PREFERENCES"),
                ("relay", "entity", "gost", None),
                ("relay", "key", "port_roles", "CONFIGURATION"),
                ("relay", "key", "relay_note", "CONFIGURATION"),
                ("infra", "entity", "sss", None),
                ("infra", "key", "zram_note", "TECHNICAL"),
            ):
                payload = {
                    "domain": domain, "dimension": dimension, "canonical_name": name,
                    "definition": f"{name} term", "reason": "test vocabulary",
                }
                if category:
                    payload["category"] = category
                proposed = client.post("/api/vocabulary/proposals", headers=admin_headers, json=payload)
                assert proposed.status_code == 200, proposed.text
                assert proposed.json()["status"] == "ACTIVE"

            def add_memory(domain: str, entity: str, category: str, key: str, value: str) -> str:
                response = client.post("/api/memories/candidates", headers=admin_headers, json={
                    "domain": domain, "entity": entity, "category": category, "key": key,
                    "value": value, "type": "FACT", "confidence": 1.0, "reason": "domain scope test",
                })
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["candidate_status"] == "CREATED", body
                return body["memory_id"]

            general_id = add_memory("general", "user", "PREFERENCES", "shared_note", "隔离关键词 共享偏好")
            relay_id = add_memory("relay", "gost", "CONFIGURATION", "port_roles", "隔离关键词 中转端口")
            infra_id = add_memory("infra", "sss", "TECHNICAL", "zram_note", "隔离关键词 调优参数")

            def mcp_call(headers: dict, name: str, arguments: dict, request_id: int = 1) -> tuple[bool, object]:
                response = client.post("/mcp/messages", headers=headers, json={
                    "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                })
                assert response.status_code == 200, response.text
                result = response.json()["result"]
                payload = json.loads(result["content"][0]["text"])
                return bool(result.get("isError")), payload

            initialized = client.post("/mcp/messages", headers=scoped_headers, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "scope-test", "version": "1.0"}},
            })
            assert initialized.status_code == 200, initialized.text
            assert "relay" in initialized.json()["result"]["instructions"]

            error_flag, bootstrap = mcp_call(scoped_headers, "memory_bootstrap", {})
            assert error_flag is False
            assert bootstrap["domain_scope"]["scoped"] is True
            assert bootstrap["domain_scope"]["default_domain"] == "relay"
            assert bootstrap["domain_scope"]["visible_domains"] == ["relay", "general"]
            assert bootstrap["default_domain"] == "relay"
            assert bootstrap["vocabulary"]["default_domain"] == "relay"
            assert {item["domain"] for item in bootstrap["vocabulary"]["domains"]} == {"relay", "general"}
            assert {item["domain"] for item in bootstrap["vocabulary"]["terms"]} <= {"relay", "general"}
            compact_ids = {item["memory_id"] for item in bootstrap["compact_index"]}
            assert general_id in compact_ids and relay_id in compact_ids and infra_id not in compact_ids

            error_flag, scoped_search = mcp_call(scoped_headers, "memory_search", {"query": "隔离关键词"})
            assert error_flag is False
            found_ids = {item["memory_id"] for item in scoped_search["results"]}
            assert general_id in found_ids and relay_id in found_ids and infra_id not in found_ids

            error_flag, denied = mcp_call(scoped_headers, "memory_search", {"query": "隔离关键词", "domain": "infra"})
            assert error_flag is True and denied["error"]["code"] == "FORBIDDEN"
            error_flag, general_search = mcp_call(
                scoped_headers, "memory_search", {"query": "隔离关键词", "domain": "general"}
            )
            assert error_flag is False
            assert {item["memory_id"] for item in general_search["results"]} == {general_id}

            error_flag, recent = mcp_call(scoped_headers, "memory_get_recent", {"limit": 50})
            assert error_flag is False
            recent_ids = {item["memory_id"] for item in recent}
            assert general_id in recent_ids and relay_id in recent_ids and infra_id not in recent_ids
            error_flag, denied = mcp_call(scoped_headers, "memory_get_detail", {"memory_id": infra_id})
            assert error_flag is True and denied["error"]["code"] == "FORBIDDEN"

            error_flag, written = mcp_call(scoped_headers, "memory_add_candidate", {
                "entity": "gost", "category": "CONFIGURATION", "key": "relay_note",
                "value": "作用域默认写入中转域", "type": "FACT", "confidence": 1.0,
                "reason": "scope default write",
            })
            assert error_flag is False and written["candidate_status"] == "CREATED"
            assert written["domain"] == "relay"
            error_flag, denied = mcp_call(scoped_headers, "memory_add_candidate", {
                "domain": "infra", "entity": "sss", "category": "TECHNICAL", "key": "zram_note",
                "value": "越权写入", "type": "FACT", "confidence": 1.0, "reason": "scope denied",
            })
            assert error_flag is True and denied["error"]["code"] == "FORBIDDEN"
            error_flag, general_write = mcp_call(scoped_headers, "memory_add_candidate", {
                "domain": "general", "entity": "user", "category": "PREFERENCES", "key": "shared_note_2",
                "value": "作用域显式写入通用域", "type": "FACT", "confidence": 1.0,
                "reason": "scope explicit general write",
            })
            assert error_flag is False and general_write["candidate_status"] == "CREATED"
            assert general_write["domain"] == "general"

            rest_bootstrap = client.get("/api/bootstrap", headers=scoped_headers)
            assert rest_bootstrap.status_code == 200, rest_bootstrap.text
            rest_payload = rest_bootstrap.json()
            assert rest_payload["domain_scope"]["default_domain"] == "relay"
            rest_ids = {item["memory_id"] for item in rest_payload["compact_index"]}
            assert infra_id not in rest_ids and relay_id in rest_ids
            rest_search = client.post(
                "/api/search", headers=scoped_headers, json={"query": "隔离关键词"}
            )
            assert rest_search.status_code == 200, rest_search.text
            assert {item["memory_id"] for item in rest_search.json()["results"]} == {general_id, relay_id}

            unscoped_bootstrap = client.get("/api/bootstrap", headers=admin_headers).json()
            assert unscoped_bootstrap["domain_scope"]["scoped"] is False
            unscoped_compact = {item["memory_id"] for item in unscoped_bootstrap["compact_index"]}
            assert {general_id, relay_id, infra_id} <= unscoped_compact
            assert {"general", "relay", "infra"} <= {
                item["domain"] for item in unscoped_bootstrap["vocabulary"]["domains"]
            }

            error_flag, new_bootstrap = mcp_call(new_headers, "memory_bootstrap", {})
            assert error_flag is False
            assert new_bootstrap["domain_scope"]["scoped"] is True
            assert new_bootstrap["domain_scope"]["default_domain"] == "payment"
            assert new_bootstrap["domain_scope"]["visible_domains"] == ["payment", "general"]
            assert "payment" not in {
                item["domain"] for item in new_bootstrap["vocabulary"]["domains"]
            }

            error_flag, proposed_entity = mcp_call(new_headers, "memory_propose_term", {
                "domain": "payment", "domain_name": "支付业务",
                "domain_description": "支付与结算业务", "dimension": "entity",
                "canonical_name": "payment", "definition": "支付业务对象",
                "reason": "new business domain proposal",
            })
            assert error_flag is False and proposed_entity["status"] == "PENDING"
            assert proposed_entity["domain_status"] == "PENDING"
            assert proposed_entity["domain_proposed"] is True
            error_flag, proposed_key = mcp_call(new_headers, "memory_propose_term", {
                "domain": "payment", "dimension": "key", "category": "CONFIGURATION",
                "canonical_name": "payment_note", "definition": "支付配置说明",
                "reason": "new business domain proposal",
            })
            assert error_flag is False and proposed_key["status"] == "PENDING"
            assert proposed_key["domain_status"] == "PENDING"

            pending = client.get("/api/vocabulary?status=PENDING", headers=admin_headers)
            assert pending.status_code == 200, pending.text
            pending_payload = pending.json()
            assert "payment" in {item["domain"] for item in pending_payload["domains"]}
            pending_term_ids = {item["term_id"] for item in pending_payload["terms"]}
            assert {proposed_entity["term_id"], proposed_key["term_id"]} <= pending_term_ids
            admin_bootstrap = client.get("/api/bootstrap", headers=admin_headers).json()
            assert "payment" not in {
                item["domain"] for item in admin_bootstrap["vocabulary"]["domains"]
            }

            approved_entity = client.post(
                f"/api/vocabulary/terms/{proposed_entity['term_id']}/approve",
                headers=admin_headers, json={"reason": "activate new business domain"},
            )
            assert approved_entity.status_code == 200, approved_entity.text
            assert approved_entity.json()["status"] == "ACTIVE"
            assert approved_entity.json().get("domain_activated") is True
            approved_key = client.post(
                f"/api/vocabulary/terms/{proposed_key['term_id']}/approve",
                headers=admin_headers, json={"reason": "approve second term"},
            )
            assert approved_key.status_code == 200, approved_key.text
            error_flag, new_bootstrap_active = mcp_call(new_headers, "memory_bootstrap", {})
            assert error_flag is False
            assert "payment" in {
                item["domain"] for item in new_bootstrap_active["vocabulary"]["domains"]
            }
            error_flag, new_write = mcp_call(new_headers, "memory_add_candidate", {
                "entity": "payment", "category": "CONFIGURATION", "key": "payment_note",
                "value": "新业务默认写入支付域", "type": "FACT", "confidence": 1.0,
                "reason": "new business write",
            })
            assert error_flag is False and new_write["candidate_status"] == "CREATED"
            assert new_write["domain"] == "payment"
            error_flag, cross = mcp_call(new_headers, "memory_add_candidate", {
                "domain": "relay", "entity": "gost", "category": "CONFIGURATION", "key": "relay_note",
                "value": "新业务越权写中转", "type": "FACT", "confidence": 1.0, "reason": "denied",
            })
            assert error_flag is True and cross["error"]["code"] == "FORBIDDEN"

        env = os.environ.copy()
        env.update({
            "PYTHONPATH": str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "PMEMORY_URL": base, "PMEMORY_API_KEY": raw_scoped,
            "PMEMORY_CLIENT_ID": "relay-agent", "PMEMORY_DOMAIN": "relay",
        })
        process = subprocess.Popen(
            [sys.executable, "-m", "pmemory.mcp_stdio"],
            cwd=str(ROOT), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        try:
            process.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "memory_bootstrap", "arguments": {}},
            }) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            assert line, process.stderr.read()
            response = json.loads(line)
            result = response["result"]
            bridge_payload = json.loads(result["content"][0]["text"])
            assert bridge_payload["domain_scope"]["scoped"] is True
            assert bridge_payload["domain_scope"]["default_domain"] == "relay"
        finally:
            try:
                if process.stdin:
                    process.stdin.close()
                process.wait(timeout=5)
            except Exception:
                process.kill()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_workspace_binding_isolation_and_paths() -> None:
    win = normalize_workspace_path("d:/PERCA/Project/")
    assert win["path"] == r"d:\PERCA\Project"
    assert win["key"] == r"d:\perca\project"
    chinese_path = r"D:\项目\路径"
    chinese_header = encode_workspace_header(chinese_path)
    assert decode_workspace_header(chinese_header) == chinese_path
    assert workspace_is_within(r"d:\perca\s\3hub", r"d:\perca\s", "\\")
    assert not workspace_is_within(r"d:\perca\s2", r"d:\perca\s", "\\")
    assert suggest_workspace_domain(r"D:\perca\S") == "perca-s"
    assert suggest_workspace_domain(r"D:\general") == "workspace-general"
    assert suggest_workspace_domain(r"D:\orgA\api", {"api"}) == "orga-api"
    assert suggest_workspace_domain(r"D:\orgB\api", {"api", "orga-api"}) == "orgb-api"
    unc = normalize_workspace_path("//Server/Share/Folder/")
    assert unc["path"] == r"\\Server\Share\Folder"
    assert unc["key"] == r"\\server\share\folder"
    assert unc["separator"] == "\\" and unc["windows"] is True

    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue("admin", ["read", "write_candidate", "admin"], "workspace-admin")
    raw_writer, _ = service.keys.issue(
        "writer", ["read", "write_candidate"], "workspace-writer"
    )
    app = create_app(settings)
    server, thread, base = launch_server(app)
    processes: list[subprocess.Popen] = []

    def spawn_stdio(cwd: str, *, domain: str = "") -> subprocess.Popen:
        env = os.environ.copy()
        env.update({
            "PYTHONPATH": str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "PMEMORY_URL": base,
            "PMEMORY_API_KEY": raw_admin,
            "PMEMORY_CLIENT_ID": "workspace-stdio",
        })
        for name in ("PMEMORY_DOMAIN", "PMEMORY_DEFAULT_DOMAIN", "PMEMORY_WORKSPACE"):
            env.pop(name, None)
        if domain:
            env["PMEMORY_DOMAIN"] = domain
        process = subprocess.Popen(
            [sys.executable, "-m", "pmemory.mcp_stdio"],
            cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        processes.append(process)
        return process

    def stdio_tool(process: subprocess.Popen, name: str, arguments: dict, request_id: int = 1):
        process.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }, ensure_ascii=False) + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
        assert line, process.stderr.read()
        result = json.loads(line)["result"]
        return bool(result.get("isError")), json.loads(result["content"][0]["text"])

    try:
        admin_headers = {"X-API-Key": raw_admin, "X-Client-Id": "workspace-admin"}
        writer_headers = {"X-API-Key": raw_writer, "X-Client-Id": "workspace-writer"}
        relay_root = r"C:\P-Memory-Test\Relay"
        relay_child = relay_root + r"\Child"
        relay_deep = relay_child + r"\Deep"
        relay_similar = r"C:\P-Memory-Test\Relay2"
        override_workspace = r"C:\P-Memory-Test\Override"

        with httpx.Client(base_url=base, timeout=15.0) as client:
            unscoped_source = client.post("/api/sources", headers=admin_headers, json={
                "kind": "manual", "title": "no scope", "content": "no domain source",
            })
            assert unscoped_source.status_code == 409, unscoped_source.text
            assert unscoped_source.json()["error"]["code"] == "DOMAIN_SCOPE_REQUIRED"

            for domain, name in (("relay", "中转业务"), ("infra", "基础设施")):
                created = client.post("/api/vocabulary/domains", headers=admin_headers, json={
                    "domain": domain, "name": name, "description": f"{name} domain",
                })
                assert created.status_code == 200, created.text

            def add_memory(domain: str, key: str, value: str, workspace: str | None = None) -> dict:
                payload = {
                    "entity": key, "category": "CONFIGURATION", "key": key,
                    "value": value, "type": "FACT", "confidence": 1.0,
                    "reason": "workspace isolation test",
                }
                if domain:
                    payload["domain"] = domain
                if workspace:
                    payload["workspace"] = workspace
                response = client.post(
                    "/api/memories/candidates", headers=admin_headers, json=payload
                )
                assert response.status_code == 200, response.text
                return response.json()

            general_id = add_memory("general", "shared_note", "隔离令牌 通用")["memory_id"]
            relay_id = add_memory("relay", "relay_note", "隔离令牌 中转")["memory_id"]
            infra_id = add_memory("infra", "infra_note", "隔离令牌 基础设施")["memory_id"]
            cross_merge = client.post("/api/memories/merge", headers=admin_headers, json={
                "primary_id": general_id, "duplicate_id": relay_id,
                "reason": "cross-domain merge must be rejected",
            })
            assert cross_merge.status_code == 409, cross_merge.text
            assert cross_merge.json()["error"]["code"] == "CROSS_DOMAIN_MERGE_FORBIDDEN"

            unbound_boot = client.get(
                "/api/bootstrap", headers=admin_headers, params={"workspace": relay_similar}
            )
            assert unbound_boot.status_code == 200, unbound_boot.text
            unbound_scope = unbound_boot.json()["domain_scope"]
            assert unbound_scope["state"] == "unbound" and unbound_scope["scoped"] is False
            assert unbound_scope["default_domain"] is None
            assert unbound_scope["visible_domains"] == ["general"]
            assert unbound_scope["workspace"]["path"] == relay_similar
            assert unbound_scope["workspace"]["source"] == "tool_argument"

            blocked = client.post("/api/memories/candidates", headers=writer_headers, json={
                "workspace": relay_similar, "entity": "shared_note", "category": "PREFERENCES",
                "key": "shared_note", "value": "不能隐式写 general",
            })
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["error"]["code"] == "WORKSPACE_UNBOUND"
            scoped_blocked = client.post("/api/memories/candidates", headers=writer_headers, json={
                "workspace": relay_similar, "domain": "relay", "entity": "relay_note",
                "category": "CONFIGURATION", "key": "relay_note", "value": "不能越级绑定",
            })
            assert scoped_blocked.status_code == 409, scoped_blocked.text
            assert scoped_blocked.json()["error"]["code"] == "WORKSPACE_UNBOUND"

            general_write = add_memory(
                "general", "shared_note_2", "隔离令牌 显式通用写入", workspace=relay_similar
            )
            assert general_write["domain"] == "general"
            unbound_search = client.post("/api/search", headers=admin_headers, json={
                "workspace": relay_similar, "query": "隔离令牌", "limit": 20,
            })
            assert unbound_search.status_code == 200, unbound_search.text
            unbound_ids = {
                item["memory_id"] for item in unbound_search.json()["results"]
            }
            assert unbound_ids == {general_id, general_write["memory_id"]}, unbound_search.json()
            assert client.post("/api/search", headers=admin_headers, json={
                "workspace": relay_similar, "domain": "relay", "query": "隔离令牌",
            }).json()["error"]["code"] == "WORKSPACE_UNBOUND"
            assert client.get(
                f"/api/memories/{relay_id}", headers=admin_headers,
                params={"workspace": relay_similar},
            ).status_code == 403

            no_scope = client.post("/api/memories/candidates", headers=writer_headers, json={
                "entity": "shared_note", "category": "PREFERENCES", "key": "shared_note",
                "value": "没有作用域",
            })
            assert no_scope.status_code == 409, no_scope.text
            assert no_scope.json()["error"]["code"] == "DOMAIN_SCOPE_REQUIRED"

            general_bind = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": relay_root, "domain": "general",
            })
            assert general_bind.json()["error"]["code"] == "WORKSPACE_GENERAL_FORBIDDEN"
            relative_bind = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": "relative/path", "domain": "orphan-domain",
                "domain_name": "不应残留的业务域",
            })
            assert relative_bind.json()["error"]["code"] == "WORKSPACE_INVALID"
            orphan_domains = client.get(
                "/api/vocabulary", headers=admin_headers, params={"status": "ALL"}
            ).json()["domains"]
            assert "orphan-domain" not in {item["domain"] for item in orphan_domains}
            forbidden_bind = client.post("/api/workspaces/bind", headers=writer_headers, json={
                "workspace": relay_root, "domain": "relay",
            })
            assert forbidden_bind.status_code == 403

            relay_bound = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": relay_root, "domain": "relay", "reason": "seed relay workspace",
            })
            assert relay_bound.status_code == 200, relay_bound.text
            assert relay_bound.json()["domain"] == "relay"
            assert relay_bound.json()["domain_created"] is False
            failed_rebind = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": relay_root, "domain": "beta", "domain_name": "不应残留的改绑域",
            })
            assert failed_rebind.status_code == 409, failed_rebind.text
            assert failed_rebind.json()["error"]["code"] == "WORKSPACE_ALREADY_BOUND"
            domains_after_rebind = client.get(
                "/api/vocabulary", headers=admin_headers, params={"status": "ALL"}
            ).json()["domains"]
            assert "beta" not in {item["domain"] for item in domains_after_rebind}
            audit = client.get("/api/audit", headers=admin_headers, params={"limit": 50}).json()
            relay_audit = next(
                item for item in audit
                if item["action"] == "workspace.bind" and item["detail"].get("domain") == "relay"
            )
            assert relay_audit["detail"]["reason"] == "seed relay workspace"
            child_bound = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": relay_child, "domain": "nested",
                "domain_name": "嵌套业务", "domain_description": "按最长路径隔离的业务",
            })
            assert child_bound.status_code == 200, child_bound.text
            assert child_bound.json()["domain_created"] is True

            longest_boot = client.get(
                "/api/bootstrap", headers=admin_headers, params={"workspace": relay_deep}
            ).json()
            assert longest_boot["domain_scope"]["state"] == "bound"
            assert longest_boot["domain_scope"]["default_domain"] == "nested"
            assert longest_boot["domain_scope"]["visible_domains"] == ["nested", "general"]
            assert longest_boot["domain_scope"]["workspace"]["binding"] == "nested"
            assert {
                item["domain"] for item in longest_boot["domain_scope"]["available_domains"]
            } == {"nested", "general"}

            normalized_boot = client.get(
                "/api/bootstrap", headers=admin_headers,
                params={"workspace": "c:/p-memory-test/relay/child/deep/"},
            ).json()
            assert normalized_boot["domain_scope"]["workspace"]["binding"] == "nested"
            boundary_boot = client.get(
                "/api/bootstrap", headers=admin_headers, params={"workspace": relay_similar}
            ).json()
            assert boundary_boot["domain_scope"]["state"] == "unbound"
            chinese_boot = client.get("/api/bootstrap", headers={
                **admin_headers, "X-P-Memory-Workspace": chinese_header,
            }).json()
            assert chinese_boot["domain_scope"]["workspace"]["path"] == chinese_path
            assert chinese_boot["domain_scope"]["state"] == "unbound"

            relay_boot = client.get(
                "/api/bootstrap", headers=admin_headers, params={"workspace": relay_root}
            ).json()
            assert relay_boot["domain_scope"]["default_domain"] == "relay"
            assert {
                item["memory_id"] for item in relay_boot["compact_index"]
            } <= {general_id, relay_id, general_write["memory_id"]}
            assert infra_id not in {
                item["memory_id"] for item in relay_boot["compact_index"]
            }
            relay_search = client.post("/api/search", headers=admin_headers, json={
                "workspace": relay_root, "query": "隔离令牌", "limit": 20,
            }).json()
            found_ids = {item["memory_id"] for item in relay_search["results"]}
            assert general_id in found_ids and relay_id in found_ids and infra_id not in found_ids
            collision_boot = client.get(
                "/api/bootstrap", headers=admin_headers,
                params={"workspace": r"C:\Elsewhere\relay"},
            ).json()
            assert collision_boot["domain_scope"]["state"] == "unbound"
            assert (
                collision_boot["domain_scope"]["workspace"]["candidate_domain"]
                == "elsewhere-relay"
            )

            relay_source = client.post("/api/sources", headers=admin_headers, json={
                "domain": "relay", "kind": "manual", "title": "relay evidence",
                "content": "relay-only evidence token",
            }).json()
            infra_source = client.post("/api/sources", headers=admin_headers, json={
                "domain": "infra", "kind": "manual", "title": "infra evidence",
                "content": "infra-only evidence token",
            }).json()
            assert client.get(
                f"/api/sources/{relay_source['source_id']}", headers=admin_headers,
                params={"workspace": relay_root},
            ).status_code == 200
            assert client.get(
                f"/api/sources/{infra_source['source_id']}", headers=admin_headers,
                params={"workspace": relay_root},
            ).status_code == 403
            visible_sources = client.get(
                "/api/sources", headers=admin_headers, params={"workspace": relay_root},
            ).json()
            visible_source_ids = {item["source_id"] for item in visible_sources}
            assert relay_source["source_id"] in visible_source_ids
            assert infra_source["source_id"] not in visible_source_ids

            default_relay = add_memory("", "relay_default", "默认落域", workspace=relay_root)
            assert default_relay["domain"] == "relay"
            assert client.post("/api/memories/candidates", headers=admin_headers, json={
                "workspace": relay_root, "domain": "infra", "entity": "infra_note",
                "category": "CONFIGURATION", "key": "infra_note", "value": "跨域拒绝",
            }).json()["error"]["code"] == "FORBIDDEN"
            cross_source = client.post(
                "/api/memories/candidates", headers=admin_headers,
                json={
                    "workspace": relay_root, "entity": "relay_source_note",
                    "category": "CONFIGURATION", "key": "relay_source_note",
                    "value": "不能引用其他业务来源",
                    "source_ids": [infra_source["source_id"]],
                },
            )
            assert cross_source.status_code == 403, cross_source.text
            cross_supersede = client.post(
                "/api/memories/candidates", headers=admin_headers,
                json={
                    "workspace": relay_root, "entity": "relay_replace",
                    "category": "CONFIGURATION", "key": "relay_replace",
                    "value": "不能替代其他业务记忆",
                    "supersedes": infra_id,
                },
            )
            assert cross_supersede.status_code == 403, cross_supersede.text

            visible_memory_count = app.state.service.store.connection().execute(
                "SELECT COUNT(*) FROM memories WHERE status='ACTIVE' AND domain IN ('relay','general')"
            ).fetchone()[0]
            scoped_evolution = client.post(
                "/api/maintenance/evolve", headers=admin_headers,
                json={"workspace": relay_root, "dry_run": True},
            ).json()
            assert scoped_evolution["scanned"] == visible_memory_count

            explicit_headers = {**admin_headers, "X-P-Memory-Domain": "infra"}
            explicit_boot = client.get("/api/bootstrap", headers=explicit_headers).json()
            assert explicit_boot["domain_scope"]["state"] == "explicit"
            assert explicit_boot["domain_scope"]["default_domain"] == "infra"
            mismatch = client.get("/api/bootstrap", headers={
                **explicit_headers,
                "X-P-Memory-Workspace": encode_workspace_header(relay_root),
            })
            assert mismatch.status_code == 409, mismatch.text
            assert mismatch.json()["error"]["code"] == "WORKSPACE_DOMAIN_MISMATCH"
            matched = client.get("/api/bootstrap", headers={
                **admin_headers,
                "X-P-Memory-Domain": "relay",
                "X-P-Memory-Workspace": encode_workspace_header(relay_root),
            }).json()
            assert matched["domain_scope"]["state"] == "bound"
            assert matched["domain_scope"]["default_domain"] == "relay"

            def mcp_call(name: str, arguments: dict, headers: dict | None = None):
                response = client.post("/mcp/messages", headers=headers or admin_headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                })
                assert response.status_code == 200, response.text
                result = response.json()["result"]
                return bool(result.get("isError")), json.loads(result["content"][0]["text"])

            tool_workspace = r"C:\P-Memory-Test\MCP Tool"
            tool_headers = {
                **admin_headers,
                "X-P-Memory-Workspace": encode_workspace_header(tool_workspace),
            }
            error_flag, mcp_unbound = mcp_call("memory_bootstrap", {}, tool_headers)
            assert error_flag is False and mcp_unbound["domain_scope"]["state"] == "unbound"
            error_flag, mcp_bound = mcp_call("memory_bind_workspace", {
                "domain": "mcptool", "domain_name": "MCP 工具业务",
                "domain_description": "由 MCP 自动创建", "reason": "zero-touch binding",
            }, tool_headers)
            assert error_flag is False and mcp_bound["domain"] == "mcptool"
            assert mcp_bound["domain_created"] is True
            error_flag, mcp_boot = mcp_call("memory_bootstrap", {}, tool_headers)
            assert error_flag is False
            assert mcp_boot["domain_scope"]["state"] == "bound"
            assert mcp_boot["domain_scope"]["default_domain"] == "mcptool"
            error_flag, mcp_write = mcp_call("memory_add_candidate", {
                "entity": "mcp_note", "category": "CONFIGURATION", "key": "mcp_note",
                "value": "MCP 自动落域", "type": "FACT", "confidence": 1.0,
                "reason": "bound default write",
            }, tool_headers)
            assert error_flag is False and mcp_write["domain"] == "mcptool"

            unbound_process = spawn_stdio(str(ROOT))
            error_flag, stdio_unbound = stdio_tool(unbound_process, "memory_bootstrap", {})
            assert error_flag is False
            assert stdio_unbound["domain_scope"]["state"] == "unbound"
            assert stdio_unbound["domain_scope"]["workspace"]["path"] == str(ROOT)
            assert stdio_unbound["domain_scope"]["workspace"]["source"] == "request_header"
            assert (
                stdio_unbound["domain_scope"]["workspace"]["candidate_domain"]
                == suggest_workspace_domain(str(ROOT))
            )
            error_flag, stdio_blocked = stdio_tool(unbound_process, "memory_add_candidate", {
                "entity": "shared_note", "category": "PREFERENCES", "key": "shared_note",
                "value": "stdio 自动 cwd 不应盲写",
            }, request_id=2)
            assert error_flag is True
            assert stdio_blocked["error"]["code"] == "WORKSPACE_UNBOUND"

            root_bind = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": str(ROOT), "domain": "stdio", "domain_name": "stdio 业务",
            })
            assert root_bind.status_code == 200, root_bind.text
            assert root_bind.json()["domain_created"] is True
            error_flag, stdio_bound = stdio_tool(
                unbound_process, "memory_bootstrap", {}, request_id=3
            )
            assert error_flag is False
            assert stdio_bound["domain_scope"]["state"] == "bound"
            assert stdio_bound["domain_scope"]["default_domain"] == "stdio"

            override_bind = client.post("/api/workspaces/bind", headers=admin_headers, json={
                "workspace": override_workspace, "domain": "infra",
            })
            assert override_bind.status_code == 200
            error_flag, override_boot = stdio_tool(
                unbound_process, "memory_bootstrap",
                {"workspace": override_workspace}, request_id=4,
            )
            assert error_flag is False
            assert override_boot["domain_scope"]["default_domain"] == "infra"
            assert override_boot["domain_scope"]["workspace"]["source"] == "tool_argument"

            explicit_process = spawn_stdio(str(ROOT), domain="infra")
            error_flag, explicit_stdio = stdio_tool(
                explicit_process, "memory_bootstrap", {}, request_id=1
            )
            assert error_flag is False
            assert explicit_stdio["domain_scope"]["state"] == "explicit"
            assert explicit_stdio["domain_scope"]["default_domain"] == "infra"

            unbound = client.post("/api/workspaces/unbind", headers=admin_headers, json={
                "workspace": relay_root, "reason": "test unbind",
            })
            assert unbound.status_code == 200, unbound.text
            unbound_after = client.get(
                "/api/bootstrap", headers=admin_headers, params={"workspace": relay_root}
            ).json()
            assert unbound_after["domain_scope"]["state"] == "unbound"
            bindings = client.get(
                "/api/workspaces", headers=admin_headers, params={"include_inactive": True}
            ).json()["bindings"]
            inactive = next(
                item for item in bindings if item["workspace_key"] == r"c:\p-memory-test\relay"
            )
            assert inactive["active"] is False
    finally:
        for process in processes:
            try:
                if process.stdin:
                    process.stdin.close()
                process.wait(timeout=5)
            except Exception:
                process.kill()
        server.should_exit = True
        thread.join(timeout=5)


def _expect_code(code: str, fn) -> None:
    try:
        fn()
    except AppError as exc:
        assert exc.code == code, f"expected {code}, got {exc.code}: {exc.message}"
        return
    raise AssertionError(f"expected AppError {code}")


def test_vocabulary_lifecycle_and_reclassify() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    base = {"actor_id": "key_ai", "client_id": "ai-client"}

    initial = store.list_vocabulary(status="ALL")
    assert initial["default_domain"] == "general"
    assert any(domain["domain"] == "general" for domain in initial["domains"])
    assert any(term["dimension"] == "entity" and term["canonical_name"] == "user" for term in initial["terms"])
    assert store.vocab_version() >= 2

    pending = store.propose_term(
        domain="general", dimension="key", category="PREFERENCES", canonical_name="editor",
        definition="Preferred code editor", aliases=["favorite_editor"], value_format="text",
        examples=["VS Code"], reason="preference key", auto_approve=False, **base,
    )
    assert pending["status"] == "PENDING" and pending["proposal_status"] == "PENDING"
    _expect_code("VOCABULARY_TERM_PENDING", lambda: store.add_candidate(
        domain="general", entity="user", category="PREFERENCES", key="editor", value="VS Code",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=1.0, reason="test",
        auto_register_terms=False, **base,
    ))
    approved = store.approve_term(pending["term_id"], reason="ok", **base)
    assert approved["status"] == "ACTIVE"
    again = store.propose_term(
        domain="general", dimension="key", category="PREFERENCES", canonical_name="editor",
        definition="duplicate", auto_approve=False, **base,
    )
    assert again["already_exists"] is True and again["term_id"] == pending["term_id"]

    created = store.add_candidate(
        domain="general", entity="user", category="PREFERENCES", key="favorite_editor", value="VS Code",
        memory_type="PREFERENCE", detail={"theme": "dark"}, source_ids=[], tags=["编辑器"],
        confidence=1.0, reason="user confirmed", auto_register_terms=False, **base,
    )
    assert created["candidate_status"] == "CREATED" and created["key"] == "editor"
    assert created["domain"] == "general"
    duplicate = store.add_candidate(
        domain="general", entity="user", category="PREFERENCES", key="editor", value="VS Code",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=["编辑器"],
        confidence=1.0, reason="repeat", auto_register_terms=False, **base,
    )
    assert duplicate["candidate_status"] == "DUPLICATE_MERGED"
    assert duplicate["memory_id"] == created["memory_id"]
    tags = store.list_vocabulary(dimension="tag")
    assert any(term["canonical_name"] == "编辑器" for term in tags["terms"])

    _expect_code("VOCABULARY_CATEGORY_MISMATCH", lambda: store.add_candidate(
        domain="general", entity="user", category="TECHNICAL", key="editor", value="VS Code",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=1.0, reason="wrong category",
        auto_register_terms=False, **base,
    ))
    _expect_code("VOCABULARY_TERM_REQUIRED", lambda: store.add_candidate(
        domain="general", entity="project", category="PREFERENCES", key="editor", value="VS Code",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=1.0, reason="missing entity",
        auto_register_terms=False, **base,
    ))

    enum_term = store.propose_term(
        domain="general", dimension="key", category="CONFIGURATION", canonical_name="theme_mode",
        definition="UI theme mode", value_format="enum", enum_values=["light", "dark"],
        auto_approve=True, **base,
    )
    assert enum_term["status"] == "ACTIVE"
    _expect_code("VALIDATION_ERROR", lambda: store.add_candidate(
        domain="general", entity="user", category="CONFIGURATION", key="theme_mode", value="blue",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=0.9, reason="invalid enum",
        auto_register_terms=False, **base,
    ))
    valid_enum = store.add_candidate(
        domain="general", entity="user", category="CONFIGURATION", key="theme_mode", value="dark",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=["界面"], confidence=0.9,
        reason="valid enum", auto_register_terms=False, **base,
    )
    assert valid_enum["candidate_status"] == "CREATED"

    renamed = store.update_term(
        pending["term_id"], changes={"canonical_name": "code_editor"}, reason="rename key", **base,
    )
    assert renamed["canonical_name"] == "code_editor"
    assert "editor" in renamed["aliases"] and "favorite_editor" in renamed["aliases"]
    migrated = store.get_memory(created["memory_id"])
    assert migrated["key"] == "code_editor" and migrated["version"] == duplicate["version"] + 1
    assert store.history(created["memory_id"])[-1]["event"] == "RECLASSIFY"
    old_alias = store.add_candidate(
        domain="general", entity="user", category="PREFERENCES", key="favorite_editor", value="VS Code",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=1.0, reason="old alias",
        auto_register_terms=False, **base,
    )
    assert old_alias["candidate_status"] == "DUPLICATE_MERGED"
    assert old_alias["memory_id"] == created["memory_id"]

    technical_key = store.propose_term(
        domain="general", dimension="key", category="TECHNICAL", canonical_name="editor_technical",
        definition="Technical editor fact", auto_approve=True, **base,
    )
    before_reclassify = store.get_memory(created["memory_id"])
    reclassified = store.reclassify_memory(
        created["memory_id"], category="TECHNICAL", key=technical_key["canonical_name"],
        memory_type="FACT", reason="reclassify test", auto_register_terms=False, **base,
    )
    assert reclassified["category"] == "TECHNICAL"
    assert reclassified["key"] == "editor_technical" and reclassified["type"] == "FACT"
    assert reclassified["version"] == before_reclassify["version"] + 1
    assert store.history(created["memory_id"])[-1]["event"] == "RECLASSIFY"
    assert store.search_memories("VS Code", category="TECHNICAL")["count"] >= 1

    old_term = store.propose_term(
        domain="general", dimension="key", category="PREFERENCES", canonical_name="old_editor",
        definition="legacy key", auto_approve=True, **base,
    )
    new_term = store.propose_term(
        domain="general", dimension="key", category="PREFERENCES", canonical_name="new_editor",
        definition="canonical key", auto_approve=True, **base,
    )
    merged_terms = store.merge_term(
        old_term["term_id"], new_term["term_id"], reason="merge vocab", **base,
    )
    assert merged_terms["status"] == "DEPRECATED" and merged_terms["merged_into"] == new_term["term_id"]
    assert "old_editor" in merged_terms["target"]["aliases"]
    via_merge = store.add_candidate(
        domain="general", entity="user", category="PREFERENCES", key="old_editor", value="Neovim",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=0.9, reason="merged alias",
        auto_register_terms=False, **base,
    )
    assert via_merge["candidate_status"] == "CREATED" and via_merge["key"] == "new_editor"

    deprecated = store.propose_term(
        domain="general", dimension="key", category="PREFERENCES", canonical_name="retired_key",
        definition="retired", auto_approve=True, **base,
    )
    store.deprecate_term(deprecated["term_id"], reason="no longer used", **base)
    _expect_code("VOCABULARY_TERM_DEPRECATED", lambda: store.add_candidate(
        domain="general", entity="user", category="PREFERENCES", key="retired_key", value="x",
        memory_type="PREFERENCE", detail={}, source_ids=[], tags=[], confidence=0.9, reason="deprecated",
        auto_register_terms=False, **base,
    ))

    _expect_code("VOCABULARY_DOMAIN_REQUIRED", lambda: store.propose_term(
        domain="business_x", dimension="key", category="FINANCE", canonical_name="quarter_target",
        definition="quarterly target", auto_approve=False, **base,
    ))
    domain_term = store.propose_term(
        domain="business_x", domain_name="业务 X", domain_description="Business domain",
        dimension="key", category="FINANCE", canonical_name="quarter_target",
        definition="Quarterly revenue target", value_format="number", auto_approve=True, **base,
    )
    assert domain_term["domain"] == "business_x" and domain_term["status"] == "ACTIVE"
    domains = {item["domain"]: item for item in store.list_domains()}
    assert domains["business_x"]["name"] == "业务 X"
    business_memory = store.add_candidate(
        domain="business_x", entity="project", category="FINANCE", key="quarter_target", value="100000",
        memory_type="GOAL", detail={}, source_ids=[], tags=[], confidence=0.9, reason="business domain",
        auto_register_terms=True, **base,
    )
    assert business_memory["candidate_status"] == "CREATED"
    assert store.search_memories("100000", domain="business_x")["count"] >= 1
    status, payload = store.health()["stats"]["vocab_term_count"], store.list_vocabulary(status="ALL")
    assert status >= 10 and payload["counts"].get("ACTIVE", 0) >= 5


def test_reclassify_refreshes_source_domain() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    base = {"actor_id": "key_ai", "client_id": "ai-client"}

    source = store.create_source(
        kind="document",
        title="Reclassify evidence",
        content="Evidence follows the reclassified memory.",
        domain="general",
        **base,
    )
    created = store.add_candidate(
        domain="general",
        entity="user",
        category="TECHNICAL",
        key="editor_technical",
        value="Source ownership should follow its memory.",
        memory_type="FACT",
        detail={},
        source_ids=[source["source_id"]],
        tags=["迁移"],
        confidence=1.0,
        reason="reclassify source ownership test",
        auto_register_terms=True,
        **base,
    )
    assert store.get_source(source["source_id"])["domain"] == "general"

    store.create_domain("alpha", name="Alpha", description="Alpha project", **base)
    reclassified = store.reclassify_memory(
        created["memory_id"],
        domain="alpha",
        reason="Move project-specific memory to its business domain",
        auto_register_terms=True,
        **base,
    )

    assert reclassified["domain"] == "alpha"
    assert store.get_source(source["source_id"])["domain"] == "alpha"
    assert store.source_visibility_domains(source["source_id"]) == ["alpha"]
    assert store.history(created["memory_id"])[-1]["event"] == "RECLASSIFY"

    store.create_domain("beta", name="Beta", description="Beta project", **base)
    shared = store.add_candidate(
        domain="beta",
        entity="user",
        category="TECHNICAL",
        key="editor_technical",
        value="Another domain also references the source.",
        memory_type="FACT",
        detail={},
        source_ids=[source["source_id"]],
        tags=["迁移"],
        confidence=1.0,
        reason="create shared source reference",
        auto_register_terms=True,
        **base,
    )
    store.reclassify_memory(
        shared["memory_id"],
        domain="beta",
        reason="Refresh source ownership after another reclassification",
        auto_register_terms=True,
        **base,
    )

    assert store.get_source(source["source_id"])["domain"] is None
    assert store.source_visibility_domains(source["source_id"]) == ["alpha", "beta"]


def test_granular_scopes_http() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue("admin", ["read", "write_candidate", "admin"], "test-admin")
    raw_memory, _ = service.keys.issue("memory-manager", ["manage_memory"], "memory-manager")
    raw_vocab, _ = service.keys.issue("vocab-manager", ["manage_vocabulary"], "vocab-manager")
    raw_propose, _ = service.keys.issue("proposer", ["propose_term"], "proposer")
    raw_read, _ = service.keys.issue("reader", ["read"], "reader")
    app = create_app(settings)
    server, thread, base = launch_server(app)
    try:
        with httpx.Client(base_url=base, timeout=10.0) as client:
            admin_headers = {"X-API-Key": raw_admin, "X-Client-Id": "test-admin"}
            boot_admin = client.get("/api/bootstrap", headers=admin_headers).json()
            assert boot_admin["permissions"]["can"]["admin"] is True
            boot_reader = client.get("/api/bootstrap", headers={"X-API-Key": raw_read}).json()
            assert boot_reader["permissions"]["can"] == {
                "read": True, "write_candidate": False, "propose_term": False,
                "manage_memory": False, "manage_vocabulary": False, "admin": False,
            }
            boot_memory = client.get("/api/bootstrap", headers={"X-API-Key": raw_memory}).json()
            assert boot_memory["permissions"]["can"]["manage_memory"] is True
            assert boot_memory["permissions"]["can"]["write_candidate"] is False
            boot_vocab = client.get("/api/bootstrap", headers={"X-API-Key": raw_vocab}).json()
            assert boot_vocab["permissions"]["can"]["manage_vocabulary"] is True

            memory = client.post("/api/memories/candidates", headers=admin_headers, json={
                "domain": "general", "entity": "user", "category": "PREFERENCES",
                "key": "scope_editor", "value": "VS Code",
                "type": "PREFERENCE", "confidence": 1.0, "reason": "scope test",
            }).json()
            memory_id = memory["memory_id"]
            memory_headers = {"X-API-Key": raw_memory, "X-Client-Id": "memory-manager"}
            updated = client.put(f"/api/memories/{memory_id}", headers=memory_headers, json={
                "value": "Neovim", "reason": "manager update",
            })
            assert updated.status_code == 200, updated.text
            assert client.put(f"/api/memories/{memory_id}", headers={"X-API-Key": raw_vocab}, json={
                "value": "bad", "reason": "vocab manager cannot edit memory",
            }).status_code == 403
            assert client.get("/api/keys", headers=memory_headers).status_code == 403

            proposal = client.post("/api/vocabulary/proposals", headers={"X-API-Key": raw_propose}, json={
                "domain": "general", "dimension": "key", "category": "TECHNICAL",
                "canonical_name": "proposed_only",
                "definition": "proposer key",
            })
            assert proposal.status_code == 200, proposal.text
            assert proposal.json()["status"] == "PENDING"
            assert client.post("/api/memories/candidates", headers={"X-API-Key": raw_propose}, json={
                "entity": "user", "category": "TECHNICAL", "key": "proposed_only", "value": "x",
                "type": "INFERENCE", "confidence": 0.5,
            }).status_code == 403
            vocab_headers = {"X-API-Key": raw_vocab, "X-Client-Id": "vocab-manager"}
            approved = client.post(
                f"/api/vocabulary/terms/{proposal.json()['term_id']}/approve",
                headers=vocab_headers, json={"reason": "scope approval"},
            )
            assert approved.status_code == 200 and approved.json()["status"] == "ACTIVE"
            auto_active = client.post("/api/vocabulary/proposals", headers=vocab_headers, json={
                "domain": "general", "dimension": "key", "category": "TECHNICAL",
                "canonical_name": "manager_term",
                "definition": "auto active",
            })
            assert auto_active.status_code == 200 and auto_active.json()["status"] == "ACTIVE"
            assert client.post("/api/vocabulary/proposals", headers=memory_headers, json={
                "domain": "general", "dimension": "key", "category": "TECHNICAL",
                "canonical_name": "memory_term",
            }).status_code == 403
            assert client.get("/api/vocabulary", headers=admin_headers).json()["default_domain"] == "general"
            assert client.get("/api/vocabulary/proposals", headers=admin_headers).json()["terms"] == []
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_db_instructions_and_default_loading() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    raw_admin, _ = service.keys.issue("admin", ["read", "write_candidate", "admin"], "instr-admin")
    raw_write, _ = service.keys.issue("writer", ["read", "write_candidate"], "instr-writer")
    store = service.store
    store.propose_term(
        domain="general", dimension="key", category="USER_PROFILE", canonical_name="city",
        definition="city of residence", value_format="text", auto_approve=True,
        actor_id="test", client_id="test",
    )
    store.add_candidate(
        domain="general", entity="user", category="USER_PROFILE", key="city", value="上海",
        memory_type="FACT", detail={}, source_ids=[], tags=[], confidence=1.0, reason="test",
        auto_register_terms=False, actor_id="test", client_id="test",
    )
    app = create_app(settings)
    server, thread, base = launch_server(app)
    admin_headers = {"X-API-Key": raw_admin, "X-Client-Id": "instr-admin"}
    writer_headers = {"X-API-Key": raw_write, "X-Client-Id": "writer-client"}
    try:
        with httpx.Client(base_url=base, timeout=10.0) as client:
            boot = client.get("/api/bootstrap", headers=writer_headers).json()
            assert boot["compact_index_count"] == 1 and len(boot["compact_index"]) == 1
            assert boot["compact_index"][0]["key"] == "city"
            assert boot["compact_index_limit"] == 100 and boot["compact_index_truncated"] is False
            assert boot["global_instructions"]["doc_key"] == "global-memory"
            assert "writer-client" in boot["global_instructions"]["text"]
            assert boot["initialization_state"]["compact_index_loaded"] is True
            assert boot["initialization_state"]["global_instructions_loaded"] is True
            docs = {doc["doc_key"]: doc for doc in boot["instruction_docs"]}
            assert {
                "global-memory", "client-onboarding", "vocabulary-guide",
                "memory-migration", "correction-guide",
            }.issubset(docs)
            assert "content" not in docs["global-memory"]
            listed = client.get("/api/instructions", headers=writer_headers).json()
            assert listed["count"] == len(listed["docs"]) and listed["count"] >= 2
            onboarding = client.get("/api/instructions/client-onboarding", headers=writer_headers).json()
            assert onboarding["doc_key"] == "client-onboarding" and onboarding["version"] == 1
            assert "memory_bootstrap" in onboarding["text"]
            assert "task_closeout_log" in onboarding["text"]
            assert "global_rules_sync" in onboarding["text"]
            first = client.get("/api/first-read?limit=5", headers=writer_headers).json()
            assert first["compact_index"][0]["key"] == "city"
            assert first["global_instructions"]["doc_key"] == "global-memory"
            limited = client.get("/api/bootstrap?compact_limit=1", headers=writer_headers).json()
            assert limited["compact_index_limit"] == 1 and limited["compact_index_count"] == 1

            forbidden = client.put(
                "/api/instructions/global-memory", headers=writer_headers, json={"content": "hacked"}
            )
            assert forbidden.status_code == 403
            old_text = boot["global_instructions"]["text"]
            updated = client.put("/api/instructions/global-memory", headers=admin_headers, json={
                "title": "Custom Global",
                "content": "CUSTOM RULES for {{client_id}}; call memory_bootstrap first.",
                "reason": "test admin update",
            })
            assert updated.status_code == 200, updated.text
            body = updated.json()
            assert body["version"] == 2 and body["changed"] is True
            again = client.put("/api/instructions/global-memory", headers=admin_headers, json={
                "title": "Custom Global",
                "content": "CUSTOM RULES for {{client_id}}; call memory_bootstrap first.",
                "reason": "same content",
            }).json()
            assert again["changed"] is False and again["version"] == 2
            boot2 = client.get("/api/bootstrap", headers=writer_headers).json()
            assert boot2["global_instructions"]["text"] == (
                "CUSTOM RULES for writer-client; call memory_bootstrap first."
            )
            assert boot2["global_instructions"]["version"] == 2
            history = client.get("/api/instructions/global-memory/history", headers=writer_headers).json()
            assert [item["version"] for item in history["versions"]] == [2, 1]
            history_full = client.get(
                "/api/instructions/global-memory/history?include_content=true", headers=writer_headers
            ).json()
            assert history_full["versions"][1]["content"] == old_text.replace("writer-client", "{{client_id}}")

            created = client.put("/api/instructions/project-guide", headers=admin_headers, json={
                "title": "Project Guide", "content": "PROJECT GUIDE {{client_id}}", "reason": "new doc",
            }).json()
            assert created["created"] is True and created["version"] == 1
            boot3 = client.get("/api/bootstrap", headers=writer_headers).json()
            assert any(doc["doc_key"] == "project-guide" for doc in boot3["instruction_docs"])
            project_doc = client.get("/api/instructions/project-guide", headers=writer_headers).json()
            assert project_doc["text"] == "PROJECT GUIDE writer-client"
            assert client.get("/api/instructions/not-exist", headers=writer_headers).status_code == 404
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    reopened = MemoryService(settings)
    assert len(reopened.store.list_instruction_docs()) >= 3
    assert reopened.get_instruction("global-memory", "after-restart")["text"] == (
        "CUSTOM RULES for after-restart; call memory_bootstrap first."
    )
    assert reopened.get_instruction("global-memory", "after-restart")["version"] == 2
    assert reopened.bootstrap("after-restart")["global_instructions"]["version"] == 2
    assert reopened.store.health()["stats"]["instruction_doc_count"] >= 3


def test_zero_touch_installer_auto_sync_and_key_rotation() -> None:
    temporary = Path(tempfile.mkdtemp(prefix="pmemory-zero-touch-"))
    settings = Settings.from_env(ROOT).with_overrides(
        root=temporary,
        data_dir=temporary / "data",
        backup_dir=temporary / "backups",
        secrets_dir=temporary / ".secrets",
        logs_dir=temporary / "logs",
        run_dir=temporary / "run",
        host="127.0.0.1",
    )
    service = MemoryService(settings)
    app = create_app(settings)
    server, thread, base = launch_server(app)

    tracked_env = {
        "CODEX_HOME": str(temporary / "clients" / "codex"),
        "DSH_HOME": str(temporary / "clients" / "dsh"),
        "CLAUDE_CONFIG_DIR": str(temporary / "clients" / "claude"),
        "PMEMORY_PORT": base.rsplit(":", 1)[1],
        "PMEMORY_DATA_DIR": str(settings.data_dir),
        "PMEMORY_BACKUP_DIR": str(settings.backup_dir),
        "PMEMORY_SECRETS_DIR": str(settings.secrets_dir),
        "PMEMORY_LOGS_DIR": str(settings.logs_dir),
        "PMEMORY_RUN_DIR": str(settings.run_dir),
        "NO_PROXY": "127.0.0.1,localhost",
    }
    original_env = {name: os.environ.get(name) for name in tracked_env}
    os.environ.update(tracked_env)
    codex_target = Path(tracked_env["CODEX_HOME"]) / "AGENTS.md"
    dsh_target = Path(tracked_env["DSH_HOME"]) / "AGENTS.md"
    codex_target.parent.mkdir(parents=True, exist_ok=True)
    dsh_target.parent.mkdir(parents=True, exist_ok=True)
    codex_config = codex_target.parent / "config.toml"
    admin_key, _ = service.keys.issue("admin", ["admin"], "admin")
    android_key, _ = service.keys.issue(
        "android-readonly", ["read"], "android-readonly"
    )
    codex_legacy_key, _ = service.keys.issue(
        "codex-desktop", ["read", "write_candidate"], "codex-desktop"
    )
    dsh_legacy_key, _ = service.keys.issue("generic-ai", ["admin"], "generic-ai")
    second_legacy_key, _ = service.keys.issue(
        "second-ai", ["read", "write_candidate"], "second-ai"
    )
    codex_config.write_text(
        f'[mcp_servers.pmemory.env]\nPMEMORY_API_KEY = "{codex_legacy_key}"\n',
        encoding="utf-8",
    )
    dsh_credentials = dsh_target.parent / ".credentials.yaml"
    dsh_credentials.write_text(
        f'PMEMORY_API_KEY: "{dsh_legacy_key}"\nOTHER_API_KEY: "test-placeholder"\n',
        encoding="utf-8",
    )
    codex_target.write_bytes(
        b"\xef\xbb\xbf" + "CUSTOM CODEX HEADER\n\nCUSTOM CODEX FOOTER\n".encode("utf-8")
    )
    key_file = settings.secrets_dir / "client-keys.txt"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(
        f"admin={admin_key}\n"
        f"codex-desktop={codex_legacy_key}\n"
        f"second-ai={second_legacy_key}\n"
        f"android-readonly={android_key}\n"
        f"generic-ai={dsh_legacy_key}\n",
        encoding="utf-8",
    )

    script_path = ROOT / "scripts" / "install-client-instructions.py"
    spec = importlib.util.spec_from_file_location("pmemory_install_client_instructions", script_path)
    assert spec is not None and spec.loader is not None
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    original_root = installer.ROOT
    installer.ROOT = temporary
    try:
        first_output = io.StringIO()
        with contextlib.redirect_stdout(first_output):
            code, first_results = installer.sync_known(
                url=base, key_file=key_file, dry_run=False, provision_key=True,
            )
        rendered_first = first_output.getvalue()
        assert code == 0 and len(first_results) == 2
        assert all(item["status"] == "ok" for item in first_results)
        assert "pm_" not in rendered_first
        codex_text = codex_target.read_text(encoding="utf-8")
        dsh_text = dsh_target.read_text(encoding="utf-8")
        assert "CUSTOM CODEX HEADER" in codex_text and "CUSTOM CODEX FOOTER" in codex_text
        assert codex_target.read_bytes().startswith(b"\xef\xbb\xbf")
        assert codex_target.read_bytes().count(b"\xef\xbb\xbf") == 1
        assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:START -->" for line in codex_text.splitlines()) == 1
        assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:END -->" for line in codex_text.splitlines()) == 1
        assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:START -->" for line in dsh_text.splitlines()) == 1
        assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:END -->" for line in dsh_text.splitlines()) == 1
        assert codex_target.with_name("AGENTS.md.pmemory.bak").is_file()
        first_key_lines = key_file.read_text(encoding="utf-8").splitlines()
        assert len(first_key_lines) == 3
        assert sum(line.startswith("shared-ai=") for line in first_key_lines) == 1
        assert any(line.startswith("admin=") for line in first_key_lines)
        assert any(line.startswith("android-readonly=") for line in first_key_lines)
        assert "provisioned shared admin key for codex-desktop" in rendered_first
        for legacy_key in (codex_legacy_key, dsh_legacy_key, second_legacy_key):
            try:
                service.keys.authenticate(legacy_key)
                raise AssertionError("legacy distributed AI key was not revoked")
            except UnauthorizedError:
                pass
        assert service.keys.authenticate(admin_key).has("admin")
        assert service.keys.authenticate(android_key).scopes == ("read",)

        first_shared_key = installer.load_key(key_file, "codex-desktop")
        assert first_shared_key.startswith("pm_")
        assert first_shared_key in codex_config.read_text(encoding="utf-8")
        assert first_shared_key in dsh_credentials.read_text(encoding="utf-8")
        first_shared_principal = service.keys.authenticate(first_shared_key)
        assert first_shared_principal.scopes == ("admin",)
        assert first_shared_principal.has("admin")
        keys_before_refusal = key_file.read_bytes()
        try:
            installer.provision_local_key(
                "codex-desktop", key_file, "http://127.0.0.1:1"
            )
            raise AssertionError("non-local URL unexpectedly provisioned a key")
        except RuntimeError as exc:
            assert "refusing to provision a local key" in str(exc)
        assert key_file.read_bytes() == keys_before_refusal

        global_template = service.get_instruction("global-memory", "any")["template"]
        marker = "ZERO-TOUCH-AUTO-UPDATE"
        service.store.update_instruction_doc(
            "global-memory",
            content=global_template + f"\n<!-- {marker} -->\n",
            reason="zero-touch installer rotation test",
            actor_id="test-admin",
            client_id="test-admin",
        )
        low_shared_key, _ = service.keys.issue(
            "shared-ai-low-test", ["read", "write_candidate"], "shared-ai"
        )
        remaining_key_lines = key_file.read_text(encoding="utf-8").splitlines()
        key_file.write_text(
            "\n".join(remaining_key_lines + [f"shared-ai={low_shared_key}"]) + "\n",
            encoding="utf-8",
        )
        dsh_credentials.write_text(
            f'PMEMORY_API_KEY: "{admin_key}"\nOTHER_API_KEY: "test-placeholder"\n',
            encoding="utf-8",
        )
        second_output = io.StringIO()
        with contextlib.redirect_stdout(second_output):
            code, second_results = installer.sync_known(
                url=base, key_file=key_file, dry_run=False, provision_key=True,
            )
        rendered_second = second_output.getvalue()
        assert code == 0 and len(second_results) == 2
        assert all(item["status"] == "ok" for item in second_results)
        assert "upgraded shared-ai to admin key for codex-desktop" in rendered_second
        assert "pm_" not in rendered_second
        upgraded_key = installer.load_key(key_file, "codex-desktop")
        assert upgraded_key.startswith("pm_")
        assert upgraded_key not in {first_shared_key, low_shared_key}
        upgraded_principal = service.keys.authenticate(upgraded_key)
        assert upgraded_principal.scopes == ("admin",)
        assert upgraded_principal.has("admin")
        for revoked_shared in (first_shared_key, low_shared_key):
            try:
                service.keys.authenticate(revoked_shared)
                raise AssertionError("previous shared-ai key was not revoked")
            except UnauthorizedError:
                pass
        assert sum(
            line.startswith("shared-ai=")
            for line in key_file.read_text(encoding="utf-8").splitlines()
        ) == 1
        assert "codex-desktop=" not in key_file.read_text(encoding="utf-8")
        assert upgraded_key in codex_config.read_text(encoding="utf-8")
        assert upgraded_key in dsh_credentials.read_text(encoding="utf-8")
        assert admin_key not in dsh_credentials.read_text(encoding="utf-8")
        assert service.keys.authenticate(admin_key).has("admin")
        assert service.keys.authenticate(android_key).scopes == ("read",)
        assert marker in codex_target.read_text(encoding="utf-8")
        assert marker in dsh_target.read_text(encoding="utf-8")

        template_for_rotation = service.get_instruction("global-memory", "any")["template"]
        rotation_marker = "ZERO-TOUCH-INVALID-ROTATION"
        service.store.update_instruction_doc(
            "global-memory",
            content=template_for_rotation + f"\n<!-- {rotation_marker} -->\n",
            reason="zero-touch installer invalid-key rotation test",
            actor_id="test-admin",
            client_id="test-admin",
        )
        with key_file.open("a", encoding="utf-8") as handle:
            handle.write("shared-ai=pm_invalid-for-rotation-test\n")
            handle.write("codex-desktop=pm_invalid-legacy-rotation-test\n")
        assert installer.load_key(key_file, "codex-desktop") == "pm_invalid-for-rotation-test"
        third_output = io.StringIO()
        with contextlib.redirect_stdout(third_output):
            code, third_results = installer.sync_known(
                url=base, key_file=key_file, dry_run=False, provision_key=True,
            )
        rendered_third = third_output.getvalue()
        assert code == 0 and len(third_results) == 2
        assert all(item["status"] == "ok" for item in third_results)
        assert "replaced invalid key with shared admin key for codex-desktop" in rendered_third
        assert "pm_" not in rendered_third
        new_codex_key = installer.load_key(key_file, "codex-desktop")
        assert new_codex_key.startswith("pm_") and new_codex_key != upgraded_key
        assert service.keys.authenticate(new_codex_key).scopes == ("admin",)
        try:
            service.keys.authenticate(upgraded_key)
            raise AssertionError("replaced shared admin key was not revoked")
        except UnauthorizedError:
            pass
        assert new_codex_key in codex_config.read_text(encoding="utf-8")
        assert new_codex_key in dsh_credentials.read_text(encoding="utf-8")
        assert service.keys.authenticate(admin_key).has("admin")
        assert service.keys.authenticate(android_key).scopes == ("read",)
        assert rotation_marker in codex_target.read_text(encoding="utf-8")
        assert rotation_marker in dsh_target.read_text(encoding="utf-8")
        summary_after_sync, bootstrap_after_sync = installer.fetch_bootstrap(
            base, new_codex_key, "codex-desktop"
        )
        expected_block = installer.managed_block(
            bootstrap_after_sync["global_instructions"], "codex-desktop"
        )
        direct_probe = installer.install(
            codex_target, expected_block, dry_run=True,
        )
        assert "unchanged" in direct_probe, direct_probe

        subprocess_env = os.environ.copy()
        subprocess_env["PMEMORY_URL"] = base
        subprocess_env.pop("PMEMORY_API_KEY", None)
        self_update = subprocess.run(
            [
                sys.executable, str(script_path), "--self-update",
                "--client-id", "codex-desktop", "--key-file", str(key_file),
            ],
            cwd=str(ROOT), env=subprocess_env, capture_output=True, text=True, encoding="utf-8",
        )
        assert self_update.returncode == 0, self_update.stderr
        assert "unchanged" in self_update.stdout, {
            "updated": "updated:" in self_update.stdout,
            "inserted": "inserted:" in self_update.stdout,
            "has_secret_material": "pm_" in self_update.stdout or "pm_" in self_update.stderr,
            "stdout_length": len(self_update.stdout),
        }
        assert "pm_" not in self_update.stdout and "pm_" not in self_update.stderr
        final_text = codex_target.read_text(encoding="utf-8")
        assert "CUSTOM CODEX HEADER" in final_text
        assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:START -->" for line in final_text.splitlines()) == 1
        assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:END -->" for line in final_text.splitlines()) == 1
        assert marker in final_text
        assert codex_target.read_bytes().count(b"\xef\xbb\xbf") == 1

        broken_target = temporary / "clients" / "broken" / "AGENTS.md"
        broken_target.parent.mkdir(parents=True, exist_ok=True)
        broken_bytes = b"BROKEN HEADER\n<!-- P-MEMORY:GLOBAL:START -->\n"
        broken_target.write_bytes(broken_bytes)
        try:
            installer.install(broken_target, "<!-- P-MEMORY:GLOBAL:END -->", dry_run=True)
            raise AssertionError("malformed managed block was not rejected")
        except RuntimeError as exc:
            assert "invalid P-MEMORY managed block markers" in str(exc)
        assert broken_target.read_bytes() == broken_bytes
    finally:
        installer.ROOT = original_root
        server.should_exit = True
        thread.join(timeout=5)
        for name, value in original_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_start_server_script_auto_provisions_and_syncs_known_clients() -> None:
    if os.name != "nt":
        return
    temporary = Path(tempfile.mkdtemp(prefix="pmemory-start-script-"))
    scripts = temporary / "scripts"
    scripts.mkdir()
    for name in ("start-server.ps1", "stop-server.ps1", "install-client-instructions.py"):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    codex_home = temporary / "clients" / "codex"
    dsh_home = temporary / "clients" / "dsh"
    codex_home.mkdir(parents=True)
    dsh_home.mkdir(parents=True)
    (codex_home / "config.toml").write_text(
        '[mcp_servers.pmemory.env]\nPMEMORY_API_KEY = "pm_old-codex-start-test"\n',
        encoding="utf-8",
    )
    (dsh_home / ".credentials.yaml").write_text(
        'PMEMORY_API_KEY: "pm_old-dsh-start-test"\nOTHER_API_KEY: "test-placeholder"\n',
        encoding="utf-8",
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    environment = os.environ.copy()
    environment.update({
        "PYTHONPATH": str(ROOT),
        "PMEMORY_PYTHON": sys.executable,
        "PMEMORY_HOST": "127.0.0.1",
        "PMEMORY_PORT": str(port),
        "PMEMORY_DATA_DIR": str(temporary / "data"),
        "PMEMORY_BACKUP_DIR": str(temporary / "backups"),
        "PMEMORY_SECRETS_DIR": str(temporary / ".secrets"),
        "PMEMORY_LOGS_DIR": str(temporary / "logs"),
        "PMEMORY_RUN_DIR": str(temporary / "run"),
        "CODEX_HOME": str(codex_home),
        "DSH_HOME": str(dsh_home),
        "CLAUDE_CONFIG_DIR": str(temporary / "clients" / "claude"),
        "NO_PROXY": "127.0.0.1,localhost",
    })
    environment.pop("PMEMORY_SKIP_GLOBAL_SYNC", None)
    start_stdout_path = temporary / "start.stdout.txt"
    start_stderr_path = temporary / "start.stderr.txt"
    try:
        with start_stdout_path.open("w", encoding="utf-8") as stdout_file, \
                start_stderr_path.open("w", encoding="utf-8") as stderr_file:
            started = subprocess.run(
                [
                    "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden",
                    "-ExecutionPolicy", "Bypass", "-File", str(scripts / "start-server.ps1"),
                ],
                cwd=str(temporary), env=environment,
                stdout=stdout_file, stderr=stderr_file,
                timeout=60,
            )
        started_stdout = start_stdout_path.read_text(encoding="utf-8")
        started_stderr = start_stderr_path.read_text(encoding="utf-8")
        assert started.returncode == 0, started_stderr
        assert "global_sync=ok" in started_stdout
        assert "pm_" not in started_stdout and "pm_" not in started_stderr
        health = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=10).json()
        assert health["status"] == "ok" and health["version"] == __version__
        key_file = temporary / ".secrets" / "client-keys.txt"
        key_lines = key_file.read_text(encoding="utf-8").splitlines()
        assert len(key_lines) == 1
        assert key_lines[0].startswith("shared-ai=")
        shared_key = key_lines[0].split("=", 1)[1]
        assert shared_key in (codex_home / "config.toml").read_text(encoding="utf-8")
        assert shared_key in (dsh_home / ".credentials.yaml").read_text(encoding="utf-8")
        bootstrap_headers = {
            "X-API-Key": shared_key,
            "X-Client-Id": "codex-desktop",
        }
        shared_bootstrap = httpx.get(
            f"http://127.0.0.1:{port}/api/bootstrap",
            headers=bootstrap_headers,
            timeout=10,
        ).json()
        assert shared_bootstrap["permissions"]["scopes"] == ["admin"]
        assert shared_bootstrap["permissions"]["can"]["admin"] is True
        for target in (codex_home / "AGENTS.md", dsh_home / "AGENTS.md"):
            content = target.read_text(encoding="utf-8-sig")
            assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:START -->" for line in content.splitlines()) == 1
            assert sum(line.strip() == "<!-- P-MEMORY:GLOBAL:END -->" for line in content.splitlines()) == 1
            assert "永久默认" in content
        sync_log = (temporary / "logs" / "client-instructions-sync.log").read_text(encoding="utf-8")
        assert "PASS key:" in sync_log and "pm_" not in sync_log
    finally:
        subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden",
                "-ExecutionPolicy", "Bypass", "-File", str(scripts / "stop-server.ps1"),
            ],
            cwd=str(temporary), env=environment, capture_output=True, text=True,
            encoding="utf-8", timeout=30,
        )


def test_bounded_bootstrap_context() -> None:
    settings = isolated_settings().with_overrides(
        vocabulary_max_bytes=2600,
        compact_index_max_bytes=1400,
        bootstrap_max_bytes=45000,
    )
    service = MemoryService(settings)
    for index in range(60):
        service.store.add_memory(
            entity="user",
            category="TECHNICAL",
            key=f"bounded_bootstrap_topic_{index:03d}",
            value=(
                f"第 {index} 条经验：这是用于验证记忆库上下文预算的较长技术结论，"
                "详细说明应当只在按需检索时加载，默认工作记忆必须保持有界。"
            ),
            memory_type="FACT",
            status="ACTIVE",
            confidence=0.99,
            importance=0.65,
            detail={},
            source_ids=[],
            tags=["context-budget"],
            valid_from=None,
            valid_until=None,
            actor_id="test",
            client_id="test",
        )
    boot = service.bootstrap("budget-test", compact_limit=100)
    encoded = json.dumps(boot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= settings.bootstrap_max_bytes
    assert boot["context_budget"]["vocabulary_terms_truncated"] is True
    assert boot["vocabulary"]["details_omitted"] is True
    assert boot["vocabulary"]["terms"]
    assert all("definition" not in term for term in boot["vocabulary"]["terms"])
    assert 0 < boot["compact_index_count"] < 60
    assert boot["compact_index_truncated"] is True


def test_candidate_auto_supersede_and_importance_update() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    first = store.add_candidate(
        entity="user",
        category="PREFERENCES",
        key="editor_state",
        value="首选编辑器 VS Code",
        memory_type="PREFERENCE",
        detail={"theme": "dark"},
        source_ids=[],
        tags=["编辑器"],
        confidence=1.0,
        reason="用户确认",
        actor_id="test",
        client_id="test",
    )
    updated = store.add_candidate(
        entity="user",
        category="PREFERENCES",
        key="editor_state",
        value="首选编辑器 Cursor",
        memory_type="PREFERENCE",
        detail={"theme": "light"},
        source_ids=[],
        tags=["AI编辑器"],
        confidence=1.0,
        reason="用户明确更改",
        actor_id="test",
        client_id="test",
    )
    assert updated["candidate_status"] == "AUTO_UPDATED"
    assert updated["memory_id"] == first["memory_id"]
    assert updated["version"] == 2
    assert updated["value"] == "首选编辑器 Cursor"
    assert updated["previous_value"] == "首选编辑器 VS Code"
    assert [item["event"] for item in store.history(first["memory_id"])] == ["ADD", "SUPERSEDE"]

    weaker = store.add_candidate(
        entity="user",
        category="PREFERENCES",
        key="editor_state",
        value="首选编辑器 Vim",
        memory_type="GOAL",
        detail={},
        source_ids=[],
        tags=[],
        confidence=1.0,
        reason="低等级候选不应覆盖",
        actor_id="test",
        client_id="test",
    )
    assert weaker["candidate_status"] == "CONFLICT_CREATED"
    assert store.get_memory(first["memory_id"])["value"] == "首选编辑器 Cursor"

    explicit = store.add_candidate(
        entity="user",
        category="PREFERENCES",
        key="editor_state",
        value="首选编辑器 Vim",
        memory_type="INFERENCE",
        detail={},
        source_ids=[],
        tags=[],
        confidence=0.5,
        supersedes=first["memory_id"],
        reason="明确指定替代关系",
        actor_id="test",
        client_id="test",
    )
    assert explicit["candidate_status"] == "AUTO_UPDATED"
    assert explicit["value"] == "首选编辑器 Vim"

    manual = store.update_memory(
        first["memory_id"],
        value=None,
        detail=None,
        reason="手动调整关注度",
        actor_id="test",
        client_id="test",
        importance=0.2,
    )
    assert manual["importance"] == 0.2
    assert manual["importance_base"] == 0.2
    assert manual["auto_delta"] == 0.0


def test_self_consolidation_and_bounded_evolution() -> None:
    settings = isolated_settings()
    service = MemoryService(settings)
    store = service.store
    first = store.add_memory(
        entity="user",
        category="TECHNICAL",
        key="migration_backup_rule",
        value="数据库迁移前必须完整备份并验证恢复流程，然后再执行升级操作。",
        memory_type="FACT",
        status="ACTIVE",
        confidence=0.99,
        importance=0.6,
        detail={"source": "manual"},
        source_ids=[],
        tags=["迁移"],
        valid_from=None,
        valid_until=None,
        actor_id="test",
        client_id="test",
    )
    duplicate = store.add_memory(
        entity="user",
        category="TECHNICAL",
        key="database_migration_backup",
        value="数据库迁移前必须完整备份并验证恢复流程，然后再执行升级操作",
        memory_type="FACT",
        status="ACTIVE",
        confidence=0.95,
        importance=0.5,
        detail={"copied": True},
        source_ids=[],
        tags=["数据库"],
        valid_from=None,
        valid_until=None,
        actor_id="test",
        client_id="test",
    )
    plan = service.consolidate(dry_run=True, threshold=0.86)
    assert plan["candidate_count"] == 1
    assert store.get_memory(duplicate["memory_id"])["status"] == "ACTIVE"
    applied = service.consolidate(dry_run=False, threshold=0.86)
    assert applied["merged_count"] == 1
    primary = store.get_memory(first["memory_id"], detail=True)
    archived = store.get_memory(duplicate["memory_id"])
    assert primary["status"] == "ACTIVE"
    assert archived["status"] == "ARCHIVED"
    assert duplicate["memory_id"] in primary["detail"]["merged_from"]
    assert "数据库" in primary["tags"]

    for _ in range(10):
        store.record_usage([first["memory_id"]])
    dry = service.evolve(dry_run=True)
    assert dry["adjusted_count"] >= 1
    assert store.get_memory(first["memory_id"])["importance"] == 0.6
    applied_evolution = service.evolve(dry_run=False)
    assert applied_evolution["reinforced_count"] >= 1
    reinforced = store.get_memory(first["memory_id"])
    assert abs(reinforced["importance"] - 0.7) < 0.00001
    for _ in range(20):
        store.record_usage([first["memory_id"]])
    service.evolve(dry_run=False)
    assert 0.7 < store.get_memory(first["memory_id"])["importance"] <= 0.75

    with store.transaction() as connection:
        connection.execute(
            """UPDATE memories
               SET importance=0.7, importance_base=0.6, auto_delta=0.1, reinforced_hits=0,
                   last_used_at='2020-01-01T00:00:00.000Z',
                   importance_updated_at='2020-01-01T00:00:00.000Z',
                   updated_at='2020-01-01T00:00:00.000Z'
               WHERE memory_id=?""",
            (first["memory_id"],),
        )
    decay = service.evolve(dry_run=False)
    assert decay["decayed_count"] >= 1
    assert 0.6 < store.get_memory(first["memory_id"])["importance"] < 0.7

    report = service.run_maintenance(dry_run=False)
    assert report["dry_run"] is False
    status = service.maintenance_status()
    assert status["last_run"] is not None
    assert status["last_report"]["evolution"]["scanned"] >= 1


def test_periodic_maintenance_and_mcp_entry() -> None:
    settings = isolated_settings().with_overrides(
        maintenance_enabled=True,
        maintenance_interval_seconds=60,
    )
    service = MemoryService(settings)
    raw_key, _ = service.keys.issue("periodic-admin", ["read", "write_candidate", "admin"], "test-admin")
    headers = {"x-api-key": raw_key, "x-client-id": "periodic-admin"}
    from pmemory.mcp import call_tool

    mcp_status = call_tool(service, "memory_maintenance", {"action": "status"}, headers)
    assert mcp_status["enabled"] is True and mcp_status["interval_seconds"] == 60
    mcp_dry_run = call_tool(
        service,
        "memory_maintenance",
        {"action": "run", "dry_run": True},
        headers,
    )
    assert mcp_dry_run["dry_run"] is True

    service.store.set_meta("maintenance_last_run", "2020-01-01T00:00:00.000Z")
    app = create_app(settings)
    server, thread, base = launch_server(app)
    try:
        deadline = time.time() + 5
        report = None
        while time.time() < deadline:
            status = httpx.get(
                f"{base}/api/maintenance/status",
                headers=headers,
                timeout=2,
            ).json()
            report = status.get("last_report")
            if report is not None and status.get("last_run") != "2020-01-01T00:00:00.000Z":
                break
            time.sleep(0.05)
        assert report is not None
        assert report["dry_run"] is False
        assert report["consolidation"]["merged_count"] == 0
    finally:
        server.should_exit = True
        thread.join(timeout=5)
