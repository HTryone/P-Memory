# P-Memory 准确性与可靠性审计及改进方案

审计日期：2026-12-21  
审计基线：生产服务 `0.5.1`、协议 `1.4`、schema `5`；代码仓库 `D:\perca\pmemory`  
审计范围：写入与自动维护、冲突与版本、删除与凭据、全文检索、`task_closeout_log`、bootstrap 与词表、作用域、Python/Go 一致性  
文档状态：审计与改进方案；`0.6.0-go` 已完成纯 Go 全量迁移（schema `6` / protocol `1.5` / 31 工具），Python 运行时代码已移除并从生产 `8787` 切换（见 §1.2 与 §1.3）

> 本文只记录脱敏结论。文中的临时库复现未使用真实业务数据；生产库均以只读方式检查，未输出密码、API Key 或来源正文。

> 除特别说明外，条数、字节、比例和响应大小均来自本次审计快照；实时值应以生产 API 和只读数据库查询为准。

> 源码行号说明：下文 §3-§5 中的 `文件:行号` 引用是**审计时点（v0.5.1）的源码位置快照**；本轮 Python 修复已改动相关文件，行号发生漂移，不再声称 39 处行号在当前源码逐行校验通过，请以当前源码与自动化测试为准。

## 1. 结论摘要

P-Memory 当前“存得进去”，但若干关键路径还不能保证“写得对、搜得准、删得干净、上下文稳定”。最需要处理的是会制造错误事实或错误删除的结构性问题：

1. 凭据只是逻辑隐藏，原文仍可能残留在记忆、来源、版本、全文索引和 WAL 中。
2. `AUTO_UPDATED` 会返回成功，但不会把候选的 `type` 写入记忆；旧冲突还可能覆盖已经更新的新版本。
3. 周期近重复合并会忽略端口、日期、否定词等关键差异，自动归档仍然有效的另一条状态。
4. BM25 分数方向写反，精确 key/value 加分又发生在候选集截断之后，排序和召回均可能失真。
5. `task_closeout_log` 把完整历史重复写入聚合记忆、版本、来源和 FTS，形成近似 O(n²) 膨胀，并污染普通搜索。
6. bootstrap 把大部分预算给了长词表和 `general`，当前业务域及其核心 key 可能被截掉，连 `task_closeout_log` 也未返回。

因此，修复顺序应先保证数据正确性和安全，再处理检索、上下文分配与自适应记忆；不宜先增加新的“智能”能力。

### 1.1 审计快照

| 项目 | 审计时数据 |
| --- | --- |
| 记忆 | 189 条：185 ACTIVE、3 DELETED、1 ARCHIVED |
| 来源 | 417 条 |
| 版本快照 | 454 条 |
| 收尾日志条目 | 审计当日 93 条，分布在 6 个域的聚合记忆中；后续写入会持续增加 |
| 数据库体积 | 主库约 7.68 MB，WAL 约 4.30 MB |
| 收尾日志占版本快照字符 | 1,703,878 / 2,073,020，约 **82.2%** |
| 当前态有效期 | 189/189 条的 `valid_from`、`valid_until` 均为空 |

以上数字用于说明问题规模；正常写入会继续改变计数。

### 1.2 历史记录：Python 0.6.0 修复与首次生产切换（2026-12-21，已由纯 Go 取代）

已将审计要求落到开发仓库 `D:\perca\pmemory` 的 Python 实现，并按 `docs/DEPLOYMENT.md` §16 完成本地生产切换；未提交 Git、未修改 Go 生产实现。

**已实现（Python 0.6.0 / schema 6 / protocol 1.5 / 31 个 MCP 工具）**

