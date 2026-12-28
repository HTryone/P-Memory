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

`X-Client-Id` 可选；未提供时使用签发 Key 时绑定的 `client_id`。使用共享 `shared-ai` Key 时，AI 客户端应始终传自己的 `X-Client-Id`，否则审计身份会记为 `shared-ai`。所有时间字段为带时区的 ISO-8601（推荐 `2026-12-19T08:00:00+08:00` 或 `...Z`），服务端统一转 UTC 存储。

MCP stdio 桥接在未固定显式域时，会从真实进程 cwd（或 `--workspace`/`PMEMORY_WORKSPACE`）生成 URL 编码的 `X-P-Memory-Workspace: <absolute-path>`。HTTP/REST 还支持 query/body 中的 `workspace`；单次工具参数 `workspace` 优先于请求头。服务端按规范化后的完整路径边界做最长前缀匹配 `workspace_bindings`，禁止把工作区绑定到 `general`。

`bootstrap.domain_scope.state` 有四态：

| state | 读取 | 写入 |
| --- | --- | --- |
| `bound` | 绑定业务域 + `general` | 省略 `domain` 落绑定域；跨业务内容显式写 `general`；其他域 403 |
| `explicit` | 显式域 + `general` | 兼容 `PMEMORY_DOMAIN` / `--domain` / `X-P-Memory-Domain` 固定域 |
| `unbound` | 仅显式 `general` | 仅显式 `general`；业务读写先 `memory_bind_workspace`，否则 409 `WORKSPACE_UNBOUND` |
| `unscoped` | 仅无 allowlist 的 admin Key 可兼容宽读；其他 Key 只能读 `general` 或自身 `allowed_domains`，受 `allowed_workspaces` 限制的 Key 必须提供工作区 | 必须提供绝对 `workspace` 或显式 `domain`，否则 409 `DOMAIN_SCOPE_REQUIRED` |

`unbound`/`unscoped` 的 `default_domain` 为 `null`；任何状态都不再隐式写入 `general`。`X-P-Memory-Domain` 若与已知工作区绑定冲突，返回 409 `WORKSPACE_DOMAIN_MISMATCH`。

Key 级最小权限：`POST /api/keys` 可附加 `allowed_domains`（域名数组）与 `allowed_workspaces`（绝对路径数组，按目录边界前缀匹配）。`allowed_domains` 会与工作区可见域求交集，交集为空返回 403；`allowed_workspaces` 要求每次调用带绝对 `workspace`（MCP 桥接自动上报 cwd）且路径必须位于允许目录内。`GET /api/keys` 只返回元数据与 allowlist，不含明文/哈希。

Scope：

| Scope | 能力 |
| --- | --- |
| `read` | health、protocol、bootstrap、first-read、search、list/get/detail/history/source、vocabulary、conflicts list、recent |
| `write_candidate`（含 read + propose_term） | 上述读取 + 创建来源、提交候选、创建冲突、注册客户端、提议词条 |
| `propose_term`（含 read） | 读取 + 在可见业务域提议词条（无 manage_vocabulary 时为 PENDING） |
| `manage_memory`（含 read） | 更新、重新归类、合并、归档、恢复、删除、批量修改、冲突裁决 |
| `manage_vocabulary`（含 read + propose_term） | 词条提议直接生效、绑定/解绑工作区并自动建业务域、通过/驳回/改名/合并/弃用词条 |
| `read_secrets`（含 read） | 读取脱敏凭据元数据、显式 reveal 单个凭据（写审计） |
| `manage_secrets`（含 read_secrets + read） | 创建、轮换、遗忘、扫描与迁移凭据 |
| `admin`（全部） | 上述全部 + 密钥管理（含 allowlist）、指令文档、审计、备份/恢复、重建索引、客户端列表、凭据密钥轮换 |

成功响应为 JSON。错误响应格式：

```json
{"error": {"code": "VALIDATION_ERROR", "message": "...", "details": null}}
```

常见状态码：`400` MCP JSON 解析错误（JSON-RPC `-32700`）；`401 UNAUTHORIZED`；`403 FORBIDDEN`；`404 NOT_FOUND`；`409 CONFLICT`；`422 VALIDATION_ERROR`；`429 RATE_LIMITED`（带 `Retry-After`）；`500 INTERNAL_ERROR`。

工作区相关错误：`WORKSPACE_UNBOUND`、`DOMAIN_SCOPE_REQUIRED`、`WORKSPACE_DOMAIN_MISMATCH`、`WORKSPACE_ALREADY_BOUND`、`WORKSPACE_REQUIRED` 为 409；`WORKSPACE_NOT_BOUND` 为 404；`WORKSPACE_INVALID`、`WORKSPACE_GENERAL_FORBIDDEN` 为 422。跨域合并返回 409 `CROSS_DOMAIN_MERGE_FORBIDDEN`，需先把两侧归到同一业务域再合并。凭据与冲突错误：普通记忆/来源/候选/冲突写入包含疑似凭据明文时返回 422 `SECRET_STORAGE_REQUIRED`（应改用凭据接口）；closeout 同幂等键异文返回 409 `IDEMPOTENCY_CONFLICT`；冲突基线已被更新返回 409 `STALE_CONFLICT`；同身份多活返回 409 `MULTIPLE_ACTIVE_IDENTITIES` / `IDENTITY_CONFLICT`；迁移缺少确认短语返回 422 `CONFIRMATION_REQUIRED`。

请求体大小上限默认 4 MiB（`PMEMORY_MAX_BODY_BYTES`）。

## 2. REST 端点

记忆与来源读写端点支持 query（GET）或 body（POST/PUT/PATCH/DELETE）字段 `workspace`；也可由桥接发送 `X-P-Memory-Workspace`。只有 `bound` 工作区写入时可省略 `domain` 并自动落入绑定域；其余上下文必须显式指定可见域或先绑定。

