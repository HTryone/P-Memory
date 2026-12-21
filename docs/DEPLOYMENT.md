# P-Memory 部署与运维（纯 Go）

本文适用于唯一仓库 `D:\P-Memory`。本机运行根是 `dist\`，打包产物在 `bin\`；数据权威源为 SQLite + FTS5（schema `6`），协议 `1.5`，31 个 MCP 工具。

## 1. 目录规范与运行前提

### 单一仓库布局

```text
D:\P-Memory\
├─ go\          # Go 源码
├─ scripts\     # 启停、备份、打包、Linux 安装脚本
├─ docs\        # 开发、部署、备份与审计文档
├─ bin\         # CI / 本地打包产物，文件名带版本号
└─ dist\        # 本机运行根，整体 Git 忽略
   ├─ pmemory-go.exe
   ├─ data\
   ├─ backups\
   ├─ .secrets\
   ├─ logs\
   └─ run\
```

`dist` 不是递归扫描目录；服务只按启动参数里的固定路径定位数据库、备份和密钥。

| 路径 | 用途 |
| --- | --- |
| `dist\pmemory-go.exe` | 本机运行时可执行文件 |
| `dist\data\pmemory.sqlite3` | 本机数据库（禁止提交/粘贴） |
| `dist\.secrets\client-keys.txt` | 本机共享 AI Key 文件（禁止输出/提交） |
| `dist\.secrets\issued-keys.json` | 已签发 Key 注册表（含哈希） |
| `dist\.secrets\credentials.key` | 凭据 Fernet 主密钥 |
| `dist\.secrets\backup.key` | 备份 Fernet 加密密钥 |
| `scripts\*.ps1` | 启停、备份、恢复、客户端安装 |
| `dist\logs\`、`dist\run\` | 运行基础设施日志与 PID（不是 AI 任务日志） |

运行前提：Windows 10/11 或 Windows Server，监听端口 `8787` 可用。无需 Python、Node.js、Docker、WSL。

## 2. 启动与停止

```powershell
cd D:\P-Memory
.\scripts\start-server.ps1
Invoke-RestMethod http://127.0.0.1:8787/healthz
.\scripts\stop-server.ps1
```

`start-server.ps1` 以隐藏窗口启动：

```
dist\pmemory-go.exe --addr 127.0.0.1:8787 --db dist\data\pmemory.sqlite3 --writable-db ^
  --issued-keys dist\.secrets\issued-keys.json --credentials-key dist\.secrets\credentials.key ^
  --data-dir dist\data --backup-dir dist\backups --backup-key dist\.secrets\backup.key