- **P0-01 凭据**：新增 `pmemory/credentials.py`、`credentials` 加密表、`read_secrets`/`manage_secrets` 权限、8 个凭据 MCP 工具、`/api/credentials*` REST（`no-store`、显式 reveal 审计、轮换、遗忘、scan、migrate、reencrypt）；普通写入疑似明文返回 422 `SECRET_STORAGE_REQUIRED`；安全遗忘清理多表/FTS/WAL/空闲页并写 tombstone，备份恢复执行 reconcile；备份 manifest 标明凭据计数/加密状态/主密钥不在备份。存量迁移仅处理 memory 命中；source/conflict/closeout 等命中计入 `blocked_non_memory_matches` 并保留，version 命中不计入 blocked（匹配已迁移明文的快照会随 scrub 清理，其余保留在 `remaining_scan`）。
- **P0-02 类型迁移**：`AUTO_TYPE_TRANSITIONS` 显式矩阵（`UNKNOWN -> INFERENCE/GOAL/PREFERENCE/FACT(>=0.95)`、`INFERENCE -> FACT(>=0.95)`、`GOAL/PREFERENCE/FACT` 仅同类型；`FACT` 与 `PREFERENCE` 不自动互换）；`AUTO_UPDATED` 原子落库 type/confidence/importance/tags/detail/时间字段/headline/summary 并返回 `previous_type/effective_type/changed_fields`；低置信 `FACT` 仍降级。
- **P0-03 自动合并**：`consolidate` 仅在知识类目内、完整身份 `domain/entity/category/key/type` 相同且 raw `value` 完全一致时自动合并；近重复只进入 `proposed`；数字/端口/日期/版本/IP/路径/命令/否定词/引号文本/大小写/空白差异进入 `rejected` 并带 `protected_differences`；返回真实 `scope_type/scope_domains`。
- **P0-04 冲突**：保存完整候选快照（value/detail/sources/type/confidence/importance/tags）、`base_version`、`base_semantic_hash`、稳定 `candidate_fingerprint`、`evidence_count`；重复候选复用同一 OPEN 冲突；旧冲突接受返回 409 `STALE_CONFLICT`；冲突创建/接受/拒绝均带域可见性校验与审计。
- **P0-05 收尾日志**：独立 `closeout_entries` + `closeout_entries_fts`；聚合记忆只保留计数/最新指针/摘要；`idempotency_key` 支持 `IDEMPOTENT_REPLAY` 与 409 `IDEMPOTENCY_CONFLICT`；`/api/closeouts` 与 `memory_closeout_timeline` 支持 `q/query` 与 `(logged_at, entry_index, entry_id)` 组合 `cursor`/`next_cursor`；普通搜索默认排除聚合日志（`include_closeouts=true` 可包含）。
- **P0-06/P1-05 检索**：字段化 `memory_fts`（key/entity/tags/value_headline/value/detail 权重 5/4/3/2/1/0.5）、正确 BM25 方向、精确命中保底、别名扩展、`ranking_version=v3`、`matched_fields/matched_expansions/coverage/snippet`、`cursor` 分页与 `as_of/include_expired`。
- **P1-01 上下文**：`domain_scope.available_domains` 在 `visible_domains` 非空时按可见域过滤；compact index 具备业务域/通用域字节统计、pinned 当前态与预算截断信息；bootstrap 总预算仍受 64 KiB 约束（含词表紧凑清单与核心工作流/规则降级顺序）。
- **P1-02 有效期**：`memories` 新增并写入 `valid_from/valid_until/observed_at/effective_at/headline/summary`；候选/更新支持这些字段与 `type`；未知候选字段返回 422；搜索 `as_of` 与 `include_expired` 生效。
- **P1-03 使用反馈**：`usage_events`（`impression/open/reuse/citation`，唯一事件键去重）分离曝光与使用；搜索只记 impression，打开详情按 session/client 去重记 open；`evolution_ledger` 记录重要度调整并保持 +0.15/-0.12 边界。
- **P1-04/P0-07 身份与事务**：`memories` 增加 `semantic_hash/semantic_version` 并维护；多条同身份 ACTIVE 返回 409 `MULTIPLE_ACTIVE_IDENTITIES`/`IDENTITY_CONFLICT`；候选合并/升版/冲突接受、凭据迁移/遗忘等核心复合写路径置于单事务；冲突接受前校验语义哈希防止旧提案覆盖新事实。事务故障注入专项测试尚未单独补齐。
- **P2-01/P2-02 权限与解释**：Key 支持 `allowed_domains`/`allowed_workspaces`（目录边界校验）；非 admin 且无 allowlist 的低权限 Key 在 `unscoped` 下不再宽读；`maintenance_status()` 返回真实 `scope_type/scope_domains` 并按实际范围计算 `applies_to_requested_scope`；搜索返回字段解释/摘要/覆盖率/分页游标。
- **文档与默认规范**：更新 `README.md`、`docs/API-MCP.md`、`docs/ARCHITECTURE.md`、`docs/BACKUP-RESTORE.md`、`docs/DEPLOYMENT.md`、`docs/GO-COMPATIBILITY.md`、`docs/GO-MIGRATION-PLAN.md`、`.env.example` 与 `pmemory/instructions.py` 默认规范正文；DB 种子不覆盖已有文档，升级时需版本化更新并刷新客户端托管块。

**验证结果（开发目录）**

- `python -m compileall -q pmemory`：通过；
- `python scripts/run-tests.py`：`TOTAL 26 PASSED 26 FAILED 0`（含 schema 5→6 旧库迁移回归测试，覆盖补列索引顺序与字段化 FTS 回填）；
- `python scripts/verify-e2e.py`：`E2E PASS`（真实服务进程、MCP stdio、备份恢复、指令文档、工作区、收尾日志等）。

**生产切换与迁移验收（2026-12-21）**

- 生产 `D:\P-Memory` 已运行 Python `0.6.0` / schema `6` / protocol `1.5`；`127.0.0.1:8787` 监听进程为 `python.exe`，未切换到 Go。
- 切换前加密备份 `pmemory-2026-12-20T23-43-55-114Z.sqlite3.enc` 校验通过（`valid=true`、`integrity=ok`、旧版 `0.5.1`/schema `5`）。
- `/healthz`、`/api/health`、`/api/bootstrap` 与 `verify-client.py --client codex-desktop --require-shared-key` 通过；`tools=31`、`fts5=ok`、`context_budget.enforced=true`，全局规则托管块为 `global-memory v10`。
- 存量凭据迁移：dry-run 为 `eligible_memories=1`、`blocked_non_memory_matches=4`；正式迁移 `migrated_count=1`、`tombstone_count=1`，新凭据 `sec_eda37c2fe4d9458e85b8f913a82b5a83`（`relay` 域）。迁移后 `remaining_scan` 为 `memories=0`、`sources=2`、`versions=7`、`conflicts=0`、`closeouts=2`；非 memory 命中未自动清空，需后续人工复核。
- 迁移后新备份 `pmemory-2026-12-20T23-51-28-367Z.sqlite3.enc` 校验通过（schema `6`、`credential_count=1`、`credentials_included=true`、`credentials_encrypted=true`、`credential_master_key_included=false`）。
- `.secrets/credentials.key` 已存在，需与 `backup.key`、`issued-keys.json` 分开离线保管。

### 1.3 纯 Go 全量迁移完成状态（2026-12-21）

- **运行时**：`pmemory/`、`tests/`、`scripts/*.py`、`requirements.txt` 已删除；唯一服务二进制为 `D:\P-Memory\bin\pmemory-go.exe`，生产 `127.0.0.1:8787` 以 `--writable-db` 原生 Go 模式运行，`/healthz` 返回 `mode=native-go`、`storage=sqlite`、无 upstream。
- **契约 parity**：schema `6`、protocol `1.5`、31 个 MCP 工具（含 8 个凭据工具）；实现 schema 6 迁移与列回填、凭据 Fernet 加密与扫描/迁移/遗忘/轮换/重加密、类型迁移矩阵、冲突完整快照与 `STALE_CONFLICT`、独立 `closeout_entries`/`closeout_entries_fts` 与幂等键、usage/evolution 账本、Key allowlist 与工作区最长前缀作用域、字段化 FTS 与 ranking v3（`matched_fields`/`coverage`/`snippet`/`matched_expansions`/`cursor`/`as_of`/`include_expired`/`include_closeouts`）、指令文档列表/更新/历史与 `{{client_id}}` 渲染、sources/conflicts/clients/audit 列表路由、REST 备份/恢复与恢复后凭据 reconcile+scan。
- **客户端**：Codex 与 DSH 的 MCP 配置改为 `pmemory-go.exe mcp-stdio`，已移除 `PYTHONPATH` 与 Python 入口；`install-client` 负责托管块同步；`scripts/` 全部为 Go-only 启停/备份脚本。
- **验证**：`go build ./...`、`go test ./... -count=1`（store/server/config/textindex，含新增指令生命周期、sources/conflicts/clients/audit、search v3、closeout 排除、有效期与 as_of 用例）、`go vet ./...` 通过；生产加密备份已创建并校验，生产 `/healthz`、`/api/health`、`/api/bootstrap`、MCP stdio、指令文档、备份恢复与凭据元数据验收通过。
- **剩余人工项**：存量凭据扫描中非 memory 命中（来源/版本/收尾日志）仍按设计保留待人工复核；`backup.key`、`credentials.key` 与备份文件需离线分开保管。

