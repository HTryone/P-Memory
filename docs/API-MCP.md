# API 与 MCP 接入说明

基础地址（默认）：`http://127.0.0.1:8787`

## 1. 认证与通用约定

请求头二选一：

```http
Authorization: Bearer pm_xxxxxxxx
```

或：

```http
X-API-Key: pm_xxxxxxxx
X-Client-Id: codex-desktop
```

`X-Client-Id` 可选；未提供时使用签发 Key 时绑定的 `client_id`。所有时间字段为带时区的 ISO-8601（推荐 `2026-12-19T08:00:00+08:00` 或 `...Z`），服务端统一转 UTC 存储。

Scope：

| Scope | 能力 |
| --- | --- |
| `read` | health、protocol、bootstrap、first-read、search、list/get/detail/history/source、clients list、conflicts list、recent |
| `write_candidate`（含 read） | 上述读取 + 创建来源、提交候选、创建冲突、注册客户端 |
| `admin`（含 read/write_candidate） | 上述全部 + update、merge、archive、restore、delete、batch、conflict resolve、keys、audit、backup/restore、reindex |

成功响应为 JSON。错误响应格式：

```json
{"error": {"code": "VALIDATION_ERROR", "message": "...", "details": null}}
```

常见状态码：`400` MCP JSON 解析错误（JSON-RPC `-32700`）；`401 UNAUTHORIZED`；`403 FORBIDDEN`；`404 NOT_FOUND`；`409 CONFLICT`（并发版本冲突/冲突已裁决）；`422 VALIDATION_ERROR`；`429 RATE_LIMITED`（带 `Retry-After`）；`500 INTERNAL_ERROR`。

请求体大小上限默认 4 MiB（`PMEMORY_MAX_BODY_BYTES`）。

## 2. REST 端点

### 2.1 存活、协议与首次接入

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/healthz` | 无需 Key | 仅返回 `{"status":"ok","service":"P-Memory","version":"0.1.0"}`，不访问记忆数据 |
| GET | `/` | 无需 Key | 返回管理台 HTML；实际操作需要输入管理员 Key |
| GET | `/api/health` | read | 数据库状态、FTS5 integrity-check、记忆/来源/版本/客户端/冲突/审计计数 |
| GET | `/api/protocol` | read | 系统/协议版本与工具列表 |
| GET | `/api/bootstrap` | read | 系统版本、library_id、分类、类型、状态、14 个工具、读取规则、初始化状态、last_sync_at、next_step；同时 touch 客户端 |
| GET | `/api/first-read?limit=100` | read | 返回 Compact Memory 索引（ACTIVE，按 importance/updated_at 排序，最多 500） |
| POST | `/api/clients/register` | read | 注册客户端；body：`client_id`、`client_version`、`capabilities` |
| GET | `/api/clients` | admin | 列出客户端接入状态 |

`/api/bootstrap` 返回示例（节选）：

```json
{
  "system": "P-Memory",
  "system_version": "0.1.0",
  "memory_protocol_version": "1.0",
  "schema_version": "1",
  "library_id": "library_personal_001",
  "memory_version": 0,
  "categories": ["USER_PROFILE", "PREFERENCES", "..."],
  "tools": [{"name": "memory_bootstrap", "permission": "READ", "description": "..."}],
  "read_rules": ["Every new session: call memory_bootstrap before answering.", "..."],
  "initialization_state": {"database_ready": true, "compact_index_available": true, "fts5_keyword_search": true, "client": "codex-desktop"},
  "next_step": "Call memory_get_recent or GET /api/first-read to load the compact index, then memory_search for task-specific recall.",
  "last_sync_at": "2026-12-19T..."
}
```

### 2.2 来源（原始证据）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/sources` | write_candidate | body：`kind`（`conversation`/`message`/`document`/`manual`/`import`）、`title`、`content`、`metadata`、`captured_at`、`redacted`；返回含 `content_sha256` 的记录 |
| GET | `/api/sources?limit=100` | read | 来源元数据列表（不含完整 content） |
| GET | `/api/sources/{source_id}` | read | 读取完整来源内容与元数据；不存在返回 404 |

