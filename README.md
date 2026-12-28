# P-Memory：跨 AI 个人长期记忆系统（纯 Go）

跨 AI 个人长期记忆服务。发行版就是一个二进制，没有额外脚本；下载后零参数即可启动并自动初始化。

- 当前版本：`1.0.0-go`（协议 `1.5`，schema `6`，31 个 MCP 工具）
- 服务地址：`http://127.0.0.1:8787/`（默认仅本机监听）
- 健康检查：`GET /healthz`（无需 Key，不返回记忆数据）
- Release：Windows / Linux amd64 / Linux arm64，均带 `checksums.txt`
- 默认运行目录：二进制所在目录下的 `data/`、`backups/`、`.secrets/`、`run/`

## 核心原则：认准记忆库

**记忆库是唯一事实源，不再维护重复文档。**

- 运行规范（全局记忆规则、客户端接入、词表、迁移、纠错）存放在 SQLite 的 `instruction_docs` 表，版本可追溯，由 `memory_bootstrap` 自动下发。
- `memory_bootstrap` / `GET /api/bootstrap` 返回有字节硬预算的 `domain_scope`、`compact_index`、紧凑 `vocabulary` 清单、`context_budget`、`global_instructions`、`permissions`、`instruction_docs`、`onboarding`、`tools`、`read_rules`。
- 服务默认每 6 小时后台执行自我维护：只对完整身份与原文完全一致的记忆自动合并，近重复进入建议队列；重要性演化写入 `evolution_ledger`，支持 `memory_maintenance`、REST `/api/maintenance/*`。
- 客户端全局规则托管块由 `pmemory-go.exe install-client` 从记忆库拉取并写入；说一次“接入 P-Memory”后即成为永久默认。
- 任务完成、部署、批次/里程碑或最终回复前，AI 必须用 `task_closeout_log` 追加收尾日志；普通 `memory_search` 默认排除聚合日志，`include_closeouts=true` 可包含；历史检索用 `GET /api/closeouts` 或 `memory_closeout_timeline`。
- 仓库只保留开发、部署、备份与审计文档；客户端规范存放在 DB 指令文档。

## 快速开始

### Windows

```powershell
.\pmemory-go-<version>-windows-amd64.exe
```

### Linux

```bash
./pmemory-go-<version>-linux-amd64
```

服务器一键安装（systemd 服务，装到 `/opt/pmemory`）：

```bash
curl -fsSL https://raw.githubusercontent.com/HTryone/P-Memory/main/deploy/install-server.sh | bash
```

脚本会自动识别 CPU 架构、下载对应二进制、校验 SHA-256、写入 systemd unit 并启动服务。常用变量：`PMEMORY_VERSION`、`PMEMORY_PREFIX`、`PMEMORY_PORT`、`PMEMORY_SERVICE`。

零参数会：

- 创建 `data\pmemory.sqlite3` 并初始化 schema `6`
- 创建 `backups\` 和 `.secrets\`
- 生成 admin 密钥 `issued-keys.json`
- 生成本机 Key 文件 `client-keys.txt`
- 写入 `run\server.pid`
- 监听 `127.0.0.1:8787`

运行目录结构（二进制同级自动生成，Linux 用 `/`）：

```
pmemory-go.exe              # 发行版就这一个二进制
├── data/
│   └── pmemory.sqlite3     # 记忆库（唯一事实源）
├── .secrets/               # 权限 700，切勿提交或外传
│   ├── client-keys.txt     # 本机各客户端 Key
│   ├── issued-keys.json    # 已签发 Key 登记
│   ├── credentials.key     # 凭据加密密钥
│   └── backup.key          # 备份加密密钥
├── backups/                # 加密备份（.sqlite3.enc）
├── logs/                   # 运行日志
└── run/
    └── server.pid          # 进程号，供 service stop 使用
```

备份里不含 `.secrets\`，密钥必须单独离线保管。

## 密钥与权限

首次启动自动生成唯一的 `shared-ai` admin Key，保存到运行根（即 `pmemory-go.exe` 所在目录）的 `.secrets\client-keys.txt`，本机为 `dist\.secrets\client-keys.txt`；客户端应以 `bootstrap.global_rules_sync.key_file` 为准，不要硬编码绝对路径。不要复制、粘贴、截图或提交 Key。

常用密钥命令（不回显明文）：

```powershell
# 检查 shared-ai 是否存在，只看状态
Select-String -Path .\dist\.secrets\client-keys.txt -Pattern '^shared-ai=pm_' -Quiet

# 启动服务；缺失或旧低权限 shared-ai 会自动签发/替换
.\dist\pmemory-go.exe

# 手动刷新本机已知客户端托管块，必要时补齐 shared-ai
.\dist\pmemory-go.exe install-client --sync-known --provision-key --url http://127.0.0.1:8787 --key-file .\dist\.secrets\client-keys.txt

# 只给指定客户端刷新托管块
.\dist\pmemory-go.exe install-client --self-update --client-id codex-desktop --url http://127.0.0.1:8787 --key-file .\dist\.secrets\client-keys.txt