## 2. 问题总览

| 编号 | 优先级 | 问题 | 直接影响 |
| --- | --- | --- | --- |
| P0-01 | P0 | 凭据为明文持久化，删除后仍可检索 | 敏感信息泄漏、假删除 |
| P0-02 | P0 | `AUTO_UPDATED` 不更新 `type`，类型等级可跨语义覆盖 | 偏好被写成事实，或事实被写成偏好 |
| P0-03 | P0 | 周期近重复合并忽略关键差异并自动归档 | 端口、日期、否定条件误合并 |
| P0-04 | P0 | 冲突缺少完整候选快照和 `base_version` | 旧提案覆盖新事实 |
| P0-05 | P0 | 收尾日志 O(n²) 存储且污染普通搜索 | 上下文膨胀、历史命中返回错误摘要 |
| P0-06 | P0 | BM25 方向错误，精确命中未保证进入候选集 | 最相关结果排在后面或完全漏召回 |
| P0-07 | P0 | 合并、接受冲突、追加日志不是单事务 | 失败后留下半完成状态 |
| P1-01 | P1 | bootstrap 与词表截断没有域配额和核心保底 | 关键当前态和本域 key 不可见 |
| P1-02 | P1 | 当前态没有结构化有效期和验证时间 | 端口、线路、成本等旧状态无法自动降权 |
| P1-03 | P1 | 搜索曝光会自动增加重要度 | 富者愈富，无关内容长期占据上下文 |
| P1-04 | P1 | ACTIVE 身份无唯一约束，恢复和重复合并不完整 | 同身份多活、恢复错分类、新字段被旧值覆盖 |
| P1-05 | P1 | 中文词频、覆盖率、字段边界和别名检索粗糙 | 长问题漏召回或结构性字段误命中 |
| P2-01 | P2 | scoped 维护报告与 unscoped 读取边界不准确 | 权限越界和统计误报 |
| P2-02 | P2 | 搜索结果缺少字段解释、摘要和分页 | 无法判断命中原因，长历史不可控 |
| P2-03 | P2 | Go 实现复制了主要缺陷且与 Python 有偏差 | 切换 Go 会继续携带错误或产生双实现分歧 |

优先级定义：

- **P0**：可能写错、删错、漏掉关键数据，或造成敏感信息残留，必须先修。
- **P1**：会让检索、上下文和当前态长期失真，影响日常使用。
- **P2**：可解释性、权限边界和迁移一致性问题，应在正式扩展或切换 Go 前完成。

## 3. P0 问题与修复要求

### 3.1 P0-01 凭据存储与安全遗忘

**现状**

- 一条已 `DELETED` 的密码型记忆仍能从记忆值、候选来源以及 ADD/DELETE 版本快照中命中。本文不复述机名、记忆 ID 或密码内容。
- 417/417 条来源都被标记为 `redacted=1`，但 `create_source()` 只是原样保存，没有执行检测或脱敏：`pmemory/store.py:2150`。
- 默认删除为逻辑删除，保留值和版本；SQLite 当前 `secure_delete=0`，WAL 也可能保留旧页。

**已表达的需求与待确认的安全架构**

用户已明确要求运营密码可以直接记录，因此不能简单通过“一律拒绝写入”回避需求。但从普通记忆升级为专用凭据库会改变权限、主密钥托管和备份恢复边界，实施前需要确认具体方案，不能把“允许记录密码”直接等同于“允许在普通来源和版本中保留明文”。

推荐把凭据与普通知识分开：

- 普通记忆只保存引用、用途、账号、主机和更新时间，不保存密码正文。
- 密码进入独立加密凭据域，至少有单独的读取权限、审计和轮换记录。
- 全文检索、普通版本快照和普通来源不得包含凭据正文。
- 明确主密钥由 Windows DPAPI/Credential Manager、系统受保护密钥文件或其他等价机制托管，并定义解锁、轮换、恢复、设备迁移和备份策略。

**修复要求**

1. 新增专用凭据存储，使用经过验证的 AEAD 加密；主密钥不进入 SQLite、仓库或日志。
2. 记忆侧仅存不透明 `secret_ref`、带密钥 HMAC 指纹、用途和更新时间；不要用无盐哈希代替指纹。`memory_get` 默认只返回引用，只有显式授权动作才能取得秘密。
3. 迁移存量密码时先 dry-run 输出命中类别、数量和需裁决冲突，经人工复核后在进程内加密迁移；不能打印、回显或送入 FTS。
4. 真正的“安全遗忘”需要进入受控维护模式并停止写入，清理 memories、sources、versions、conflicts、closeout、audit_log、FTS、临时文件和全部引用；重建或优化 FTS 后多次 checkpoint，再执行 `VACUUM` 与 WAL truncate，最后对数据库和 WAL 原始字节扫描。
5. 旧备份无法原地可靠擦除，必须记录包含哪些凭据、隔离保存到期或销毁，并定义从旧备份恢复时的墓碑和再次清理策略。
6. 审计仅记录“读取/轮换/遗忘某个引用”，不得记录秘密值。

**验收**

- 对数据库、WAL、FTS、版本、来源、冲突、收尾时间线和审计记录执行结构化查询及原始字节扫描，均无法命中已遗忘的秘密。
- 普通 `memory_search`、`memory_get` 和备份列表不泄露秘密正文。
- 权限不足的 Key 即使知道 `secret_ref` 也不能读取秘密。
- 完成主密钥轮换、恢复、设备迁移和旧备份恢复演练，确认生命周期行为可验证。

