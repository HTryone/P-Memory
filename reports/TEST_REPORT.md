# P-Memory 实际功能测试报告

测试日期：2026-12-19（Windows 本机时间）

## 1. 测试环境

| 项目 | 实际值 |
| --- | --- |
| 操作系统 | Windows-11-10.0.26200-SP0 |
| Python | 3.14.3 |
| SQLite | 3.50.4（FTS5 可用） |
| FastAPI | 0.141.1 |
| Uvicorn | 0.52.4 |
| Pydantic | 2.13.4 |
| cryptography | 47.0.0 |
| httpx | 0.28.1 |
| 服务版本 | P-Memory `0.1.0`，schema `1`，MCP protocol `2025-06-18` |
| 外部依赖 | 无 Ollama、无本地 LLM、无 Docker、无 WSL、无 Postgres |

## 2. 阶段一：Mem0 审计

基于官方 `v2.2.1` 源码快照（tag commit `94c3fe9f238f3dbf29c9ce98643bd71eb13077cd`，审计时 `main` 为 `01e71093f862b7a76d83384433f7be3a955da06e`），静态检查了 `pyproject.toml`、`LICENSE`、`server/`、`docker-compose.yaml`、`mem0/memory/main.py`、`integrations/` 等。结论：Apache-2.0；官方自托管栈为 Docker Compose + Postgres pgvector + Dashboard + 云端 LLM/embedder Key；具备 API Key/用户、Dashboard、请求日志与历史事件，但缺少本项目要求的中文 FTS、类型分层、不可变来源归档、冲突/合并/回滚、读写 scope 与 AI 客户端 bootstrap 协议。未安装或运行 Mem0，未使用任何真实个人数据。完整分析见 `docs/MEM0-AUDIT.md`。

## 3. 自动化测试（隔离临时数据库）

命令：

```powershell
python scripts\run-tests.py
```

实际结果：**TOTAL 6 PASSED 6 FAILED 0（约 4.1 秒）**

| 测试用例 | 覆盖内容 | 结果 |
| --- | --- | --- |
| `test_direct_store_and_fts` | 来源归档与 SHA-256、新增记忆、中英文检索、更新、版本历史、恢复版本、FTS5 健康检查 | PASS |
| `test_http_auth_search_backup_restore` | 鉴权 401/403、scope 隔离、bootstrap 14 工具、中文检索、详情/来源、更新与历史、冲突、MCP HTTP initialize/tools/list/tools/call、加密备份校验、在线恢复 | PASS |
| `test_candidate_dedupe_conflict_and_resolution` | 候选创建、提供的 source_ids 归档关联、相同事实重复提交自动合并来源/标签/detail（`MERGE_SOURCE`，版本 1→2）、不同事实创建冲突且不覆盖、reject 不改记忆、accept 应用提议值/详情/来源（版本 3，事件 `CONFLICT_ACCEPT`）、低置信度 FACT 降级为 INFERENCE | PASS |
| `test_merge_delete_batch_and_reindex` | 合并主/副记忆并合并来源和快照、归档、恢复历史版本、逻辑删除、批量修改 200 原子项/缺失项错误统计、FTS5 rebuild 后检索、彻底删除记忆并清理未引用来源（记忆/来源 404、检索不再命中） | PASS |
| `test_rate_limit_and_request_validation` | 非法 JSON 返回 422 而非 500、读限流第 3 次 429 + `Retry-After`、认证失败限流、MCP 非法 JSON 返回 JSON-RPC `-32700`/HTTP 400 | PASS |
| `test_mcp_stdio_two_clients_and_permissions` | 真实 `python -m pmemory.mcp_stdio` 子进程：initialize/tools/list(14)、注册两个客户端、客户端 A 写候选、客户端 B 用中文检索到同一记忆并读取精简值、只读 Key 写入被拒 403/FORBIDDEN、客户端列表含两个注册客户端、撤销 Key 后调用返回 UNAUTHORIZED | PASS |

## 4. 真实进程端到端验证（隔离目录 + 随机端口 + 重启）

命令：

```powershell
python scripts\verify-e2e.py
```

该脚本用随机空闲端口启动真实 `python -m pmemory.server` 子进程，使用临时 `data/backups/logs/.secrets`，不触碰生产数据库。实际结果 **29 项全部 PASS，E2E PASS**：

