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
| `PMEMORY_BOOTSTRAP_MAX_BYTES` | `65536` | bootstrap 总响应目标上限；超出时先压缩词表/索引预算并如实标记 |
| `PMEMORY_VOCABULARY_MAX_BYTES` | `16000` | bootstrap 紧凑词表标准名的字节预算 |
| `PMEMORY_COMPACT_INDEX_MAX_BYTES` | `8000` | bootstrap 精简记忆索引的字节预算 |
| `PMEMORY_MAINTENANCE_ENABLED` | `true` | 是否启用后台周期自我维护 |
| `PMEMORY_MAINTENANCE_INTERVAL_SECONDS` | `21600` | 维护周期（秒），默认 6 小时，最小 60 |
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
3. **客户端配置**：受信任本机 AI 客户端共用唯一的 `shared-ai` admin Key，并通过各自的 `client_id` 保留审计身份。只有分享给外部人员、远程 Android 浏览器或只读设备时，才单独签发按需低权限 Key（例如 `.secrets/client-keys.txt` 中的 `android-readonly`），不要把本机 `client-keys.txt` 整份复制到外部设备。
4. **当前验证边界**：已在 Windows 本机验证 HTTP 服务、MCP stdio 与两个独立客户端进程；**尚未在真实 Android 设备或公网 VPS 上完成远程访问实测**。配置 TLS 后请先在局域网用手机浏览器访问 `/healthz` 与 `/`，并确认证书链有效后再使用 Key。

若使用反向代理，请只让可信代理访问后端端口；服务当前直接读取 `X-Forwarded-For` 作为认证失败限流标识，直接暴露给不可信客户端时该头可被伪造。

## 6. API Key 生命周期

```powershell
# 首次初始化（新数据库才需要；当前部署已完成，不要重复运行）
python -m pmemory.cli init --label local-admin

# 通常由安装器自动创建；手动签发共享 AI Key 时使用（明文只输出一次）
python -m pmemory.cli key issue --label shared-ai --client-id shared-ai --scopes admin

# 查看元数据（不显示明文/哈希）
python -m pmemory.cli key list

# 禁用/撤销
python -m pmemory.cli key revoke --key-id key_xxxxxxxxxxxxxxxx

# 轮换：签发同 label/client/scopes 的新 Key 并撤销旧 Key（明文只输出一次）
python -m pmemory.cli key rotate --key-id key_xxxxxxxxxxxxxxxx
```

- 受信任本机 AI 客户端默认共用唯一的 `shared-ai` admin Key（最高权限），通过各自的 `PMEMORY_CLIENT_ID` / `X-Client-Id` 保留审计身份；不得自动降级为低权限。
- 只有外部分享才单独签发低权限 Key（如只读设备 `android-readonly`）。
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

- 升级顺序：代码仓库测试通过 → 备份当前生产库（`scripts\backup.ps1` 或 `POST /api/backup`）→ 同步代码/文档 → 重启服务（`scripts\stop-server.ps1`、`scripts\start-server.ps1`）→ 检查 `/healthz`、`/api/health`（当前 `schema_version=5`、`fts5=ok`、`vocabulary_version`）→ 运行 `python scripts\verify-client.py --client <name>` 做只读接入验收。
- 旧库启动自动迁移：`memories` 增加 `domain` 列；新建词表表；现有记忆的 `entity/key/tags` 自动回填为 `general` 域的 ACTIVE 词条，不改变原记忆内容/来源/版本。
- 新客户端接入：用户只需第一次说“接入 P-Memory”。AI 执行 bootstrap 后运行 `global_rules_sync.command`；脚本自动定位 Codex/DSH/Claude，未知客户端用 `--target`，缺 Key 或 `shared-ai` 为低权限时用 `--provision-key` 在本机内部创建/升级唯一的共享 `shared-ai` admin Key，并同步 Codex/DSH 凭据、撤销旧分散或低权限 AI Key。服务启动脚本同时运行 `--sync-known --provision-key`，自动创建缺失托管块并在旧 Key 失效时内部替换且不打印明文。托管块写入后即永久默认，后续新会话无需用户重复提醒。
- 权限选择：受信任本机 AI 默认 `admin`；只有分享给外部人员或设备时才按需降权（只读→`read`，只写候选→`write_candidate`，等）。
- 运行规范统一存放在 DB 指令文档库：`global-memory`、`client-onboarding`、`vocabulary-guide`、`memory-migration`、`correction-guide`；用 `python -m pmemory.cli instruction list|show|set` 或 `PUT /api/instructions/{doc_key}` 维护，`GET /api/instructions/{doc_key}` / MCP `memory_get_instruction` 读取。仓库只保留开发/部署/运维文档，不再保留重复的客户端规范长文档。
- 部署后仍须遵守：先代码仓库测试成功再部署生产；生产数据变更前先备份；不向生产库写入合成测试数据。

