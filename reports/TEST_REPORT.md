# P-Memory 测试报告（截至 v0.4.0）

测试日期：2026-12-19（Windows 本机）

## 环境

| 项目 | 实际值 |
| --- | --- |
| 服务版本 | 历史基线 P-Memory `0.2.0`；当前 `0.4.0`（schema `4`，协议 `1.3`，MCP `2025-06-18`） |
| Python / SQLite | Python 3.14，SQLite 3.50+（FTS5 可用） |
| 运行方式 | Windows 本机独立进程，无 Docker / WSL / 本地 LLM / 向量库 |
| 测试隔离 | 自动化与 E2E 均使用临时数据目录，未向生产库写入测试记忆 |

## 自动化测试（隔离临时数据库）

命令：`python scripts\run-tests.py`

实际结果：**TOTAL 9 PASSED 9 FAILED 0**（约 6 秒）

| 测试用例 | 覆盖内容 | 结果 |
| --- | --- | --- |
| `test_direct_store_and_fts` | 来源 SHA-256、新增、中英文检索、更新、版本、恢复、FTS5 健康 | PASS |
| `test_http_auth_search_backup_restore` | 鉴权/403、bootstrap 默认加载、检索、冲突、MCP HTTP、加密备份校验与在线恢复 | PASS |
| `test_candidate_dedupe_conflict_and_resolution` | 候选创建、重复合并、冲突创建与 accept/reject、低置信度 FACT 降级 | PASS |
| `test_merge_delete_batch_and_reindex` | 合并、归档、恢复、逻辑删除、批量修改、FTS rebuild、彻底删除与来源清理 | PASS |
| `test_rate_limit_and_request_validation` | 非法 JSON 422、读写限流、认证失败限流、MCP 解析错误 | PASS |
| `test_mcp_stdio_two_clients_and_permissions` | 真实 `mcp_stdio` 子进程、19 工具、双客户端共享、`memory_get_instruction`、只读拒绝、Key 撤销 | PASS |
| `test_vocabulary_lifecycle_and_reclassify` | 词表提议/审批/别名解析、类别校验、枚举校验、改名/合并/弃用、自动建业务域、记忆重新归类 | PASS |
| `test_granular_scopes_http` | `read/write_candidate/propose_term/manage_memory/manage_vocabulary/admin` 细粒度权限矩阵 | PASS |
| `test_db_instructions_and_default_loading` | bootstrap 默认 `compact_index` + `global_instructions` + `instruction_docs`；指令文档 REST 读写/403/版本历史/占位符渲染/重启持久化 | PASS |

## 真实进程 E2E（隔离目录 + 随机端口 + 重启）

命令：`python scripts\verify-e2e.py`

实际结果：**全部检查 PASS，E2E PASS**（退出码 0）。覆盖：

- `/healthz`、`/api/health` FTS5、管理台页面、未授权拒绝。
- bootstrap 默认下发 `compact_index`、`global_instructions`、5 个内置指令文档、词表与权限。
- 候选写入后重新 bootstrap 即可在 `compact_index` 看到 ACTIVE 记忆。
- DB 指令文档读取、admin 更新、bootstrap 实时反映、版本历史、重启后持久化。
- 全局规则安装脚本：`--dry-run` 不写文件；实际安装把 DB 的 `global_instructions` 正文写入托管块；重复运行幂等。
- 中文检索、详情/来源、更新/恢复版本、冲突裁决、索引重建与检索。
- 加密备份校验、在线恢复、恢复后数据一致。
- MCP stdio 初始化、19 工具、读 DB 指令文档、双客户端共享、词表提议/审批/别名解析、只读拒绝、Key 撤销。
- 服务重启后记忆、词表、指令文档与 compact index 均保持一致。

## 只读客户端验收

部署到 `D:\P-Memory` 后运行：`python D:\P-Memory\scripts\verify-client.py --client generic-ai`

检查 `healthz`、bootstrap（含 `compact_index` 默认加载、`global_instructions`、`instruction_docs`、词表、权限）、`first-read`、`/api/instructions/client-onboarding`、`search`；不写入任何记忆。结果见部署后记录。

## 生产部署后只读验收（2026-12-19）

- `/healthz`：`{"status":"ok","service":"P-Memory","version":"0.2.0"}`。
- 数据库迁移后：`schema_version=2`；`memories=54`、`sources=107`、`versions=54`、`conflicts=0`、`active_memories=54`，与部署前基线一致；自动回填 `vocab_terms=139`、内置 `instruction_docs=5`。
- `verify-client.py --client codex-desktop`：全部 PASS；bootstrap `tools=19`、`compact_index=54`、`global_instructions=v1`、`instruction_docs=5`、`vocabulary active_terms=139`。
- `verify-client.py --client generic-ai`：全部 PASS（管理员 Key 权限字段正常）。
- 管理台 `/` 已包含“指令文档（记忆库自动下发）”面板。
- Codex 全局规则 `C:\Users\Htryone\.codex\AGENTS.md` 已写入 `global-memory v1` 托管块（实际全局正文 1718 字符），开局即加载全局内容。

