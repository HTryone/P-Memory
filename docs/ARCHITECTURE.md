# P-Memory 架构说明

## 1. 总体结构

```text
AI 客户端 / 脚本
        │  REST (Bearer / X-API-Key)
        │  MCP JSON-RPC over HTTP (/mcp, /mcp/messages)
        │  MCP stdio 桥接 (python -m pmemory.mcp_stdio)
        ▼
pmemory.app (FastAPI)
  ├─ 认证：KeyManager（SHA-256 哈希存储、scope、撤销、last_used_at）
  ├─ 限流：进程内按 (scope, key_id / 来源 IP) 滑动窗口
  ├─ 审计：所有写操作与 HTTP 错误写入 audit_log
  ├─ REST API（不提供管理后台）
  └─ pmemory.mcp（23 个工具、工具调用权限映射）
        ▼
pmemory.service (MemoryService)
  ├─ bootstrap / first_read
  ├─ merge / archive / consolidate / evolve / maintenance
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
| `pmemory/instructions.py` | DB 托管指令文档的默认种子与 `{{client_id}}` 渲染 |
| `pmemory/service.py` | 有界 bootstrap、首次读取、合并、归档、周期自我维护、加密备份/恢复/校验 |
| `pmemory/scope.py` | 统一解析 `bound` / `explicit` / `unbound` / `unscoped` 四态工作区作用域 |
| `pmemory/workspace_paths.py` | 绝对路径规范化、Windows 大小写/边界处理、最长前缀匹配与工作区请求头编码 |
| `pmemory/app.py` | FastAPI 应用工厂、中间件、REST 路由、MCP HTTP 端点 |
| `pmemory/mcp.py` | MCP JSON-RPC `initialize` / `ping` / `tools/list` / `tools/call` 与 23 个工具实现 |
| `pmemory/mcp_stdio.py` | 标准输入输出 JSON-RPC ↔ HTTP 桥接，自动上报工作区；Key 只从环境变量/参数读取 |
| `pmemory/server.py` | `python -m pmemory.server` 入口，可选 uvicorn TLS |
| `pmemory/cli.py` | init、key issue/revoke/rotate/list、backup create/verify/restore、instruction list/show/set/history、doctor、reindex |

## 2. SQLite 数据模型

### memories（当前状态）

核心字段：`memory_id`（`mem_` + UUID hex）、`entity`、`category`、`key`、`value`、`value_norm`、`type`、`status`、`confidence`、`importance`（有效值）、`importance_base`（人工/基础值）、`auto_delta`（有界自动增量）、`hit_count`、`reinforced_hits`、`last_used_at`、`importance_updated_at`、`created_at`、`updated_at`、`valid_from`、`valid_until`、`source_ids`、`detail_ref`、`tags`、`version`、`checksum`、`compact_text`、`detail_json`、`search_text`。

索引：`type`、`status`、`category`、`updated_at`、`entity`、`domain`、`importance(status, importance DESC, updated_at DESC)`、`last_used_at`。

### versions（不可变历史）

每次状态变化插入一行：`version_id`、`memory_id`、`version`、`event`、`reason`、`snapshot`（完整记忆快照 JSON，含 detail/source_ids/tags/时间）、`snapshot_sha256`、`created_at`、`actor_id`（执行 Key）、`client_id`。`UNIQUE(memory_id, version)`。

事件类型：`ADD`、`UPDATE`、`SUPERSEDE`（更强候选或显式替代）、`APPEND`（任务收尾日志追加）、`MERGE_SOURCE`、`MERGE`（主记忆合并）、`CONFLICT_ACCEPT`、`RESTORE`、`RECLASSIFY`、`BATCH_UPDATE`、`DELETE`。周期 importance 演化写审计汇总而不为每次微调制造版本噪音。

`restore_version` 会读取指定版本快照，将 `value/detail/status/confidence/tags/source_ids` 写回并生成一个新的版本（事件 `RESTORE`），不会删除中间历史。

### sources（原始证据归档）

`source_id`、`domain`（可空）、`kind`（`conversation`/`message`/`document`/`manual`/`import`）、`title`、`client_id`、`actor_id`、`captured_at`、`redacted`、`content`、`content_sha256`、`metadata`。仅追加，无更新接口；只有管理员显式 `hard=true&purge_sources=true` 时才可能清理不再被任何记忆、版本或冲突引用的来源。

新来源的写入请求可用 `domain` 或 `workspace` 解析目标业务域，落库时只持久化解析后的 `domain`，不另存工作区路径。schema 4 升级为旧表无损增加可空 `domain` 列：仅被单一业务域记忆引用的旧来源自动回填该域；被多个域引用的历史混合来源和孤立来源保持 `NULL`。记忆重新归类会在同一事务重算其关联来源：仅被单一域引用时归属该域，仍被多域引用或无引用时保持 `NULL`。作用域读取与引用校验会拒绝其他域来源：显式 `domain` 必须可见；旧 `NULL` 来源只有被当前可见域记忆引用时才可见，混合或孤立来源不会向已绑定域暴露。

### conflicts（待确认变更）

`conflict_id`、`memory_id`、`proposed_value`、`proposed_detail`、`proposed_sources`、`reason`、`status`（`OPEN`/`RESOLVED`/`REJECTED`）、`created_at`、`resolved_at`、`resolved_by`、`resolution`。

`accept`：先把提议值/详情/来源应用到目标记忆（生成 `CONFLICT_ACCEPT` 版本），再把冲突标记为 `RESOLVED`；`reject` 仅标记 `REJECTED`，不修改记忆。

### clients（AI 客户端接入状态）

`client_id`（主键）、`client_version`、`capabilities`、`first_seen_at`、`last_seen_at`、`bootstrap_count`、`registered`。`memory_bootstrap` 会 touch 客户端（`registered=0` 直到调用 `memory_register_client`），注册客户端不会写入 `memories`。

### audit_log（操作审计）

`audit_id` 自增、`created_at`、`actor_id`、`client_id`、`action`、`resource_type`、`resource_id`、`result`、`status_code`、`detail` JSON。覆盖来源创建、候选新增、更新、合并、归档、恢复、删除、冲突创建/裁决、索引重建、Key 签发/撤销、备份恢复及 HTTP 错误。

### closeout_entries（独立收尾日志条目）

`entry_id`（主键）、`memory_id`、`domain`、`entry_index`、`logged_at`、`value`、`detail_json`、`type`、`client_id`、`source_id`、`workspace_path`、`workspace_key`、`log_version`、`created_at`。`(memory_id, entry_index)` 唯一；保留 `task_closeout_log` 聚合记忆与 `detail.entries` 兼容形态，同时让每条任务历史独立可查。初始化时把旧 `detail.entries` 幂等回填到本表，新的追加在各自原生写入后落一条独立记录。`domain` 记录写入时归属，后续记忆重新归类不会改写历史任务条目。

### meta / FTS5

- `meta`：`schema_version=5`、`memory_protocol_version=1.4`、`system_name`、`initialized_at`、`vocabulary_version`、`maintenance_last_run`、`maintenance_last_report`。
- `memory_fts`：`fts5(search_text, content='memories', content_rowid='rowid', tokenize="unicode61 remove_diacritics 2")`；`memories_ai`/`memories_ad`/`memories_au` 三个触发器与主表写操作在同一事务中同步更新。

### instruction_docs / instruction_doc_versions（DB 托管指令文档）

`instruction_docs` 保存当前规范正文：`doc_key`、`title`、`format`、`content`、`version`、`checksum`、`created_at`、`updated_at`、`updated_by`、`updated_client`。`instruction_doc_versions` 以 `(doc_key, version)` 保存每次创建/修改的完整快照、修改原因与操作者。初始化时自动种入 `global-memory`、`client-onboarding`、`vocabulary-guide`、`memory-migration`、`correction-guide`，不覆盖已有文档；服务端读取时把 `{{client_id}}` 渲染为当前客户端。

### workspace_bindings（工作区 → 业务域）

`workspace_key`（规范化绝对路径，Windows 小写归一，主键）、`workspace_path`、`domain_id`、`active`、`created_at`、`updated_at`、`created_by`、`updated_by`。匹配按完整目录边界和最长前缀；`general` 不可作为绑定域，解绑保留停用记录并写审计。

## 3. 中文关键词检索

SQLite 默认 `unicode61` 不会切分中文词，因此 P-Memory 在写入 `search_text` 前自行生成 token：

1. 对文本做 NFKC 归一化并 `casefold()`。
2. 连续 CJK 片段：索引**每个单字**和**相邻二元组**（例如“红米平板” → `红`、`米`、`平`、`板`、`红米`、`米平`、`平板`）。
3. 英文/数字连续片段：作为完整 token 索引，查询时长度 ≥2 的英文词使用前缀匹配（`word*`）。
4. 查询先尝试所有单元的 `AND`；无结果时回退 `OR` 并过滤常见中文疑问二元组（如“什么”“怎么”“是否”等），最后按 BM25 归一化分数 + key 精确匹配加分 + value 包含加分 + importance 权重排序。
5. 支持字段过滤：`category`、`type`、`status`、`entity`、`tag`（标签归一化为小写、空白转连字符）、`valid_from`、`valid_until`、`limit`。

已知边界：这是关键词/字词重叠检索，不是语义向量检索；同义改写、跨语言语义与复杂长问句可能召回不足（见 `reports/LIMITATIONS.md`）。

## 4. 候选记忆处理流程

`add_candidate` 的输入：`domain`、`entity`、`category`、`key`、`value`、`type`（默认 `INFERENCE`）、`detail`、`source_ids`、`tags`、`confidence`、可选 `importance`/`supersedes`、`reason`。

1. 校验必填字段、分类、类型、置信度、来源是否存在；若 `type=FACT` 且 `confidence<0.95`，降级为 `INFERENCE`。
2. 将候选摘要写入一条 `message` 来源（`metadata.candidate=true`），并与调用方提供的 `source_ids` 合并去重。
3. 标准收尾日志身份 `task / EVENTS / task_closeout_log` 走原生追加：首次 `ADD`，后续把条目追加到 `detail.entries` 并生成 `APPEND` 版本，跳过普通同 key 冲突判定；`type` 固定为 `INFERENCE` 且自动补 `日志` tag。各 ACTIVE 域和新激活域自动预置这三个核心词条。
4. 其他候选查找同 `entity`（忽略大小写）、同 `category`、同 `key`（忽略大小写）的 `ACTIVE` 记忆：
   - 若存在归一化 value 相同者：合并新来源、标签，并用候选 detail 补齐现有 detail 缺失字段（现有字段优先）；调用 `update_memory(event="MERGE_SOURCE")` 生成新版本，返回 `candidate_status=DUPLICATE_MERGED`。
   - 若存在但 value 不同：type 等级更高（`UNKNOWN < INFERENCE < GOAL < PREFERENCE=FACT`），或同等级且 confidence 不低于旧值，或 `supersedes` 明确指向该 ACTIVE 记忆时，生成 `SUPERSEDE` 新版本并返回 `AUTO_UPDATED`；否则保留原值并创建 `OPEN` 冲突，返回 `CONFLICT_CREATED`。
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
{"manifest": {"format":"pmemory-backup","format_version":1,"created_at":"...","system_version":"0.5.1","schema_version":"5","database_filename":"...","database_sha256":"...","include_secrets":false,"credentials_included":false,"encrypted_file":"...","encrypted_sha256":"..."}, "database": "<SQLite 文件字节的 hex>"}
```