### 3.2 P0-02 `AUTO_UPDATED` 类型与语义覆盖

**现状**

- 候选判断使用了类型等级 `MEMORY_TYPE_RANK`，但后续更新始终保留当前记忆的 `type`：`pmemory/store.py:2945-2973`、`pmemory/store.py:2531-2549`。
- 已复现：`INFERENCE -> FACT` 返回 `AUTO_UPDATED`，落库类型仍是 `INFERENCE`。
- `PREFERENCE` 与 `FACT` 等级相同，目前可用同等级数值规则互相覆盖，但两者语义不可互换。
- 生产库已存在“候选为 `PREFERENCE`，当前仍是 `FACT`”的实际记录。
- Go 实现存在同类问题：`go/internal/store/store_write.go:526-611`。

**修复要求**

- 用显式类型迁移矩阵替代单一数值等级，不以 `FACT > PREFERENCE` 之类的总序判断语义。
- 同一类型内可按证据强度自动更新；`INFERENCE -> FACT` 仅在证据足够且规则允许时自动升级。
- `FACT` 与 `PREFERENCE` 之间必须走显式重新分类或冲突裁决。
- `AUTO_UPDATED` 必须原子写入候选的类型、置信度、重要度、标签和详情，不能只更新值。
- 返回结果增加 `previous_type`、`effective_type` 和变更字段，便于审计。

**验收**

- 所有允许与禁止的类型迁移组合均有 Python 和 Go 回归测试。
- 返回 `AUTO_UPDATED` 后，重新读取的 `type` 必须等于规则规定的有效类型。

### 3.3 P0-03 自动近重复合并

**现状**

- `consolidate` 只在 `domain/category/type-rank` 范围内按字符 bigram Jaccard 判断相似，不检查 `entity/key`，也不保护数字、日期、端口和否定词：`pmemory/service.py:764-833`。
- 调度器默认 `dry_run=False`，问题会在后台自动发生：`pmemory/app.py:147-151`。
- `MEMORY_TYPE_RANK` 把 `FACT` 和 `PREFERENCE` 都归为 3，因此不同语义类型也会进入同一合并组。
- 使用满足现有时长门槛的合成文本“测试环境的所有服务监听端口必须统一使用 3005 不允许随意改动”和对应 `3003` 版本，bigram Jaccard 为 `0.870967`，超过默认 `0.86`；临时库执行维护后会保留 3005 并归档 3003。

**修复要求**

1. 自动合并仅允许完整身份相同且可证明无信息损失的值完全相等，包括 `domain/entity/category/key/type`。不能直接复用会 casefold、NFKC 和压缩空白的 `normalize_value`；大小写敏感路径、命令和有格式要求的文本至少要求原文完全相等。
2. 近重复结果只进入“合并建议”，不得自动归档；人工或模型裁决必须展示两条原文、差异字段和来源。
3. 差异保护至少覆盖数字、端口、日期、版本、IP、路径、命令、否定词和引号内文本。
4. 主条目选择必须显式考虑当前状态、有效期、证据来源和更新时间，不能由字符相似度决定。
5. 恢复自动维护前，对现有 `MERGE`/归档记录执行一次 dry-run 复核。

**验收**

- 仅端口、日期、版本、数字、否定词、大小写或空白语义不同的条目不会被自动合并。
- 完整身份相同的不同值不会自动归档；完全相同的标准化副本才有自动合并资格。
- 维护报告区分 `auto_safe_merged`、`proposed` 和 `rejected`。

### 3.4 P0-04 冲突快照与过期保护

**现状**

- `conflicts` 表只保存提议值、详情、来源和原因，没有候选类型、置信度、重要度、标签和 `base_version`：`pmemory/store.py:183-199`。
- 同一候选重复提交可能生成多个 OPEN 冲突；接受冲突时不检查记忆是否已更新：`pmemory/store.py:3300-3342`。
- 已复现：v1 创建冲突，正常更新到 v2，再接受旧冲突，结果 v2 被旧提案覆盖成 v3。

**修复要求**

- 冲突保存完整候选快照：值、详情、类型、置信度、重要度、标签、来源、创建时间和 `base_version`。
- 为候选生成稳定指纹，指纹不得包含每次新建的 `source_id`；同一目标、同一候选指纹只保留一个 OPEN 冲突，并累计新增证据次数。
- 仅比较版本号不足以检测并发变化，因为 `evolve_importance` 会直接修改派生重要度而不递增 version。增加只随语义内容变化的 `semantic_version` 或 `content_hash`，明确排除曝光、自动重要度等派生字段。
- `resolve_conflict(accept)` 必须检查当前语义版本或内容哈希是否仍与创建冲突时一致，不一致时返回 `STALE_CONFLICT`，不得覆盖。
- 接受、拒绝、版本写入和候选来源关联必须在同一事务内完成。
- 定义存量 OPEN 冲突迁移：补齐可推断的基线哈希，无法推断的进入待复核状态，不直接猜测 `base_version`。

**验收**

- v2 已产生后，基于 v1 的旧冲突无论怎样提交都不能直接覆盖 v2。
- 重复提交同一候选只增加证据，不增加 OPEN 冲突数量。
- 冲突接受失败后，记忆、冲突状态和版本数均不发生变化。

### 3.5 P0-05 收尾日志数据模型

**现状**

- 每次追加都把完整 `entries[]` 写回聚合记忆，再保存整份版本快照；`closeout_entries`、来源和 FTS 又各保存一次：`pmemory/store.py:2829-2887`、`pmemory/store.py:2451-2470`。
- 6 条聚合日志占全部版本快照字符的 82.2%；审计快照中单条日志的最大版本快照达到 43,988 字符。追加响应默认回显完整 `entries[]`，实际 JSON 字节数随历史条目继续增长。
- 整个历史数组进入 FTS。搜索旧端口或旧状态会命中 `task_closeout_log`，但返回的是最新 `value` 对应的聚合记忆。
- 现有 `closeout_entries` 和时间线接口已经具备独立存储基础，但普通搜索、compact index 和追加返回值仍依赖聚合历史。