# 列出 Key 元数据（不含明文）
$headers = @{ 'X-API-Key' = (Get-Content .\dist\.secrets\client-keys.txt | Where-Object { $_ -like 'shared-ai=*' }).Split('=', 2)[1] }
Invoke-RestMethod http://127.0.0.1:8787/api/keys -Headers $headers
```

签发低权限 Key（仅外部分享时使用；响应包含明文，立即保存到安全位置，不要回显到聊天或日志）：

```powershell
$headers = @{ 'X-API-Key' = (Get-Content .\dist\.secrets\client-keys.txt | Where-Object { $_ -like 'shared-ai=*' }).Split('=', 2)[1] }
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
      "command": "C:\\path\\to\\pmemory-go.exe",
      "args": ["mcp-stdio"],
      "env": {
        "PMEMORY_URL": "http://127.0.0.1:8787",
        "PMEMORY_KEY_FILE": "C:\\path\\to\\.secrets\\client-keys.txt",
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
& C:\path\to\pmemory-go.exe install-client --self-update --client-id codex-desktop --url http://127.0.0.1:8787 --key-file C:\path\to\.secrets\client-keys.txt
& C:\path\to\pmemory-go.exe install-client --sync-known --provision-key --url http://127.0.0.1:8787 --key-file C:\path\to\.secrets\client-keys.txt
```

安装器校验 `/healthz` 与 `/api/bootstrap`，把 `global-memory` 正文写入独占行的 `P-MEMORY:GLOBAL` 托管块，自动定位 `~/.codex/AGENTS.md`、`~/.dsh/AGENTS.md`、`~/.claude/CLAUDE.md`，只替换托管块并保留 `.pmemory.bak`，幂等可重复运行。

## 服务器

服务器也只用发行版二进制。前台运行用于验证，正式运行用 systemd：

```bash
./pmemory-go-<version>-linux-amd64 --addr 127.0.0.1:8787 --db /var/lib/pmemory/pmemory.sqlite3 --writable-db --issued-keys /etc/pmemory/issued-keys.json --credentials-key /etc/pmemory/credentials.key --data-dir /var/lib/pmemory --backup-dir /var/backups/pmemory --backup-key /etc/pmemory/backup.key
```

远程访问用 SSH 隧道或反向代理，不建议直接暴露公网。

## 文档托管指令

| doc_key | 内容 |
| --- | --- |
| `global-memory` | 每个新会话默认加载的全局长期记忆规则（随 bootstrap 下发） |
| `client-onboarding` | 客户端自助接入、权限、写入前规则、强制收尾日志、验收 |
| `vocabulary-guide` | 词表分层、命名、value_format、提议/审核/改名/合并/弃用 |
| `memory-migration` | 分批迁移顺序、字段、词表、冲突与验收 |
| `correction-guide` | 更新、重新归类、合并、恢复、归档、删除与安全边界 |

REST：`GET /api/instructions`、`GET /api/instructions/{doc_key}`、`PUT /api/instructions/{doc_key}`（admin）、`GET /api/instructions/{doc_key}/history`。MCP：`memory_get_instruction(doc_key)`。正文支持 `{{client_id}}` 占位符，由服务端渲染。

## 服务管理

```powershell
.\pmemory-go.exe version
.\pmemory-go.exe service start
.\pmemory-go.exe service stop
.\pmemory-go.exe service status
.\pmemory-go.exe service backup
.\pmemory-go.exe service verify-backup --file .\backups\<file>.sqlite3.enc
.\pmemory-go.exe service restore-backup --file .\backups\<file>.sqlite3.enc
```

### 开机自启动

Windows（写入当前用户的启动文件夹，无需管理员权限）：

```powershell
.\pmemory-go.exe service autostart on     # 开启
.\pmemory-go.exe service autostart status  # 查看
.\pmemory-go.exe service autostart off    # 关闭
```

开启后会在 `启动文件夹` 下生成 `P-Memory.vbs`（wscript 静默运行，无黑窗），登录时自动执行 `service start`。

Linux：安装脚本已执行 `systemctl enable pmemory`，用 `systemctl status pmemory` 查看。

### 恢复备份

```powershell
.\pmemory-go.exe service restore-backup --file .\backups\<file>.sqlite3.enc --confirm-phrase "RESTORE OVERWRITE"
```

`--confirm-phrase` 必须精确等于 `RESTORE OVERWRITE`，否则拒绝覆盖。恢复前会自动生成 `pre-restore-*.sqlite3` 安全备份。

## 备份与恢复

Fernet 加密 + SHA-256 + SQLite `integrity_check`。`.secrets/credentials.key`、`.secrets/backup.key` 与 `.secrets/issued-keys.json` 不在备份内，必须单独离线保管。恢复后自动执行遗忘凭据 tombstone reconcile 与凭据扫描。详见 `docs/BACKUP-RESTORE.md`。

## 文档索引（仅开发/运维）

- `docs/API-MCP.md`：REST API、MCP 工具、错误码、DB 指令文档接口与首次接入流程
- `docs/ARCHITECTURE.md`：Go 模块、表结构、检索、版本、权限与指令文档设计
- `docs/DEPLOYMENT.md`：配置、启停、Key 生命周期、备份与版本升级
- `docs/BACKUP-RESTORE.md`：加密备份、恢复与灾难恢复
- `docs/PRECISION-AUDIT.md`：准确性与可靠性审计及 Go 完成状态
- `docs/MEM0-AUDIT.md`：Mem0 v2.2.1 历史选型审计（非运行说明）
- `docs/prompts/`：极简提示词入口（规范正文在 DB 指令文档）
