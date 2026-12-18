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
            check(len(bootstrap["tools"]) == 14 and bootstrap["system"] == "P-Memory", "bootstrap protocol")
            dashboard = client.get("/")
            check(dashboard.status_code == 200 and "P-Memory 管理台" in dashboard.text, "admin dashboard")
            unauthorized = client.get("/api/health", headers={"X-API-Key": ""})
            check(unauthorized.status_code == 401, "unauthorized rejected")

            source = client.post("/api/sources", json={
                "kind": "conversation", "title": "E2E 原始证据",
                "content": "用户明确说：我的常用平板是 Redmi Pad SE，也就是红米平板。",
            }).json()
            candidate = client.post("/api/memories/candidates", json={
                "entity": "user", "category": "DEVICES", "key": "device_tablet",
                "value": "Redmi Pad SE 红米平板", "type": "FACT", "confidence": 1.0,
                "detail": {"note": "用户明确说明", "confirmed": True},
                "source_ids": [source["source_id"]], "tags": ["设备"], "reason": "用户明确说明",
            }).json()
            device_id = candidate["memory_id"]
            check(candidate["candidate_status"] == "CREATED" and len(candidate["source_ids"]) == 2, "candidate created with sources")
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
                "entity": "user", "category": "USER_PROFILE", "key": "city", "value": "上海",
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
        check(len(tools["result"]["tools"]) == 14, "MCP tools/list")
        error_a, registered_a = client_a.tool("memory_register_client", {
            "client_id": "e2e-ai-a", "client_version": "1.0", "capabilities": ["tools"],
        })
        error_b, registered_b = client_b.tool("memory_register_client", {
            "client_id": "e2e-ai-b", "client_version": "2.0", "capabilities": ["tools"],
        })
        check(not error_a and not error_b and registered_a["registered"] and registered_b["registered"], "MCP client registration")
        error_add, added = client_a.tool("memory_add_candidate", {
            "entity": "user", "category": "PREFERENCES", "key": "favorite_editor",
            "value": "VS Code 编辑器", "type": "PREFERENCE", "confidence": 1.0,
            "detail": {"reason": "用户明确偏好"}, "tags": ["工具"], "reason": "MCP 客户端 A 提交",
        })
        check(not error_add and added["candidate_status"] == "CREATED", "MCP client A writes candidate")
        error_search, found = client_b.tool("memory_search", {"query": "VS Code 编辑器"})
        check(not error_search and found["count"] >= 1 and found["results"][0]["memory_id"] == added["memory_id"], "MCP client B reads shared memory")
        error_detail, shared_detail = client_b.tool("memory_get_detail", {"memory_id": added["memory_id"]})
        check(not error_detail and shared_detail["detail"]["reason"] == "用户明确偏好", "MCP client B expands detail")
        error_denied, denied = client_read.tool("memory_add_candidate", {
            "entity": "user", "category": "DEVICES", "key": "x", "value": "y",
        })
        check(error_denied and denied["error"]["code"] == "FORBIDDEN", "MCP read-only key cannot write")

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