1. health 与 FTS5 `ok`
2. 初始隔离数据库为空
3. bootstrap 返回 `P-Memory` 与 14 个工具
4. 管理台 `GET /` 返回 200 且包含“P-Memory 管理台”
5. 无 Key 访问 `/api/health` 返回 401
6. 候选创建成功并关联调用方来源 + 内部候选来源（2 个 source）
7. 中文关键词“红米平板设备”检索命中正确记忆
8. `memory_get_detail` 展开完整结构化 detail
9. 来源归档可读取原始中文内容
10. 更新生成版本 2
11. 恢复历史版本 2 生成版本 4，值正确回滚
12. history 版本序列 `[1,2,3,4]`
13. 加密备份校验 `valid=true`、SQLite `integrity=ok`
14. 备份后修改为“杭州市”，在线恢复后回到备份时点“北京市”，返回数据库 SHA-256 与备份一致
15. 冲突 accept 后记忆值更新为“苏州市”
16. FTS 重建后 `fts5=ok`，搜索“苏州城市”命中
17. MCP stdio `initialize` 返回 `pmemory`
18. `tools/list` 返回 14 个工具
19. 两个 MCP 客户端分别注册成功
20. MCP 客户端 A 提交候选（`CREATED`）
21. MCP 客户端 B 用中文“VS Code 编辑器”检索到 A 写入的同一记忆
22. MCP 客户端 B 展开 detail 读取到“用户明确偏好”
23. 只读 Key 调用 `memory_add_candidate` 返回 `isError=true`、`FORBIDDEN`
24. HTTP 撤销 Key 返回 200
25. 被撤销 Key 再调用 MCP 返回 `UNAUTHORIZED`
26. 终止并重新启动真实服务进程后，记忆值与版本 4 保留
27. 重启后中文搜索“红米平板”仍命中
28. 重启后 `/api/health` 为 `healthy` 且 `fts5=ok`
29. 客户端表中记录了 `e2e-ai-a`、`e2e-ai-b`

## 5. 生产部署实测（`127.0.0.1:8787`，干净数据库）

完成合成数据清理与数据库重置后，使用 `scripts\start-server.ps1` 启动生产服务并执行只读/无写入冒烟检查：

- `GET /healthz` → 200，`{"status":"ok","service":"P-Memory","version":"0.1.0"}`
- `GET /api/health`（admin Key）→ 200，`healthy`，`fts5=ok`，`memories=0`，`sources=0`
- `GET /api/bootstrap` → 200，`P-Memory 0.1.0`，`tools=14`
- `GET /` → 200，返回新版“P-Memory 管理台”
- `GET /api/keys` → 4 个已签发 Key（`local-admin` 全权限；`codex-desktop`、`second-ai` 为读+候选写入；`android-readonly` 只读），全部有效；响应不含 Key 明文/哈希
- 只读 Key `POST /api/search` → 200，`count=0`（干净库）
- 只读 Key `POST /api/admin/reindex` → 403 `FORBIDDEN`
- 只读 Key 通过真实 MCP stdio 调用 `memory_add_candidate` → `isError=true`，`FORBIDDEN`
- 真实 MCP stdio（`codex-desktop` Key）`initialize` + `tools/list`（14）+ `memory_health` → `healthy`，`memories=0`
- 管理员 `POST /api/backup` → 生成 `backups/pmemory-2026-12-18T23-24-13-659Z.sqlite3.enc`；`POST /api/backup/verify` → `valid=true`、`integrity=ok`；`GET /api/backups` → `backup_count=1`
- 最终复查数据库：`memories=0`、`sources=0`、`versions=0`，未留下任何合成记忆

说明：`GET /api/bootstrap` 的冒烟检查会让 `clients` 表出现 `clients` 接入元数据（非用户记忆）；审计日志保留运维访问记录。真实个人记忆仍为 0 条，等待用户首次写入。

## 6. 数据清理与密钥安全

- 已停止旧服务进程，删除旧 `data/`、`backups/`、`logs/`、`run/` 与 `.secrets/issued-keys.json`、`backup.key`，移除 `tests/_tmp_test.py`。
- 重新执行 `python -m pmemory.cli init --label local-admin` 初始化全新数据库；当前真实记忆数为 0。
- 重新签发 4 个客户端 Key，明文只写入 `.secrets/client-keys.txt`（`.gitignore` 忽略，ACL 仅本机用户与 Codex 沙箱账户可访问）；未在本文档、日志、公开配置中写入任何明文 Key（已扫描公开/仓库文件，明文 Key 泄漏计数为 0）。
- 首次生产备份已生成 `.secrets/backup.key`（Fernet 密钥）；请把该文件与 `backups/` 分开离线保存，否则加密备份无法在灾难场景恢复。
- 生产数据库与密钥文件未被上传到任何外部服务。

## 7. 尚未完成的验收项

- “Windows 与 Android 可以远程访问”：Windows 本机服务已验证；**真实 Android 设备远程访问未实测**（需要配置 TLS/反向代理与 Windows 防火墙，见 `docs/DEPLOYMENT.md`）。
- “两个不同 AI 能读取同一份记忆”：已在协议层用**两个独立 MCP stdio 客户端进程 + 两个独立 Key/client_id** 完成共享读写验证；尚未连接两个真实第三方 AI 应用账号做 GUI 级验证。
- “AI 从对话中自动提取”：由接入的 AI 按读取规则在对话中判断并调用 `memory_add_candidate`；服务端不内置云端 LLM 抽取流水线（符合“基础搜索不依赖模型”，但自动提取依赖客户端提示词/工具调用）。

其余验收项（中文检索、精简/详情、来源不丢、版本查看与恢复、无 Ollama 运行、重启持久化、备份恢复、未授权拒绝、Key 撤销、冲突/合并/去重）均已实际验证。
