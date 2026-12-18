# P-Memory 架构说明

## 1. 总体结构

```text
AI 客户端 / 管理台 / 脚本
        │  REST (Bearer / X-API-Key)
        │  MCP JSON-RPC over HTTP (/mcp, /mcp/messages)
        │  MCP stdio 桥接 (python -m pmemory.mcp_stdio)
        ▼
pmemory.app (FastAPI)
  ├─ 认证：KeyManager（SHA-256 哈希存储、scope、撤销、last_used_at）
  ├─ 限流：进程内按 (scope, key_id / 来源 IP) 滑动窗口
  ├─ 审计：所有写操作与 HTTP 错误写入 audit_log
  ├─ REST 路由 + 静态管理台 admin.html
  └─ pmemory.mcp（14 个工具、工具调用权限映射）
        ▼
pmemory.service (MemoryService)
  ├─ bootstrap / first_read
  ├─ merge / archive
  ├─ 加密备份、校验、在线恢复
  └─ 业务规则编排
        ▼
pmemory.store (MemoryStore)
  ├─ SQLite（WAL、外键、busy_timeout=10s、autocommit 连接）
  ├─ 事务内 BEGIN IMMEDIATE（写串行化、并发版本检查）
  └─ FTS5 外部内容表 + 触发器
        ▼
data/pmemory.sqlite3
```

模块列表：

| 文件 | 职责 |
| --- | --- |
| `pmemory/config.py` | 读取 `.env` 与环境变量，生成不可变 `Settings`；确保目录存在 |
| `pmemory/errors.py` | 统一业务错误与 HTTP 状态码（401/403/404/409/422/429） |
| `pmemory/timeutil.py` | 强制带时区的 ISO-8601 解析与 UTC 归一化 |
| `pmemory/textindex.py` | NFKC 归一化、中英文分词与 FTS 查询表达式、标签归一化 |
| `pmemory/security.py` | API Key 签发/认证/撤销/轮换、Fernet 备份加解密 |
| `pmemory/store.py` | SQLite schema、连接池（线程本地 + generation）、CRUD、版本、来源、冲突、客户端、审计、FTS、统计 |
| `pmemory/service.py` | 首次读取、合并、归档、加密备份/恢复/校验 |
| `pmemory/app.py` | FastAPI 应用工厂、中间件、REST 路由、MCP HTTP 端点、管理台 |
| `pmemory/mcp.py` | MCP JSON-RPC `initialize` / `ping` / `tools/list` / `tools/call` 与 14 个工具实现 |
| `pmemory/mcp_stdio.py` | 标准输入输出 JSON-RPC ↔ HTTP 桥接，Key 只从环境变量/参数读取 |
| `pmemory/server.py` | `python -m pmemory.server` 入口，可选 uvicorn TLS |
| `pmemory/cli.py` | init、key issue/revoke/rotate/list、backup create/verify/restore、doctor、reindex |
| `pmemory/static/admin.html` | 无外部依赖的单页管理台，Key 只保存在页面内存 |

## 2. SQLite 数据模型

### memories（当前状态）

核心字段：`memory_id`（`mem_` + UUID hex）、`entity`、`category`、`key`、`value`、`value_norm`、`type`、`status`、`confidence`、`importance`、`created_at`、`updated_at`、`valid_from`、`valid_until`、`source_ids`（JSON 数组）、`detail_ref`、`tags`（JSON 数组，写入时归一化）、`version`、`checksum`（快照 canonical JSON 的 SHA-256）、`compact_text`、`detail_json`、`search_text`。

索引：`type`、`status`、`category`、`updated_at`、`entity`。

### versions（不可变历史）

每次状态变化插入一行：`version_id`、`memory_id`、`version`、`event`、`reason`、`snapshot`（完整记忆快照 JSON，含 detail/source_ids/tags/时间）、`snapshot_sha256`、`created_at`、`actor_id`（执行 Key）、`client_id`。`UNIQUE(memory_id, version)`。

事件类型：`ADD`、`UPDATE`、`MERGE_SOURCE`（重复候选合并来源）、`MERGE`（管理员合并主记忆）、`CONFLICT_ACCEPT`、`RESTORE`、`BATCH_UPDATE`、`DELETE`。

`restore_version` 会读取指定版本快照，将 `value/detail/status/confidence/tags/source_ids` 写回并生成一个新的版本（事件 `RESTORE`），不会删除中间历史。

### sources（原始证据归档）

`source_id`、`kind`（`conversation`/`message`/`document`/`manual`/`import`）、`title`、`client_id`、`actor_id`、`captured_at`、`redacted`、`content`、`content_sha256`、`metadata`。仅追加，无更新接口；只有管理员显式 `hard=true&purge_sources=true` 时才可能清理不再被任何记忆、版本或冲突引用的来源。

### conflicts（待确认变更）

`conflict_id`、`memory_id`、`proposed_value`、`proposed_detail`、`proposed_sources`、`reason`、`status`（`OPEN`/`RESOLVED`/`REJECTED`）、`created_at`、`resolved_at`、`resolved_by`、`resolution`。

`accept`：先把提议值/详情/来源应用到目标记忆（生成 `CONFLICT_ACCEPT` 版本），再把冲突标记为 `RESOLVED`；`reject` 仅标记 `REJECTED`，不修改记忆。

### clients（AI 客户端接入状态）

`client_id`（主键）、`client_version`、`capabilities`、`first_seen_at`、`last_seen_at`、`bootstrap_count`、`registered`。`memory_bootstrap` 会 touch 客户端（`registered=0` 直到调用 `memory_register_client`），注册客户端不会写入 `memories`。

### audit_log（操作审计）

