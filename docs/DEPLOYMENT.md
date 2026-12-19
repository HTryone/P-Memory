# 部署与运维说明

## 1. 运行要求

- 已实际验证：Windows 11（10.0.26200）、Python 3.14.3、SQLite 3.50.4（FTS5 可用）
- Python 依赖：`fastapi`、`uvicorn`、`pydantic`、`cryptography`、`httpx`（见 `requirements.txt`）
- 不需要 Docker、WSL、Postgres、Ollama 或任何本地大模型
- 安装依赖：`python -m pip install -r requirements.txt`
- 项目根目录：`D:\perca\pmemory`（以下命令均在该目录执行）

## 2. 目录与文件

| 路径 | 用途 | 是否提交/公开 |
| --- | --- | --- |
| `data/pmemory.sqlite3`（及 `-wal`/`-shm`） | 主数据库 | 否，`.gitignore` |
| `backups/` | 加密备份与 `pre-restore-*.sqlite3` 安全副本 | 否，`.gitignore` |
| `.secrets/issued-keys.json` | API Key 的 SHA-256 哈希与元数据（无明文） | 否，`.gitignore`，ACL 限制 |
| `.secrets/backup.key` | 备份 Fernet 加密密钥（首次备份/校验/恢复时生成） | 否，`.gitignore`，必须单独离线备份 |
| `.secrets/client-keys.txt` | 本机已签发客户端 Key 明文清单（当前部署生成） | 否，`.gitignore`，严禁外传/提交 |
| `logs/` | `server.out.log`、`server.err.log`、`pmemory.log` | 否，`.gitignore` |
| `run/server.pid` | 后台服务 PID | 否，`.gitignore` |
| `.env` | 本机配置覆盖（可选） | 否，`.gitignore` |
| `_research/mem0-2.2.1/` | Mem0 审计源码快照，不参与运行 | 否，`.gitignore` |

当前 `.secrets/` 的 Windows ACL 仅授予本机用户 `Htryone` 与当前 Codex 沙箱运行账户 `CodexSandboxOffline` 完全控制。若只希望保留 Windows 登录用户，可在确认服务以该用户运行时执行：

```powershell
icacls .secrets /remove "DESKTOP-4DC7V5C\CodexSandboxOffline" /T
```

（替换为实际机器名\\账户名；不要盲目复制到其他机器。）

## 3. 配置项

复制 `.env.example` 为 `.env` 后按需修改；环境变量优先于 `.env` 中未设置的同名项（`_load_env_file` 只在环境变量不存在时写入）。所有配置均有默认值。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PMEMORY_HOST` | `127.0.0.1` | 监听地址；默认仅本机。局域网/远程访问改为 `0.0.0.0` 前请阅读 TLS 与防火墙章节 |
| `PMEMORY_PORT` | `8787` | 监听端口 |
| `PMEMORY_LIBRARY_NAME` | `Personal Memory Library` | bootstrap 返回的记忆库名称 |
| `PMEMORY_DATA_DIR` | `<root>/data` | 数据库目录 |
| `PMEMORY_BACKUP_DIR` | `<root>/backups` | 备份目录（恢复接口只允许此目录内文件） |
| `PMEMORY_SECRETS_DIR` | `<root>/.secrets` | Key 哈希与备份密钥目录 |
| `PMEMORY_LOGS_DIR` | `<root>/logs` | 日志目录 |
| `PMEMORY_RUN_DIR` | `<root>/run` | PID 目录 |
| `PMEMORY_BACKUP_KEY_FILE` | `<secrets>/backup.key` | 备份加密密钥文件 |
| `PMEMORY_RATE_READ` | `180` | 每窗口每 Key 读请求上限 |
| `PMEMORY_RATE_WRITE` | `60` | 每个 write_candidate 请求上限 |
| `PMEMORY_RATE_ADMIN` | `120` | 每个 admin 请求上限 |
| `PMEMORY_RATE_AUTH_FAIL` | `30` | 每窗口每来源 IP 认证失败上限 |
| `PMEMORY_RATE_WINDOW_SECONDS` | `60` | 限流窗口（秒） |
| `PMEMORY_MAX_BODY_BYTES` | `4194304`（4 MiB） | 请求体上限 |
| `PMEMORY_BACKUP_RETENTION` | `30` | 加密备份保留份数（超出自动删除最旧备份及清单） |
| `PMEMORY_TLS_CERTFILE` | 空 | TLS 证书路径；必须与 `PMEMORY_TLS_KEYFILE` 同时设置 |
| `PMEMORY_TLS_KEYFILE` | 空 | TLS 私钥路径 |

`.env` 示例：

```dotenv
PMEMORY_HOST=127.0.0.1
PMEMORY_PORT=8787
PMEMORY_RATE_READ=180
PMEMORY_RATE_WRITE=60
PMEMORY_RATE_ADMIN=120
PMEMORY_BACKUP_RETENTION=30
```

## 4. 启动、停止与日志

```powershell
.\scripts\start-server.ps1
Invoke-RestMethod http://127.0.0.1:8787/healthz
.\scripts\stop-server.ps1
```

`start-server.ps1` 的行为：

1. 切换到项目根目录，创建 `logs/`、`run/`。
2. 检查端口是否已被监听；已监听则输出 `already_listening` 并退出 0。
3. 使用 `Start-Process -WindowStyle Hidden` 启动 `python -m pmemory.server`，stdout/stderr 分别重定向到 `logs/server.out.log`、`logs/server.err.log`。
4. 写入 `run/server.pid`，轮询 `http(s)://<host>:<port>/healthz` 最多 30 秒；失败时打印错误日志尾部并退出 1。

