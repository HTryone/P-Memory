# P-Memory 测试报告（v0.2.0）

测试日期：2026-12-19（Windows 本机）

## 环境

| 项目 | 实际值 |
| --- | --- |
| 服务版本 | P-Memory `0.2.0`，数据库 schema `2`，协议 `1.1`，MCP `2025-06-18` |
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