## v0.3.0 增量验证（2026-12-19）

### 隔离测试

- `python scripts\run-tests.py`：**TOTAL 17 PASSED 17 FAILED 0**。
- `python scripts\verify-e2e.py`：**E2E PASS**。
- 新增覆盖：有界 bootstrap 上下文、候选自动替代与 importance 更新、自合并与有界 importance 演化、周期维护与 MCP 维护入口。

### 生产升级后只读验收

- `/healthz`：`status=ok`、`version=0.3.0`；`/api/health`：`schema_version=3`、`healthy`、`fts5=ok`、152 条 ACTIVE 记忆。
- 真实 `/api/bootstrap`：HTTP 响应 `64218` 字节，`context_budget.enforced=true`，总上限 `65536` 字节。
- 紧凑词表：返回 `159` 个标准名，`15917 / 16000` 字节，`terms_truncated=true`、`details_omitted=true`；完整定义按需加载。
- 默认紧凑索引：`20` 条，`7767 / 8000` 字节；AIRAg 历史归档和收尾日志占用 `0` 条，仍可检索。
- 周期维护：`enabled=true`、`interval_seconds=21600`；首轮 `consolidate` 合并 `0` 条、`evolve` 调整 `0` 条，报告与 `last_run` 已持久化。
- 5 份托管规范已升级为：`global-memory v6`、`client-onboarding v6`、`vocabulary-guide v4`、`memory-migration v6`、`correction-guide v2`。
- `verify-client.py --client codex-desktop --require-shared-key` 与 `--client generic-ai --require-shared-key`：全部 PASS；bootstrap 报告 `version=0.3.0`、`protocol=1.2`、`schema=3`、`tools=20`。
- Codex、DSH、Claude 三端托管规则均已确认写入 `global-memory v6`。

## v0.4.0 增量验证（2026-12-19）

### 隔离测试

- `python scripts\run-tests.py`：**TOTAL 19 PASSED 19 FAILED 0**。
- `python scripts\verify-e2e.py`：**E2E PASS**。
- `python -m compileall -q pmemory scripts tests`：通过。
- 新增覆盖：Windows/UNC/中文路径规范化与边界、最长前缀匹配、`bound|explicit|unbound|unscoped` 四态作用域、未绑定阻断、自动建域与绑定、改绑/解绑、跨域合并与替代拒绝、来源作用域隔离、重新归类时来源域事务内重算、共享来源回落 `NULL`、工作区维护范围、MCP stdio cwd 自动上报与单次 `workspace` 覆盖。

### 生产升级

- 升级前加密备份：`backups\pmemory-2026-12-19T03-38-28-306Z.sqlite3.enc`，`verify-backup.ps1` 返回 `valid=true`、`integrity=ok`；升级前代码快照：`backups\code-before-v0.4.0-20261219-113903.zip`。
- 所有生产改动经停服、同步、数据库迁移后再启动；未覆盖或提交 `.git`、`.secrets/`、`data/`、`backups/`、`logs/`、`run/`。
- `/healthz`：`status=ok`、`version=0.4.0`；`/api/health`：`schema_version=4`、`fts5=ok`；ACTIVE 记忆 `164`、来源 `312`，升级前后总数不变。
- 预置 `11` 个精确工作区映射、`10` 个业务域；`D:\perca\S\SSS\CNIX-GZ1 -> relay` 正确覆盖父级 `D:\perca\S\SSS -> infra`，未知子目录 `D:\perca\S\tmp` 保持 `unbound`，没有宽泛父目录兜底绑定。
- 迁移 `6` 条混入记忆：`general -> typoraj` 1 条、`general -> idm` 2 条、`general -> openlist` 1 条、`pmemory -> dsh` 1 条、`controlhub -> general` 1 条；全部保留 `RECLASSIFY` 版本历史，`general` ACTIVE 数量由 93 降到 90，四个已迁出 key 在 `general` 的残留为 `0`。
- 重新归类同步更新 10 条目标专属来源；跨 dsh 与 general 的共享来源继续为 `NULL`，来源总数仍为 `312`、`NULL` 混合来源为 `1`。24 项只读 REST 验收全部通过，覆盖目标域可读、跨域 403、迁移历史与来源隔离。
- 5 份 DB 托管规范已更新：`global-memory v7`、`client-onboarding v7`、`vocabulary-guide v5`、`memory-migration v7`、`correction-guide v3`；Codex/DSH/Claude 全局托管块自动同步成功。
- 真实 bootstrap：协议 `1.3`、`onboarding.version=1.5`、工具 `21`；绑定工作区响应 `65,337` 字节，低于 `65,536` 字节上限；`compact_index=11`，默认全局正文为 `global-memory v7`。
- `verify-client.py --client codex-desktop --require-shared-key` 与 `--client generic-ai --require-shared-key` 均全部 PASS；脚本为只读验收，生产库未写入合成测试记忆。
