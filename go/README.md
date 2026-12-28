# P-Memory Go 实现

本目录是 P-Memory 的完整 Go 实现（`1.0.0-go`，schema `6`，protocol `1.5`，31 个 MCP 工具）。生产与开发均只运行此二进制，Python 运行时已移除。

## 模块

- `cmd/pmemory`：唯一入口。默认启动 HTTP 服务；子命令 `mcp-stdio`、`install-client`、`backup create|verify|restore|list`。
- `internal/server`：REST / HTTP MCP / stdio 工具分发、鉴权与 scope、工作区作用域、指令文档、凭据与备份管理路由。
- `internal/store`：SQLite schema 6、记忆/版本/来源/冲突/收尾日志/词表/凭据/指令文档、类型迁移矩阵、维护任务与检索 ranking v3。
- `internal/textindex`：中文二元组分词、字段化索引文本、查询单元匹配与覆盖率。
- `internal/backup`、`internal/fernet`、`internal/keys`：Fernet 加密备份恢复、Fernet 实现、API Key 注册表。

## 构建与测试

```powershell
cd D:\perca\pmemory\go
gofmt -l .\cmd .\internal
go vet ./...
go test ./... -count=1
go build -o ..\bin\pmemory-go.exe .\cmd\pmemory
```

一体化脚本：`powershell -ExecutionPolicy Bypass -File .\tools\run-full-go-tests.ps1`。

## 运行

生产部署由 `D:\P-Memory\scripts\start-server.ps1` 启动 `D:\P-Memory\dist\pmemory-go.exe`，默认监听 `127.0.0.1:8787`，数据库 `data\pmemory.sqlite3`。

本地直接运行（以生产只读副本为例）：

```powershell
.\bin\pmemory-go.exe --addr 127.0.0.1:8787 --db D:\P-Memory\data\pmemory.sqlite3
# 可写副本/测试库需显式加 --writable-db
```

常用参数：`--addr`、`--db`、`--writable-db`、`--issued-keys`、`--credentials-key`、`--data-dir`、`--backup-dir`、`--backup-key`、`--backup-retention`、`--config`。环境变量见仓库根 `.env.example`。

## CLI 子命令

```powershell
# MCP stdio 桥接（stdin/stdout JSON-RPC）
.\bin\pmemory-go.exe mcp-stdio --url http://127.0.0.1:8787 --client-id codex-desktop

# 客户端全局规则托管块
.\bin\pmemory-go.exe install-client --sync-known --provision-key
.\bin\pmemory-go.exe install-client --self-update --client-id codex-desktop --dry-run

# 备份
.\bin\pmemory-go.exe backup create --root D:\P-Memory
.\bin\pmemory-go.exe backup verify --root D:\P-Memory --file .\backups\<name>.sqlite3.enc
.\bin\pmemory-go.exe backup restore --root D:\P-Memory --file .\backups\<name>.sqlite3.enc --confirm-phrase "RESTORE OVERWRITE"
.\bin\pmemory-go.exe backup list --root D:\P-Memory
```

完整 API、部署、备份与架构说明见仓库根 `README.md`、`docs/DEPLOYMENT.md`、`docs/API-MCP.md`、`docs/BACKUP-RESTORE.md`、`docs/ARCHITECTURE.md`。
