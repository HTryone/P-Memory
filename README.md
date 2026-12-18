# P-Memory：跨 AI 个人长期记忆系统

P-Memory 是一个在本机独立运行、可审计、跨 AI 客户端共享的个人长期记忆服务。它使用 SQLite 作为主账本、FTS5 中文/英文关键词检索、FastAPI REST 与 MCP（HTTP + stdio）接入，不依赖 Ollama、本地大模型、Docker 或 WSL。

当前版本：`0.1.0`（协议版本 `1.0`，数据库 schema `1`）。Mem0 自托管版审计结论见 [`docs/MEM0-AUDIT.md`](docs/MEM0-AUDIT.md)。

## 当前状态

- 服务地址：`http://127.0.0.1:8787/`（默认仅本机监听）
- 管理台：`http://127.0.0.1:8787/`（使用管理员 API Key）
- 存活检查：`GET http://127.0.0.1:8787/healthz`（无需 Key，不返回任何记忆数据）
- 生产数据库：`data/pmemory.sqlite3`，已完成重置，当前真实记忆数为 `0`，没有保留任何合成测试记忆
- 本地客户端密钥：`.secrets/client-keys.txt`（已加入 `.gitignore`，不要把内容粘贴到聊天、日志或公开配置）
- 已签发客户端：`local-admin`（管理员）、`codex-desktop`（读 + 候选写入）、`second-ai`（读 + 候选写入）、`android-readonly`（只读）

## 快速开始

依赖已在当前 Python 3.14 环境安装；需要重建环境时执行：

```powershell
python -m pip install -r requirements.txt
```

启动、停止与状态检查：

```powershell
.\scripts\start-server.ps1
Invoke-RestMethod http://127.0.0.1:8787/healthz
.\scripts\stop-server.ps1
```

启动脚本以后台方式运行 `python -m pmemory.server`，日志写入 `logs/server.out.log`、`logs/server.err.log` 与 `logs/pmemory.log`，PID 写入 `run/server.pid`。服务启动后访问 `http://127.0.0.1:8787/`，输入 `.secrets/client-keys.txt` 中的 `admin` 密钥即可使用管理台。

## 首次使用与密钥

查看已有密钥（仅本机）：

```powershell
Get-Content .secrets\client-keys.txt
```

为新 AI 客户端签发独立密钥（明文只输出一次，请立即保存到密码管理器或 `.secrets/client-keys.txt`）：

```powershell
python -m pmemory.cli key issue --label claude-desktop --client-id claude-desktop --scopes read write_candidate
```

更多命令：

```powershell
python -m pmemory.cli key list
python -m pmemory.cli key revoke --key-id key_xxxxxxxxxxxxxxxx
python -m pmemory.cli key rotate --key-id key_xxxxxxxxxxxxxxxx
python -m pmemory.cli doctor
python -m pmemory.cli reindex
```

权限分级：`read`（读取/搜索/健康检查）、`write_candidate`（提交候选记忆，含 `read`）、`admin`（更新、合并、归档、恢复、删除、批量修改、密钥管理、备份恢复、重建索引）。普通 AI 客户端不要签发 `admin`。

## MCP 接入

### stdio 桥接（推荐给标准 MCP 客户端）

`python -m pmemory.mcp_stdio` 从 stdin/stdout 转发 JSON-RPC 到本机服务，密钥只通过环境变量传入：

```json
{
  "mcpServers": {
    "pmemory": {
      "command": "python",
      "args": ["-m", "pmemory.mcp_stdio"],
      "cwd": "D:\\P-Memory",
      "env": {
        "PMEMORY_URL": "http://127.0.0.1:8787",
        "PMEMORY_API_KEY": "<把 client-keys.txt 中对应客户端的密钥放这里>",
        "PMEMORY_CLIENT_ID": "codex-desktop"
      }
    }
  }
}
```

### HTTP JSON-RPC

- `POST http://127.0.0.1:8787/mcp`（或 `/mcp/messages`）
- 请求头：`Authorization: Bearer <API Key>` 或 `X-API-Key: <API Key>`，以及 `X-Client-Id: <client-id>`
- `GET /mcp` 返回服务信息；`GET /api/protocol` 需要读权限

已实现 14 个 MCP 工具：`memory_bootstrap`、`memory_register_client`、`memory_search`、`memory_get`、`memory_get_detail`、`memory_get_source`、`memory_add_candidate`、`memory_update`、`memory_merge`、`memory_archive`、`memory_restore`、`memory_history`、`memory_get_recent`、`memory_health`。

## 接入协议（每次新会话）

1. 调用 `memory_bootstrap`：获取系统版本、记忆库 ID、分类、读取规则、工具列表、当前记忆版本与最近同步时间。
2. 调用 `memory_get_recent`（或 REST `GET /api/first-read`）：读取 Compact Memory 精简索引。
3. 用 `memory_search` 按当前问题检索，再用 `memory_get_detail` / `memory_get_source` 展开细节与来源。
4. 调用 `memory_register_client` 记录客户端标识、版本、能力和首次/最近接入时间（注册客户端不会写入用户记忆）。
5. 值得长期保存的信息通过 `memory_add_candidate` 提交。系统会自动处理重复（合并来源）、冲突（创建待确认冲突）和低置信度 FACT（降级为 INFERENCE）；新会话必须重新执行第 1-3 步。

