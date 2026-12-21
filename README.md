# P-Memory：跨 AI 个人长期记忆系统（纯 Go）

本机独立运行、可审计、跨 AI 客户端共享的个人长期记忆服务。单一 Go 二进制提供 HTTP REST、HTTP MCP、MCP stdio 桥接、加密备份与客户端安装器；SQLite + FTS5 中文/英文检索，不依赖 Python、Docker、WSL 或本地大模型。

- 当前版本：`0.6.0-go`（协议 `1.5`，schema `6`，31 个 MCP 工具）
- 服务地址：`http://127.0.0.1:8787/`（默认仅本机监听）
- 健康检查：`GET /healthz`（无需 Key，不返回记忆数据）
- 唯一仓库：`D:\P-Memory`
- 本机运行根：`D:\P-Memory\dist`；运行目录 `dist/` 已整体忽略
- 打包目录：`D:\P-Memory\bin`，输出文件名带版本号
- 本机数据库：`D:\P-Memory\dist\data\pmemory.sqlite3`；密钥仅保存在 `dist\.secrets/`，禁止输出/提交

## 核心原则：认准记忆库

**记忆库是唯一事实源，不再维护重复文档。**

- 运行规范（全局记忆规则、客户端接入、词表、迁移、纠错）存放在 SQLite 的 `instruction_docs` 表，版本可追溯，由 `memory_bootstrap` 自动下发。
- `memory_bootstrap` / `GET /api/bootstrap` 返回有字节硬预算的 `domain_scope`、`compact_index`、紧凑 `vocabulary` 清单、`context_budget`、`global_instructions`、`permissions`、`instruction_docs`、`onboarding`、`tools`、`read_rules`。
- 服务默认每 6 小时后台执行自我维护：只对完整身份与原文完全一致的记忆自动合并，近重复进入建议队列；重要性演化写入 `evolution_ledger`，支持 `memory_maintenance`、REST `/api/maintenance/*`。
- 客户端全局规则托管块由 `pmemory-go.exe install-client` 从记忆库拉取并写入；说一次“接入 P-Memory”后即成为永久默认。
- 任务完成、部署、批次/里程碑或最终回复前，AI 必须用 `task_closeout_log` 追加收尾日志；普通 `memory_search` 默认排除聚合日志，`include_closeouts=true` 可包含；历史检索用 `GET /api/closeouts` 或 `memory_closeout_timeline`。
- 仓库只保留开发、部署、备份与审计文档；客户端规范存放在 DB 指令文档。

## 快速开始

开发构建与测试（在同一仓库）：

```powershell
cd D:\P-Memory\go
go build ./...
go test ./... -count=1
```