旁边 `.manifest.json` 保存明文清单（含数据库 SHA-256、密文 SHA-256）。备份不包含 `.secrets/issued-keys.json` 与 `.secrets/backup.key`。默认保留最近 30 份（`PMEMORY_BACKUP_RETENTION`）。

## 8. v0.2.0 词表与权限架构（schema 2 / protocol 1.1）

- 新增表：`vocab_domains`（业务域）、`vocab_terms`（entity/key/tag 词条，含状态/版本/值格式/枚举/示例/审核字段/merged_into）、`vocab_term_aliases`（同一域+维度内标准名与别名的唯一映射）。`memories` 新增 `domain` 列并默认 `general`。
- 初始化迁移：`MemoryStore.initialize()` 检测旧库并 `ALTER TABLE memories ADD COLUMN domain`；`meta.schema_version` 升为 `2`，`memory_protocol_version` 升为 `1.1`；`_seed_vocabulary()` 创建 `general` 域与 `user` entity，并扫描现有记忆把旧 `entity/key/tags` 自动登记为 ACTIVE 词条，旧数据不丢不改。
- 词表版本：`meta.vocabulary_version` 每次词表变更递增；`bootstrap` / `first-read` 下发；写入/检索/归类统一通过 `_resolve_term_row` 解析标准名或别名。
- 记忆去重键升级为 `domain + entity_term(规范名) + category + key_term(规范名)`；`memory_reclassify` 支持修改 `entity/category/key/domain/type` 并写 `RECLASSIFY` 版本。
- 权限从三级扩展为 `read / write_candidate / propose_term / manage_memory / manage_vocabulary / admin`，`admin` 兼容全部；`write_candidate` 隐含 `read + propose_term`；`manage_vocabulary` 隐含 `read + propose_term`；`manage_memory` 隐含 `read`。
- 限流桶按实际 scope 映射：`read`→rate_read，`write_candidate/propose_term`→rate_write，`manage_memory/manage_vocabulary/admin`→rate_admin。
- 新增审计动作：`vocab.domain.create`、`vocab.term.propose/activate/approve/reject/update/deprecate/merge`、`memory.reclassify`。
- `memory_bootstrap` 返回完整 `onboarding`（清单/工作流/示例）、`permissions`、`vocabulary`，让新客户端首次接入即可自助完成；MCP `initialize.instructions` 也包含首次调用 bootstrap 的指引。
- MCP 工具由 14 个增至 19 个：新增 `memory_propose_term`、`memory_list_vocabulary`、`memory_review_term`、`memory_reclassify`、`memory_get_instruction`。
- 新增 `instruction_docs` / `instruction_doc_versions`：运行规范（全局记忆、接入、词表、迁移、纠错）存放在 SQLite 并由 `memory_bootstrap` 自动下发；`global_instructions` 与 `compact_index` 默认加载，仓库不再维护重复的客户端规范长文档。
- 备份/恢复自动包含新表；恢复后 `MemoryStore.initialize()` 再次执行兼容迁移与词表种子。

