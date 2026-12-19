# P-Memory：跨 AI 个人长期记忆系统

本机独立运行、可审计、跨 AI 客户端共享的个人长期记忆服务。SQLite + FTS5 中文/英文检索，FastAPI REST 与 MCP（HTTP + stdio），不依赖 Docker、WSL 或本地大模型。

- 当前版本：`0.2.2`（协议 `1.1`，schema `2`）
- 服务地址：`http://127.0.0.1:8787/`（默认仅本机监听）
- 健康检查：`GET /healthz`（无需 Key，不返回记忆数据）
- 生产目录：`D:\P-Memory`；本仓库为开发与测试目录 `D:\perca\pmemory`
- 生产数据库：`D:\P-Memory\data\pmemory.sqlite3`；密钥仅保存在本机 `.secrets/client-keys.txt`（已忽略，禁止输出/提交）

## 核心原则：认准记忆库

**记忆库是唯一事实源，不再维护重复文档。**

- 运行规范（全局记忆规则、客户端接入、词表、迁移、纠错）存放在 SQLite 的 `instruction_docs` 表，版本可追溯，由 `memory_bootstrap` 自动下发。
- `memory_bootstrap` / `GET /api/bootstrap` 默认返回 `compact_index`（ACTIVE 记忆精简索引，默认 100 条）、`global_instructions`、`permissions`、`vocabulary`、`instruction_docs`、`onboarding`、`tools`、`read_rules`。
- 客户端全局规则文件的托管块由 `scripts/install-client-instructions.py` 从记忆库拉取并写入实际全局内容（`global-memory` 正文），开局加载就能看到全局规则，不会盲目开局；说一次“接入 P-Memory”后即成为永久默认，每个新会话自动 `memory_bootstrap`、自更新、检索和收尾，无需再次提醒。
- 任务完成、部署、批次/里程碑或最终回复前，AI 必须用 `task_closeout_log` 追加收尾日志；这是系统运行规范，不是用户偏好。多个条目写入同一条域内日志并保留版本，不产生同 key 冲突，也不再写本地任务/部署/进度日志文件或重复 Markdown。
- 仓库只保留开发、部署、备份与审计文档；客户端规范不再写成长 Markdown 重复维护。

## 快速开始

```powershell
cd D:\P-Memory
python -m pip install -r requirements.txt
.\scripts\start-server.ps1
Invoke-RestMethod http://127.0.0.1:8787/healthz
.\scripts\stop-server.ps1
```

启动脚本后台运行 `python -m pmemory.server`，成功后还会自动执行 `--sync-known --provision-key` 刷新本机已知客户端；缺少或失效的共享 AI Key 会在本机内部自动签发/替换且绝不打印。服务进程/错误/自动同步日志在 `logs/`，PID 在 `run/server.pid`；这些是运行基础设施，不是 AI 的任务日志。访问 `http://127.0.0.1:8787/` 输入管理员 Key 使用管理台。

## 密钥与权限

```powershell
# 通常由安装器自动创建；手动签发共享 AI Key 时使用：
python -m pmemory.cli key issue --label shared-ai --client-id shared-ai --scopes read write_candidate
python -m pmemory.cli key list
python -m pmemory.cli key revoke --key-id key_xxxxxxxxxxxxxxxx
python -m pmemory.cli key rotate --key-id key_xxxxxxxxxxxxxxxx
```

权限：`read`；`write_candidate`（隐含 `read + propose_term`）；`propose_term`；`manage_memory`；`manage_vocabulary`（自动生效词条/建业务域/审核）；`admin`（全部 + Key、指令文档、备份、索引）。同机 AI 客户端共用唯一的 `shared-ai` 最小权限 Key，各自通过 `client_id` 保留审计身份；`admin` 与权限不同的只读设备 Key 单独保留。普通 AI 不要使用 `admin` Key。

## MCP 接入

stdio 桥接（推荐）：

```json
{
  "mcpServers": {
    "pmemory": {
      "command": "C:\\Users\\Htryone\\AppData\\Local\\Programs\\Python\\Python314\\python.exe",
      "args": ["-m", "pmemory.mcp_stdio"],
      "cwd": "D:\\P-Memory",
      "env": {
        "PMEMORY_URL": "http://127.0.0.1:8787",
        "PMEMORY_API_KEY": "<client-keys.txt 中 shared-ai 的 Key>",
        "PMEMORY_CLIENT_ID": "<审计身份，如 codex-desktop 或 generic-ai>",
        "PMEMORY_DOMAIN": "<业务域，如 relay；不填则可读全库>",
        "PYTHONPATH": "D:\\P-Memory"
      }
    }
  }
}
```

HTTP：`POST http://127.0.0.1:8787/mcp`；REST：`/api/...`，请求头 `X-API-Key` 或 `Authorization: Bearer`。共 19 个 MCP 工具，详见 `docs/API-MCP.md`。

**业务隔离（可选但推荐）**：每个业务工作区在 MCP 配置里设 `PMEMORY_DOMAIN=<业务域>`（或 `--domain`；HTTP/REST 用请求头 `X-P-Memory-Domain`）。绑定后：

