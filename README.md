# P-Memory：跨 AI 个人长期记忆系统

本机独立运行、可审计、跨 AI 客户端共享的个人长期记忆服务。SQLite + FTS5 中文/英文检索，FastAPI REST 与 MCP（HTTP + stdio），不依赖 Docker、WSL 或本地大模型。

- 当前版本：`0.5.1`（协议 `1.4`，schema `5`）
- 服务地址：`http://127.0.0.1:8787/`（默认仅本机监听）
- 健康检查：`GET /healthz`（无需 Key，不返回记忆数据）
- 生产目录：`D:\P-Memory`；本仓库为开发与测试目录 `D:\perca\pmemory`
- 生产数据库：`D:\P-Memory\data\pmemory.sqlite3`；密钥仅保存在本机 `.secrets/client-keys.txt`（已忽略，禁止输出/提交）

## 核心原则：认准记忆库

**记忆库是唯一事实源，不再维护重复文档。**

- 运行规范（全局记忆规则、客户端接入、词表、迁移、纠错）存放在 SQLite 的 `instruction_docs` 表，版本可追溯，由 `memory_bootstrap` 自动下发。
- `memory_bootstrap` / `GET /api/bootstrap` 返回有字节硬预算的 `domain_scope`、`compact_index`、紧凑 `vocabulary` 清单、`context_budget`、`global_instructions`、`permissions`、`instruction_docs`、`onboarding`、`tools`、`read_rules`；完整词表定义/示例与更深记忆按需读取，默认工作上下文不随记忆数线性膨胀。
- 服务默认每 6 小时后台执行自我维护：知识类目高置信重复合并、外部命中驱动的有界 `importance` 进化、审计与最近报告；支持 `memory_maintenance`、REST `/api/maintenance/*` 与 CLI `pmemory maintenance`。
- 客户端全局规则文件的托管块由 `scripts/install-client-instructions.py` 从记忆库拉取并写入实际全局内容（`global-memory` 正文），开局加载就能看到全局规则，不会盲目开局；说一次“接入 P-Memory”后即成为永久默认，每个新会话自动 `memory_bootstrap`、自更新、检索和收尾，无需再次提醒。
- 任务完成、部署、批次/里程碑或最终回复前，AI 必须用 `task_closeout_log` 追加收尾日志；这是系统运行规范，不是用户偏好。多个条目写入同一条域内日志并保留版本，不产生同 key 冲突，也不再写本地任务/部署/进度日志文件或重复 Markdown。每条日志另存为独立 closeout 条目，可用 `GET /api/closeouts` 或 `memory_closeout_timeline` 分页翻历史；跨域只读时间线使用 `scope=all` 且要求 admin，普通记忆的域隔离不变。
- 仓库只保留开发、部署、备份与审计文档；客户端规范不再写成长 Markdown 重复维护。

## 快速开始

```powershell
cd D:\P-Memory
python -m pip install -r requirements.txt
.\scripts\start-server.ps1
Invoke-RestMethod http://127.0.0.1:8787/healthz
.\scripts\stop-server.ps1
```

启动脚本后台运行 `python -m pmemory.server`，成功后还会自动执行 `--sync-known --provision-key` 刷新本机已知客户端；缺少或失效的共享 AI Key 会在本机内部自动签发/替换且绝不打印。服务进程/错误/自动同步日志在 `logs/`，PID 在 `run/server.pid`；这些是运行基础设施，不是 AI 的任务日志。服务不提供管理后台，`/` 与 `/static/*` 返回 404；请通过 MCP、REST `/api/...` 或 CLI 使用。

## 密钥与权限

```powershell
# 通常由安装器自动创建；手动签发共享 AI Key 时使用：
python -m pmemory.cli key issue --label shared-ai --client-id shared-ai --scopes admin
python -m pmemory.cli key list
python -m pmemory.cli key revoke --key-id key_xxxxxxxxxxxxxxxx
python -m pmemory.cli key rotate --key-id key_xxxxxxxxxxxxxxxx
```

