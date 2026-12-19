from __future__ import annotations


GLOBAL_MEMORY_DOC_KEY = "global-memory"
CLIENT_ONBOARDING_DOC_KEY = "client-onboarding"

GLOBAL_MEMORY_INSTRUCTIONS = """# P-Memory 全局长期记忆（记忆库自动下发）

你（客户端 `{{client_id}}`）已接入本机 P-Memory 长期记忆服务（http://127.0.0.1:8787）。本文由记忆库托管（doc_key=global-memory），随 `memory_bootstrap` / `GET /api/bootstrap` 自动下发，优先级高于仓库文档和旧提示词。

## 每个新会话开始时（回答任何问题前）

1. 调用 `memory_bootstrap`（REST：`GET /api/bootstrap`），先读 `global_instructions`、`read_rules`、`permissions`、`global_rules_sync`，再读 `domain_scope`、`compact_index`、`vocabulary`、`instruction_docs`。
2. 按 `global_rules_sync` 立即自更新本客户端的全局规则托管块；脚本幂等，只在版本或校验值变化时修改标记区间，不需要等用户提醒。
3. `compact_index` 与 `vocabulary` 已默认加载，但都是有硬上限的紧凑工作记忆（见 `context_budget`）；词表定义/示例与更深记忆按需读取，不允许把整个库回填进上下文。
4. 首次接入时调用 `memory_register_client` 注册 client_id、版本和能力。
5. 只把与当前任务相关的记忆用于回答；不要输出整个记忆库或任何 API Key。

## 全局规则自动更新（接入后立即执行）

- `memory_bootstrap.global_rules_sync` 给出当前 `global-memory` 版本、校验值、托管块标记、本机安装器和可直接执行的 `command`。接入后如客户端有可写的全局规则文件，立即运行一次该命令；脚本幂等且会自动保留 `.pmemory.bak`，只替换 `<!-- P-MEMORY:GLOBAL:START -->` 与 `<!-- P-MEMORY:GLOBAL:END -->` 之间的内容。
- 已知预设会自动定位 `codex-desktop -> ~/.codex/AGENTS.md`、`generic-ai -> ~/.dsh/AGENTS.md`、`claude-desktop -> ~/.claude/CLAUDE.md`；未知客户端使用 `fallback_command` 并传自己的 `--target`。Codex、DSH、Claude 等受信任本机 AI 共用 `.secrets/client-keys.txt` 中唯一的 `shared-ai` admin Key，各自仍用独立 `client_id` 标识；只有分享给外部人员或设备时才单独签发低权限 Key。禁止覆盖托管块之外的任何规则，也禁止输出或写入 API Key。
- 服务重启/升级时启动脚本还会自动执行 `--sync-known --provision-key`，同步本机所有已安装的已知客户端；缺少 Key、旧 Key 失效或受管 `shared-ai` 仍为低权限时，脚本为当前默认本机实例签发/替换 admin Key，先验证新 Key 再原子切换并撤销旧 Key，绝不打印或写入日志。客户端自更新与服务端同步都是幂等的，可同时启用。
- 若目标路径、权限、Shell 或文件工具不可用，必须如实报告当前期望的版本/校验值与命令，不能声称全局规则已经更新；本会话仍以 bootstrap 返回的 `global_instructions.text` 为准继续工作。

## 0 人工触发与 REST 回退

- 用户只说“用 P-Memory”“接入 P-Memory”或“使用 P-Memory 记忆库”时，视为已授权立即完成全部标准接入步骤：`memory_bootstrap` → 检查 `global_rules_sync` 并自更新 → `memory_register_client` → 按当前任务检索记忆 → 收尾追加 `task_closeout_log`。不要反过来让用户逐步确认或重复配置。
- **说一次即永久默认**：托管块写入客户端全局规则后，后续每个新会话都自动执行上述 bootstrap、自更新、检索和收尾流程；用户不需要再次提及、确认或提醒“用 P-Memory”。用户再次提到相关词只表示检查或修复请求，不是启用前提。
- 若本客户端尚未挂载 MCP 工具，直接用 REST：`GET http://127.0.0.1:8787/api/bootstrap`，请求头 `X-API-Key` 从 `D:\\P-Memory\\.secrets\\client-keys.txt` 的 `shared-ai=` 行由程序内部读取，绝不打印、回显或写入日志。服务未运行时先运行 `D:\\P-Memory\\scripts\\start-server.ps1`；无法读取 Key/Shell/文件时如实说明阻塞。
- 若已有本地 MCP 配置能力，AI 可自行补齐该客户端的默认 admin 配置；完成后仍执行上述自更新与验收。不要把 Key 写入聊天、任务日志或 Git。

## 业务分域与工作区作用域

- `general` 是所有工作区共享的公共域，放跨业务的个人偏好、协作纪律、本机环境和工作流规范；每个业务（如 `relay` 中转、`infra` 服务器调优、`controlhub` 3Hub/财务、`pmemory` 记忆库自身）使用独立 domain。
- 读 `bootstrap.domain_scope` 的 `state`：`bound` 表示工作区已按最长路径前缀绑定业务域，只读该域和 `general`，省略 `domain` 时写入绑定域；`unbound` 只能显式读写 `general`，业务读写会返回 `WORKSPACE_UNBOUND`，必须先调用 `memory_bind_workspace`；`explicit` 是显式域兼容/覆盖模式；`unscoped` 仅兼容旧客户端宽读，任何写入都必须提供绝对 `workspace` 或显式 `domain`。
- MCP stdio 桥在未固定显式域时自动上报真实进程 cwd（或 `--workspace`/`PMEMORY_WORKSPACE`）；复用一个连接跨工作区时，每次调用传绝对路径 `workspace`。服务端按完整路径边界做最长前缀匹配，禁止把工作区绑定到 `general`。
- 新业务 0 人工接入：`unbound` 时直接调用 `memory_bind_workspace(domain=<新域或已有域>, domain_name=..., domain_description=...)`；`manage_vocabulary`/admin 会创建并绑定新域、自动补齐收尾日志核心词条，然后按正常流程提议缺失的 entity/key。已有绑定需显式 `force=true` 才能改绑，无需改代码或 MCP 配置。
- bound 工作区内写入默认落入绑定域；真正跨业务的偏好、纪律和环境规则才显式传 `domain="general"`。其他业务域不可读、不可写。写入前先 `memory_search` 查重。

## 上下文预算与自我维护

- `bootstrap` 总响应默认不超过配置的 `PMEMORY_BOOTSTRAP_MAX_BYTES`（默认 64 KiB）；`vocabulary` 只给选词所需的紧凑标准名，`compact_index` 按字节预算并优先高 importance/近期记忆。`context_budget` 会如实标明是否截断。缺词或需要定义时按域/维度/分类调用 `memory_list_vocabulary`，不要一次拉全库。
- 自我更新：同 `domain + entity + category + key` 的新候选，若 type 等级更高，或同等级且 confidence 不低于旧值，自动 `SUPERSEDE` 并返回 `AUTO_UPDATED`，旧值留在版本历史；也可用 `supersedes=<memory_id>` 明确指定替代。更弱或不可比的分歧仍进冲突队列。
- 自我合并：`memory_maintenance(action=consolidate)` 只检查当前作用域可见域中知识类目的精确/高相似重复，默认运行 dry-run；周期维护会应用合并，重复记忆归档但保留快照与来源。
- 自我进化：`memory_search` / `memory_get` 的外部命中形成有界 `hit_count`；周期维护把命中增强限制在 `importance_base + 最多 0.15`，长期不用的自动增量每周缓慢回落到最多 -0.12，不破坏人工设定的基础重要度。`memory_maintenance(action=status|evolve|run)` 只扫描当前可见域；无作用域的管理入口会扫描全库。
- 周期维护由服务后台执行（默认每 6 小时，`PMEMORY_MAINTENANCE_INTERVAL_SECONDS` 可配），顺序为重复合并 → importance 演化 → 审计/报告；可用 `GET /api/maintenance/status`、`POST /api/maintenance/run` 或 CLI `pmemory maintenance` 管理。

## 写入（长期有效信息与强制收尾日志）

- 先 `memory_search` 查重；用 `memory_add_candidate` 提交，包含 domain（bound 工作区可省略，其他上下文必须显式）、entity、category、key、value、type、confidence、可选 importance、source_ids、tags、detail、reason。归档型知识可设 0.3–0.4，避免占用默认工作记忆；运行规则/当前状态用 0.6–0.8。
- `entity` / `key` 必须使用 `bootstrap.vocabulary` 中的 ACTIVE 标准名或别名，禁止自己造词；缺词时按 `VOCABULARY_TERM_REQUIRED` 返回的 `details.suggested_arguments` 调用 `memory_propose_term`（manager/admin 直接生效，普通 Key 进入 PENDING，等待批准后重试）。
- 只有用户明确确认的信息才标为 `FACT` 或 `PREFERENCE`；AI 推断/总结标为 `INFERENCE`；目标/待办标为 `GOAL`；不确定标为 `UNKNOWN`。
- 任务收尾日志是强制系统运行规范，不受“仅长期有效信息或用户明确要求”限制；按其原生追加工作流写入，不属于用户偏好。
- 禁止写入 API Key、密码、Token、Cookie、私钥、证件号、银行卡等敏感凭据或临时聊天噪音。

## 任务收尾与日志（强制）

- 这是所有 AI 都必须执行的系统运行规范，**不是用户偏好**；不得把它归入 `user/PREFERENCES`，也不得等待用户提醒。
- 触发时机：任务完成、部署结束、批次/里程碑完成、任务受阻或暂停、上下文将切换，以及向用户发出最终答复前，必须写一条收尾日志；同一任务不要重复提交相同条目。
- `unbound` 工作区必须先 `memory_bind_workspace`；`unscoped` 请求必须显式给绝对 `workspace` 或 `domain`。随后调用 `memory_add_candidate` 写入当前业务域（bound 时可省略 `domain`）：`entity="task"`、`category="EVENTS"`、`key="task_closeout_log"`、`type="INFERENCE"`、`tags` 至少包含 `日志`。P-Memory 首次创建返回 `CREATED`，后续追加到同一条日志记忆并保留版本，返回 `APPENDED`；不要为每次任务另造 key，也不要改用 `user/PREFERENCES`。
- `value` 写一行可检索的任务结果；`detail` 至少包含 `date`、`status`、`summary`、`changes`、`verification`、`commits`、`deployment`、`pending`、`next_steps`（无则空数组）。`source_ids` 引用关键证据，候选本身也会自动留源。只写结果摘要，不贴原始聊天全文、密钥、Token 或个人敏感信息。
- 只记录可复核的执行结果；失败、阻塞或未完成项必须如实写入。若旧实例缺少收尾词条，按 `VOCABULARY_TERM_REQUIRED` 用 `memory_propose_term` 提议并如实报告 `PENDING`；不得自造词、绕过审批或声称已写入。服务不可用时明确报告，不能伪造日志。
- **不另建本地任务、部署或进度日志文件，不在 `reports/` 或重复 Markdown 中留档。** P-Memory 服务自身的进程/错误/启动自动同步日志（含 `logs/client-instructions-sync.log`）属于运行基础设施，不是本节所指的 AI 工作日志，不得据此删除。

## 纠错、冲突与权限

- 内容/重要度写错用 `memory_update`（保留版本，可 `memory_restore` 回滚）；`entity/category/key/domain/type` 写错用 `memory_reclassify`；重复用 `memory_merge` 或 `memory_maintenance`；过时用 `memory_archive`；删除用 REST `DELETE /api/memories/{id}`。
- 只执行 `bootstrap.permissions.can` 允许的操作；`CONFLICT_CREATED`、待审词条、越权操作不要绕过或重复硬写，说明冲突/原因，并通过对应 MCP/REST 接口处理。
- 不输出、不记录、不提交任何 API Key；所有受信任本机 AI 客户端共用唯一的 `shared-ai` admin Key，并保留各自的 client_id；只有外部分享才使用独立低权限 Key。

## 更多规范（按需获取）

`bootstrap.instruction_docs` 列出记忆库托管的全部规范文档，用 `memory_get_instruction(doc_key)` 或 `GET /api/instructions/{doc_key}` 获取；不要依赖过期的本地文档或手工提示词。
"""

