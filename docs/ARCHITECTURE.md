# P-Memory 架构说明（纯 Go）

## 1. 总体结构

```
AI 客户端
  ├─ MCP stdio  ── pmemory-go.exe mcp-stdio ── HTTP ─┐
  ├─ MCP HTTP   ── POST /mcp ───────────────────────┤
  └─ REST       ── /api/* ──────────────────────────┤
                                                     ▼
                                     pmemory-go.exe（单进程）
                                     ├─ internal/server  路由/鉴权/作用域/MCP
                                     ├─ internal/store   SQLite 读写、FTS5、事务
                                     ├─ internal/textindex 中文分词/字段索引/BM25 解释
                                     ├─ internal/backup  Fernet 加密备份与恢复
                                     ├─ internal/fernet  Fernet 兼容实现
                                     └─ internal/keys    API Key 注册表与校验
                                                     │
                                                     ▼
                                      data/pmemory.sqlite3 (WAL + FTS5)
```

运行时代码全部位于 `go/`，无 Python、Node.js 或其他运行时依赖。唯一二进制 `bin/pmemory-go.exe` 同时提供：

- 服务模式（默认）：REST、HTTP MCP、管理路由、维护调度；
- `mcp-stdio`：stdin/stdout JSON-RPC 桥接，自动上报真实 cwd；
- `install-client`：把 DB 托管规范写入客户端全局规则托管块；
- `backup create|verify|restore|list`：离线加密备份与恢复。

## 2. SQLite 数据模型（schema 6）

| 表 | 作用 |
| --- | --- |
| `memories` | 当前状态记忆；含 `value/value_norm`、`type/status/confidence/importance`、`valid_from/valid_until/observed_at/effective_at`、`headline/summary`、`semantic_hash`、`search_*` 字段化索引列 |
| `versions` | 不可变版本快照，支持 restore 与审计 |
| `sources` | 原始证据归档（`content_sha256`、`redacted`、`metadata`） |
| `conflicts` | 待确认变更；保存候选快照、`base_version`、`candidate_fingerprint`、`evidence_count` |
| `closeout_entries` / `closeout_entries_fts` | 收尾日志独立条目与独立 FTS；聚合记忆只存计数、最新指针与摘要 |
| `usage_events` / `evolution_ledger` | 曝光/打开/引用事件去重与重要度演化账本 |
| `credentials` | Fernet 加密凭据；仅元数据可列表，reveal 写审计 |
| `vocab_domains` / `vocab_terms` | 域与 entity/key/tag 标准词表、别名、状态与版本 |
| `workspace_bindings` | 绝对工作区路径 → 业务域（最长前缀匹配） |
| `instruction_docs` / `instruction_doc_versions` | DB 托管规范文档与版本历史 |
| `clients` / `audit_log` / `meta` | 客户端注册、操作审计与 schema/词表版本元数据 |
| `memory_fts` | 字段化 FTS5：key/entity/tags/value_headline/value/detail，权重 5/4/3/2/1/0.5 |

## 3. 中文关键词检索与排序（ranking v3）

- `internal/textindex` 对中文按连续汉字二元组切分，英文按词切分并去停用词，支持前缀匹配；索引文本写入 `search_key/search_entity/search_tags/search_value_headline/search_value/search_detail`。
- 搜索先走 `FTSAllTerms`（全部词元 AND），无结果或无候选时采用 `FTSAnyTerm`（OR），同时执行精确身份匹配（memory_id、key、entity、value_norm、tag）。
- 打分：`0.50*bm25 + 0.25*coverage + 0.90*exact_score + strategy_bonus + 0.03*importance + 0.02*confidence`，`bm25(memory_fts, 5,4,3,2,1,0.5)` 使用 SQLite 原始负分方向，`strength/(1+strength)` 归一化。
- 词表 `ACTIVE` 别名命中查询时扩展搜索 canonical 词（最多 16 条）。
- 结果附带 `score`、`match_strategy`、`matched_fields`、`matched_expansions`、`coverage`、`snippet`、`ranking_version=v3`；顶层返回 `strategy`、`units`、`query_expansions`、`query_expansion_sources`、`limit`、`has_more`、`next_cursor`。
- 默认排除 `task/EVENTS/task_closeout_log` 聚合日志（`include_closeouts=true` 可包含），默认排除过期记忆（`as_of`/`include_expired` 可调），并支持稳定游标分页。

