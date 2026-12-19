from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(base: str, process: subprocess.Popen, timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"server exited early with code {process.returncode}")
        try:
            response = httpx.get(base + "/healthz", timeout=1.5)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("server did not become healthy in time")


def start_server(env: dict[str, str], base: str, out_log: Path, err_log: Path) -> subprocess.Popen:
    stdout = out_log.open("ab")
    stderr = err_log.open("ab")
    process = subprocess.Popen(
        [sys.executable, "-m", "pmemory.server"], cwd=str(ROOT), env=env,
        stdout=stdout, stderr=stderr,
    )
    try:
        wait_health(base, process)
    except Exception:
        process.terminate()
        raise
    finally:
        stdout.close()
        stderr.close()
    return process


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def cli_json(args: list[str], env: dict[str, str]) -> dict:
    result = subprocess.run(
        [sys.executable, "-m", "pmemory.cli", *args], cwd=str(ROOT), env=env,
        capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode != 0:
        raise RuntimeError(f"CLI failed: {' '.join(args)}: {result.stderr.strip()}")
    return json.loads(result.stdout)


class StdioClient:
    def __init__(self, base: str, api_key: str, client_id: str) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONIOENCODING"] = "utf-8"
        env["PMEMORY_URL"] = base
        env["PMEMORY_API_KEY"] = api_key
        env["PMEMORY_CLIENT_ID"] = client_id
        self.process = subprocess.Popen(
            [sys.executable, "-m", "pmemory.mcp_stdio"], cwd=str(ROOT), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        self.next_id = 0

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        payload = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            payload["params"] = params
        self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("MCP stdio process closed unexpectedly: " + self.process.stderr.read())
        return json.loads(line)

    def tool(self, name: str, arguments: dict) -> tuple[bool, object]:
        response = self.rpc("tools/call", {"name": name, "arguments": arguments})
        result = response["result"]
        return bool(result.get("isError")), json.loads(result["content"][0]["text"])

    def close(self) -> None:
        try:
            if self.process.stdin:
                self.process.stdin.close()
            self.process.wait(timeout=5)
        except Exception:
            self.process.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated end-to-end verification for P-Memory")
    parser.add_argument("--keep", action="store_true", help="Keep the temporary data directory")
    args = parser.parse_args()
    temporary = Path(tempfile.mkdtemp(prefix="pmemory-e2e-"))
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update({
        "PMEMORY_HOST": "127.0.0.1",
        "PMEMORY_PORT": str(port),
        "PMEMORY_DATA_DIR": str(temporary / "data"),
        "PMEMORY_BACKUP_DIR": str(temporary / "backups"),
        "PMEMORY_SECRETS_DIR": str(temporary / ".secrets"),
        "PMEMORY_LOGS_DIR": str(temporary / "logs"),
        "PMEMORY_RUN_DIR": str(temporary / "run"),
        "PMEMORY_HTTP_PROXY": "",
        "NO_PROXY": "127.0.0.1,localhost",
    })
    server: subprocess.Popen | None = None
    clients: list[StdioClient] = []

    def check(condition: bool, label: str) -> None:
        if not condition:
            raise AssertionError(label)
        print("PASS", label)

    try:
        init = cli_json(["init", "--label", "e2e-admin"], env)
        admin_key = init["key"]
        server = start_server(env, base, temporary / "server.out.log", temporary / "server.err.log")
        admin_headers = {"X-API-Key": admin_key, "X-Client-Id": "e2e-admin"}

        with httpx.Client(base_url=base, timeout=15.0, headers=admin_headers) as client:
            health = client.get("/api/health").json()
            check(health["status"] == "healthy" and health["fts5"] == "ok", "health and FTS5")
            check(health["stats"]["memory_count"] == 0, "clean production-like database")
            bootstrap = client.get("/api/bootstrap").json()
            check(len(bootstrap["tools"]) == 23 and bootstrap["system"] == "P-Memory", "bootstrap protocol")
            openapi = client.get("/openapi.json").json()
            candidate_body = openapi["paths"]["/api/memories/candidates"]["post"]["requestBody"]
            schema_name = candidate_body["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
            candidate_schema = openapi["components"]["schemas"][schema_name]
            check(
                "USER_PROFILE" in candidate_schema["properties"]["category"]["enum"]
                and "/api/closeouts" in openapi["paths"]
                and "/api/scope" in openapi["paths"],
                "OpenAPI candidate schema and closeout/scope endpoints",
            )
            check(
                bool(bootstrap["onboarding"]["first_connect_checklist"])
                and bool(bootstrap["onboarding"]["workflows"]["write_memory"])
                and bool(bootstrap["onboarding"]["workflows"]["closeout_log"])
                and bool(bootstrap["onboarding"]["examples"]["memory_add_candidate"]),
                "bootstrap self-onboarding payload",
            )
            check(
                any(rule.startswith("CLOSEOUT LOG") for rule in bootstrap["read_rules"])
                and "task_closeout_log" in bootstrap["global_instructions"]["text"],
                "bootstrap default-loads mandatory closeout log norm",
            )
            check(
                isinstance(bootstrap["compact_index"], list)
                and bootstrap["compact_index_count"] == 0
                and bootstrap["compact_index_limit"] == 100
                and "memory_bootstrap" in bootstrap["global_instructions"]["text"]
                and {"global-memory", "client-onboarding"}
                <= {doc["doc_key"] for doc in bootstrap["instruction_docs"]},
                "bootstrap default-loads global memory and instructions",
            )
            check(
                bootstrap["vocabulary"]["default_domain"] is None
                and any(term["canonical_name"] == "user" for term in bootstrap["vocabulary"]["terms"]),
                "bootstrap vocabulary",
            )
            check(client.get("/").status_code == 404, "management UI removed")
            check(client.get("/static/admin.html").status_code == 404, "static management UI removed")
            unauthorized = client.get("/api/health", headers={"X-API-Key": ""})
            check(unauthorized.status_code == 401, "unauthorized rejected")

            source = client.post("/api/sources", json={
                "domain": "general", "kind": "conversation", "title": "E2E 原始证据",
                "content": "用户明确说：我的常用平板是 Redmi Pad SE，也就是红米平板。",
            }).json()
            candidate = client.post("/api/memories/candidates", json={
                "domain": "general", "entity": "user", "category": "DEVICES", "key": "device_tablet",
                "value": "Redmi Pad SE 红米平板", "type": "FACT", "confidence": 1.0,
                "detail": {"note": "用户明确说明", "confirmed": True},
                "source_ids": [source["source_id"]], "tags": ["设备"], "reason": "用户明确说明",
            }).json()
            device_id = candidate["memory_id"]
            check(candidate["candidate_status"] == "CREATED" and len(candidate["source_ids"]) == 2, "candidate created with sources")
            boot_with_memory = client.get("/api/bootstrap").json()
            check(
                boot_with_memory["compact_index_count"] >= 1
                and any(item["memory_id"] == device_id for item in boot_with_memory["compact_index"]),
                "bootstrap compact_index includes active memory by default",
            )
            search = client.post("/api/search", json={"query": "红米平板设备"}).json()
            check(search["count"] >= 1 and search["results"][0]["memory_id"] == device_id, "Chinese keyword search")
            detail = client.get(f"/api/memories/{device_id}/detail").json()
            check(detail["detail"]["note"] == "用户明确说明" and detail["detail"]["confirmed"] is True, "detail expansion")
            archived_source = client.get(f"/api/sources/{source['source_id']}").json()
            check("红米平板" in archived_source["content"], "source archive")

            updated = client.put(f"/api/memories/{device_id}", json={
                "value": "Redmi Pad SE 红米平板（已升级）", "reason": "用户纠正",
                "status": "ACTIVE", "tags": ["设备"],
            }).json()
            check(updated["version"] == 2, "memory update versioning")
            third = client.put(f"/api/memories/{device_id}", json={"value": "临时值", "reason": "E2E 临时修改"}).json()
            restored_version = client.post(f"/api/memories/{device_id}/restore", json={"version": 2}).json()
            check(third["version"] == 3 and restored_version["version"] == 4 and restored_version["value"].endswith("（已升级）"), "version restore")
            versions = client.get(f"/api/memories/{device_id}/history").json()
            check([item["version"] for item in versions] == [1, 2, 3, 4], "history snapshots")

            city = client.post("/api/memories/candidates", json={
                "domain": "general", "entity": "user", "category": "USER_PROFILE",
                "key": "city", "value": "上海",
                "type": "FACT", "confidence": 1.0, "tags": ["城市"], "reason": "E2E 城市测试",
            }).json()
            city_id = city["memory_id"]
            client.put(f"/api/memories/{city_id}", json={"value": "北京市", "reason": "E2E 更新"})
            backup = client.post("/api/backup", json={}).json()
            verify = client.post("/api/backup/verify", json={"file": backup["backup_file"]}).json()
            check(verify["valid"] is True and verify["integrity"] == "ok", "encrypted backup verification")
            client.put(f"/api/memories/{city_id}", json={"value": "杭州市", "reason": "E2E 备份后更新"})
            restore_result = client.post("/api/backup/restore", json={
                "file": backup["backup_file"], "confirm_phrase": "RESTORE OVERWRITE",
            }).json()
            restored_city = client.get(f"/api/memories/{city_id}").json()
            check(restore_result["restored_database_sha256"] == backup["database_sha256"] and restored_city["value"] == "北京市", "backup restore")

            workspace_one = r"D:\PMemoryE2E\Workspace"
            workspace_mcp = r"D:\PMemoryE2E\MCP"
            unbound_boot = client.get(
                "/api/bootstrap", params={"workspace": workspace_one}
            ).json()
            check(
                unbound_boot["domain_scope"]["state"] == "unbound"
                and unbound_boot["domain_scope"]["default_domain"] is None
                and unbound_boot["domain_scope"]["visible_domains"] == ["general"],
                "unbound workspace is limited to general",
            )
            blocked_write = client.post("/api/memories/candidates", json={
                "workspace": workspace_one, "entity": "user", "category": "PREFERENCES",
                "key": "e2e_workspace_note", "value": "不应隐式写入 general",
            })
            check(
                blocked_write.status_code == 409
                and blocked_write.json()["error"]["code"] == "WORKSPACE_UNBOUND",
                "unbound workspace blocks implicit general write",
            )
            general_note = client.post("/api/memories/candidates", json={
                "workspace": workspace_one, "domain": "general",
                "entity": "user", "category": "PREFERENCES", "key": "e2e_workspace_note",
                "value": "E2E 工作区隔离 公共规则", "type": "PREFERENCE",
                "confidence": 1.0, "reason": "explicit shared preference",
            }).json()
            check(
                general_note["candidate_status"] == "CREATED"
                and general_note["domain"] == "general",
                "unbound workspace allows explicit general write",
            )
            forbidden_bind = client.post("/api/workspaces/bind", json={
                "workspace": workspace_one, "domain": "general",
            })
            check(
                forbidden_bind.status_code in {400, 422}
                and forbidden_bind.json()["error"]["code"] == "WORKSPACE_GENERAL_FORBIDDEN",
                "general cannot be bound as a workspace domain",
            )
            bound = client.post("/api/workspaces/bind", json={
                "workspace": workspace_one, "domain": "e2e-space",
                "domain_name": "E2E 工作区业务",
                "domain_description": "isolated production-like workspace",
            }).json()
            bound_boot = client.get(
                "/api/bootstrap", params={"workspace": workspace_one}
            ).json()
            check(
                bound["domain_created"] is True
                and bound_boot["domain_scope"]["state"] == "bound"
                and bound_boot["domain_scope"]["default_domain"] == "e2e-space"
                and bound_boot["domain_scope"]["visible_domains"] == ["e2e-space", "general"],
                "workspace creates and binds a new business domain",
            )
            business_note = client.post("/api/memories/candidates", json={
                "workspace": workspace_one, "entity": "e2e_item",
                "category": "CONFIGURATION", "key": "e2e_item_note",
                "value": "E2E 工作区隔离 业务记忆", "type": "FACT",
                "confidence": 1.0, "reason": "bound default write",
            }).json()
            check(
                business_note["candidate_status"] == "CREATED"
                and business_note["domain"] == "e2e-space",
                "bound workspace writes to its business domain by default",
            )
            resolved_scope = client.get(
                "/api/scope", params={"workspace": workspace_one}
            ).json()
            check(
                resolved_scope["binding_domain"] == "e2e-space"
                and resolved_scope["default_write_domain"] == "e2e-space",
                "scope can be resolved before writing",
            )
            workspace_search = client.post("/api/search", json={
                "workspace": workspace_one, "query": "E2E 工作区隔离", "limit": 20,
            }).json()
            workspace_ids = {item["memory_id"] for item in workspace_search["results"]}
            check(
                workspace_ids == {general_note["memory_id"], business_note["memory_id"]},
                "bound workspace reads its domain plus general only",
            )
            explicit_boot = client.get("/api/bootstrap", headers={
                **admin_headers, "X-P-Memory-Domain": "e2e-space",
            }).json()
            check(
                explicit_boot["domain_scope"]["state"] == "explicit"
                and explicit_boot["domain_scope"]["default_domain"] == "e2e-space",
                "explicit domain header remains compatible",
            )

            def mcp_http(name: str, arguments: dict) -> tuple[bool, object]:
                response = client.post("/mcp/messages", json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                })
                result = response.json()["result"]
                return bool(result.get("isError")), json.loads(result["content"][0]["text"])

            mcp_unbound_error, mcp_unbound = mcp_http(
                "memory_bootstrap", {"workspace": workspace_mcp}
            )
            mcp_bind_error, mcp_bind = mcp_http("memory_bind_workspace", {
                "workspace": workspace_mcp, "domain": "e2e-mcp",
                "domain_name": "E2E MCP", "domain_description": "MCP workspace binding",
                "reason": "end-to-end binding",
            })
            mcp_after_error, mcp_after = mcp_http(
                "memory_bootstrap", {"workspace": workspace_mcp}
            )
            check(
                not mcp_unbound_error and mcp_unbound["domain_scope"]["state"] == "unbound"
                and not mcp_bind_error and mcp_bind["domain_created"] is True
                and not mcp_after_error
                and mcp_after["domain_scope"]["default_domain"] == "e2e-mcp",
                "MCP binding creates and immediately activates workspace scope",
            )
            unbound = client.post("/api/workspaces/unbind", json={
                "workspace": workspace_one, "reason": "E2E unbind verification",
            }).json()
            unbound_after = client.get(
                "/api/bootstrap", params={"workspace": workspace_one}
            ).json()
            check(
                unbound["active"] is False
                and unbound_after["domain_scope"]["state"] == "unbound",
                "unbind immediately restores unbound protection",
            )

            onboarding_doc = client.get("/api/instructions/client-onboarding").json()
            check(
                onboarding_doc["doc_key"] == "client-onboarding" and "memory_bootstrap" in onboarding_doc["text"],
                "DB-hosted instruction document",
            )
            global_template = client.get("/api/instructions/global-memory").json()["template"]
            marker = "<!-- e2e-global-update -->"
            updated_global = client.put("/api/instructions/global-memory", json={
                "content": global_template + "\n" + marker,
                "reason": "e2e instruction update",
            }).json()
            check(updated_global["version"] == 2 and updated_global["changed"] is True, "update DB-hosted global instructions")
            boot_updated = client.get("/api/bootstrap").json()
            check(
                marker in boot_updated["global_instructions"]["text"]
                and boot_updated["global_instructions"]["version"] == 2,
                "bootstrap reflects updated DB instructions",
            )
            doc_history = client.get("/api/instructions/global-memory/history").json()
            check([item["version"] for item in doc_history["versions"]] == [2, 1], "instruction version history")
            install_env = os.environ.copy()
            install_env["PMEMORY_URL"] = base
            install_env["PMEMORY_API_KEY"] = admin_key
            target_file = temporary / "client-global" / "AGENTS.md"
            dry = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts" / "install-client-instructions.py"),
                    "--target", str(target_file), "--client-id", "e2e-admin", "--dry-run",
                ],
                cwd=str(ROOT), env=install_env, capture_output=True, text=True, encoding="utf-8",
            )
            check(
                dry.returncode == 0 and "would be inserted" in dry.stdout and not target_file.exists(),
                "global instruction installer dry-run",
            )
            installed = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts" / "install-client-instructions.py"),
                    "--target", str(target_file), "--client-id", "e2e-admin",
                ],
                cwd=str(ROOT), env=install_env, capture_output=True, text=True, encoding="utf-8",
            )
            installed_text = target_file.read_text(encoding="utf-8") if target_file.is_file() else ""
            check(
                installed.returncode == 0
                and "<!-- P-MEMORY:GLOBAL:START -->" in installed_text
                and "P-Memory 全局长期记忆" in installed_text
                and marker in installed_text
                and "memory_bootstrap" in installed_text,
                "global instruction installer embeds DB content",
            )
            again_install = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts" / "install-client-instructions.py"),
                    "--target", str(target_file), "--client-id", "e2e-admin",
                ],
                cwd=str(ROOT), env=install_env, capture_output=True, text=True, encoding="utf-8",
            )
            check(
                again_install.returncode == 0 and "unchanged" in again_install.stdout,
                "global instruction installer is idempotent",
            )

            conflict = client.post("/api/conflicts", json={
                "memory_id": city_id, "proposed_value": "苏州市", "reason": "E2E 冲突",
            }).json()
            resolved = client.post(f"/api/conflicts/{conflict['conflict_id']}/resolve", json={"resolution": "accept"}).json()
            accepted_city = client.get(f"/api/memories/{city_id}").json()
            check(resolved["status"] == "RESOLVED" and accepted_city["value"] == "苏州市", "conflict resolution applies proposal")
            reindexed = client.post("/api/admin/reindex", json={}).json()
            check(reindexed["fts5"] == "ok" and client.post("/api/search", json={"query": "苏州城市"}).json()["count"] >= 1, "index rebuild and search")

            key_a = client.post("/api/keys", json={
                "label": "e2e-ai-a", "client_id": "e2e-ai-a", "scopes": ["read", "write_candidate"],
            }).json()
            key_b = client.post("/api/keys", json={
                "label": "e2e-ai-b", "client_id": "e2e-ai-b", "scopes": ["read", "write_candidate"],
            }).json()
            key_read = client.post("/api/keys", json={
                "label": "e2e-reader", "client_id": "e2e-reader", "scopes": ["read"],
            }).json()

        client_a = StdioClient(base, key_a["key"], "e2e-ai-a")
        client_b = StdioClient(base, key_b["key"], "e2e-ai-b")
        client_read = StdioClient(base, key_read["key"], "e2e-reader")
        clients.extend([client_a, client_b, client_read])
        initialized = client_a.rpc("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "e2e-a", "version": "1.0"}})
        check(initialized["result"]["serverInfo"]["name"] == "pmemory", "MCP stdio initialize")
        tools = client_a.rpc("tools/list")
        check(len(tools["result"]["tools"]) == 23, "MCP tools/list")
        instruction_error, instruction_doc = client_a.tool("memory_get_instruction", {"doc_key": "client-onboarding"})
        check(
            not instruction_error and instruction_doc["doc_key"] == "client-onboarding"
            and "memory_bootstrap" in instruction_doc["text"],
            "MCP reads DB-hosted instruction document",
        )
        error_a, registered_a = client_a.tool("memory_register_client", {
            "client_id": "e2e-ai-a", "client_version": "1.0", "capabilities": ["tools"],
        })
        error_b, registered_b = client_b.tool("memory_register_client", {
            "client_id": "e2e-ai-b", "client_version": "2.0", "capabilities": ["tools"],
        })
        check(not error_a and not error_b and registered_a["registered"] and registered_b["registered"], "MCP client registration")
        error_missing, missing = client_a.tool("memory_add_candidate", {
            "domain": "general", "entity": "user", "category": "PREFERENCES", "key": "favorite_editor",
            "value": "VS Code 编辑器", "type": "PREFERENCE", "confidence": 1.0,
            "detail": {"reason": "用户明确偏好"}, "tags": ["工具"], "reason": "MCP 客户端 A 提交",
        })
        check(
            error_missing and missing["error"]["code"] == "VOCABULARY_TERM_REQUIRED",
            "candidate requires ACTIVE vocabulary term",
        )
        error_proposal, proposal = client_a.tool("memory_propose_term", {
            "domain": "general", "dimension": "key", "category": "PREFERENCES",
            "canonical_name": "favorite_editor", "definition": "Preferred code editor",
            "aliases": ["preferred_editor"], "value_format": "text",
            "examples": ["VS Code", "Neovim"], "reason": "MCP client A proposes a reusable preference key",
        })
        check(
            not error_proposal and proposal["status"] == "PENDING",
            "non-manager vocabulary proposal is pending",
        )
        with httpx.Client(base_url=base, timeout=15.0, headers=admin_headers) as review_client:
            approved = review_client.post(
                f"/api/vocabulary/terms/{proposal['term_id']}/approve", json={"reason": "e2e approval"}
            )
            check(
                approved.status_code == 200 and approved.json()["status"] == "ACTIVE",
                "admin approves vocabulary term",
            )
        error_add, added = client_a.tool("memory_add_candidate", {
            "domain": "general", "entity": "user", "category": "PREFERENCES", "key": "preferred_editor",
            "value": "VS Code 编辑器", "type": "PREFERENCE", "confidence": 1.0,
            "detail": {"reason": "用户明确偏好"}, "tags": ["工具"], "reason": "MCP 客户端 A 提交",
        })
        check(not error_add and added["candidate_status"] == "CREATED", "MCP client A writes candidate")
        check(added["key"] == "favorite_editor", "vocabulary alias resolves to canonical term")
        error_search, found = client_b.tool("memory_search", {"query": "VS Code 编辑器"})
        check(not error_search and found["count"] >= 1 and found["results"][0]["memory_id"] == added["memory_id"], "MCP client B reads shared memory")
        error_detail, shared_detail = client_b.tool("memory_get_detail", {"memory_id": added["memory_id"]})
        check(not error_detail and shared_detail["detail"]["reason"] == "用户明确偏好", "MCP client B expands detail")
        error_denied, denied = client_read.tool("memory_add_candidate", {
            "domain": "general", "entity": "user", "category": "DEVICES", "key": "x", "value": "y",
        })
        check(error_denied and denied["error"]["code"] == "FORBIDDEN", "MCP read-only key cannot write")
        error_log1, log1 = client_a.tool("memory_add_candidate", {
            "domain": "general", "entity": "task", "category": "EVENTS", "key": "task_closeout_log",
            "value": "E2E 第一批任务完成", "type": "INFERENCE", "confidence": 0.95,
            "detail": {"status": "completed", "verification": ["mcp pass"]},
            "tags": ["部署"], "reason": "任务收尾系统规范",
        })
        error_log2, log2 = client_a.tool("memory_add_candidate", {
            "domain": "general", "entity": "task", "category": "EVENTS", "key": "task_closeout_log",
            "value": "E2E 第二轮部署完成", "type": "INFERENCE", "confidence": 0.95,
            "detail": {"status": "completed", "verification": ["e2e pass"]},
            "tags": ["进度"], "reason": "任务收尾系统规范",
        })
        check(
            not error_log1 and log1["candidate_status"] == "CREATED"
            and not error_log2 and log2["candidate_status"] == "APPENDED"
            and log2["memory_id"] == log1["memory_id"] and log2["log_entry_count"] == 2
            and log2["detail"]["entries"][0]["value"] == "E2E 第一批任务完成",
            "MCP closeout log appends with version history",
        )
        check(
            log1["closeout"]["domain"] == "general"
            and log1["closeout"]["memory_id"] == log1["memory_id"]
            and log2["closeout"]["log_version"] == 2
            and bool(log2["closeout"]["logged_at"]),
            "MCP closeout response carries domain, memory_id, time and log version",
        )
        error_timeline, closeout_timeline = client_a.tool(
            "memory_closeout_timeline", {"scope": "all", "limit": 20}
        )
        check(
            error_timeline and closeout_timeline["error"]["code"] == "FORBIDDEN",
            "MCP cross-domain closeout timeline requires admin",
        )
        with httpx.Client(base_url=base, timeout=15.0, headers=admin_headers) as timeline_client:
            timeline_response = timeline_client.get(
                "/api/closeouts", params={"scope": "all", "limit": 20}
            )
        check(
            timeline_response.status_code == 200
            and timeline_response.json()["count"] >= 2
            and {"E2E 第一批任务完成", "E2E 第二轮部署完成"}
            <= {entry["value"] for entry in timeline_response.json()["entries"]},
            "cross-domain closeout timeline returns independent entries",
        )

        with httpx.Client(base_url=base, timeout=15.0, headers=admin_headers) as client:
            revoked = client.delete(f"/api/keys/{key_a['record']['key_id']}")
            check(revoked.status_code == 200, "API key revocation")
            error_revoked, revoked_payload = client_a.tool("memory_health", {})
            check(error_revoked and revoked_payload["error"]["code"] == "UNAUTHORIZED", "revoked key rejected")

        stop_server(server)
        server = start_server(env, base, temporary / "server.out.log", temporary / "server.err.log")
        with httpx.Client(base_url=base, timeout=15.0, headers=admin_headers) as client:
            persisted = client.get(f"/api/memories/{device_id}").json()
            check(persisted["value"].endswith("（已升级）") and persisted["version"] == 4, "restart persistence")
            search_after = client.post("/api/search", json={"query": "红米平板"}).json()
            check(search_after["count"] >= 1, "search after restart")
            health_after = client.get("/api/health").json()
            check(health_after["status"] == "healthy" and health_after["fts5"] == "ok", "health after restart")
            boot_after = client.get("/api/bootstrap").json()
            check(
                boot_after["schema_version"] == "5"
                and any(term["canonical_name"] == "favorite_editor" for term in boot_after["vocabulary"]["terms"]),
                "vocabulary persisted after restart",
            )
            persisted_workspaces = client.get(
                "/api/workspaces", params={"include_inactive": True}
            ).json()["bindings"]
            mcp_binding = next(
                item for item in persisted_workspaces
                if item["workspace_key"] == workspace_mcp.casefold()
            )
            check(
                mcp_binding["active"] is True and mcp_binding["domain"] == "e2e-mcp",
                "workspace binding persisted after restart",
            )
            check(
                boot_after["global_instructions"]["version"] == 2
                and marker in boot_after["global_instructions"]["text"]
                and any(item["memory_id"] == device_id for item in boot_after["compact_index"]),
                "DB-hosted instructions and compact index persisted after restart",
            )
            clients_list = client.get("/api/clients").json()
            check({"e2e-ai-a", "e2e-ai-b"}.issubset({item["client_id"] for item in clients_list}), "clients recorded")

        print("E2E PASS")
        return 0
    except Exception as exc:
        print("E2E FAIL:", type(exc).__name__, exc, file=sys.stderr)
        for log_name in ("server.err.log", "logs/pmemory.log"):
            log_path = temporary / log_name
            if log_path.is_file():
                print(f"--- {log_name} ---", file=sys.stderr)
                print("\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]), file=sys.stderr)
        return 1
    finally:
        for item in clients:
            item.close()
        if server is not None:
            stop_server(server)
        if not args.keep:
            shutil.rmtree(temporary, ignore_errors=True)
        else:
            print("kept", temporary)


if __name__ == "__main__":
    raise SystemExit(main())