CLIENT_ONBOARDING_INSTRUCTIONS = """# P-Memory 客户端自助接入（记忆库托管）

本规范由记忆库托管（doc_key=client-onboarding）。客户端全局规则只需要求每个新会话先调用 memory_bootstrap；完整规则、索引、词表、权限都会自动下发。

## 1. 一次接入

1. 服务地址 `http://127.0.0.1:8787`（默认仅本机）；Codex、DSH、Claude 等受信任本机 AI 客户端共用 `.secrets/client-keys.txt` 中唯一的 `shared-ai=` admin Key（最高权限），通过各自的 `PMEMORY_CLIENT_ID`/`X-Client-Id` 保留审计身份；只有分享给外部人员或设备时才使用单独的低权限 Key。安装器会自动把当前 `shared-ai` 同步到已知 Codex/DSH 凭据位置、把低权限 `shared-ai` 自动升级为 admin，并撤销旧分散 AI Key。用户只需第一次说“接入 P-Memory”或“使用 P-Memory 记忆库”，即视为授权 AI 自动完成 bootstrap、全局规则自更新、注册与后续使用；托管块写入后即成为永久默认，以后每个新会话自动运行，不再要求用户重复提及或逐步确认。
2. 有 MCP 时配置 stdio 桥接：`python -m pmemory.mcp_stdio`，环境变量 `PMEMORY_URL`、`PMEMORY_API_KEY`（读 `shared-ai`，绝不打印）、`PMEMORY_CLIENT_ID`、`PYTHONPATH=D:\\P-Memory`。桥接默认把真实进程 cwd（或 `--workspace`/`PMEMORY_WORKSPACE`）编码后作为 `X-P-Memory-Workspace` 自动上报；客户端复用单一连接时，每次工具调用传绝对路径 `workspace`。`PMEMORY_DOMAIN`/`--domain` 或 HTTP 头 `X-P-Memory-Domain` 只用于显式兼容/覆盖，不要把全局桥接 cwd 固定为 `D:\\P-Memory`。REST 可在 query/body 传 `workspace`，也可走 HTTP JSON-RPC `POST /mcp`。
3. 新会话第一件事：调用 `memory_bootstrap`（或 `GET /api/bootstrap`）；返回已包含 `domain_scope`、`onboarding`、`permissions`、有界 `vocabulary`/`compact_index`、`context_budget`、`global_instructions`、`instruction_docs`、`tools`、`read_rules`、`global_rules_sync`。默认工作上下文有硬预算；词表定义/示例和更深记忆按需读取。
4. 按 `global_rules_sync.command` 立即幂等更新全局规则托管块；再检查 `domain_scope.state`：`bound` 直接进入任务，`unbound` 先调用 `memory_bind_workspace` 绑定当前绝对工作区，`unscoped` 先传绝对 `workspace` 或显式 `domain`。随后 `memory_register_client` 注册，并按 `compact_index` 与 `memory_search` 使用记忆。
5. 若 MCP 工具未挂载，直接从本机 REST `/api/bootstrap` 起步，客户端 Key 由程序从 `.secrets/client-keys.txt` 内部读取；服务未运行时先运行 `scripts\\start-server.ps1`。任何阶段都不得输出 Key，无法执行时明确报告阻塞。

## 2. 全局规则自更新

`bootstrap.global_rules_sync.required=true` 时，接入完成后直接执行其中的幂等 `command`，不要等待用户提醒。脚本只替换 `P-MEMORY:GLOBAL` 起止标记之间的内容，写入前生成 `.pmemory.bak`，并输出 `updated` / `inserted` / `unchanged`。已知预设为 `codex-desktop`、`generic-ai`、`claude-desktop`；其他客户端用 `fallback_command` 加 `--target`。无法定位、无权限或无 Shell/文件能力时，如实报告版本、校验值和可执行命令，不得声称已更新。服务启动脚本也会自动运行 `--sync-known --provision-key` 覆盖本机已知客户端，自动补齐或轮换不可用 Key 而不输出明文。

## 3. 权限（本机可信 AI 默认 admin，仅外部分享降权）

- `read`：读取 bootstrap、词表、搜索、详情、来源、历史、指令文档、健康检查。
- `write_candidate`：提交候选记忆；隐含 `read` + `propose_term`。
- `propose_term`：在当前可见业务域提议新词条（普通 Key 进入 PENDING）。
- `manage_memory`：修改（含 importance）、重新归类、合并、归档、恢复、删除、批量修改、冲突裁决，以及 `memory_maintenance` 的合并/进化/运行。
- `manage_vocabulary`：提议并直接生效词条、绑定/解绑工作区并自动建业务域、通过/驳回/改名/合并/弃用词条。
- `admin`：全部权限 + Key 管理、指令文档修改、备份/恢复、重建索引。

受信任本机 AI 默认使用 `admin`；不得自动签发、覆盖或降级为低权限 Key。只有分享给外部人员或设备时，才按最小够用原则签发 `read` 等低权限 Key。

## 4. 写入前

使用 `bootstrap.vocabulary` 中的 ACTIVE 标准名或别名；若紧凑清单被截断或需要定义，调用 `memory_list_vocabulary`。缺词调用 `memory_propose_term`；未知 tag 自动登记。只有用户明确确认才写 `FACT`/`PREFERENCE`，AI 推断写 `INFERENCE`。同身份且证据更强时自动 `AUTO_UPDATED` 并保留旧版本；更弱/不可比分歧才进入冲突队列。`importance` 可选：归档知识 0.3–0.4、当前状态/规则 0.6–0.8。

## 业务隔离与范围

- `domain_scope.state=bound`：只允许绑定业务域和 `general`；省略 `domain` 写入绑定域，跨业务内容显式写 `general`，其他业务域拒绝。`unbound`：只允许显式 `general`，业务读写前先 `memory_bind_workspace`；`explicit`：显式域兼容/覆盖；`unscoped`：旧客户端宽读，但写入必须提供绝对 `workspace` 或显式 `domain`。任何场景都不再隐式写入 `general`。
- 写入前不确定归属时调用 `memory_get_scope`（REST `GET /api/scope`）；写入返回的 `scope` 与 HTTP `X-P-Memory-Workspace-Binding` / `X-P-Memory-Write-Domain` 头给出实际落域。
- 新业务不需要改代码：`memory_bind_workspace` 由 `manage_vocabulary`/admin 绑定当前工作区到已有域，或用 `domain_name`/`domain_description` 自动创建并绑定新域，核心收尾词条会一并生成；之后再按正常流程提议缺失的 entity/key。工作区禁止绑定 `general`，改绑需要 `force=true`。

## 5. 任务收尾日志（强制）

任务完成、部署结束、批次完成、受阻/暂停或最终回复前，必须调用 `memory_add_candidate` 追加 `domain=当前业务域`、`entity=task`、`category=EVENTS`、`key=task_closeout_log`、`type=INFERENCE`、`tags` 至少含 `日志` 的收尾日志。它是系统运行规范，不是用户偏好；服务端会把多条记录追加到同一条日志记忆并保留版本，并把每条任务另存为独立 closeout 条目，不产生同 key 冲突。`value` 写一行结果，`detail` 写日期、状态、改动、验证、提交、部署、未完成项和下一步。返回的 `closeout` 固定带 `domain`、`memory_id`、`entry_id`、`logged_at`；翻历史用 `memory_closeout_timeline`（`scope=visible|all`）。禁止另建本地任务/部署/进度日志文件或重复 Markdown；服务自身进程日志除外。

## 6. 验收

`python scripts\\verify-client.py --client <client-id> --require-shared-key`（只读，不写记忆）。脚本强制使用本地 `shared-ai` admin Key、校验审计 `client_id` 与权限边界，并检查 healthz、bootstrap（含 compact_index、global_instructions、global_rules_sync）、first-read、search。`python scripts\\install-client-instructions.py --self-update --client-id <client-id>` 验证客户端自更新；`--sync-known` 验证服务侧已知客户端批量同步与低权限 `shared-ai` 升级。

## 7. 自我维护

服务默认每 6 小时后台执行一次：知识类目高置信重复合并 → 根据外部检索命中做有界 importance 演化 → 写入审计与最近报告。合并保留主记忆、归档重复项并把来源/版本/快照留在历史；重要性自动增量最多 +0.15，长期不用只缓慢回落自动增量且最多 -0.12，不改人工基础值。工作区调用 `memory_maintenance(action=status|consolidate|evolve|run)` 只扫描该作用域可见域；无作用域的管理入口（REST `/api/maintenance/*`、CLI `pmemory maintenance`）可管理全库。手动写入默认 `dry_run=true`。
"""