```

就绪判定使用 `GET /healthz`（返回 `status=ok`）；随后自动执行：

```
dist\pmemory-go.exe install-client --sync-known --provision-key --url http://127.0.0.1:8787 --key-file dist\.secrets\client-keys.txt
```

结果写入 `dist\logs\client-instructions-sync.log`。设置 `PMEMORY_SKIP_GLOBAL_SYNC=1` 可跳过同步。`stop-server.ps1` 先按 `dist\run\server.pid` 停止 `pmemory-go` 进程，再按端口查找监听 `pmemory-go` 的进程兜底停止；不会杀其他进程。

环境变量覆盖：`PMEMORY_PORT`、`PMEMORY_HOST`、`PMEMORY_DB`、`PMEMORY_DATA_DIR`、`PMEMORY_BACKUP_DIR`、`PMEMORY_BACKUP_KEY`。

## 3. 配置

命令行参数优先于 `.env` 与 JSON 配置（`--config`）。默认读取工作目录 `.env` 与进程环境变量：

- `PMEMORY_GO_ADDR`、`PMEMORY_GO_ISSUED_KEYS`、`PMEMORY_GO_CREDENTIALS_KEY`、`PMEMORY_GO_SCOPES`
- `PMEMORY_DATA_DIR`、`PMEMORY_BACKUP_DIR`、`PMEMORY_BACKUP_KEY_FILE`、`PMEMORY_BACKUP_RETENTION`
- `PMEMORY_VECTOR_MODE`（默认 `disabled`）

完整字段见 `go/config.example.json` 与 `.env.example`。不要提交 `.env`、`dist/`、`bin/`。

## 4. 健康检查与只读验收

```powershell
Invoke-RestMethod http://127.0.0.1:8787/healthz
$key = (Get-Content D:\P-Memory\dist\.secrets\client-keys.txt | Where-Object { $_ -like 'shared-ai=*' } | Select-Object -First 1).Split('=', 2)[1]
$headers = @{ 'X-API-Key' = $key }
Invoke-RestMethod http://127.0.0.1:8787/api/health -Headers $headers
Invoke-RestMethod http://127.0.0.1:8787/api/bootstrap -Headers $headers
```

`/healthz` 应返回 `status=ok`、`mode=native-go`、`storage=sqlite`，且不包含 `upstream`。`/api/health` 应返回 `fts5=ok`、`schema_version=6`。`/api/bootstrap` 应包含 31 个 tools 与已渲染 `{{client_id}}` 的 `global_instructions.text`。

## 5. Key 与权限

受信任本机 AI 客户端共用 `dist\.secrets\client-keys.txt` 中的 `shared-ai` admin Key；启动脚本在缺失或失效时自动签发/替换且不打印 Key 明文。管理接口（需要 admin Key）：

- `GET /api/keys`：列出 Key 元数据（不含明文）
- `POST /api/keys`：签发，body `{label, client_id, scopes, allowed_domains?, allowed_workspaces?}`
- `DELETE /api/keys/{key_id}`：撤销

权限集合：`read`、`write_candidate`、`propose_term`、`manage_memory`、`manage_vocabulary`、`read_secrets`、`manage_secrets`、`admin`。低权限 Key 用于外部设备或分享场景，禁止把 shared-ai admin Key 分发给外部人员。

## 6. 客户端接入与托管块同步

```powershell
& D:\P-Memory\dist\pmemory-go.exe install-client --self-update --client-id codex-desktop
& D:\P-Memory\dist\pmemory-go.exe install-client --sync-known --provision-key
& D:\P-Memory\dist\pmemory-go.exe install-client --target D:\path\to\AGENTS.md --client-id generic-ai --self-update
```

安装器验证 `/healthz` 与 `/api/bootstrap`，只替换 `<!-- P-MEMORY:GLOBAL:START -->` 与 `<!-- P-MEMORY:GLOBAL:END -->` 之间的托管块，保留其他内容与 `.pmemory.bak`，幂等可重复运行。

MCP stdio 配置：`command = D:\P-Memory\dist\pmemory-go.exe`，`args = ["mcp-stdio"]`，环境变量 `PMEMORY_URL`、`PMEMORY_API_KEY`、`PMEMORY_CLIENT_ID`；不需要 `PYTHONPATH` 或其他解释器配置。

## 7. 指令文档升级

运行规范存放在 DB `instruction_docs` 表，`instruction_doc_versions` 保存历史。默认种子只补齐缺失文档，不覆盖生产库已有文档。升级后如需更新规范：

```powershell
$body = @{ content = (Get-Content -Raw .\guide.md); title = '项目规范'; reason = 'v11 更新' } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8787/api/instructions/global-memory -Method Put -Headers $headers -ContentType 'application/json' -Body $body
Invoke-RestMethod 'http://127.0.0.1:8787/api/instructions/global-memory/history?include_content=true' -Headers $headers
```

更新后重跑 `install-client --sync-known --provision-key` 刷新客户端托管块。

## 8. 备份、恢复与升级流程

```powershell
.\scripts\backup.ps1
.\scripts\verify-backup.ps1 -File .\dist\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
.\scripts\stop-server.ps1
.\scripts\restore-backup.ps1 -File .\dist\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
.\scripts\start-server.ps1
```

升级顺序：

1. 单一仓库 `go test ./... -count=1`、`go vet ./...`、`go build ./...` 全部通过；
2. 生产目录创建并校验加密备份（`scripts\backup.ps1` + `scripts\verify-backup.ps1`）；
3. 停止服务，替换 `dist\pmemory-go.exe` 与 `scripts\`、`docs\`；
4. 启动服务，检查 `/healthz`、`/api/health`、`/api/bootstrap` 与 MCP `memory_health`；
5. 需要时通过 REST 版本化更新指令文档并刷新客户端托管块。

不得向生产库写入测试记忆。凭据存量迁移使用 `POST /api/credentials/scan` 与 `POST /api/credentials/migrate`，先在 dry-run 复核，再执行 `dry_run=false, confirm=MIGRATE_CREDENTIALS`。

## 9. 故障排查

- 启动失败：查看 `dist\logs\server.err.log` 与 `dist\logs\server.out.log`；确认端口未被占用。
- Key 无效：运行 `install-client --sync-known --provision-key` 或调用 `GET /api/keys`（admin）。
- 搜索异常：`GET /api/health` 检查 `fts5=ok`；管理员可 `POST /api/admin/reindex` 重建 FTS。
- 备份失败：检查 `dist\.secrets\backup.key` 与 `dist\backups\` 写权限；`backup verify` 报告 `valid=true` 才可用于恢复。