## 4. 候选记忆处理流程

1. 鉴权与域作用域解析（`internal/server/scope.go`）：工作区最长前缀绑定 → 可见域 = 绑定域 + `general`；`unbound` 业务写入前需 `memory_bind_workspace`。
2. 词表校验（`internal/store/store_write.go`）：entity/key/tag 必须为 ACTIVE 词条；缺失时返回 `VOCABULARY_TERM_REQUIRED`，管理/管理员可 auto-register。
3. 疑似明文凭据检测：普通记忆写入命中凭据模式返回 422 `SECRET_STORAGE_REQUIRED`，凭据只能走 `/api/credentials*` 或凭据 MCP 工具。
4. 去重与类型迁移矩阵：同身份候选按 `UNKNOWN -> INFERENCE/GOAL/PREFERENCE/FACT(>=0.95)`、`INFERENCE -> FACT(>=0.95)`、`FACT/PREFERENCE/GOAL` 仅同类型自动更新；弱化/不可比/类型冲突进入冲突队列。
5. 单事务写入 memory/version/source/conflict/audit；`task_closeout_log` 追加到 `closeout_entries` 并维持幂等键与聚合摘要。
6. 维护任务（默认每 6 小时）：重复合并检测 → importance 演化 → 审计报告，结果落 `meta` 与 `evolution_ledger`。

## 5. 权限与作用域

- Scope：`read`、`write_candidate`、`propose_term`、`manage_memory`、`manage_vocabulary`、`read_secrets`、`manage_secrets`、`admin`。
- Key 可绑定 `allowed_domains` 与 `allowed_workspaces`（目录前缀边界）；非 admin 受限 Key 不再宽读全部域。
- 写入必须提供绝对 `workspace` 或显式 `domain`；未绑定工作区只能显式写 `general`，任何状态下隐式写 `general` 被拒绝。
- 工作区绑定按完整目录边界最长前缀匹配；一个业务域可绑定多个工作区；`general` 禁止绑定。

## 6. 凭据与备份

- 凭据值使用 Fernet 加密存于 `credentials` 表；API 只返回脱敏元数据，显式 reveal 写审计；支持 create/list/get/reveal/rotate/forget/scan/migrate/reencrypt。
- 扫描与迁移覆盖 memories/sources/versions/conflicts/closeouts；普通写入禁止明文秘密；遗忘使用 tombstone 并在恢复后 reconcile。
- 备份使用 SQLite 快照 → canonical JSON（manifest + database hex）→ Fernet 加密；manifest 记录 SHA-256、schema/版本与凭据计数；恢复前自动生成 `pre-restore-*.sqlite3`。

## 7. 指令文档与客户端自更新

- `instruction_docs` 保存 `global-memory`、`client-onboarding`、`vocabulary-guide`、`memory-migration`、`correction-guide` 等规范，`instruction_doc_versions` 保存每次修改历史。
- REST `GET /api/instructions`、`GET/PUT /api/instructions/{doc_key}`、`GET /api/instructions/{doc_key}/history` 管理；MCP `memory_get_instruction` 读取。
- 返回契约渲染 `{{client_id}}` 占位符，包含 `text`、`template`、`client_id`、`system_version`、`default_loaded`；bootstrap 中的 `global_instructions` 为去掉 `template` 的同源渲染结果。
- `install-client` 校验 `/healthz` 与 `/api/bootstrap` 后只替换 `<!-- P-MEMORY:GLOBAL:START/END -->` 托管块，保留 `.pmemory.bak`。

## 8. 代码位置

- 入口与 CLI：`go/cmd/pmemory/main.go`、`mcp_stdio.go`、`install_client.go`、`backup_cli.go`
- HTTP 路由与鉴权：`go/internal/server/server.go`、`write.go`、`scope.go`、`workspaces.go`、`admin.go`、`credentials.go`
- MCP 工具定义与分发：`go/internal/server/mcp.go`、`onboarding.go`
- SQLite 存储：`go/internal/store/store.go`、`store_write.go`、`store_ops.go`、`credentials.go`、`workspace.go`、`extras.go`
- 检索：`go/internal/textindex/textindex.go`
- 备份与加密：`go/internal/backup/backup.go`、`go/internal/fernet/fernet.go`
- API Key：`go/internal/keys/keys.go`