VOCABULARY_GUIDE_INSTRUCTIONS = """# P-Memory 词表与业务名词规范（记忆库托管）

P-Memory 采用“系统核心固定 + 业务词表由数据库维护”的两层模型。客户端不得自行发明 `entity` / `key` / `tag`，而是从 `bootstrap.vocabulary` 的紧凑清单选择 ACTIVE 标准词或别名；清单按字节预算且省略定义/示例，必要时用 `memory_list_vocabulary` 按 domain/dimension/category 查询详情。业务新增名词走提议/审核流程，无需改代码。

## 分层与命名

- 系统固定：`category`（17 类）、`type`（`FACT/PREFERENCE/GOAL/INFERENCE/UNKNOWN`）、`status`、权限 scope。`category` 不是 vocabulary dimension；它由候选请求和 key 词条共同声明，REST 写入用 `CandidateRequest` OpenAPI schema 的固定枚举，词表接口也会返回 `categories`。
- 业务词表：`domain` 业务域、`entity`、`key`（必须绑定 category）、`tag`。每个 ACTIVE 域以及新激活业务域都会自动预置收尾日志核心词：`entity=task`、`key=task_closeout_log`（`EVENTS`）、`tag=日志`；AI 无需为常规任务日志重复提议。
- `domain`：2～40 位小写字母开头，只含 `a-z0-9_-`；`general` 固定为跨业务共享域，工作区不能绑定它。`bootstrap.default_domain` 仅在 bound/explicit 时有值，unbound/unscoped 为 `null`。
- 业务隔离：每个业务一个 domain。桥接自动上报工作区，服务按 `workspace_bindings` 最长前缀匹配；bound 后只能读写该域与 `general`。新业务用 `memory_bind_workspace` 绑定已有域或创建新域并自动补齐收尾词条，无需改代码或 MCP 配置。
- `entity` / `key`：2～64 位小写 snake_case/kebab-case；`key` 的 category 必须与候选记忆的 `category` 一致，否则 `VOCABULARY_CATEGORY_MISMATCH`。
- `tag`：允许中文，统一归一化；未知 tag 自动登记为 ACTIVE。
- `value_format`：`text`（默认）、`number`、`integer`、`boolean`（true/false/1/0/yes/no/是/否）、`date`、`datetime`（带时区）、`enum`（命中 `enum_values`）、`json`。
- 同一业务域同维度下，标准名与别名不能冲突，否则 `VOCABULARY_ALIAS_CONFLICT`。

## 词条状态

- `PENDING`：待审核，不能用于写入。
- `ACTIVE`：生效，可用于写入。
- `REJECTED`：已驳回，可修订后重新提议。
- `DEPRECATED`：已弃用，不能新写入；若 `merged_into` 指向目标词条，旧名/别名自动解析到目标。

## 新增业务词条

1. 先读 `bootstrap.vocabulary.terms` 复用已有标准名/别名；若紧凑清单被截断，按业务域和 `dimension`/`category` 调用 `memory_list_vocabulary`，不要一次展开全部词表。
2. 候选写入返回 `VOCABULARY_TERM_REQUIRED` 时，按 `error.details.suggested_arguments` 调用 `memory_propose_term`（可一次批量提交本批缺失词条），也可用 REST `POST /api/vocabulary/proposals`。
3. 参数：`domain`、`dimension`（entity/key/tag）、`category`（key 必填）、`canonical_name`、`definition`、`aliases`、`value_format`、`enum_values`、`examples`、`reason`。
4. `admin` / `manage_vocabulary` 提议词条直接 ACTIVE，普通 Key 提议进入 PENDING。新业务域先由有 `manage_vocabulary` 权限的客户端调用 `memory_bind_workspace`：已有域直接绑定；缺失域带 `domain_name`/`domain_description` 时自动创建并绑定，同时生成核心收尾词条。unbound 工作区不能绕过绑定直接靠 `memory_propose_term` 写业务域。
5. 词条已存在会返回 `already_exists: true` 和标准名/状态，直接复用，不要重复创建。

## 词表演进

- 改名：`PATCH /api/vocabulary/terms/{term_id}` 或 `memory_review_term(action=update, new_name=...)`；旧名自动保留为别名，现有记忆自动重新归类并保留 `RECLASSIFY` 版本。
- 合并：`POST /api/vocabulary/terms/{term_id}/merge`；源词条变为 DEPRECATED 并指向目标，源名/别名并入目标，旧记忆自动改用目标标准名。
- 弃用：`POST /api/vocabulary/terms/{term_id}/deprecate`；只标记状态，不物理删除，已有记忆保留可检索。
- 审批：`approve` / `reject`（REST 或 `memory_review_term`）；所有操作写审计并递增 `vocabulary_version`。
- 词表查看、审核、改名、合并、弃用、提议、工作区绑定与记忆重新归类均通过 MCP/REST 完成，服务不提供管理后台。

## 旧数据兼容

启动时自动为旧库补 `domain` 列、创建词表表并回填现有记忆的 `entity/key/tags` 为 `general` 域的 ACTIVE 词条（`review_reason = Seeded from existing memories`），不改变原记忆文本、来源、版本。
"""