## 9. v0.2.2 永久默认与零人工接入

- `global-memory` / `client-onboarding` 定义“说一次即永久默认”：托管块写入客户端全局规则后，每个新会话自动 bootstrap、自更新、检索与写收尾日志，无需用户重复提醒。
- `bootstrap.global_rules_sync` 下发当前全局规则版本、SHA-256、当前实例 `--url`/`--key-file`、独占行起止标记、可直接执行的 `--self-update` 命令与未知客户端回退命令；`onboarding.zero_touch` 列出完整授权、MCP/REST 路径和阻塞条件。
- `install-client-instructions.py` 支持已知客户端自动定位、幂等替换、`.pmemory.bak`、批量 `--sync-known`、本机 AI 默认 admin Key 签发、低权限 `shared-ai` 自动升级与失效自动替换；只有外部分享才使用低权限 Key。即使全局规则正文包含标记文本，也只匹配独占一整行的起止标记，BOM 保留，损坏标记安全失败。Key 只对当前默认本机实例签发，先验证新 Key 再在加锁的 0600 临时文件原子切换并撤销旧 Key，失败自动清理临时文件。所有输出与异常均不包含 Key。
- `start-server.ps1` 在服务健康后自动运行 `--sync-known --provision-key`，因此开机启动、服务升级和手动启动都会自动收敛本机客户端；同步失败以非零退出码报告。核心收尾词条禁止改名、弃用、合并或改绑类别，避免原生追加身份失效。MCP `initialize.instructions` 动态读取 DB 中 `global-memory` 与 `client-onboarding`。