## 9. v0.2.1 任务收尾日志升级

- 每个 ACTIVE 业务域启动时自动补 `entity=task`、`key=task_closeout_log`（`category=EVENTS`）、`tag=日志`；新激活业务域也会立即获得同一组核心词条。旧库无需手工迁移词表。
- `memory_add_candidate` 对该标准身份启用原生追加：首次 `CREATED`，后续将条目写入 `detail.entries` 并生成 `APPEND` 版本，返回 `APPENDED`；不会触发普通候选的同 key 不同值冲突。服务端固定日志类型为 `INFERENCE`，并自动补 `日志` 标签。
- 生产升级顺序：开发目录 `run-tests.py` 与 `verify-e2e.py` 通过 → 创建并校验加密备份 → 同步代码/测试/文档 → 用管理员 CLI `instruction set` 同步 `default_instruction_docs` → 重启服务 → `verify-client.py` 校验新规则与新工作流 → 重跑 `install-client-instructions.py` 刷新 Codex/DSH 全局托管块。
- 任务、部署、进度日志只写 P-Memory，不再另建本地工作日志或重复 Markdown；服务自身的 `logs/` 进程/错误日志仍作为运行基础设施保留。

## 10. v0.2.2 零人工接入升级

- 开发验证：`run-tests.py`（13 组）与 `verify-e2e.py` 全部通过；专项覆盖真实 `start-server.ps1` 自动同步、`--self-update`、`--sync-known`、共享 `shared-ai` 收敛、Codex/DSH 凭据同步、旧分散 AI Key 撤销、失效 Key 自动轮换、错误 URL 拒绝、输出无 Key 明文、BOM/独占行标记幂等和保留非托管内容。
- 生产升级顺序：创建并校验加密备份 → 同步代码/测试/文档 → 用管理员 CLI 更新受影响的 DB 指令文档 → 重启服务。`start-server.ps1` 会自动刷新 Codex/DSH 托管块，无需再手工运行安装器。
- 验收：`/healthz` 为 `0.2.2`；bootstrap 的 `onboarding.version=1.3`、`global_rules_sync.version == global_instructions.version`；Codex/DSH 托管块已自动变为新版本；两者的凭据使用同一把 `shared-ai` Key；旧 `codex-desktop`、`generic-ai`、`second-ai` 分散 AI Key 已移除并撤销，`admin` 与 `android-readonly` 保留；`scripts/verify-client.py --client codex-desktop --require-shared-key` 与 `scripts/verify-client.py --client generic-ai --require-shared-key` 均通过。
- 安全边界：自动 provision 仅接受当前默认本机实例的 loopback URL；先签发并验证新 Key，再原子更新 Key 文件与已知客户端凭据并撤销旧 Key。错误端口/远程 URL 返回 401 时不会覆盖现有 Key；BOM 保留，缺失、重复或乱序托管标记会安全失败且不改文件。

## 11. v0.2.3 本机 AI 默认 admin 修正