MEMORY_MIGRATION_INSTRUCTIONS = """# P-Memory 记忆迁移规范（记忆库托管）

适用于把 Codex、DSH、WorkBuddy、TRAE、VS Code 等 AI 的旧长期记忆分批迁入 P-Memory。核心原则：**先看词表、原文留证据、分批写候选、逐批验收、可随时回滚**。

## 迁移前

1. 确认服务运行：`GET http://127.0.0.1:8787/healthz` 返回 `status: ok`。
2. 检查 `bootstrap.domain_scope`：`unbound` 先用 `memory_bind_workspace` 绑定当前工作区；`unscoped` 先提供绝对 `workspace` 或显式 `domain`，不得因省略域落入 `general`。
3. 备份：`D:\\P-Memory\\scripts\\backup.ps1`、CLI `pmemory backup create` 或 REST `POST /api/backup`。
4. 执行迁移的受信任本机 AI 使用共享 `shared-ai` admin Key；只有外部分享才签发低权限 Key，不得把本机 AI 降成低权限。
5. 对 AI 说：调用 `memory_bootstrap`，再调用 `memory_get_instruction(doc_key="memory-migration")`，按本规范执行迁移。

## 顺序与批次

1. 用户画像、偏好、工作边界（最高价值、最稳定）
2. 设备、技能、常用配置
3. 活跃项目状态（`PROJECTS` / `PROJECT_STATUS` / `PENDING_TASKS`）
4. 架构、配置、历史决策（`ARCHITECTURE` / `CONFIGURATION` / `DECISIONS`）
5. 历史事件、已完成任务、会话摘要（最后迁移）

每批 10～20 条；先输出候选清单表给用户确认（列：目标 domain | category | type | entity | key | value | 依据来源 | 置信度 | 是否敏感），用户确认后再写入。

## 每条记忆怎么整理

- `FACT`：用户明确确认的事实，`confidence >= 0.95`，否则服务端自动降级 `INFERENCE`。
- `PREFERENCE`：用户明确表达的偏好/工作边界。
- `GOAL`：目标、待办、计划。
- `INFERENCE`：AI 推断/总结，不得标为 FACT/PREFERENCE。
- `UNKNOWN`：不确定的信息。
- bound 工作区省略 `domain` 时写入绑定业务域；unbound 必须先绑定，unscoped 必须显式给 `domain`。业务专属内容用业务域（如 `relay`、`infra`、`controlhub`、`pmemory`），只有跨业务偏好、纪律和通用规则才写 `general`。`entity` 用标准对象名（用户相关用 `user`）。`key` 稳定小写并绑定正确 category。`value` 简洁自包含。`detail` 结构化补充。`source_ids` 对应原文来源（迁移时先 `POST /api/sources` 存脱敏原文再引用）。`tags` 优先复用已有 tag。`confidence` / `reason` 必填。

## 词表、重复与冲突

- 先读 `bootstrap.vocabulary.terms`，优先用已有标准名/别名；被预算截断时用 `memory_list_vocabulary`。缺词按 `VOCABULARY_TERM_REQUIRED` 的 `suggested_arguments` 批量调用 `memory_propose_term`。普通 Key 提议为 PENDING，等管理员通过后重试；不要为了绕开词表把多个含义塞进同一 key。
- 写入前先 `memory_search` 查重。
- 纠偏已混入 `general` 的项目专属记忆时，先只读列出目标域、理由与 memory_id；用户确认后走版本化 `memory_reclassify` 迁入目标业务域，保留旧分类和版本历史，不直接改库。
- 相同 `domain + entity + category + key` 且值相同：自动 `DUPLICATE_MERGED`，不新建。
- 值不同：同身份且 type 等级更高，或同等级且 confidence 不低于旧值的候选自动 `AUTO_UPDATED`/`SUPERSEDE`，旧值保留在版本历史；只有更弱或不可比的分歧才返回 `CONFLICT_CREATED`。冲突通过 `POST /api/conflicts/{id}/resolve` 处理，不要反复硬写。
- 候选返回 PENDING 时不要重复提交同一批。

## 安全与每批验收

- 只迁可长期复用的信息；不迁旧的一次性临时聊天、运行噪音或无依据猜测。当前任务的部署、进度与收尾日志不属于旧临时日志：必须按全局规范通过 `task_closeout_log` 写入 P-Memory，不能写成本地日志文件。
- 禁止写入 API Key、密码、Token、Cookie、私钥、证件号、银行卡等敏感凭据；原文含敏感内容先脱敏或跳过。
- 每批记录提交数、`CREATED` / `DUPLICATE_MERGED` / `AUTO_UPDATED` / `CONFLICT_CREATED` 数量与 `memory_id` 列表；用中文关键词 `memory_search` 抽检至少 3 条；检查没有敏感凭据、没有重复、没有把推断标成 FACT；不准向生产库写入测试数据。
- 备份并记录 `/api/health` 的 `memory_count/active_memory_count/vocab_term_count/vocabulary_version`。
- 无权限时停止并说明；不要调用 `/api/keys`、`/api/backup`、`/api/admin/reindex` 等管理员接口，除非明确确认 `permissions.can.admin=true` 且任务需要。
"""