打包（输出到 `bin\`，自动带版本号）：

```powershell
cd D:\P-Memory
.\scripts\package.ps1 -Targets @('windows-amd64','linux-amd64','linux-arm64')
```

本机启停（使用 `D:\P-Memory\dist\pmemory-go.exe`）：

```powershell
cd D:\P-Memory
.\scripts\start-server.ps1
Invoke-RestMethod http://127.0.0.1:8787/healthz
.\scripts\stop-server.ps1
```

`start-server.ps1` 以 `--writable-db` 后台启动原生 Go 服务并写入 `run/server.pid`，就绪后自动执行 `install-client --sync-known --provision-key` 刷新本机已知客户端托管块。服务进程/错误/自动同步日志在 `logs/`。服务不提供管理后台，`/` 与 `/static/*` 返回 404；请通过 MCP、REST `/api/...` 或 CLI 使用。

服务参数：`--addr`、`--db`、`--writable-db`、`--issued-keys`、`--credentials-key`、`--data-dir`、`--backup-dir`、`--backup-key`、`--backup-retention`；可用环境变量 `PMEMORY_PORT`、`PMEMORY_HOST`、`PMEMORY_DB`、`PMEMORY_DATA_DIR`、`PMEMORY_BACKUP_DIR`、`PMEMORY_BACKUP_KEY` 覆盖脚本默认值。

## 密钥与权限

受信任本机 AI 客户端共用唯一的 `shared-ai` **admin Key**，保存在 `D:\P-Memory\dist\.secrets\client-keys.txt`；启动脚本会校验并在必要时自动签发/替换。Key 管理通过 admin REST：

```powershell
$headers = @{ 'X-API-Key' = '<shared-ai 的 Key>' }
Invoke-RestMethod http://127.0.0.1:8787/api/keys -Headers $headers
# 签发低权限 Key（仅外部分享时使用）
$body = @{ label = 'readonly'; client_id = 'android-readonly'; scopes = @('read') } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8787/api/keys -Method Post -Headers $headers -ContentType 'application/json' -Body $body
Invoke-RestMethod http://127.0.0.1:8787/api/keys/<key_id> -Method Delete -Headers $headers
```

权限：`read`；`write_candidate`（隐含 `read + propose_term`）；`propose_term`；`manage_memory`；`manage_vocabulary`；`read_secrets`；`manage_secrets`；`admin`（全部 + Key、指令文档、备份、索引）。Key 可选绑定 `allowed_domains` 与 `allowed_workspaces`。

## MCP 接入

stdio 桥接（推荐，纯 Go 可执行文件）：

```json
{
  "mcpServers": {
    "pmemory": {
      "command": "D:\\P-Memory\\bin\\pmemory-go.exe",
      "args": ["mcp-stdio"],
      "env": {
        "PMEMORY_URL": "http://127.0.0.1:8787",
        "PMEMORY_API_KEY": "<client-keys.txt 中 shared-ai 的 Key>",
        "PMEMORY_CLIENT_ID": "<审计身份，如 codex-desktop 或 generic-ai>"
      }
    }
  }
}
```

HTTP：`POST http://127.0.0.1:8787/mcp`；REST：`/api/...`，请求头 `X-API-Key` 或 `Authorization: Bearer`。共 31 个 MCP 工具，详见 `docs/API-MCP.md`。`memory_search` 支持 `as_of`、`include_expired`、`include_closeouts`、`cursor`，返回 `matched_fields`、`snippet`、`coverage`、`ranking_version`。

**工作区自动隔离**：`mcp-stdio` 自动上报真实进程 cwd（或 `--workspace` / `PMEMORY_WORKSPACE`）；单次调用 `workspace=<绝对 cwd>` 可覆盖。路径按目录边界做最长前缀匹配，绑定业务域后只读写绑定域和 `general`；`unbound` 工作区可用 `memory_bind_workspace` 自动建域并绑定。

客户端零人工接入（用户只需第一次说“接入 P-Memory”）：

```powershell
& D:\P-Memory\dist\pmemory-go.exe install-client --self-update --client-id codex-desktop
& D:\P-Memory\dist\pmemory-go.exe install-client --sync-known --provision-key
```

安装器校验 `/healthz` 与 `/api/bootstrap`，把 `global-memory` 正文写入独占行的 `P-MEMORY:GLOBAL` 托管块，自动定位 `~/.codex/AGENTS.md`、`~/.dsh/AGENTS.md`、`~/.claude/CLAUDE.md`，只替换托管块并保留 `.pmemory.bak`，幂等可重复运行。

## Linux 服务器一键安装

```bash
curl -fsSL https://raw.githubusercontent.com/HTryone/P-Memory/main/scripts/install-server.sh \
  | sudo bash
```

默认安装到：

- `/usr/local/bin/pmemory-go`
- `/etc/pmemory/`
- `/var/lib/pmemory/`
- `/var/backups/pmemory/`
- `/var/log/pmemory/`

服务默认监听 `127.0.0.1:8787`，远程访问用 SSH 隧道或反向代理。可用的环境变量包括 `PMEMORY_VERSION`、`PMEMORY_BINARY_URL`、`PMEMORY_CHECKSUM_URL`、`PMEMORY_ADDR`、`PMEMORY_SERVICE_NAME`。

## 文档托管指令

| doc_key | 内容 |
| --- | --- |
| `global-memory` | 每个新会话默认加载的全局长期记忆规则（随 bootstrap 下发） |
| `client-onboarding` | 客户端自助接入、权限、写入前规则、强制收尾日志、验收 |
| `vocabulary-guide` | 词表分层、命名、value_format、提议/审核/改名/合并/弃用 |
| `memory-migration` | 分批迁移顺序、字段、词表、冲突与验收 |
| `correction-guide` | 更新、重新归类、合并、恢复、归档、删除与安全边界 |

REST：`GET /api/instructions`、`GET /api/instructions/{doc_key}`、`PUT /api/instructions/{doc_key}`（admin）、`GET /api/instructions/{doc_key}/history`。MCP：`memory_get_instruction(doc_key)`。正文支持 `{{client_id}}` 占位符，由服务端渲染。

## 验证

```powershell
cd D:\P-Memory\go
gofmt -l .\cmd .\internal
go vet ./...
go test ./... -count=1
go build ./...
```

或运行一体化脚本：`powershell -ExecutionPolicy Bypass -File D:\P-Memory\go\tools\run-full-go-tests.ps1`。

## 备份与恢复

```powershell
.\scripts\backup.ps1
.\scripts\verify-backup.ps1 -File .\dist\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
.\scripts\restore-backup.ps1 -File .\dist\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
```

等价 CLI：`dist\pmemory-go.exe backup create|verify|restore|list`。Fernet 加密 + SHA-256 + SQLite `integrity_check`；`dist\.secrets/credentials.key`、`dist\.secrets/backup.key` 与 `dist\.secrets/issued-keys.json` 不在备份内，必须单独离线保管。恢复后自动执行遗忘凭据 tombstone reconcile 与凭据扫描。详见 `docs/BACKUP-RESTORE.md`。

## 文档索引（仅开发/运维）

- `docs/API-MCP.md`：REST API、MCP 工具、错误码、DB 指令文档接口与首次接入流程
- `docs/ARCHITECTURE.md`：Go 模块、表结构、检索、版本、权限与指令文档设计
- `docs/DEPLOYMENT.md`：配置、启停、Key 生命周期、备份与版本升级
- `docs/BACKUP-RESTORE.md`：加密备份、恢复与灾难恢复
- `docs/PRECISION-AUDIT.md`：准确性与可靠性审计及 Go 完成状态
- `docs/MEM0-AUDIT.md`：Mem0 v2.2.1 历史选型审计（非运行说明）
- `docs/prompts/`：极简提示词入口（规范正文在 DB 指令文档）