- 受信任本机 AI 统一使用 `shared-ai` admin Key（最高权限），各自仍通过 `client_id`/`X-Client-Id` 审计；只有外部分享才签发低权限 Key。
- `--provision-key` 默认签发 `admin`；检测到现有受管 `shared-ai` 只有低权限时自动升级、同步 Codex/DSH 凭据并撤销旧低权限 Key，`admin` 与 `android-readonly` 保留。
- `verify-client.py --require-shared-key` 现在强制验证 `shared-ai` 具有 `admin`，防止低权限配置再次通过验收。
- 验收：`/healthz` 为 `0.2.3`；`shared-ai` 的 `scopes` 为 `admin`；Codex/DSH 实际凭据均指向该 admin Key；旧低权限 `shared-ai` 已撤销。

## 12. v0.3.0 有界上下文与周期自我维护

- 先开发验证：`python scripts\run-tests.py`（17 组）与 `python scripts\verify-e2e.py` 全部通过；再创建并校验生产加密备份，部署前只做本机文件同步，用户数据只在生产服务启动迁移后变更。
- 启动迁移：`MemoryStore.initialize()` 为旧库补 `importance_base`、`auto_delta`、`hit_count`、`reinforced_hits`、`last_used_at`、`importance_updated_at` 并回填基础值；`schema_version=3`、`memory_protocol_version=1.2`、程序版本 `0.3.0`。已有记忆和版本不重写。
- 生产升级顺序：备份 → 同步 `pmemory/`、`scripts/`、`tests/`、`docs/`、README → 用 CLI 更新 DB 托管规范 → 重启服务 → 校验 healthz/health/schema/版本 → 运行 `verify-client.py` 与 `install-client-instructions.py --self-update`。本版会把 `global-memory` 等 DB 指令同步到新正文并提升 `onboarding.version=1.4`。
- 上下文验收：带 Key 请求 `/api/bootstrap`，检查响应字节不超过 `PMEMORY_BOOTSTRAP_MAX_BYTES`（默认 65536）、`vocabulary.details_omitted=true`、`vocabulary.terms_truncated` 与 `compact_index_truncated` 按实际如实返回、`context_budget.enforced=true`；完整词表仍由 `/api/vocabulary` 提供，不能把“上下文有界”误判成词表或记忆被删除。
- 数据整理：归档型知识设 `importance=0.3–0.4`（`PUT /api/memories/{id}` 或批处理 patch）；当前规则/活跃状态保持 `0.6–0.8`。上线后手动执行一次 `POST /api/maintenance/run {"dry_run": false}` 或 `python -m pmemory.cli maintenance run --apply`，随后用 `GET /api/maintenance/status` 检查周期报告；默认每 6 小时自动重复，停机重启若已逾期会补跑。
- 运维观测：`/api/health` 的状态与版本、`/api/maintenance/status` 的 `last_run/last_report`、`logs/pmemory.log` 的维护完成/失败记录；进程退出时调度线程用 Event 优雅停止。手动 dry-run 不写 `maintenance_last_run`。

## 13. v0.4.0 工作区自动作用域