### 2.3 记忆检索与读取

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/search` | read | body：`query`（必填）、`category`、`type`、`status`（默认 `ACTIVE`）、`entity`、`tag`、`valid_from`、`valid_until`、`limit`（默认 20，最大 100）、`detail`（默认 false） |
| GET | `/api/memories` | read | 查询参数：`category`、`type`、`status`、`entity`、`tag`、`limit`（最大 500）、`detail`；默认不按状态过滤 |
| GET | `/api/memories/{memory_id}?detail=false` | read | 读取单条记忆，默认精简结构 |
| GET | `/api/memories/{memory_id}/detail` | read | 读取完整结构（包含 `detail` JSON） |
| GET | `/api/memories/{memory_id}/history` | read | 返回按 version 升序的完整快照、原因、actor_id、client_id、snapshot_sha256 |

`/api/search` 响应：

```json
{
  "query": "红米平板设备",
  "strategy": "all_terms",
  "units": [{"kind": "cjk", "term": "红米"}],
  "count": 1,
  "results": [{
    "memory_id": "mem_...", "entity": "user", "category": "DEVICES", "key": "device_tablet",
    "value": "Redmi Pad SE 红米平板", "type": "FACT", "status": "ACTIVE",
    "confidence": 1.0, "importance": 0.7, "created_at": "...", "updated_at": "...",
    "valid_from": null, "valid_until": null, "source_ids": ["src_..."], "detail_ref": null,
    "tags": ["设备"], "version": 1, "checksum": "...", "compact_text": "[DEVICES/FACT] device_tablet: ...",
    "score": 0.95, "match_strategy": "all_terms"
  }]
}
```

`detail=true` 时每条结果额外包含 `detail`。`strategy` 可能为 `all_terms`（全部单元 AND）、`any_term`（OR 回退）或 `none`。

### 2.4 候选记忆、更新、合并、归档、版本恢复

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/memories/candidates` | write_candidate | body：`entity`、`category`、`key`、`value`（必填）、`type`（默认 `INFERENCE`）、`detail`、`source_ids`、`tags`、`confidence`（默认 0.7）、`reason` |
| PUT | `/api/memories/{memory_id}` | admin | body 可含 `value`、`detail`、`status`、`confidence`、`tags`、`reason`；保留旧版本，并发版本不匹配返回 409 |
| POST | `/api/memories/{memory_id}/restore` | admin | body：`{"version": 1}`；将历史快照写回并生成新版本 |
| POST | `/api/memories/merge` | admin | body：`{"primary_id":"...", "duplicate_id":"...", "reason":"..."}`；合并来源/标签/置信度，保存重复快照到 `detail.duplicate_snapshot`，归档 duplicate，保留双方历史 |
| POST | `/api/memories/{memory_id}/archive` | admin | body：`{"status":"ARCHIVED" 或 "EXPIRED", "reason":"..."}`；不删除历史 |
| DELETE | `/api/memories/{memory_id}?hard=false&purge_sources=false&reason=...` | admin | 默认逻辑删除（`DELETED`，保留版本/来源）；`hard=true` 彻底删除记忆、版本与关联冲突；`purge_sources=true` 仅清理不再被任何记忆/版本/冲突引用的来源 |
| POST | `/api/memories/batch` | admin | body：`memory_ids`（1-200 个）、`patch`（可含 `value`/`detail`/`status`/`confidence`/`tags`）、`reason`；返回 `updated_count`、`error_count`、`updated`、`errors`（逐项独立执行） |

`POST /api/memories/candidates` 的三种返回形态：

1. 新建 / 重复合并：返回记忆对象，并带 `candidate_status`（`CREATED` 或 `DUPLICATE_MERGED`）与 `merged_source_id`；重复合并时 `version` 递增、来源/标签/缺失 detail 被合并，不新建记忆。
2. 冲突：返回 `{"status":"CONFLICT","candidate_status":"CONFLICT_CREATED","memory_id":"原记忆ID","source_id":"...","conflict":{...}}`，原记忆不被改写。
3. 校验失败：422 `VALIDATION_ERROR`（未知分类/类型、缺少字段、未知 source_id、置信度越界、低置信度 FACT 已自动降级而不会报错）。

`POST /api/memories/merge` 会先更新 primary（`event=MERGE`），再把 duplicate 置为 `ARCHIVED`（生成 duplicate 的新版本），因此双方 `history` 都保留。

### 2.5 冲突工作流

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/conflicts` | write_candidate | body：`memory_id`、`proposed_value`、`reason`、`proposed_detail`、`proposed_sources`；创建 `OPEN` 冲突并写入审计 |
| GET | `/api/conflicts?status=OPEN` | read | 按状态列出冲突（默认 OPEN） |
| POST | `/api/conflicts/{conflict_id}/resolve` | admin | body：`{"resolution":"accept" 或 "reject"}`；`accept` 应用提议值/详情/来源并生成 `CONFLICT_ACCEPT` 版本，返回冲突对象及 `applied_memory`；`reject` 仅标记 `REJECTED` |

### 2.6 管理：审计、密钥、备份、索引

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/audit?limit=200` | admin | 最近操作审计（最大 1000） |
| GET | `/api/keys` | admin | 列出 Key 元数据（不含明文/哈希） |
| POST | `/api/keys` | admin | body：`label`、`client_id`、`scopes`（`read`/`write_candidate`/`admin` 子集）；返回 `{"key":"pm_...","record":{...}}`；明文只返回这一次 |
| DELETE | `/api/keys/{key_id}` | admin | 撤销 Key；之后认证返回 401，已签发记录保留 `revoked_at` |
| POST | `/api/backup` | admin | 创建加密备份，返回 `backup_file`、`manifest_file`、`database_sha256`、`encrypted_sha256` |
| GET | `/api/backups` | admin | 列出备份文件、大小、创建时间 |
| POST | `/api/backup/verify` | admin | body：`{"file":"<备份目录内路径>"}`；解密并校验 SHA-256 + SQLite `integrity_check`，返回 `valid`、`integrity`、`manifest` |
| POST | `/api/backup/restore` | admin | body：`{"file":"<备份目录内路径>","confirm_phrase":"RESTORE OVERWRITE"}`；先创建 `pre-restore-*.sqlite3` 安全副本，再用 SQLite backup API 在线写回并返回 `restored_database_sha256`、`safety_backup`、`restart_required:false` |
| POST | `/api/admin/reindex` | admin | 重建 FTS5 索引（`INSERT INTO memory_fts(memory_fts) VALUES('rebuild')`）并返回健康状态 |