`stop-server.ps1` 先按 `run/server.pid` 停止 Python 进程，再按端口 `netstat` 兜底查找监听该端口的 Python 进程并停止；不会杀非 Python 进程。日志不记录 Key 与请求头；`logs/pmemory.log` 记录应用启动/停止与未处理异常栈。

## 5. TLS 与远程访问（Windows → Android 等）

默认部署仅监听 `127.0.0.1`，这是最安全的本地模式；Android 设备或其他电脑无法直接访问。远程访问必须满足：

1. **启用 TLS**：二选一
   - 方式 A（内置 uvicorn TLS）：在 `.env` 设置 `PMEMORY_TLS_CERTFILE`、`PMEMORY_TLS_KEYFILE`，然后 `PMEMORY_HOST=0.0.0.0`、`PMEMORY_PORT=8787`，重启服务。证书需被客户端信任（公网用 Let's Encrypt 等，局域网可自建 CA 并让 Android 安装信任）。
   - 方式 B（推荐，反向代理终止 TLS）：保持 P-Memory 监听 `127.0.0.1:8787`，用 Caddy/Nginx 对外提供 HTTPS 并反代到 `http://127.0.0.1:8787`。Caddy 示例：

     ```caddyfile
     memory.example.com {
         reverse_proxy 127.0.0.1:8787
     }
     ```

     或通过 Tailscale/Cloudflare Tunnel 等私有网络/隧道访问，不要把 `8787` 直接暴露公网。
2. **Windows 防火墙**：只允许所需私网/隧道/代理端口；不要放行数据库文件共享或管理端口到公网。
3. **客户端配置**：Android 浏览器或 MCP 客户端把 `PMEMORY_URL` 改为 `https://<域名>`，使用为对应设备单独签发的 Key（例如 `.secrets/client-keys.txt` 中的 `android-readonly`，或新签发的 `read write_candidate` Key）。
4. **当前验证边界**：已在 Windows 本机验证 HTTP 服务、MCP stdio 与两个独立客户端进程；**尚未在真实 Android 设备或公网 VPS 上完成远程访问实测**。配置 TLS 后请先在局域网用手机浏览器访问 `/healthz` 与 `/`，并确认证书链有效后再使用 Key。

若使用反向代理，请只让可信代理访问后端端口；服务当前直接读取 `X-Forwarded-For` 作为认证失败限流标识，直接暴露给不可信客户端时该头可被伪造。

## 6. API Key 生命周期

```powershell
# 首次初始化（新数据库才需要；当前部署已完成，不要重复运行）
python -m pmemory.cli init --label local-admin

# 签发（明文只输出一次）
python -m pmemory.cli key issue --label claude-desktop --client-id claude-desktop --scopes read write_candidate

# 查看元数据（不显示明文/哈希）
python -m pmemory.cli key list

# 禁用/撤销
python -m pmemory.cli key revoke --key-id key_xxxxxxxxxxxxxxxx

# 轮换：签发同 label/client/scopes 的新 Key 并撤销旧 Key（明文只输出一次）
python -m pmemory.cli key rotate --key-id key_xxxxxxxxxxxxxxxx
```

- 每个客户端独立 Key，禁止多个 AI 共用一个 admin Key。
- 普通 AI：`read write_candidate`；只读设备：`read`；只有管理台/运维脚本使用 `admin`。
- Key 签名与 scope 在服务端检查；Key 哈希文件被修改/删除会导致对应 Key 失效，需预留 `issued-keys.json` 的离线备份。
- 建议每 90 天或怀疑泄露时 `rotate`；离职/下线设备立即 `revoke`。