- 读取（bootstrap 的 `compact_index`、`memory_search`、`memory_get_recent`、词表、详情）只返回“该业务域 + `general`”，其他业务域不可见；
- 写入默认落入该业务域，跨业务偏好/通用规则显式传 `domain="general"`；写其他业务域会被拒绝；
- 未绑定作用域的客户端保持原行为（全库可见，默认写 `general`），用于跨业务查询和管理；
- 新业务：用 `memory_propose_term` 提议新 domain 和缺失词条（管理台也可建），批准后自动出现在所有客户端 `bootstrap.vocabulary.domains`，无需改代码；再给新工作区配上 `PMEMORY_DOMAIN=<新域>` 即可。

客户端零人工接入（用户只需第一次说“接入 P-Memory”）：

```powershell
python scripts\install-client-instructions.py --self-update --client-id codex-desktop
python scripts\install-client-instructions.py --sync-known --provision-key
```

脚本校验 `/healthz` 与带 Key 的 `/api/bootstrap`，把记忆库下发的 `global_instructions` 正文（含版本、SHA-256 与来源注释）写入独占行的 `P-MEMORY:GLOBAL` 托管块，自动定位 `~/.codex/AGENTS.md`、`~/.dsh/AGENTS.md`、`~/.claude/CLAUDE.md`；未知客户端用 `--target`。它只替换托管块、保留其他内容与 `.pmemory.bak`，幂等可重复运行。MCP `initialize.instructions` 也动态读取 DB 中的全局与接入规范。

## 数据库托管指令文档

默认种子（首次启动/升级自动写入，不覆盖已编辑内容）：

| doc_key | 内容 |
| --- | --- |
| `global-memory` | 每个新会话默认加载的全局长期记忆规则（随 bootstrap 下发） |
| `client-onboarding` | 客户端自助接入、权限、写入前规则、强制收尾日志、验收 |
| `vocabulary-guide` | 词表分层、命名、value_format、提议/审核/改名/合并/弃用 |
| `memory-migration` | 分批迁移顺序、字段、词表、冲突与验收 |
| `correction-guide` | 更新、重新归类、合并、恢复、归档、删除与安全边界 |

管理命令（本机直接读写 SQLite，先停写或低峰执行更稳妥）：

```powershell
python -m pmemory.cli instruction list
python -m pmemory.cli instruction show global-memory
python -m pmemory.cli instruction set project-guide --file D:\path\to\guide.md --title "项目规范" --reason "新增项目规范"
python -m pmemory.cli instruction history global-memory --include-content
```

REST：`GET /api/instructions`、`GET /api/instructions/{doc_key}`、`PUT /api/instructions/{doc_key}`（admin）、`GET /api/instructions/{doc_key}/history`。MCP：`memory_get_instruction(doc_key)`。管理台有“指令文档（记忆库自动下发）”面板；正文支持 `{{client_id}}` 占位符。

## 验证

```powershell
python scripts\run-tests.py
python scripts\verify-e2e.py
python scripts\verify-client.py --client generic-ai
```

- `run-tests.py`：隔离临时数据库运行 13 组自动化测试（含收尾日志原生追加、全局规则自更新/Key 无泄露轮换、启动脚本真实自动签发同步、DB 指令文档默认加载/版本历史、词表全生命周期、业务域作用域隔离与新业务域提议、权限矩阵、迁移兼容）。
- `verify-e2e.py`：随机端口真实服务进程，覆盖健康检查、bootstrap 默认加载、指令文档更新与重启持久化、词表、检索、版本、冲突、加密备份恢复、MCP stdio 双客户端、权限与 Key 撤销。
- `verify-client.py`：只读接入验收，不写任何记忆。

部署流程：先在 `D:\perca\pmemory` 测试全部通过 → 备份 `D:\P-Memory` → 同步代码/静态/脚本/文档 → 重启服务 → 只读验收；不向生产库写测试记忆。

## 备份与恢复

```powershell
.\scripts\backup.ps1
.\scripts\verify-backup.ps1 -File .\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
.\scripts\restore-backup.ps1 -File .\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
```

Fernet 加密 + SHA-256 + SQLite `integrity_check`。`.secrets/backup.key` 与 `.secrets/issued-keys.json` 不包含在数据库备份中，需单独离线备份。详见 `docs/BACKUP-RESTORE.md`。

## 文档索引（仅开发/运维）

- `docs/API-MCP.md`：REST API、MCP 工具、错误码、DB 指令文档接口与首次接入流程
- `docs/ARCHITECTURE.md`：模块、表结构、检索、版本、权限与指令文档设计
- `docs/DEPLOYMENT.md`：配置、启停、TLS/远程、Key 生命周期与版本升级
- `docs/BACKUP-RESTORE.md`：加密备份、恢复与灾难恢复
- `docs/MEM0-AUDIT.md`：Mem0 v2.2.1 审计与选型结论
- `docs/prompts/`：极简提示词入口（规范正文在 DB 指令文档）
- `reports/TEST_REPORT.md`、`reports/LIMITATIONS.md`：实测报告与限制