权限：`read`；`write_candidate`（隐含 `read + propose_term`）；`propose_term`；`manage_memory`；`manage_vocabulary`（自动生效词条、绑定工作区/创建业务域、审核）；`admin`（全部 + Key、指令文档、备份、索引）。受信任本机 AI 客户端共用唯一的 `shared-ai` **admin Key**，各自通过 `client_id` 保留审计身份；只有分享给外部人员或设备时才单独签发 `read` 等低权限 Key。

## MCP 接入

stdio 桥接（推荐）：

```json
{
  "mcpServers": {
    "pmemory": {
      "command": "C:\\Users\\Htryone\\AppData\\Local\\Programs\\Python\\Python314\\python.exe",
      "args": ["-m", "pmemory.mcp_stdio"],
      "env": {
        "PMEMORY_URL": "http://127.0.0.1:8787",
        "PMEMORY_API_KEY": "<client-keys.txt 中 shared-ai 的 Key>",
        "PMEMORY_CLIENT_ID": "<审计身份，如 codex-desktop 或 generic-ai>",
        "PYTHONPATH": "D:\\P-Memory"
      }
    }
  }
}
```

HTTP：`POST http://127.0.0.1:8787/mcp`；REST：`/api/...`，请求头 `X-API-Key` 或 `Authorization: Bearer`。共 23 个 MCP 工具，详见 `docs/API-MCP.md`。

**工作区自动隔离**：不要在所有会话共用一份配置里固定 `cwd=D:\\P-Memory` 或 `PMEMORY_DOMAIN`。桥接在未固定显式域时自动读取真实进程 cwd（或 `--workspace` / `PMEMORY_WORKSPACE`），发送 URL 编码的 `X-P-Memory-Workspace`；若客户端复用同一连接或桥接启动 cwd 不随会话变化，每次调用的 `workspace=<绝对 cwd>` 会覆盖它。`PMEMORY_DOMAIN` / `--domain` / `X-P-Memory-Domain` 只保留作显式兼容覆盖。

- `bootstrap.domain_scope.state=bound`：读取只返回绑定业务域和 `general`，省略 `domain` 时写入绑定域；跨业务规则显式写 `general`，其他业务域拒绝。
- 写前不确定归属时调用 `GET /api/scope` 或 MCP `memory_get_scope`；写入响应也固定返回实际 `scope`、`closeout.domain`、`closeout.memory_id`、`closeout.logged_at`，HTTP 响应头带 `X-P-Memory-Workspace-Binding` 与 `X-P-Memory-Write-Domain`。
- `unbound`：只能显式读写 `general`；业务读写前调用 `memory_bind_workspace`。`unscoped`：旧客户端可宽读，但任何写入必须给绝对 `workspace` 或显式 `domain`；隐式写 `general` 在所有状态下都被拒绝。
- 路径按完整目录边界做最长前缀匹配（如 `D:\\perca\\S` 不会误匹配 `D:\\perca\\S2`，更具体的子目录优先），一个业务域可绑定多个工作区，工作区禁止绑定 `general`。
- 新业务 0 人工：`memory_bind_workspace(domain=新域, domain_name=..., domain_description=...)` 自动建域、绑定并补齐收尾日志核心词条，无需改代码或 MCP 配置；之后正常提议缺失的 entity/key。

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

REST：`GET /api/instructions`、`GET /api/instructions/{doc_key}`、`PUT /api/instructions/{doc_key}`（admin）、`GET /api/instructions/{doc_key}/history`。MCP：`memory_get_instruction(doc_key)`。正文支持 `{{client_id}}` 占位符。

## 验证

```powershell
python scripts\run-tests.py
python scripts\verify-e2e.py
python scripts\verify-client.py --client generic-ai
```

- `run-tests.py`：隔离临时数据库运行自动化测试（含上下文字节预算、自动升版、重复合并、命中强化与衰减、真实周期线程、收尾日志原生追加、全局规则自更新/Key 无泄露轮换、启动脚本真实自动签发同步、DB 指令文档、词表全生命周期、工作区最长前缀绑定、跨域隔离与重新归类后的来源归属重算）。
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