`audit_id` 自增、`created_at`、`actor_id`、`client_id`、`action`、`resource_type`、`resource_id`、`result`、`status_code`、`detail` JSON。覆盖来源创建、候选新增、更新、合并、归档、恢复、删除、冲突创建/裁决、索引重建、Key 签发/撤销、备份恢复及 HTTP 错误。

### meta / FTS5

- `meta`：`schema_version=1`、`memory_protocol_version=1.0`、`system_name`、`initialized_at`。
- `memory_fts`：`fts5(search_text, content='memories', content_rowid='rowid', tokenize="unicode61 remove_diacritics 2")`；`memories_ai`/`memories_ad`/`memories_au` 三个触发器与主表写操作在同一事务中同步更新。

## 3. 中文关键词检索

SQLite 默认 `unicode61` 不会切分中文词，因此 P-Memory 在写入 `search_text` 前自行生成 token：

1. 对文本做 NFKC 归一化并 `casefold()`。
2. 连续 CJK 片段：索引**每个单字**和**相邻二元组**（例如“红米平板” → `红`、`米`、`平`、`板`、`红米`、`米平`、`平板`）。
3. 英文/数字连续片段：作为完整 token 索引，查询时长度 ≥2 的英文词使用前缀匹配（`word*`）。
4. 查询先尝试所有单元的 `AND`；无结果时回退 `OR` 并过滤常见中文疑问二元组（如“什么”“怎么”“是否”等），最后按 BM25 归一化分数 + key 精确匹配加分 + value 包含加分 + importance 权重排序。
5. 支持字段过滤：`category`、`type`、`status`、`entity`、`tag`（标签归一化为小写、空白转连字符）、`valid_from`、`valid_until`、`limit`。

已知边界：这是关键词/字词重叠检索，不是语义向量检索；同义改写、跨语言语义与复杂长问句可能召回不足（见 `reports/LIMITATIONS.md`）。

## 4. 候选记忆处理流程

`add_candidate` 的输入：`entity`、`category`、`key`、`value`、`type`（默认 `INFERENCE`）、`detail`、`source_ids`、`tags`、`confidence`、`reason`。

1. 校验必填字段、分类、类型、置信度、来源是否存在；若 `type=FACT` 且 `confidence<0.95`，降级为 `INFERENCE`。
2. 将候选摘要写入一条 `message` 来源（`metadata.candidate=true`），并与调用方提供的 `source_ids` 合并去重。
3. 查找同 `entity`（忽略大小写）、同 `category`、同 `key`（忽略大小写）的 `ACTIVE` 记忆：
   - 若存在归一化 value 相同者：合并新来源、标签，并用候选 detail 补齐现有 detail 缺失字段（现有字段优先）；调用 `update_memory(event="MERGE_SOURCE")` 生成新版本，返回 `candidate_status=DUPLICATE_MERGED`。
   - 若存在但 value 不同：不覆盖原记忆，创建 `OPEN` 冲突，返回 `candidate_status=CONFLICT_CREATED`、`memory_id`（原记忆）、`source_id`、`conflict`。
   - 若不存在：创建新记忆（`ADD`），返回 `candidate_status=CREATED`。

## 5. 并发与连接生命周期

- 每个 `MemoryStore` 使用线程本地 SQLite 连接，所有连接以 `isolation_level=None`（autocommit）打开，避免隐式事务长期持锁；显式写事务统一使用 `BEGIN IMMEDIATE`。
- `close_all_shared_connections()` 增加 generation 计数并关闭已登记连接；其他线程下次取连接时发现 generation 变化会自动重连，避免备份/恢复后使用已关闭连接。
- 备份通过 SQLite `backup` API 生成一致副本；恢复通过 SQLite `backup` API 将解密后的完整数据库页写回目标库（不删除 Windows 上仍可能被占用的 WAL/SHM 文件），随后重新执行 schema 初始化。
- `update_memory` 使用 `WHERE memory_id=? AND version=?` 乐观并发检查，冲突返回 409 `CONFLICT`。

## 6. 权限、限流与日志安全

- Key 明文形如 `pm_` + 32 字节随机 URL-safe token；`issued-keys.json` 只存 SHA-256 哈希与元数据；认证时对 `pm_invalid` 等统一返回 401，不泄露 key 是否存在。
- scope 层级：`admin` > `write_candidate` > `read`。REST 与 MCP 工具都按所需 scope 检查；MCP `tools/call` 与 HTTP 共用同一限流器。
- 限流桶：`read`、`write_candidate`、`admin`、`auth_fail`；默认每 60 秒 180/60/120/30 次，超限返回 429 + `Retry-After`。限流为进程内内存实现，重启后清零。
- 日志只记录版本、数据库路径、异常栈和 HTTP 访问行，不记录请求头或 API Key；`.secrets/`、`.env`、`data/`、`backups/`、`logs/`、`run/` 均在 `.gitignore` 中。
- HTTP 响应带 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`X-PMemory-Version`、`X-Response-Time-Ms`。

## 7. 备份格式

备份文件 `backups/pmemory-<UTC时间戳>.sqlite3.enc` 是 Fernet 密文，解密后为 canonical JSON：

```json
{"manifest": {"format":"pmemory-backup","format_version":1,"created_at":"...","system_version":"0.1.0","schema_version":"1","database_filename":"...","database_sha256":"...","include_secrets":false,"credentials_included":false,"encrypted_file":"...","encrypted_sha256":"..."}, "database": "<SQLite 文件字节的 hex>"}
```

旁边 `.manifest.json` 保存明文清单（含数据库 SHA-256、密文 SHA-256）。备份不包含 `.secrets/issued-keys.json` 与 `.secrets/backup.key`。默认保留最近 30 份（`PMEMORY_BACKUP_RETENTION`）。