**目标模型**

```text
closeout_entries
  每条日志的不可变正文与时间线记录，并单独保存 source_id
       │
       ├── closeout_entries_fts（仅索引独立条目）
       │
       └── task_closeout_log 聚合头
             只保留 entry_count、latest_entry_id、last_logged_at、latest_summary
             不累计历史 source_ids，也不保存完整 entries[]
```

**修复要求**

1. `closeout_entries` 成为唯一正文真相源，每条记录独立版本化或只追加，不再在聚合记忆中保存完整 `entries[]`。
2. 聚合记忆只保留计数、最新条目指针与简短摘要；`APPEND` 不保存整份日志快照，也不把每条日志的来源累计进聚合头 `source_ids`。否则每版快照复制不断增长的来源列表，仍会保持 O(n²)。
3. 独立建立 closeout FTS。检索历史时返回真正命中的 `entry_id`、`logged_at`、摘要和所在记忆；普通 `memory_search` 默认排除聚合日志。
4. 追加支持 `idempotency_key`，超时重试不能重复写入；同一幂等键携带不同正文时返回冲突。
5. 追加、详情和搜索响应设置字节上限与分页；默认不返回完整历史。
6. 迁移时以 `entry_id` 和内容摘要去重，先回填并比对条数、摘要和时间，再收缩聚合字段，不先删除旧版本。

**验收**

- 统计 entries、sources、versions 和 FTS 的总存储后，追加 N 条日志的热存储应接近 O(n)，而不是每次保存 n 条完整副本。
- 搜索某条旧日志只返回该 `entry_id`，不会把最新摘要伪装成命中正文。
- 1,000 条日志下，bootstrap、普通搜索和追加响应都不随总历史线性增长。
- 同一 `idempotency_key` 重试只产生一条记录；正文不同时明确报冲突。

### 3.6 P0-06 BM25 与精确命中召回

**现状**

- FTS5 `bm25()` 为负数，越负越相关；当前 `1 / (1 + max(0, -raw_score))` 反向压缩分数，使 `-10` 低于 `-1`：`pmemory/store.py:3648-3653`。
- 精确 key/value 加分在 SQL `LIMIT` 后执行，精确命中可能根本没有进入候选池：`pmemory/store.py:3636-3640`。
- Go 实现复制了同一错误：`go/internal/store/store.go:385-394`。

**修复要求**

1. 使用单调正确的 BM25 变换，例如 `strength=max(0, -raw_score)`、`bm25_score=strength/(1+strength)`；也可以直接按原始分数升序处理，但不得先做错误倒数。
2. 精确 memory ID、身份、key、entity 和 tag 命中通过独立查询或 UNION 强制进入候选集。
3. 先召回较大的有界候选池，再应用字段权重、查询覆盖率、置信度、时效和重要度。
4. 评分逻辑保持版本化，并让 Python 与 Go 输出相同的排序结果。

**验收**

- 同一测试语料中，相关度更高的文档分数不低于低相关文档。
- 精确 key 即使在大量关键词结果之后，也能进入最终结果。
- Python/Go 对固定语料和查询返回一致的 top-k 顺序。

### 3.7 P0-07 复合操作事务化

**现状**

- `merge` 先更新主条目，再独立归档副本：`pmemory/service.py:720-740`。
- 冲突接受先更新记忆，再单独解决冲突：`pmemory/store.py:3323-3338`。
- closeout 先更新聚合记忆，再写 `closeout_entries`：`pmemory/store.py:2853-2875`。
- 任一步中断都会留下半完成状态。

**修复要求**

- 将以下操作全部包入单连接、单 `BEGIN IMMEDIATE` 事务：候选自动更新、冲突接受、合并、归档、恢复、重分类、删除、closeout 追加。
- 版本快照、来源关联、冲突状态、时间线记录和审计记录与主状态一起提交或一起回滚。
- 对事务的第二步、第三步注入异常，验证主记录、版本、冲突和 FTS 都没有半完成数据。

## 4. P1 问题与修复要求

### 4.1 P1-01 bootstrap、compact index 与词表分配

**现状**

- 当前生产 bootstrap 响应达到 `64,679 / 65,536 B`；词表为 `15,955 / 16,000 B` 并已截断，compact index 在 `D:\perca\pmemory` 工作区只返回 18 条。
- `D:\perca\pmemory` 可见域共有 501 个 ACTIVE term，只返回 151 个；本域 13 个 key 一个都没有返回，包括 `task_closeout_log`，306 个 tag 全部未返回。
- compact 选择仅按有效重要度和更新时间排序：`pmemory/store.py:3533-3575`；词表排序没有当前域配额：`pmemory/store.py:1412-1462`。
- `general` 在审计时有 95 条 ACTIVE 共享记忆，其中 24 条重要度不低于 0.7；仅靠数量和当前排序就足以挤掉业务域的端口、线路和拓扑当前态。
- compact 内容直接截取 `value` 前 64 个字符；关键更新位于尾部时不会显示。

**修复要求**

- 固定保留核心身份：`task`、`task_closeout_log`、`tag=日志` 以及当前绑定域。
- compact index 给绑定业务域设置最低字节/条目配额，给 `general` 设置上限，并给当前态/SOP 索引设置 pinned 槽位；默认排除 `EVENTS` 和 closeout 聚合头。
- 词表优先返回核心词、当前域 entity/key 和必要 tag；aliases、示例和完整定义为按需数据。
- 为 compact 条目增加显式 `headline` 或受控长度摘要，不能依赖截取 value。
- 返回按域统计的 `returned/omitted`，并标明截断发生在哪个部分。

**建议默认配额**

| 部分 | 最低/最高约束 |
| --- | --- |
| 核心身份词条 | 始终保留，不参与竞争 |
| 当前绑定业务域 memory bytes | 至少占 compact 记忆预算的 40% |
| `general` memory bytes | 不超过 compact 记忆预算的 30%，核心跨业务规则除外 |
| 当前态类别 | 在存在有效条目时至少保留 1–3 个槽位 |
| `EVENTS` / closeout 聚合头 | 不进入 compact index |