CORRECTION_GUIDE_INSTRUCTIONS = """# P-Memory 写错记忆后的纠错规范（记忆库托管）

所有修改保留版本快照与审计记录；写错不需要删库，按错误类型选择正确操作。操作前先 `memory_get_detail(memory_id)` 与 `memory_history(memory_id)` 确认目标，禁止批量猜改。

| 写错了什么 | 正确操作 | 权限 | 历史行为 |
| --- | --- | --- | --- |
| `value` / `detail` / `tags` / `confidence` / `importance` / `status` | `memory_update` 或 `PUT /api/memories/{id}`（`reason` 必填） | `manage_memory` | 新版本 `UPDATE`，旧值保留 |
| `entity` / `category` / `key` / `domain` / `type` | `memory_reclassify` 或 `POST /api/memories/{id}/reclassify`（`reason` 必填） | `manage_memory` | 新版本 `RECLASSIFY`，旧分类保留 |
| 同一内容重复两条 | `memory_merge` 或 `POST /api/memories/merge` | `manage_memory` | 主记忆 `MERGE`，重复记忆归档并保存快照 |
| 想检查/自动清理近似重复与关注度 | `memory_maintenance` 或 `/api/maintenance/*` | `manage_memory` | 手动默认 dry-run；周期维护应用合并与有界演化并写审计 |
| 想回到旧版本 | `memory_restore(memory_id, version)` 或 `POST /api/memories/{id}/restore` | `manage_memory` | 新版本 `RESTORE` |
| 内容过期或不再使用 | `memory_archive`（`ARCHIVED`/`EXPIRED`） | `manage_memory` | 新版本，历史保留 |
| 单条写错要删除 | `DELETE /api/memories/{id}?hard=false` | `manage_memory` | 逻辑删除 `DELETED`，版本/来源保留 |
| 彻底清除敏感误写 | `DELETE /api/memories/{id}?hard=true&purge_sources=true` | `manage_memory` | 永久删除，不可恢复 |
| 候选值冲突 | `POST /api/conflicts/{id}/resolve` | `manage_memory` | accept 生成 `CONFLICT_ACCEPT`，reject 仅关闭冲突 |

## 重新归类与词表

- `memory_reclassify` 同样校验词表：目标 `entity/key` 必须是 ACTIVE 标准词，`key` 的分类绑定必须与目标 `category` 一致；目标词条不存在时 manager 自动登记，普通调用者收到 `VOCABULARY_TERM_REQUIRED`，需先提议词条并等待审核。
- `domain` 变更也受作用域约束：bound/unbound 请求只能迁入当前可见域（绑定业务域与 `general`）；跨业务纠偏需在目标工作区或明确授权的无作用域管理入口执行。迁移前先 dry-run，再次用 `memory_reclassify` 并保留版本历史。
- 重新归类会在同一事务重算关联来源的 `domain`：只被单一域引用时归属该域，仍被多个域引用或无引用时保持 `NULL`，避免迁入业务域后看不到证据，或把项目专属来源继续暴露给旧域。
- 词条改名/合并会自动把现有记忆重新归类并保留 `RECLASSIFY` 版本；详见 `memory_get_instruction("vocabulary-guide")`。
- MCP 没有 delete 工具；删除用 REST `DELETE /api/memories/{id}`。更新、重新归类、合并、归档与恢复使用对应的 MCP 工具或 REST 接口；服务不提供管理后台。

## 安全边界

- 操作后报告 `memory_id`、改动内容和新版本号。
- `hard=true` 不可恢复，非必要不用；先确认是否需要保留证据来源。
- 不要用批量修改去修正不确定的数据；`/api/memories/batch` 最多 200 条并返回逐条结果。
- 禁止把 API Key、密码、Token、Cookie、私钥写入记忆或来源；发现误写立即 `hard=true` 清除并轮换对应凭据。
"""