## 7. 运行检查清单

```powershell
# 仅健康信息（需要读 Key）
python -m pmemory.cli doctor

# 存活检查（无需 Key）
Invoke-RestMethod http://127.0.0.1:8787/healthz

# 完整自动化与真实进程 E2E（使用临时目录，不影响当前生产数据库）
python scripts\run-tests.py
python scripts\verify-e2e.py
```

迁移/升级前：停止服务 → 执行备份 → 保留 `.secrets/`（含 `issued-keys.json` 与 `backup.key`）副本 → 升级代码/依赖 → 启动服务 → 检查 `/healthz`、`/api/health` 的 `status`/`fts5` → 需要时 `python -m pmemory.cli reindex`。

不要用网盘或 Syncthing 同步正在使用的 `data/pmemory.sqlite3`；远程设备应通过 HTTPS API/MCP 访问同一主服务。

## 8. v0.2.0 升级与客户端接入

- 升级顺序：代码仓库测试通过 → 备份当前生产库（`scripts\backup.ps1` 或管理台“创建加密备份”）→ 同步代码/静态文件/文档 → 重启服务（`scripts\stop-server.ps1`、`scripts\start-server.ps1`）→ 检查 `/healthz`、`/api/health`（`schema_version=2`、`fts5=ok`、`vocabulary_version`）→ 运行 `python scripts\verify-client.py --client <name>` 做只读接入验收。
- 旧库启动自动迁移：`memories` 增加 `domain` 列；新建词表表；现有记忆的 `entity/key/tags` 自动回填为 `general` 域的 ACTIVE 词条，不改变原记忆内容/来源/版本。
- 新客户端接入：签发独立 Key（`python -m pmemory.cli key issue --label <client> --client-id <client> --scopes <...>`），保存到 `.secrets\client-keys.txt`；为客户端全局规则文件安装托管块：`python scripts\install-client-instructions.py --client codex`（或 `--target <AGENTS.md/CLAUDE.md>`，`--dry-run` 预览）。脚本从 bootstrap 拉取 `global_instructions` 正文写入托管块（开局即有全局内容），并提示新会话先调用 `memory_bootstrap`；后者默认包含 `global_instructions`、`compact_index`、`permissions`、`vocabulary`、`instruction_docs`。
- 权限选择：只读→`read`；写候选+提议词条→`write_candidate`；需要纠错→加 `manage_memory`；需要自动登记业务词/建业务域/审核→加 `manage_vocabulary`；`admin` 仅用于密钥/备份/索引等完全管理。
- 运行规范统一存放在 DB 指令文档库：`global-memory`、`client-onboarding`、`vocabulary-guide`、`memory-migration`、`correction-guide`；用 `python -m pmemory.cli instruction list|show|set` 或管理台“指令文档”维护，`GET /api/instructions/{doc_key}` / MCP `memory_get_instruction` 读取。仓库只保留开发/部署/运维文档，不再保留重复的客户端规范长文档。
- 管理台新增“词表与归类（Vocabulary）”与“指令文档（记忆库自动下发）”面板：查看/审核/改名/合并/弃用词条、新建业务域、提议新词、重新归类记忆，以及编辑 DB 托管规范模板。
- 部署后仍须遵守：先代码仓库测试成功再部署生产；生产数据变更前先备份；不向生产库写入合成测试数据。

## 9. v0.2.1 任务收尾日志升级

- 每个 ACTIVE 业务域启动时自动补 `entity=task`、`key=task_closeout_log`（`category=EVENTS`）、`tag=日志`；新激活业务域也会立即获得同一组核心词条。旧库无需手工迁移词表。
- `memory_add_candidate` 对该标准身份启用原生追加：首次 `CREATED`，后续将条目写入 `detail.entries` 并生成 `APPEND` 版本，返回 `APPENDED`；不会触发普通候选的同 key 不同值冲突。服务端固定日志类型为 `INFERENCE`，并自动补 `日志` 标签。
- 生产升级顺序：开发目录 `run-tests.py` 与 `verify-e2e.py` 通过 → 创建并校验加密备份 → 同步代码/测试/文档 → 用管理员 CLI `instruction set` 同步 `default_instruction_docs` → 重启服务 → `verify-client.py` 校验新规则与新工作流 → 重跑 `install-client-instructions.py` 刷新 Codex/DSH 全局托管块。
- 任务、部署、进度日志只写 P-Memory，不再另建本地工作日志或重复 Markdown；服务自身的 `logs/` 进程/错误日志仍作为运行基础设施保留。