这些比例必须建立在可满足的固定优先级上，不能同时承诺“核心永久保留 + 所有最低值 + 64 KiB 硬上限”却不定义退化规则。推荐顺序为：硬上限 → 核心身份 → 当前域最低保障 → pinned 当前态 → `general` 上限 → 其他按重要度与新鲜度竞争。预算不足时按此顺序确定性降级，并返回各域 omitted 数量；不得像当前实现那样在无法压缩时返回 `enforced=false` 后继续超限。

同时定义 `headline`/`summary` 的真实存储字段、生成规则、长度上限和迁移回填；旧数据没有摘要时使用确定性降级，不随预算变化临时截断不同位置。

### 4.2 P1-02 当前态有效期与来源归属

**现状**

- 存储和部分检索接受 `valid_from/valid_until`，但 `CandidateRequest` 没有正式字段，`add_candidate` 固定传空值：`pmemory/app.py:46-82`、`pmemory/store.py:2989-2994`。由于请求模型允许额外字段，调用者传入时间还可能被静默忽略。
- 当前过滤把 `valid_from` 解释为 `>= 查询值`、把 `valid_until` 解释为 `<= 查询值`：`pmemory/store.py:3452-3457`、`pmemory/store.py:3618-3623`。这是范围筛选，不是“某时刻 as_of 仍有效”的语义。
- 生产库 189/189 条记忆的有效期均为空。`current_links`、`server_current_state` 等只能靠反复覆盖 value 和追加来源表达。
- 多个版本的来源被并入当前行，难以区分“当前证据”和“历史证据”。

**修复要求**

- 候选、更新和重新分类接口支持 `observed_at`、`effective_at`、`valid_from`、`valid_until`。
- 明确区分 `as_of` 当前有效性查询与 `from/to` 范围筛选。`as_of` 采用 `valid_from <= as_of AND (valid_until IS NULL OR valid_until >= as_of)`，并定义边界包含关系与时区。
- 普通搜索、compact index 和默认时间线自动排除 `as_of` 时已过期的项，并允许 `include_expired=true` 显式查询。
- 关闭候选请求的静默丢字段行为：未知字段返回校验错误，已声明的时间字段必须实际落库。
- 对 `PROJECT_STATUS`、`CONFIGURATION` 中的 current 类 key 提供必填或强提示；未设置期限时至少标记最后核验时间并返回 `stale` 提示。
- 当前行的 `source_ids` 只表示当前版本证据，历史来源保留在旧版本快照中，不无限并集到当前证据。
- 迁移存量 current 记忆时按已有 `date/as_of` 和来源时间补全，无法推断时保持未知，不伪造有效期。

### 4.3 P1-03 使用反馈与重要度演化

**现状**

- `memory_search` 默认把返回的前 20 条全部记为使用，打开详情还会再记一次：`pmemory/mcp.py:372-395`。
- 165/185 条活跃记忆已有命中记录，151 条累计了正 `auto_delta`；收尾日志聚合头可达 20–28 次命中。
- 搜索展示、实际引用和真正有用的反馈没有分离，形成“曝光越多越重要、越重要越容易曝光”的正反馈。
- 自动演化直接更新重要度，不写逐条版本，也不重算 checksum：`pmemory/store.py:3757-3785`。

**修复要求**

- 将 `impression_count`、`opened_count`、`reused_count` 分开；默认搜索结果只记录曝光。
- 只有打开详情、显式标记有用、答案引用或业务采用才累计正向强化，并按查询/会话去重。
- 搜索排序以真实相关性为主，重要度、时效、置信度只作为次级因子。
- 每次重要度变化写入轻量演化账本，记录 run ID、before/after、原因和证据；明确派生字段是否改变 checksum。

### 4.4 P1-04 身份唯一性、恢复与重复合并

**现状**

- ACTIVE 身份没有数据库唯一约束；`reclassify` 不检查目标身份是否已存在。
- `supersedes` 只验证目标 ID 存在，却固定更新 `existing_rows[0]`；传第二个 ACTIVE ID 时可能更新错行：`pmemory/store.py:2809-2815`、`pmemory/store.py:2936-2954`。
- `memory_restore` 只恢复 value/detail/status/confidence/importance/tags/sources，不恢复 domain/entity/category/key/type/有效期：`pmemory/store.py:3018-3038`。
- Python 重复候选合并使用 `{**新detail, **旧detail}`，旧字段覆盖新字段，同时不提升 confidence/type：`pmemory/store.py:2920-2934`。

**修复要求**

- 对 `domain + lower(entity) + category + lower(key)` 的 ACTIVE 状态建立部分唯一索引。
- 加唯一索引前先扫描并处理现有重复 ACTIVE 身份，记录为迁移清单；不能直接建索引导致升级失败。数据库唯一冲突统一映射为 HTTP 409 和可操作的业务错误。
- `supersedes` 严格按显式 memory ID 操作；检测到多活身份时返回结构错误，要求先执行 `memory_merge`。
- 恢复版本时恢复完整快照，或把接口明确改名为“内容回滚”；恢复为 ACTIVE 前必须执行身份碰撞检查。
- 重复候选不能静默让旧详情覆盖新详情。标量差异应产生冲突或按时间/来源权威度裁决，数组做去重合并，并记录字段来源。
- `reclassify`、`restore` 和 `merge` 变更域或身份时，同时重算关联来源的单一域归属，避免来源域与记忆域分离。

### 4.5 P1-05 中文与字段化全文索引

**现状**

- `index_tokens` 用 `dict.fromkeys` 去重，词频信号全部消失：`pmemory/textindex.py:63-100`。
- 连续中文正文被切成相邻 bigram；查询要求全量 bigram 时，长问句只要跨词多一个 bigram 就会失败，随后退化到无覆盖率门槛的 OR。
- 单字进入索引但查询基本不用，只会增加文档长度；IP、日期、版本号和端口容易被标点拆散。
- `entity` 与 `domain` 未进入索引，JSON 字段名也会被当作正文，造成 `status`、`summary` 等结构词误命中。
- 词表 aliases 只参与写入校验，不参与查询扩展。

**修复要求**