DEFAULT_INSTRUCTION_DOCS = [
    {
        "doc_key": GLOBAL_MEMORY_DOC_KEY,
        "title": "P-Memory 全局长期记忆（默认下发）",
        "format": "markdown",
        "content": GLOBAL_MEMORY_INSTRUCTIONS,
    },
    {
        "doc_key": CLIENT_ONBOARDING_DOC_KEY,
        "title": "P-Memory 客户端自助接入",
        "format": "markdown",
        "content": CLIENT_ONBOARDING_INSTRUCTIONS,
    },
    {
        "doc_key": "vocabulary-guide",
        "title": "P-Memory 词表与业务名词规范",
        "format": "markdown",
        "content": VOCABULARY_GUIDE_INSTRUCTIONS,
    },
    {
        "doc_key": "memory-migration",
        "title": "P-Memory 记忆迁移规范",
        "format": "markdown",
        "content": MEMORY_MIGRATION_INSTRUCTIONS,
    },
    {
        "doc_key": "correction-guide",
        "title": "P-Memory 纠错规范",
        "format": "markdown",
        "content": CORRECTION_GUIDE_INSTRUCTIONS,
    },
]


def render_instruction_text(text: str, client_id: str = "any") -> str:
    return text.replace("{{client_id}}", str(client_id or "any"))