### 2.1 存活、协议与首次接入

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/healthz` | 无需 Key | 仅返回 `{"status":"ok","service":"P-Memory","version":"0.6.0"}`，不访问记忆数据 |
| GET | `/api/health` | read | 数据库状态、FTS5 integrity-check、记忆/来源/版本/客户端/冲突/审计计数 |
| GET | `/api/protocol` | read | 系统/协议版本与工具列表 |
| GET | `/api/bootstrap?compact_limit=100&workspace=` | read | 系统版本、31 个工具、权限、`domain_scope`、有界紧凑 `vocabulary` 与 `compact_index`、`context_budget`、`global_instructions`、`global_rules_sync`、`instruction_docs`、初始化状态等；总响应按 `PMEMORY_BOOTSTRAP_MAX_BYTES` 约束，截断状态如实返回 |
| GET | `/api/scope?workspace=` | read | 写前快速解析当前作用域：工作区路径、绑定域、可见域、默认写入域、是否必须显式提供 `domain` |
| GET | `/api/first-read?limit=100` | read | 返回 Compact Memory 索引（ACTIVE，按 importance/updated_at 排序，最多 500）及 DB 托管的 `global_instructions` |
| GET | `/api/instructions` | read | 列出 DB 托管的指令文档元数据（不含正文） |
| GET | `/api/instructions/{doc_key}` | read | 读取指令文档（`text` 为按客户端渲染后的正文，`template` 为可编辑模板） |
| PUT | `/api/instructions/{doc_key}` | admin | 新建/更新指令文档（body：`content`/`title`/`format`/`reason`；版本快照保留） |
| GET | `/api/instructions/{doc_key}/history?include_content=false` | read | 指令文档版本历史 |
| POST | `/api/clients/register` | read | 注册客户端；body：`client_id`、`client_version`、`capabilities` |
| GET | `/api/clients` | admin | 列出客户端接入状态 |

服务不提供管理后台；`GET /` 与 `/static/*` 均返回 404。所有操作通过 MCP、REST 或 CLI 完成。

工作区管理（均要求 `manage_vocabulary`）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/workspaces?include_inactive=false` | 列出工作区绑定及当前域 |
| POST | `/api/workspaces/bind` | body：`workspace`、`domain`、可选 `domain_name`/`domain_description`、`force`（默认 false）；已有域直接绑定，缺失域自动创建并补齐收尾词条 |
| POST | `/api/workspaces/unbind` | body：`workspace`、`reason`；停用绑定并写审计 |

`/api/bootstrap` 返回示例（节选）：

```json
{
  "system": "P-Memory",
  "system_version": "0.6.0",
  "memory_protocol_version": "1.5",
  "schema_version": "6",
  "library_id": "library_personal_001",
  "default_domain": null,
  "domain_scope": {"state": "unbound", "scoped": false, "default_domain": null, "visible_domains": ["general"], "workspace": {"path": "D:\\new-business", "source": "bridge_cwd", "binding": null, "candidate_domain": "new-business"}, "available_domains": [{"domain": "general", "name": "通用"}], "write_policy": "explicit_required"},
  "memory_version": 0,
  "categories": ["USER_PROFILE", "PREFERENCES", "..."],
  "tools": [{"name": "memory_bootstrap", "permission": "READ", "rest": "GET /api/bootstrap", "description": "..."}],
  "read_rules": ["Every new session: call memory_bootstrap before answering.", "..."],
  "compact_index": [{"memory_id": "mem_...", "domain": "general", "key": "city", "compact_text": "..."}],
  "compact_index_count": 1,
  "compact_index_limit": 100,
  "context_budget": {"enforced": true, "max_bytes": 65536, "compact_index_bytes": 1234, "vocabulary_terms_bytes": 5000},
  "global_instructions": {"doc_key": "global-memory", "version": 1, "text": "# P-Memory 全局长期记忆..."},
  "global_rules_sync": {"required": true, "version": 1, "checksum": "...", "url": "http://127.0.0.1:8787", "key_file": "D:\\P-Memory\\dist\\.secrets\\client-keys.txt", "target": "C:\\Users\\Htryone\\.dsh\\AGENTS.md", "command": "\"D:\\P-Memory\\dist\\pmemory-go.exe\" install-client --self-update --provision-key --client-id generic-ai --url \"http://127.0.0.1:8787\" --key-file \"D:\\P-Memory\\dist\\.secrets\\client-keys.txt\" --target \"C:\\Users\\Htryone\\.dsh\\AGENTS.md\""},
  "instruction_docs": [{"doc_key": "global-memory", "version": 1}, {"doc_key": "client-onboarding", "version": 1}],
  "initialization_state": {"database_ready": true, "compact_index_available": true, "compact_index_loaded": true, "global_instructions_loaded": true, "fts5_keyword_search": true, "client": "codex-desktop"},
  "next_step": "Follow global_instructions; register client on first connection; compact_index is already loaded; use memory_search for task recall.",
  "last_sync_at": "2026-12-19T..."
}
```

### 2.1.1 MCP ↔ REST 对照（高频）

运行时权威表：`GET /api/mcp-rest-map`，以及 `bootstrap.tools[].rest` / `tools/list` 中的 `rest` 字段（31 个工具全覆盖）。

| MCP 工具 | REST 等价 |
| --- | --- |
| `memory_bootstrap` | `GET /api/bootstrap`（轻量模式 `?profile=lite`） |
| `memory_get_scope` | `GET /api/scope` |
| `memory_bind_workspace` | `POST /api/workspaces/bind` |
| `memory_search` | `GET\|POST /api/search` |
| `memory_add_candidate` | `POST /api/memories/candidates` |
| `memory_closeout_timeline` | `GET /api/closeouts` |
| `memory_propose_term` | `POST /api/vocabulary/proposals` |
| `memory_list_vocabulary` | `GET /api/vocabulary` |
| `memory_maintenance` | `GET /api/maintenance/status`；`POST /api/maintenance/{action}` |
| `memory_create_credential` | `POST /api/credentials` |

### 2.2 来源（原始证据）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/sources` | write_candidate | body：`kind`（`conversation`/`message`/`document`/`manual`/`import`）、`title`、`content`、`metadata`、`captured_at`、`redacted`；可用 `domain` 或 `workspace` 指定目标域（bound 工作区可省略，自动落绑定域；unbound 仅显式 `general`；unscoped 必须显式提供）；记录只持久化解析后的 `domain` 并返回 `content_sha256` |
| GET | `/api/sources?limit=100&workspace=` | read | 按当前工作区作用域过滤的来源元数据列表（不含完整 content）；旧 `NULL` 来源仅在关联当前可见域记忆时出现 |
| GET | `/api/sources/{source_id}?workspace=` | read | 读取当前作用域可见的完整来源内容与元数据；不存在返回 404，跨域返回 403 |

### 2.2.1 专用加密凭据

凭据与普通记忆、来源、版本、冲突完全分离，正文使用 Fernet 加密存入 `credentials` 表，主密钥文件默认位于运行根 `<可执行文件所在目录>\.secrets\credentials.key`（本机 `D:\P-Memory\dist\.secrets\credentials.key`，可用 `PMEMORY_CREDENTIALS_KEY_FILE` 覆盖）。所有 `/api/credentials*` 响应带 `Cache-Control: no-store` 与 `Pragma: no-cache`；除显式 `reveal` 外只返回脱敏元数据（`secret_id`、`domain`、`entity`、`key`、`label`、`fingerprint`、`status`、时间与操作者）。`fingerprint` 是以凭据密钥派生的 HMAC-SHA256，不是明文哈希。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/credentials?domain=&workspace=` | read_secrets | 列出当前可见域内的凭据脱敏元数据（不含密文/明文） |
| POST | `/api/credentials` | manage_secrets | body：`domain`/`workspace`（bound 可省略）、`entity`、`key`、`value`、可选 `label`；返回脱敏元数据 |
| GET | `/api/credentials/{secret_id}` | read_secrets | 读取单个凭据脱敏元数据；跨域返回 403 |
| POST | `/api/credentials/{secret_id}/reveal` | read_secrets | body 可带 `workspace`；显式解密返回 `value`，写 `credential.read` 审计 |
| POST | `/api/credentials/{secret_id}/rotate` | manage_secrets | body：`value`；替换密文并记录 `rotated_at`/`rotated_by` |
| DELETE | `/api/credentials/{secret_id}` | manage_secrets | 安全遗忘：删除凭据并清理普通表、版本、来源、冲突、closeout、审计与 FTS 中匹配的明文残留，写入防恢复 tombstone 后重建/压缩数据库；响应只含计数与脱敏引用 |
| POST | `/api/credentials/scan` | manage_secrets | body 可带 `domain`/`workspace`；只读扫描 memories/sources/versions/conflicts/closeouts 中的疑似凭据，返回 `dry_run:true`、`summary`、`matches_count`、`matches`（脱敏引用，最多 200 条） |
| POST | `/api/credentials/migrate` | manage_secrets | body：`dry_run`（默认 true）、`confirm`（正式执行必须为 `MIGRATE_CREDENTIALS`）、可选 `domain`/`workspace`；仅迁移 memory 命中并把原值改成 `credential_ref:<secret_id>`；source/conflict/closeout 等计入 `blocked_non_memory_matches`，version 命中不计入 blocked，匹配已迁移明文的快照会随 scrub 清理，其余以 `remaining_scan` 返回 |
| POST | `/api/credentials/reencrypt` | admin | body：`new_key_file`；用新凭据密钥文件重新加密全部凭据，用于密钥轮换演练/迁移 |

凭据主密钥不进入数据库备份；恢复包含凭据的备份时必须保留原 `credentials.key`（见 `docs/BACKUP-RESTORE.md`）。`memory_add_candidate` / `memory_update` / `create_conflict` / 来源等写入若包含疑似凭据明文，会以 `SECRET_STORAGE_REQUIRED` 拒绝，避免明文重新进入普通表。

### 2.3 记忆检索与读取

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/search` | read | body：`query`（必填）、`category`、`type`、`status`（默认 `ACTIVE`）、`entity`、`tag`、`valid_from`、`valid_until`、`as_of`、`include_expired`（默认 false）、`include_closeouts`（默认 false）、`cursor`、`limit`（默认 20，最大 100）、`detail`（默认 false） |
| GET | `/api/memories` | read | 查询参数：`category`、`type`、`status`、`entity`、`tag`、`limit`（最大 500）、`detail`；默认不按状态过滤 |
| GET | `/api/memories/{memory_id}?detail=false` | read | 读取单条记忆，默认精简结构 |
| GET | `/api/memories/{memory_id}/detail` | read | 读取完整结构（包含 `detail` JSON）；`memory_get` / 详情读取记录 `open` 使用事件并按 session/client 事件键去重 |
| GET | `/api/memories/{memory_id}/history` | read | 返回按 version 升序的完整快照、原因、actor_id、client_id、snapshot_sha256 |
| GET | `/api/closeouts?scope=visible&domain=&limit=20&before=&cursor=&q=&workspace=` | read | 按时间倒序读取独立 closeout 条目；`q` 在独立 `closeout_entries_fts` 检索，`cursor` 为 `(logged_at, entry_index, entry_id)` 组合游标，响应含 `next_cursor`。`scope=visible` 只读当前工作区可见域；`scope=all` 是只读跨域时间线，需要 `admin`。每条固定带 `domain`、`memory_id`、`entry_id`、`logged_at`、`log_version`、`detail` |

`/api/search` 响应：

```json
{
  "query": "红米平板设备",
  "strategy": "all_terms",
  "units": [{"kind": "cjk", "term": "红米"}],
  "count": 1,
  "next_cursor": null,
  "ranking_version": "v3",
  "results": [{
    "memory_id": "mem_...", "entity": "user", "category": "DEVICES", "key": "device_tablet",
    "value": "Redmi Pad SE 红米平板", "type": "FACT", "status": "ACTIVE",
    "confidence": 1.0, "importance": 0.7, "created_at": "...", "updated_at": "...",
    "valid_from": null, "valid_until": null, "source_ids": ["src_..."], "detail_ref": null,
    "tags": ["设备"], "version": 1, "checksum": "...", "compact_text": "[DEVICES/FACT] device_tablet: ...",
    "score": 0.95, "match_strategy": "all_terms",
    "matched_fields": ["key", "value"], "snippet": "...", "coverage": 1.0
  }]
}
```

`detail=true` 时每条结果额外包含 `detail`。`strategy` 可能为 `all_terms`（全部单元 AND）、`any_term`（OR 回退）或 `none`。字段化 FTS 列权重为 key/entity/tags/value_headline/value/detail = `5.0/4.0/3.0/2.0/1.0/0.5`；BM25 使用正确方向（更高相关 → 更高归一化分）并与精确 key/entity/tag/value、重要度加权，`ranking_version=v3`。`as_of` 按有效期边界过滤当前有效项，`include_expired=true` 可显式查看过期项；普通搜索默认排除 `task_closeout_log` 聚合记忆，`include_closeouts=true` 才包含。

### 2.4 候选记忆、更新、合并、归档、版本恢复

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/memories/candidates` | write_candidate | body schema 在 OpenAPI 中为 `CandidateRequest`：`entity`、`category`、`key`、`value`（必填）、`type`（默认 `INFERENCE`）、`detail`、`source_ids`、`tags`、`confidence`（默认 0.7）、可选 `domain`/`workspace`/`importance`/`supersedes`/`reason`/`valid_from`/`valid_until`/`observed_at`/`effective_at`/`headline`/`summary`/`idempotency_key`；`category` 是固定枚举，不是 vocabulary dimension，未知字段返回 422 |
| PUT | `/api/memories/{memory_id}` | manage_memory | body 可含 `value`、`detail`、`status`、`confidence`、`importance`、`tags`、`type`、`valid_from`、`valid_until`、`observed_at`、`effective_at`、`headline`、`summary`、`reason`；保留旧版本，并发版本不匹配返回 409 |
| POST | `/api/memories/{memory_id}/restore` | manage_memory | body：`{"version": 1}`；将历史快照写回并生成新版本 |
| POST | `/api/memories/{memory_id}/reclassify` | manage_memory | body 可含 `entity`、`category`、`key`、`domain`、`type`、`reason`；按词表校验、生成 `RECLASSIFY` 新版本，并在同一事务按当前记忆引用重算关联来源的 `domain` |
| POST | `/api/memories/merge` | manage_memory | body：`{"primary_id":"...", "duplicate_id":"...", "reason":"..."}`；合并来源/标签/置信度，保存重复快照到 `detail.duplicate_snapshot`，归档 duplicate，保留双方历史 |
| POST | `/api/memories/{memory_id}/archive` | manage_memory | body：`{"status":"ARCHIVED" 或 "EXPIRED", "reason":"..."}`；不删除历史 |
| DELETE | `/api/memories/{memory_id}?hard=false&purge_sources=false&reason=...` | manage_memory | 默认逻辑删除（`DELETED`，保留版本/来源）；`hard=true` 彻底删除记忆、版本与关联冲突；`purge_sources=true` 仅清理不再被任何记忆/版本/冲突引用的来源 |
| POST | `/api/memories/batch` | manage_memory | body：`memory_ids`（1-200 个）、`patch`（可含 `value`/`detail`/`status`/`confidence`/`importance`/`tags`）、`reason`；返回 `updated_count`、`error_count`、`updated`、`errors`（逐项独立执行） |

`POST /api/memories/candidates` 的常规返回形态：

1. 新建 / 重复合并：返回记忆对象，并带 `candidate_status`（`CREATED` 或 `DUPLICATE_MERGED`）与 `merged_source_id`；重复合并时 `version` 递增、来源/标签/缺失 detail 被合并，不新建记忆。
2. 自动升版：同域同身份候选按显式类型迁移矩阵判断：`UNKNOWN` 可升级为 `INFERENCE/GOAL/PREFERENCE`（及 `confidence >= 0.95` 的 `FACT`）；`INFERENCE -> FACT` 需 `confidence >= 0.95`；`FACT` 与 `PREFERENCE` 不自动互换；`GOAL/PREFERENCE/FACT` 仅同类型自动更新。允许且 confidence 不低于旧值（或 `supersedes` 明确指向该 ACTIVE 记忆）时返回记忆对象与 `candidate_status=AUTO_UPDATED`、`previous_version`、`previous_value`、`previous_type`、`effective_type`、`changed_fields`；候选的 type/confidence/importance/tags/detail/时间字段/headline/summary 会原子落库并生成 `SUPERSEDE` 版本，旧值在 history 中。
3. 冲突：更弱、不可比或类型不允许自动迁移的分歧返回 `{"status":"CONFLICT","candidate_status":"CONFLICT_CREATED","memory_id":"原记忆ID","source_id":"...","conflict":{...}}`，原记忆不被改写。冲突保存完整候选快照（`proposed_value/proposed_detail/proposed_sources/proposed_type/proposed_confidence/proposed_importance/proposed_tags`）、`base_version`、`base_semantic_hash` 与稳定 `candidate_fingerprint`；重复提交同一候选只保留一个 OPEN 冲突并增加 `evidence_count`；原记忆语义变化后接受旧冲突返回 409 `STALE_CONFLICT`。
4. 校验失败：422 `VALIDATION_ERROR`（未知分类/类型、缺少字段、未知 source_id、置信度/importance 越界、低置信度 FACT 已自动降级而不会报错）。

强制收尾日志采用原生追加语义：各 ACTIVE 业务域自动预置 `entity=task`、`category=EVENTS`、`key=task_closeout_log`、`tag=日志`。首次候选返回 `CREATED`；后续调用把新条目写入独立 `closeout_entries` / `closeout_entries_fts` 并生成 `APPEND` 版本，返回 `candidate_status=APPENDED` 与 `log_entry_count`，聚合记忆只保留计数、最新指针和摘要，不把不同任务结果判成 key 冲突。服务端固定此工作流为 `type=INFERENCE` 并自动补 `日志` 标签；新业务域激活时也会自动获得这三个核心词条。

每条 closeout 同时写入独立 `closeout_entries` 表，返回中的 `closeout` 对象固定包含 `entry_id`、`domain`、`memory_id`、`entry_index`、`entry_count`、`log_version`、`logged_at` 和实际工作区归属；不再需要从单个 `version` 猜测全局顺序。候选响应还带 `scope`（绑定域、默认写入域、可见域）。运行中的 `POST /api/memories/candidates` 与 `memory_add_candidate` 都返回这些字段；响应头也会带 `X-P-Memory-Scope-State`、`X-P-Memory-Workspace-Binding`、`X-P-Memory-Write-Domain` 等提示。升级时会把旧 `detail.entries` 幂等回填到独立表，旧记录不丢失；新写入不再依赖该 legacy 字段。

追加支持 `idempotency_key`：同域同键同内容重试返回 `candidate_status=IDEMPOTENT_REPLAY` 与原 `entry_id`，不重复写；同键不同内容返回 409 `IDEMPOTENCY_CONFLICT`。`GET /api/closeouts` 的 `scope=all` 只跨域读取 closeout，不放开普通记忆的跨域读取，并写 `closeout.timeline` 审计；低权限 Key 仍只能读 `scope=visible`。翻页使用 `cursor=<上一条 next_cursor>`（兼容旧 `before=<上一条 logged_at>`），同时间戳条目按 `(logged_at, entry_index, entry_id)` 稳定排序，不漏不重。

`POST /api/memories/merge` 会先更新 primary（`event=MERGE`），再把 duplicate 置为 `ARCHIVED`（生成 duplicate 的新版本），因此双方 `history` 都保留。

### 2.4.1 周期自我维护

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/maintenance/status` | read | 返回 `enabled`、`interval_seconds`、`running`、`last_run`、`last_report` 与真实 `scope_type/scope_domains`；scoped 调用只含当前可见域明细，`applies_to_requested_scope` 按实际范围计算 |
| POST | `/api/maintenance/run` | manage_memory | body 可选 `dry_run`（默认 true）、`threshold`（默认 0.86）、`workspace`；只对当前可见域执行 consolidate → evolve |
| POST | `/api/maintenance/consolidate` | manage_memory | 只运行重复合并；默认 dry-run；只扫描当前可见域 |
| POST | `/api/maintenance/evolve` | manage_memory | 只运行 importance 演化；默认 dry-run；只扫描当前可见域 |

后台调度使用同样的 `run` 逻辑，但自动 `dry_run=false`；默认 6 小时一次。手动 dry-run 不更新 `last_run`。

consolidate 仅在知识类目内按 `(domain, category)` 检测：只有完整身份 `domain/entity/category/key/type` 相同且 raw `value` 完全一致才具备自动合并资格（`auto_safe_merged` / `merged_count`）；近重复仅输出 `proposed_count` 建议，不自动归档；数字、端口、日期、版本、IP、路径、命令、否定词、引号文本、大小写或空白差异进入 `rejected_count` 并给出 `protected_differences`；响应含 `scope_type` 与 `scope_domains`。evolve 基于去重后的 `usage_events`（搜索曝光只记 `impression_count`，打开/引用才累计正向信号），每次 importance 调整写入 `evolution_ledger`，自动增量受 `importance_base + 0.15` 与 -0.12 边界约束。

### 2.5 冲突工作流

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/conflicts` | write_candidate | body：`memory_id`、`proposed_value`、`reason`、`proposed_detail`、`proposed_sources`、`proposed_type`、`proposed_confidence`、`proposed_importance`、`proposed_tags`；创建 `OPEN` 冲突并写入审计 |
| GET | `/api/conflicts?status=OPEN` | read | 按状态列出冲突（默认 OPEN） |
| POST | `/api/conflicts/{conflict_id}/resolve` | manage_memory | body：`{"resolution":"accept" 或 "reject"}`；`accept` 先校验 `base_semantic_hash`，不一致返回 409 `STALE_CONFLICT`；通过后应用提议值/详情/来源/类型/置信度/重要度/标签并生成 `CONFLICT_ACCEPT` 版本，返回冲突对象及 `applied_memory`；`reject` 仅标记 `REJECTED` |

### 2.6 管理：审计、密钥、备份、索引

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/audit?limit=200` | admin | 最近操作审计（最大 1000） |
| GET | `/api/keys` | admin | 列出 Key 元数据（不含明文/哈希） |
| POST | `/api/keys` | admin | body：`label`、`client_id`、`scopes`（`read`/`write_candidate`/`propose_term`/`manage_memory`/`manage_vocabulary`/`read_secrets`/`manage_secrets`/`admin`）、可选 `allowed_domains`、`allowed_workspaces`（绝对路径数组）；返回 `{"key":"pm_...","record":{...}}`；明文只返回这一次 |
| DELETE | `/api/keys/{key_id}` | admin | 撤销 Key；之后认证返回 401，已签发记录保留 `revoked_at` |
| POST | `/api/backup` | admin | 创建加密备份，返回 `backup_file`、`manifest_file`、`database_sha256`、`encrypted_sha256`；manifest 记录 `credential_count`、`credentials_included`（按实际是否存在凭据）、`credentials_encrypted:true`、`credential_master_key_included:false`、`restore_requires_original_credential_key:true` |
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
| `memory_bind_workspace` | manage_vocabulary | 参数 `domain`（必填）、可选 `workspace`/`domain_name`/`domain_description`/`force`/`reason`；绑定当前工作区到已有域或自动建域并绑定，`general` 禁止绑定 |
| `memory_get_scope` | read | 写前解析当前作用域；返回 `state`、工作区、绑定域、可见域、默认写入域和是否需要显式 `domain` |
| `memory_search` | read | 参数 `query`（必填）、`category`、`type`、`status`（默认 ACTIVE）、`entity`、`tag`、`valid_from`、`valid_until`、`as_of`、`include_expired`、`include_closeouts`、`cursor`、`limit`、`detail`；返回 `matched_fields`、`snippet`、`coverage`、`ranking_version`、`next_cursor` |
| `memory_get` | read | 参数 `memory_id`；精简记忆；记录去重的 `open` 使用事件 |
| `memory_get_detail` | read | 参数 `memory_id`；含完整 detail；记录去重的 `open` 使用事件 |
| `memory_get_source` | read | 参数 `source_id`；完整来源证据 |
| `memory_add_candidate` | write_candidate | 参数 `entity`、`category`、`key`、`value`（必填）、`type`、`detail`、`source_ids`、`tags`、`confidence`、可选 `importance`/`supersedes`/`reason`/`valid_from`/`valid_until`/`observed_at`/`effective_at`/`headline`/`summary`/`idempotency_key` |
| `memory_update` | manage_memory | 参数 `memory_id`、`reason`（必填）及可选 `value`/`detail`/`status`/`confidence`/`importance`/`tags`/`type`/`valid_from`/`valid_until`/`observed_at`/`effective_at`/`headline`/`summary` |
| `memory_reclassify` | manage_memory | 参数 `memory_id`、`reason`（必填）及可选 `entity`/`category`/`key`/`domain`/`type` |
| `memory_merge` | manage_memory | 参数 `primary_id`、`duplicate_id`、`reason` |
| `memory_maintenance` | manage_memory | 参数 `action`（status/consolidate/evolve/run）、`dry_run`（默认 true）、`threshold`（默认 0.86）；consolidate 仅完整身份同原文自动合并，近重复建议、差异拒绝；周期任务自动应用 |
| `memory_archive` | manage_memory | 参数 `memory_id`、`status`（默认 ARCHIVED）、`reason` |
| `memory_restore` | manage_memory | 参数 `memory_id`、`version` |
| `memory_propose_term` | propose_term | 参数 `domain`、`dimension`（entity/key/tag）、`category`（key 必填）、`canonical_name`、`definition`、`aliases`、`value_format`、`enum_values`、`examples`、`reason`；在当前可见域提议词条，manager 直接 ACTIVE，普通 Key 进入 PENDING。新业务域先走 `memory_bind_workspace` |
| `memory_list_vocabulary` | read | 参数 `domain`、`dimension`、`category`、`status`（默认 ACTIVE，可为 PENDING/REJECTED/DEPRECATED/ALL） |
| `memory_review_term` | manage_vocabulary | 参数 `term_id`、`action`（approve/reject/update/deprecate/merge）、`reason` 及对应修改字段 |
| `memory_history` | read | 参数 `memory_id` |
| `memory_closeout_timeline` | read | 参数 `scope`（`visible`/`all`，默认 visible）、`domain`、`limit`（最大 200）、`before`、`cursor`、`query`；按独立条目与独立 FTS 读取 closeout，返回 `next_cursor`；`scope=all` 为只读跨域且需要 `admin` |
| `memory_get_recent` | read | 参数 `limit`（默认 100，最大 200）、`domain`、`category`、`tag`；用于读取更多 Compact Memory 列表 |
| `memory_get_instruction` | read | 参数 `doc_key`；读取 DB 托管的指令文档（`global-memory` 已随 bootstrap 默认下发；其余见 `instruction_docs`） |
| `memory_health` | read | 同 `/api/health` |
| `memory_create_credential` | manage_secrets | 参数 `domain`/`workspace`（bound 可省略）、`entity`、`key`、`value`、可选 `label`；写入专用加密表，只返回脱敏元数据 |
| `memory_list_credentials` | read_secrets | 参数 `domain`；列出当前可见域凭据脱敏元数据 |
| `memory_get_credential` | read_secrets | 参数 `secret_id`；读取脱敏元数据，不返回明文 |
| `memory_reveal_credential` | read_secrets | 参数 `secret_id`；显式解密并写 `credential.read` 审计 |
| `memory_rotate_credential` | manage_secrets | 参数 `secret_id`、`value`；替换密文并记录轮换 |
| `memory_forget_credential` | manage_secrets | 参数 `secret_id`；安全遗忘并清理多表/FTS/WAL/数据库页中的明文残留 |
| `memory_scan_credentials` | manage_secrets | 参数 `domain`；dry-run 扫描疑似明文凭据，仅返回脱敏计数与引用 |
| `memory_migrate_credentials` | manage_secrets | 参数 `domain`、`dry_run`（默认 true）、`confirm`（正式执行 `MIGRATE_CREDENTIALS`）；仅迁移 memory 命中；source/conflict/closeout 等计入 `blocked_non_memory_matches`，version 命中不计入 blocked，匹配已迁移明文的快照会随 scrub 清理，其余以 `remaining_scan` 返回 |

说明：MCP 共 31 个工具（含 8 个凭据工具）。除 `memory_register_client`、`memory_get_instruction`、`memory_health` 外，上述记忆工具均接受可选 `workspace=<绝对路径>`；它优先于桥接请求头，用于共享连接跨工作区调用。删除、批量修改、凭据扫描/迁移/密钥轮换（reencrypt）等管理操作仍通过 REST 暴露；指令文档修改、Key/备份管理仅 `admin`。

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
$env:PMEMORY_API_KEY = '<程序内部读取 .secrets/client-keys.txt 的 shared-ai= 行，绝不打印或提交>'
$env:PMEMORY_CLIENT_ID = 'codex-desktop'
& D:\P-Memory\dist\pmemory-go.exe mcp-stdio
```

- 支持 `--url`、`--api-key`、`--client-id`、`--workspace`、`--domain`、`--timeout` 覆盖环境变量；`PMEMORY_URL` 可写基础地址或直接写 `.../mcp` / `.../mcp/messages`。
- 未设置显式域时，自动将 `--workspace` / `PMEMORY_WORKSPACE` / 桥接进程真实 cwd URL 编码为 `X-P-Memory-Workspace`。若客户端复用连接或不会按会话切换 cwd，每次工具调用应传绝对 `workspace`；不要把全局桥接固定到某个项目目录。
- 每行一个 JSON-RPC 消息；通知（无 id）不会输出响应；stdout 只输出 JSON-RPC，错误诊断写入 stderr。
- 不把 Key 写入文件或日志；未设置 `PMEMORY_API_KEY` 时退出码 2。

### 4.3 首次接入流程（MCP 客户端提示词/工具编排）

```text
1) memory_bootstrap()                       -> 读取 domain_scope、global_instructions、global_rules_sync、read_rules、permissions、vocabulary、compact_index、instruction_docs、tools
2) 执行 global_rules_sync.command           -> 幂等更新本客户端 P-MEMORY 托管块
3) domain_scope=unbound 时 memory_bind_workspace(...) -> 绑定已有域或创建新域；unscoped 时传绝对 workspace
4) memory_register_client(client_id, ...)   -> 记录客户端接入（首次接入时）
5) memory_search(query=当前任务关键词)        -> 获取相关记忆 ID/摘要/分数
6) memory_get_detail(memory_id)             -> 需要精确事实时展开 detail
7) memory_get_source(source_id)             -> 需要原文/证据时读取来源归档
8) memory_get_instruction(doc_key)          -> 需要词表/迁移/纠错等详细规范时按需读取
9) 对话出现长期有效新信息时 memory_add_candidate(...)
10) 最终回复前追加 task_closeout_log
```

每次新会话都必须重新执行 1、2、3、5，因为 AI 会话上下文不保证跨会话保留；不要重复创建用户资料或覆盖已有记忆。用户只需第一次说“接入 P-Memory”；托管块写入后即成为永久默认，后续无需再次提及。`pmemory-go.exe install-client --self-update --client-id <client_id>` 可自动写入和刷新托管块，不再复制长文档。

## 5. v0.2.x 自助接入与词表（schema 2 / protocol 1.1）

`memory_bootstrap` / `GET /api/bootstrap` 新增：

- `permissions`：`client_id`、`key_id`、`label`、`scopes`、`effective_scopes`、`can`（read/write_candidate/propose_term/manage_memory/manage_vocabulary/admin）、权限说明。
- bootstrap 的 `vocabulary`：与完整端点不同，是带字节预算的紧凑清单：`version/default_domain/value_formats/dimensions/domains/terms/counts`（`default_domain` 在 unbound/unscoped 时为 `null`），词条只带选词字段（别名、非 text 格式与 enum_values 仅在需要时带），省略定义/示例并可能截断，附 `details_omitted/terms_truncated/guidance`。
- `onboarding`：`version`、`zero_touch`、`summary`、`first_connect_checklist`、`workflows`（`sync_global_rules`、`write_memory`、`closeout_log`、`propose_term`、`correct_memory`、`migrate_memories`、`domain_scope`、`handle_conflict`）、`examples`（add_candidate、propose_term、reclassify、常用 REST）、`key_management`。
- `initialization_state.vocabulary_ready / vocabulary_version`；`default_domain`。
- 顶层字段 `domain` 出现在记忆对象、compact index 与搜索结果中；`memory_search` / `memory_add_candidate` / `memory_get_recent` / `GET /api/memories` 支持可选 `domain` 过滤或指定。

### 5.1 词表 REST 端点

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/vocabulary?status=ACTIVE&domain=&dimension=&category=` | read | 列出词表；status 可为 ACTIVE/PENDING/REJECTED/DEPRECATED/ALL |
| GET | `/api/vocabulary/proposals?status=PENDING&domain=` | read | 列出待审提议 |
| POST | `/api/vocabulary/domains` | manage_vocabulary | body：`domain`、`name`、`description` |
| POST | `/api/vocabulary/proposals` | propose_term | 在当前可见域提议词条；manager 直接 ACTIVE，普通 Key 进入 PENDING。新业务工作区先走 `/api/workspaces/bind` 或 `memory_bind_workspace`，避免绕过绑定 |
| POST | `/api/vocabulary/terms/{term_id}/approve` | manage_vocabulary | 通过待审词条（可带 `reason`） |
| POST | `/api/vocabulary/terms/{term_id}/reject` | manage_vocabulary | 驳回待审词条 |
| PATCH | `/api/vocabulary/terms/{term_id}` | manage_vocabulary | 改名/更新定义/别名/分类/值格式/枚举/示例；改名自动保留旧名为别名并重归类现有记忆 |
| POST | `/api/vocabulary/terms/{term_id}/deprecate` | manage_vocabulary | 弃用词条（不物理删除） |
| POST | `/api/vocabulary/terms/{term_id}/merge` | manage_vocabulary | body：`target_term_id`、`reason`；合并别名并把现有记忆改到目标标准名 |

### 5.2 词表相关错误码

| code | HTTP | 含义与处理 |
| --- | --- | --- |
| `VOCABULARY_TERM_REQUIRED` | 422 | `entity/key` 未登记；`details.suggested_arguments` 可直接传给 `memory_propose_term`，通过后重试 |
| `VOCABULARY_TERM_PENDING` | 409 | 词条待审；等管理员通过后重试，不要重复提交同一候选 |
| `VOCABULARY_TERM_DEPRECATED` | 422 | 词条已弃用；改用 ACTIVE 词条或提议替代词 |
| `VOCABULARY_CATEGORY_MISMATCH` | 422 | key 绑定的 category 与候选 category 不一致；改 category 或使用该 category 下的 key |
| `VOCABULARY_ALIAS_CONFLICT` | 409 | 标准名/别名冲突；`details` 给出已有 `term_id/canonical_name`，直接复用 |
| `VOCABULARY_DOMAIN_REQUIRED` | 422 | 业务域不存在；先用 `memory_bind_workspace` 绑定已有域或由 manager 自动创建并绑定，再提议缺失词条 |

### 5.3 写入校验补充

- 普通 `write_candidate` / `propose_term` 调用者的未知 `entity/key` 严格拒绝并进入提议流程；`manage_vocabulary` / `admin` 调用者调用 `memory_add_candidate` 时未知 `entity/key` 自动登记为 ACTIVE（审计保留 `vocab.term.activate`）。
- 未知 `tag` 自动登记为 ACTIVE tag 词条（低风险，所有 write_candidate 可用）。
- `key` 的 `value_format` 在 `memory_add_candidate`、`memory_update`（value 变更时）、`memory_reclassify` 时校验：`number/integer/boolean/date/datetime/enum/json`；违反返回 `VALIDATION_ERROR`。
- 直接调用内部 `store.add_memory`（测试/迁移脚本）自动回填 ACTIVE 词条，保持旧调用兼容。

### 5.4 入门流程（与 bootstrap 一致）

```text
1) memory_bootstrap()                         -> 完整阅读 domain_scope / global_instructions / global_rules_sync / onboarding / permissions / vocabulary / compact_index / instruction_docs / tools / examples
2) 执行 global_rules_sync.command             -> 立即幂等更新本客户端全局规则托管块
3) domain_scope=unbound：memory_bind_workspace(domain, domain_name, domain_description) -> 自动建域/绑定；unscoped 显式传绝对 workspace
4) memory_register_client(client_id, ...)     -> 注册客户端
5) memory_search(query=当前任务关键词)         -> 查重与召回（compact_index 已默认加载，无需再单独 first-read）
6) 写记忆：memory_add_candidate(domain, entity, category, key, value, type, confidence, source_ids, tags, detail, reason)（bound 可省略 domain）
   - 缺 entity/key：memory_propose_term(...) -> manager 直接 ACTIVE；普通 Key 等待 approve -> 重试 add_candidate
7) 改错：memory_update（内容）/ memory_reclassify（归类）/ memory_merge（重复）/ memory_restore（回滚）
8) 规范文档：memory_get_instruction(doc_key) 按需读取 DB 托管文档（vocabulary-guide / memory-migration / correction-guide 等）
```

只读验收：`GET /healthz`、带 `X-API-Key`/`X-Client-Id` 的 `GET /api/health` 与 `GET /api/bootstrap`（不写入任何数据；确认 `shared-ai` 具有本机 AI 默认 `admin` 权限，`instructions` 已按 `client_id` 渲染）。

### 5.5 DB 托管指令文档与默认加载

- `instruction_docs` 表存放规范正文，`instruction_doc_versions` 保存每次修改的版本快照（`PUT /api/instructions/{doc_key}`，admin Key）。
- 内置种子文档：`global-memory`（随 bootstrap 默认下发）、`client-onboarding`、`vocabulary-guide`、`memory-migration`、`correction-guide`。正文支持 `{{client_id}}` 占位符，读取时按当前客户端渲染。
- 指令模板通过 `PUT /api/instructions/{doc_key}`（admin Key）维护；运行规范以 DB 为准，仓库不再保留重复的客户端规范长文档。正文中的 `{{client_id}}` 在 REST、MCP 与 bootstrap 返回时统一渲染为实际 `client_id`。
- 客户端全局规则自更新：`bootstrap.global_rules_sync.command` 自带当前服务 `--url` 与 `--key-file`；未知客户端再追加 `--target <AGENTS.md/CLAUDE.md>`，`--dry-run` 预览。脚本从 bootstrap 拉取 `global_instructions` 正文写入独占行标记的托管块，只替换标记区间并保留 `.pmemory.bak`；BOM 会保留，标记缺失或重复时安全失败不写文件。服务启动脚本自动执行 `--sync-known --provision-key`，仅对当前默认本机实例创建或轮换唯一的共享 `shared-ai` admin Key，并自动升级旧低权限 `shared-ai`：先验证新 Key，再原子替换 Key 文件与 Codex/DSH 凭据，并撤销旧分散或低权限 AI Key；只读设备 Key 与输出/日志均不受影响且不含明文。MCP `initialize.instructions` 也动态携带 DB 中的全局与接入规范。
- 升级说明：默认种子逻辑只插入缺失文档，不覆盖生产库已有 `instruction_docs`。版本升级若更新了默认规范，必须在备份后用 admin `PUT /api/instructions/{doc_key}` 逐文档版本化写入（保留 `instruction_doc_versions` 历史），再重跑 `install-client --sync-known --provision-key` 刷新客户端托管块。