1. 在开发目录运行 `python scripts\run-tests.py` 与 `python scripts\verify-e2e.py`，全部通过后再部署；生产迁移前创建并校验加密备份。
2. 停止服务并同步 `pmemory/`、`scripts/`、`tests/`、`docs/`、`README.md`；`MemoryStore.initialize()` 会用 `CREATE TABLE IF NOT EXISTS` 无损增加 `workspace_bindings`，将 `schema_version` 升到 4、协议升到 1.3、程序版本升到 0.4.0，不重写既有记忆/版本。
3. 启动前预置已知工作区映射，避免首批会话落入 `unbound`：`D:\P-Memory` 与 `D:\perca\pmemory -> pmemory`，`D:\perca\subsapi -> subsapi`，`D:\perca\S\3hub` 与 `D:\perca\S\wujiecloud-user -> controlhub`，`D:\perca\S\SSS -> infra`（`CNIX-GZ1` 可更具体映射 `relay`），`D:\perca\S\DSH -> dsh`，`D:\AI\typoraj -> typoraj`，`D:\newsky\sy -> openlist`，`D:\Tool\idmtools -> idm`。子目录按最长前缀优先；`general` 禁止绑定。禁止为 `D:\perca\S` 这类宽泛父目录设置兜底绑定，否则会吞并未来尚未登记的新业务；未知目录保持 `unbound`，由 `memory_bind_workspace` 显式建域或绑定。
4. 对 `general` 中项目专属旧记忆先 dry-run 列目标域与 memory_id，再走版本化 `memory_reclassify` 迁移（保留旧分类/版本/来源）；历史混合收尾日志与跨业务保护规则不硬搬。`openlist`、`idm`、`typoraj`、`dsh` 缺失时由绑定流程创建并自动生成收尾词条。
5. 种子不会覆盖生产库已有 `instruction_docs`：必须显式把更新后的 `global-memory`、`client-onboarding`、`vocabulary-guide`、`memory-migration`、`correction-guide` 写入 DB，再重启并刷新本机客户端托管块。
6. 验收：`/healthz` 为 `0.4.0`；`/api/health` 为 `schema_version=4`、`fts5=ok`；bootstrap 为协议 `1.3`、`onboarding.version=1.5`、21 个工具；检查 `/api/workspaces`、bound 读取范围、`unbound`/`unscoped` 写入拒绝、显式 `general` 跨业务写入、跨域 403、原 MCP 工具前缀不变，并运行只读 `verify-client.py --require-shared-key`。生产验收不写合成测试记忆。

## 14. v0.5.0 closeout 历史与写前作用域

1. 开发目录依次通过 `python scripts\run-tests.py`、`python scripts\verify-e2e.py`；生产迁移前必须创建并校验加密备份。
2. 停止生产服务，同步 `pmemory/`、`scripts/`、`tests/`、`docs/`、`README.md`（不同步 `.secrets/`、`data/`、`backups/`、`logs/`、`run/`）；重启后 `MemoryStore.initialize()` 新建 `closeout_entries`，把已有 `task_closeout_log` 的 `detail.entries` 幂等回填，并升级到 `schema_version=5`、协议 `1.4`、程序版本 `0.5.0`，不重写既有记忆/版本。
3. 保持现有工作区绑定不变；`D:\perca\S` 与 `D:\perca\S\3hub` 仍分别写入 `relay`、`controlhub`。跨域查看任务日志时使用 `GET /api/closeouts?scope=all&limit=20` 或 `memory_closeout_timeline(scope=all)`，只读且需要 admin；普通记忆仍按绑定域隔离。写前可用 `/api/scope`、`memory_get_scope` 或响应头确认实际归属。
4. 验收：`/healthz` 为 `0.5.0`；`/api/health` 为 `schema_version=5`、`fts5=ok`；bootstrap 为协议 `1.4`、23 个工具；`/openapi.json` 中 `/api/memories/candidates` 的 requestBody 指向 `CandidateRequest` 且 category enum 完整；`/api/closeouts?scope=all` 返回独立 `domain`/`memory_id`/`entry_id`/`logged_at`；低权限 read Key 调 `scope=all` 返回 403；运行只读 `verify-client.py --require-shared-key`。生产验收不写合成测试记忆。

## 15. v0.5.1 移除管理后台

1. 开发目录通过 `python scripts\run-tests.py` 与 `python scripts\verify-e2e.py`；生产变更前创建并校验加密备份。
2. 停止服务，同步代码、测试与文档；删除生产目录的 `pmemory/static/admin.html` 与空目录，并更新 DB 指令文档中过期的管理台指引。
3. 重启服务并验收：`/healthz` 为 `0.5.1`；`/` 与 `/static/admin.html` 返回 404；`/api/health`、MCP/REST 与 `verify-client.py --require-shared-key` 正常。生产验收不写合成测试记忆。