备份路径必须在配置的 backup 目录内部，否则 422；恢复确认短语必须严格等于 `RESTORE OVERWRITE`。

## 3. MCP 工具

工具权限与 REST 一致，权限不足时 `tools/call` 返回 `result.isError=true`，`content[0].text` 为 JSON 错误信息（包含 `error.code`）。未知工具返回 JSON-RPC result 错误内容（含 `UNKNOWN_TOOL`）。

| MCP 工具 | Scope | 映射/说明 |
| --- | --- | --- |
| `memory_bootstrap` | read | 同 `/api/bootstrap` |
| `memory_register_client` | read | 参数 `client_id`（必填）、`client_version`、`capabilities`；只写 `clients` 表 |
| `memory_search` | read | 参数 `query`（必填）、`category`、`type`、`status`（默认 ACTIVE）、`entity`、`tag`、`valid_from`、`valid_until`、`limit`、`detail` |
| `memory_get` | read | 参数 `memory_id`；精简记忆 |
| `memory_get_detail` | read | 参数 `memory_id`；含完整 detail |
| `memory_get_source` | read | 参数 `source_id`；完整来源证据 |
| `memory_add_candidate` | write_candidate | 参数 `entity`、`category`、`key`、`value`（必填）、`type`、`detail`、`source_ids`、`tags`、`confidence`、`reason` |
| `memory_update` | admin | 参数 `memory_id`、`reason`（必填）及可选 `value`/`detail`/`status`/`confidence`/`tags` |
| `memory_merge` | admin | 参数 `primary_id`、`duplicate_id`、`reason` |
| `memory_archive` | admin | 参数 `memory_id`、`status`（默认 ARCHIVED）、`reason` |
| `memory_restore` | admin | 参数 `memory_id`、`version` |
| `memory_history` | read | 参数 `memory_id` |
| `memory_get_recent` | read | 参数 `limit`（默认 20，最大 200）、`category`、`tag`；用于读取 Compact Memory 列表 |
| `memory_health` | read | 同 `/api/health` |

说明：删除、批量修改、冲突裁决、密钥/备份管理属于管理员高风险操作，仅通过 REST/管理台/CLI 暴露，不在 14 个 MCP 工具内；普通 AI 使用 `write_candidate` Key 无法调用这些接口。

## 4. MCP 传输

### 4.1 HTTP JSON-RPC

`POST /mcp` 与 `POST /mcp/messages` 等价，支持 JSON-RPC 2.0 方法：`initialize`、`notifications/initialized`（返回 202 空 body）、`ping`、`tools/list`、`tools/call`。示例：

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","clientInfo":{"name":"my-ai","version":"1.0"}}}
```

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"memory_search","arguments":{"query":"红米平板设备"}}}
```

支持的协议版本协商：`2025-06-18`（默认）、`2025-03-26`、`2024-11-05`。`GET /mcp` 返回服务信息与端点说明。

### 4.2 stdio 桥接

```powershell
$env:PMEMORY_URL = 'http://127.0.0.1:8787'
$env:PMEMORY_API_KEY = '<从 .secrets/client-keys.txt 读取，勿写入公开配置>'
$env:PMEMORY_CLIENT_ID = 'codex-desktop'
python -m pmemory.mcp_stdio
```

- 支持 `--url`、`--api-key`、`--client-id`、`--timeout` 覆盖环境变量；`PMEMORY_URL` 可写基础地址或直接写 `.../mcp` / `.../mcp/messages`。
- 每行一个 JSON-RPC 消息；通知（无 id）不会输出响应；stdout 只输出 JSON-RPC，错误诊断写入 stderr。
- 不把 Key 写入文件或日志；未设置 `PMEMORY_API_KEY` 时退出码 2。

### 4.3 首次接入流程（MCP 客户端提示词/工具编排）

```text
1) memory_bootstrap()                       -> 读取系统版本、tools、read_rules、last_sync_at
2) memory_register_client(client_id, ...)   -> 记录客户端接入（首次接入时）
3) memory_get_recent(limit=100)             -> 读取 Compact Memory 索引（或 REST GET /api/first-read）
4) memory_search(query=当前任务关键词)        -> 获取相关记忆 ID/摘要/分数
5) memory_get_detail(memory_id)             -> 需要精确事实时展开 detail
6) memory_get_source(source_id)             -> 需要原文/证据时读取来源归档
7) 对话出现长期有效新信息时 memory_add_candidate(...)
```

每次新会话都必须重新执行 1、3、4，因为 AI 会话上下文不保证跨会话保留；不要重复创建用户资料或覆盖已有记忆。