- FTS schema 按字段建模，至少区分 `key`、`entity`、`tags`、`value_headline`、`value`、`detail`，分别设置权重。
- 保留词频，不再对 token 列表无条件去重；IP、端口、日期、版本号和路径使用完整 token 或短语索引。
- 详情正文与 JSON 字段名分离；字段名若有检索价值则进入独立元数据字段，不与正文混在一起造成误命中。
- 中文查询加入覆盖率门槛和短语优先；全部关键词精确命中应高于少量关键词命中。
- 用 ACTIVE 词表 aliases 做查询扩展，并记录扩展来源。
- Go 端使用同一分词规则和固定测试语料。
- FTS5 虚拟表不能原地扩列。迁移时新建字段化虚拟表、触发器和回填任务，校验文档数、字段与排序后原子切换，并保留可回滚的旧索引和重建脚本。

## 5. P2 问题与风险

### 5.1 scoped 维护报告

当前 `memory_maintenance(status)` 会把已保存的全局报告标签改成 `domains="scoped"`，但在 `D:\perca\pmemory` 工作区中 `scanned=181`，而该工作区当时只有约 106 条可见 ACTIVE 记忆：`pmemory/service.py:903`。

修复要求：

- 报告持久化真实 `scope_domains`、可见域、运行类型和生成时间。
- 请求范围与报告范围不一致时明确返回 `applies_to_requested_scope=false`，或实时计算 scoped 统计。
- 不得通过修改标签把全局数字伪装成当前域数字。

### 5.2 unscoped 宽读与 Key 范围

未携带 workspace/domain 的请求会进入 `unscoped`，可见域为空表示不限域：`pmemory/scope.py:330`、`pmemory/scope.py:193-213`。当前 Key 只有 read/write/admin 权限，没有 domain/workspace allowlist。

修复要求：

- `unscoped` 仅作为受信任本机 admin 的显式兼容模式。
- 外部或低权限 Key 必须绑定 workspace/domain，或增加 `allowed_domains/allowed_workspaces`。
- 在 scope 解析之后统一执行服务端授权，不能只依赖调用方传参。

### 5.3 搜索可解释性与分页

普通搜索结果缺少 `matched_fields`、摘要、查询覆盖率和排序版本；版本历史也经常一次返回全部记录。closeout 时间线已有 `limit/has_more/next_before`，但查询对 `value` 和 `detail_json` 做前导通配符 `LIKE`：`pmemory/store.py:3464-3508`。结果虽然有界，却会触发全表扫描，不能利用 FTS。

另外，时间线当前只按 `logged_at < before` 翻页，同一时间戳的多条记录可能被跳过；它尚未使用 `entry_index/entry_id` 组成稳定游标。

修复要求：

- 搜索响应包含 `matched_fields`、`snippet`、`coverage`、`ranking_version` 和稳定 tie-breaker。
- 搜索与历史接口支持 cursor、limit 和 `has_more`。
- closeout 时间线使用独立 FTS 和索引，不再扫描 `detail_json` 全文；游标改为稳定的 `(logged_at, entry_index, entry_id)` 组合键。

### 5.4 Python/Go 一致性

> 历史审计发现（已关闭）：以下差异针对迁移前 `go/` 旧 phase 3 实现；`0.6.0-go` 已完成全量迁移并移除 Python 实现，当前以 Go 测试与实际生产验收为准（见 §1.3）。

Go 端已经复制了 `AUTO_UPDATED` 不更新类型、BM25 方向和多步非事务写入等问题，并且存在会影响生产语义的偏差：

- Python 重复详情由旧值覆盖新值，Go 则由新值覆盖旧值：`go/internal/store/store_write.go:559-565` 对 `pmemory/store.py:2924`。
- Go `Consolidate` 没有 Python 的类目白名单和完整分组，只按排序后的相邻行比较；阈值仅做参数校验，未参与合并判断，可能跨域或跨类别比较：`go/internal/store/store_write.go:1601-1669`。
- Go `MergeMemories` 缺少 Python 的跨域保护，归档副本状态也与 Python 不同；`reclassify` 不刷新来源域。
- Go `Evolve` 即使完成调整也固定返回 `reinforced_count=0`、`decayed_count=0`，字段名、触发条件和 Python 不一致：`go/internal/store/store_write.go:1505-1584`。
- Go `MaintenanceStatus` 没有实现 scoped 过滤和真实范围标签：`go/internal/store/store_write.go:1490-1504`。
- Go 搜索在加分后未按最终分数重新排序，精确匹配仍可能被排错：`go/internal/store/store.go:385-394`。

因此 **Go 当前属于生产切换阻塞项**。先建立逐项 parity 清单：写入事务、类型迁移、合并分组与状态、来源域刷新、演化统计、scoped 报告、最终排序和 closeout 幂等；再以共享固定语料、相同数据库快照和跨语言测试证明一致。

## 6. 分阶段实施计划

### 阶段一：正确性与安全

1. 建立凭据专用加密存储与安全遗忘流程，完成存量凭据脱敏迁移。
2. 类型迁移矩阵与完整候选字段更新。
3. 停止危险近重复自动合并，只保留合并建议。
4. 冲突保存完整候选快照、`base_version` 与候选指纹。
5. 扫描重复 ACTIVE 身份，建立部分唯一索引，并补齐恢复、重分类和合并的来源域更新。
6. 将复合操作改为单事务，并加入故障注入测试。

阶段门槛：不存在成功接口写入错误类型、旧冲突覆盖新版本、多活身份、部分事务提交或删除后仍检索到凭据的情况。

### 阶段二：检索与收尾日志

1. 修正 BM25 公式和精确命中候选召回。
2. 拆分 closeout 聚合头、独立正文和独立 FTS。
3. 增加 closeout 幂等键、迁移核对与响应字节上限。
4. 新建字段化 FTS 和触发器，完成回填、校验、原子切换及回滚验证。
5. 补救词频、中文覆盖率、完整 token 与词表别名扩展。

阶段门槛：固定语料排序正确；精确 key 不漏；旧日志命中真实条目；1,000 条 closeout 不使 bootstrap 和普通搜索线性增长。

### 阶段三：当前态与上下文