## 10. v0.2.3 本机 AI 默认 admin

- 权限策略固定为“受信任本机 AI 默认最高权限，只有外部分享才降权”；`shared-ai` 自动签发为 `admin`。
- 已有有效低权限 `shared-ai` 会被自动轮换为 admin，更新 Codex/DSH 凭据并撤销旧低权限 Key；`admin` 与 `android-readonly` 不受影响。

## 11. v0.3.0 有界上下文与周期自我维护（schema 3 / protocol 1.2）

- **有界上下文**：`bootstrap` 默认总预算 `PMEMORY_BOOTSTRAP_MAX_BYTES=65536`。`vocabulary` 使用只含选词字段的紧凑清单（默认上限 16000 字节，定义/示例省略，可截断并带 guidance）；`compact_index` 使用精简字段和字节预算（默认 8000 字节、最多 100 条），按 `importance DESC, updated_at DESC` 选入。响应带 `context_budget`，完整词表和更深记忆通过显式按需接口加载。全局规则不再重复携带 template 副本。
- **自动升版**：同一 `domain + entity + category + key` 的候选值不同时，按 `UNKNOWN(0) < INFERENCE(1) < GOAL(2) < PREFERENCE=FACT(3)` 比较；等级更高，或同等级且 confidence 不低于旧值，或显式 `supersedes` 指向该 ACTIVE 记忆，生成 `SUPERSEDE` 版本并返回 `AUTO_UPDATED`；更弱/不可比的分歧仍进入冲突队列。
- **自动合并**：`consolidate` 只在知识类目内按领域/类目/type 等级分组，先识别归一化后完全重复的值，再用字符 bigram Jaccard（默认 `0.86`）识别足够长的近似重复；短值和运行状态/日志不自动合并。主记忆按 confidence/importance/hit_count/来源数择优，吸收来源与标签并累积 `detail.merged_from`，重复记忆归档且保留完整历史。
- **有界进化**：REST/MCP 的外部 `memory_search` 命中与 `memory_get`/详情读取记录 `hit_count`、`reinforced_hits`、`last_used_at`，内部管理读取不自动计分。每次周期将命中转为至多 +0.10 的自动增量（累计上限 +0.15）；长期未用至少 30 天后按周缓慢回落自动增量（下限 -0.12），不改变人工设定的 `importance_base`。
- **周期循环**：FastAPI lifespan 启动守护线程，默认每 6 小时执行 `consolidate(apply) → evolve(apply) → audit`，可用 `PMEMORY_MAINTENANCE_ENABLED` / `PMEMORY_MAINTENANCE_INTERVAL_SECONDS` 配置；服务启动时若上次运行已逾期会立即补跑，异常按退避重试，退出时通过 Event 优雅停止。`maintenance_last_run` / `maintenance_last_report` 存于 `meta`。
- **统一入口**：REST `GET /api/maintenance/status`、`POST /api/maintenance/{run|consolidate|evolve}`；MCP `memory_maintenance(action=status|consolidate|evolve|run,dry_run,threshold)`；CLI `pmemory maintenance status|run|consolidate|evolve [--apply]`。手动写操作默认 dry-run；调度器与 `--apply` 才落库。