## 数据模型与规则

每条记忆包含 `memory_id`、`entity`、`category`、`key`、`value`、`type`、`status`、`confidence`、`importance`、时间字段（明确时区的 ISO-8601）、`source_ids`、`tags`、`version`、`compact_text`、`detail` 与校验和。支持 17 个分类和 5 种类型：`FACT`、`PREFERENCE`、`GOAL`、`INFERENCE`、`UNKNOWN`。

- 原始证据保存在 `sources` 表，不因压缩、合并、更新而丢失；来源有 SHA-256 校验。
- 每次修改（包括合并、接受冲突、恢复版本、批量修改）都会在 `versions` 表保存完整前后快照、修改原因、执行 Key 与客户端。
- `add_candidate` 对同一 `entity + category + key` 的 ACTIVE 记忆：
  - value 归一化后相同：合并来源与详情，版本递增，事件 `MERGE_SOURCE`；
  - value 不同：不覆盖现有记忆，创建 `OPEN` 冲突；管理员 `accept` 后应用提议值并保留旧版本，`reject` 仅关闭冲突；
  - 没有同 key 记忆：直接创建。
- 删除默认是逻辑删除（`status=DELETED`，版本保留）；`hard=true` 可彻底删除记忆及历史，`purge_sources=true` 仅清理不再被任何记忆/版本/冲突引用的来源。

## 管理功能

管理台（`/`）已覆盖：搜索/分类/类型/状态过滤、最近记忆、精简/详情/来源/历史版本、编辑、归档/过期、逻辑/彻底删除、版本恢复、合并、冲突创建与裁决、批量修改、新增候选、客户端列表、API Key 签发/撤销、审计日志、备份列表/创建/校验/恢复、FTS 索引重建。

## 备份与恢复

```powershell
.\scripts\backup.ps1
.\scripts\verify-backup.ps1 -File .\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
.\scripts\restore-backup.ps1 -File .\backups\pmemory-YYYY-MM-DDTHH-MM-SS.sqlite3.enc
```

备份使用 Fernet 加密并带 SHA-256 与 SQLite `integrity_check`。`restore-backup.ps1` 需要先停止服务；服务运行时也可由管理员调用 `POST /api/backup/restore`（请求体 `{"file":"...","confirm_phrase":"RESTORE OVERWRITE"}`）。加密密钥 `.secrets/backup.key` 与签发密钥 `.secrets/issued-keys.json` 不包含在数据库备份中，必须单独离线备份。详见 [`docs/BACKUP-RESTORE.md`](docs/BACKUP-RESTORE.md)。

## 验证

```powershell
python scripts\run-tests.py
python scripts\verify-e2e.py
```

`run-tests.py` 在隔离临时数据库中运行 6 组自动化测试；`verify-e2e.py` 会启动一个使用随机端口和临时数据目录的真实服务进程，覆盖健康检查、bootstrap、中文检索、更新/历史/版本恢复、冲突裁决、加密备份与恢复、索引重建、两个独立 MCP stdio 客户端共享记忆、只读权限拒绝、Key 撤销、服务重启持久化。实际结果见 [`reports/TEST_REPORT.md`](reports/TEST_REPORT.md)，未实现项与限制见 [`reports/LIMITATIONS.md`](reports/LIMITATIONS.md)。

## 文档索引

- [`docs/MEM0-AUDIT.md`](docs/MEM0-AUDIT.md)：Mem0 v2.2.1 官方快照审计与选型结论
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：模块、数据表、检索、版本与权限设计
- [`docs/API-MCP.md`](docs/API-MCP.md)：REST API、MCP 工具、错误码与接入示例
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)：配置、启动停止、TLS、远程访问与密钥轮换
- [`docs/BACKUP-RESTORE.md`](docs/BACKUP-RESTORE.md)：加密备份、离线/在线恢复与灾难恢复步骤
- [`reports/TEST_REPORT.md`](reports/TEST_REPORT.md)：自动化与端到端实测报告
- [`reports/LIMITATIONS.md`](reports/LIMITATIONS.md)：尚未实现的功能与已知限制

## 目录结构

```text
pmemory/                 服务实现（store/service/app/mcp/mcp_stdio/cli/server/static）
scripts/                 启动、停止、备份、校验、恢复、测试与 E2E 脚本
tests/                   自动化测试（无需 pytest）
docs/                    审计、架构、API/MCP、部署、备份文档
reports/                 测试报告与限制清单
data/ backups/ logs/ run/ .secrets/   本机运行数据（已被 .gitignore 忽略）
_research/mem0-2.2.1/    Mem0 审计快照（不参与运行，已被 .gitignore 忽略）
```