1. bootstrap 核心保底、当前域配额、general 上限和 pinned 当前态。
2. compact 使用显式 headline/summary，不再截断 value。
3. 候选 API 支持有效期与最后核验时间，默认排除过期项。
4. 分离曝光与真实使用反馈，增加重要度演化账本。

阶段门槛：每个绑定域的核心词和当前态都可见；重复搜索不会自动制造重要记忆；旧线路和旧端口可正确标记 stale/expired。

### 阶段四：边界与双实现一致性

1. 修正 scoped 维护报告。
2. 收紧 unscoped 与外部 Key 权限。
3. 增加搜索结果解释和分页。
4. ~~修正 Go 实现，运行 Python/Go parity 套件后再评估生产切换。~~ 已完成：纯 Go 全量迁移并切换 8787，Python 实现已移除。

## 7. 迁移与发布控制

1. 先备份 `D:\perca\pmemory` 的开发数据库与测试基线；生产修复前再备份 `D:\P-Memory`。
2. schema 变更使用可回滚迁移：新增表/列并回填，不先删除旧列；旧读取路径在验证期保留。
3. 凭据迁移必须在受控进程中完成，任何日志和迁移报告只输出引用数量、成功/失败数量，不输出正文。
4. closeout 迁移前实时生成条目基线、摘要和重复清单；审计时的 93 条只是历史快照。先回填 `closeout_entries`，与只读迁前快照核对条数、`entry_id` 和内容摘要，再收缩聚合记忆；旧版本完成备份保留期后才考虑清理。
5. 自动维护在迁移期间默认切换为 `dry_run=True`，阶段一完成并复核历史合并后才重新开启自动合并。
6. ~~Python 与 Go 必须读取同一迁移后 schema；在 parity 通过前生产只由单一实现写入，禁止双写。~~ 已完成：生产只运行纯 Go 单一实现。
7. 行为、API 和约束变化同步更新 `docs/ARCHITECTURE.md`、`docs/API-MCP.md` 与 `docs/DEPLOYMENT.md`，不能继续描述旧语义。

## 8. 回归测试矩阵

| 主题 | 必须新增的测试 |
| --- | --- |
| 类型更新 | 覆盖全部类型迁移组合及低置信度规则；`INFERENCE -> FACT` 后落库为 FACT；`FACT <-> PREFERENCE` 不自动覆盖 |
| 自动合并 | 长文本 3005/3003、日期、版本号、否定词、大小写敏感路径和空白语义不同时不得自动归档 |
| 冲突 | 旧冲突在新语义版本产生后返回 `STALE_CONFLICT`；完整写回类型等字段；候选指纹稳定；重复候选只产生一个 OPEN 冲突；存量 OPEN 迁移可追踪 |
| 事务 | 在版本、来源、冲突、closeout 任一步注入失败，均无半完成状态 |
| 凭据 | 明文不进入 memories/sources/versions/FTS/audit/日志；安全遗忘后对 DB、WAL 原始字节与 FTS 均不可命中；HMAC 指纹；旧备份恢复与轮换演练 |
| closeout | 重试幂等且同键异文冲突、旧条目独立命中、响应有上限、entries/sources/versions/FTS 合计为 O(n)、迁移摘要与升级回滚 |
| BM25 | 高相关分数高于低相关分数；精确 memory ID/key/entity/tag 不被 SQL LIMIT 排除 |
| 中文检索 | 长中文问句、跨词、IP、端口、版本号、别名、JSON 字段名分离；FTS 重建与回滚 |
| bootstrap | 不可满足预算时的确定性降级、当前域最低配额、核心词保底、general 上限、headline 缺省回退和 64 KiB 硬上限 |
| 有效期 | candidate 正式落库 `as_of/from-to` 边界与时区；过期项默认不进入搜索和 compact；未知时间字段返回 422 |
| 使用反馈 | 多次搜索曝光不增加采用计数；查询/会话去重；显式引用才强化并产生演化账本 |
| 身份约束 | 迁移前识别重复 ACTIVE；唯一冲突映射为 409；`supersedes` 精确更新指定 ID |
| 恢复 | 恢复完整分类、类型和时间；发生身份碰撞时拒绝或要求合并；来源域同步刷新 |
| 权限 | 低权限 Key 未给 scope 时不能宽读全部域 |
| 维护与解释 | scoped 报告范围真实；搜索字段解释稳定；closeout 同时间戳组合游标不漏不重 |
| Go parity | 固定语料和数据库快照下，事务回滚、类型迁移、合并类目与状态、来源域、最终排序、演化统计和 closeout 幂等一致 |

## 9. 完成标准

满足以下条件后，才能认为这一轮准确性与可靠性修复完成：

- 所有 P0 回归测试通过，且不再存在假成功、误合并、旧冲突覆盖和明文残留。
- 生产 bootstrap 对每个绑定域稳定返回核心词和当前态，`general` 不能挤空业务上下文。
- 普通搜索与 closeout 历史检索互不污染，命中结果能指出具体字段和具体条目。
- 当前态具备可查询的有效期或陈旧标记，旧端口、旧线路不会再作为当前事实返回。
- 凭据读取、轮换和遗忘有独立权限与审计，普通记忆和全文索引不保存秘密正文。
- 已完成纯 Go 单一实现全量迁移并通过自动化测试与生产验收，不再保留第二套运行时。

## 10. 参考实现位置（纯 Go）

- 核心存储、版本、冲突、closeout 与 bootstrap：`go/internal/store/store.go`、`store_write.go`、`extras.go`
- 凭据加密与扫描/迁移/遗忘：`go/internal/store/credentials.go`、`go/internal/fernet/fernet.go`
- HTTP 路由、作用域与 MCP：`go/internal/server/server.go`、`store_adapter.go`、`scope.go`、`mcp.go`、`write.go`
- 中文分词与字段索引：`go/internal/textindex/textindex.go`
- 备份与恢复：`go/internal/backup/backup.go`、`go/cmd/pmemory/backup_cli.go`
- 客户端安装器与 stdio 桥：`go/cmd/pmemory/install_client.go`、`mcp_stdio.go`
- 测试：`go/internal/store/*_test.go`、`go/internal/server/*_test.go`、`go/internal/textindex/*_test.go`