## 12. v0.4.0 工作区自动作用域（schema 4 / protocol 1.3）

- `mcp_stdio` 默认将真实 cwd（或 `--workspace`/`PMEMORY_WORKSPACE`）以 URL 编码写入 `X-P-Memory-Workspace`；单次工具 `workspace` 覆盖请求头。路径按 Windows 大小写、分隔符与目录边界规范化后做最长前缀匹配。
- `bound`：只读写绑定业务域 + `general`，省略域写绑定域；`explicit`：显式域兼容覆盖；`unbound`：仅显式 `general` 可访问，业务读写返回 `WORKSPACE_UNBOUND`；`unscoped`：只读兼容全库，任何写入必须显式提供工作区或域，否则 `DOMAIN_SCOPE_REQUIRED`。隐式写 `general` 在 REST 与 MCP 边界统一拦截。
- `memory_bind_workspace` 与 `/api/workspaces/*` 支持管理员绑定已有域或自动建域并绑定；自动补齐收尾日志核心词条，改绑需 `force=true`，所有绑定/解绑写审计。记忆、词条、来源、冲突、批量、重新归类与维护均按同一作用域过滤，`evolve` 也只扫描当前可见域。
- schema 升级通过 `CREATE TABLE IF NOT EXISTS` 无损增加 `workspace_bindings`，旧库自动把 `meta.schema_version` 升到 4；协议版本升为 1.3，MCP 工具增至 21 个，原工具名前缀不变。

## 13. v0.5.0 closeout 时间线与写前作用域（schema 5 / protocol 1.4）

- `closeout_entries` 把每次 `task_closeout_log` 追加保存为独立条目，保留聚合记忆、版本历史与 `detail.entries` 兼容；启动时从旧数据回填，`(memory_id, entry_index)` 防止重复。
- `GET /api/closeouts` 与 `memory_closeout_timeline` 支持 `limit`、`before` 游标和关键词过滤。`scope=visible` 沿用工作区作用域；`scope=all` 只对 closeout 提供跨域只读时间线，要求 `admin` 并写审计，普通记忆仍按域隔离。
- closeout 候选响应固定包含 `closeout.entry_id/domain/memory_id/entry_index/log_version/logged_at`；候选响应与 HTTP 头同时给出实际 `scope`、默认写入域和工作区绑定，减少“以为写进当前项目”的错位。
- 新增 `GET /api/scope` / `memory_get_scope`，`vocabulary` 明确返回固定 `categories` 并说明 category 不是 dimension；`POST /api/memories/candidates` 在 OpenAPI 中使用 `CandidateRequest`，不再为空 schema。
- schema 5 / protocol 1.4 / v0.5.0 / 23 个 MCP 工具；旧库通过 `CREATE TABLE IF NOT EXISTS` 与幂等回填升级，不重写既有记忆和版本。

## 14. v0.5.1 移除管理后台

- 删除静态管理台页面、`/static` 资源挂载与 `/` 页面路由；`/` 和 `/static/*` 统一返回 404。
- MCP、REST API、CLI、权限与审计机制保持不变；运维与自动化统一走接口。
