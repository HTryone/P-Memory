# 加密备份、校验与恢复

## 1. 备份包含什么

备份由 `MemoryService.export_backup()` 通过 SQLite `backup` API 对当前数据库做一致性快照后加密生成，包含：

- `memories`、`versions`、`sources`、`conflicts`、`clients`、`audit_log`、`meta`
- `memory_fts` 及其触发器定义（随数据库文件一起备份）
 不包含：`.secrets/issued-keys.json`、`.secrets/backup.key`、`.env`、日志、`_research/`。

因此：

- 恢复数据库后，原来的 API Key 仍有效（只要 `issued-keys.json` 未被替换/删除）；
- 新机器灾难恢复时，必须另行保管 `issued-keys.json`（Key 元数据/哈希，丢失后需重新签发 Key）与 `backup.key`（丢失后既有加密备份无法解密）。

## 2. 备份文件格式

备份目录默认 `D:\P-Memory\backups`，每次生成：

- `pmemory-<UTC时间戳>.sqlite3.enc`：Fernet 认证加密密文；解密后是 canonical JSON，包含 `manifest` 与 `database`（SQLite 文件字节的 hex）。
- `pmemory-<UTC时间戳>.sqlite3.enc.manifest.json`：明文清单，包含格式版本、系统版本、schema 版本、数据库 SHA-256、密文 SHA-256、创建时间、`credentials_included:false`。

`manifest` 中 `database_sha256` 是解密后 SQLite 文件字节的 SHA-256；`encrypted_sha256` 是密文文件字节的 SHA-256。恢复/校验时同时验证：

1. Fernet 解密/认证成功；
2. `database_sha256` 一致；
3. 临时写入的文件可通过 SQLite `PRAGMA integrity_check` 且存在 `memories` 表。

默认保留最近 30 份加密备份及清单（`PMEMORY_BACKUP_RETENTION`）；`pre-restore-*.sqlite3` 安全副本**不自动清理**，请人工定期归档/清理。

## 3. 创建备份

### 3.1 脚本 / CLI（服务运行中也可）

```powershell
.\scripts\backup.ps1
# 等价于
python -m pmemory.cli backup create
```

### 3.2 HTTP API（需要 admin Key）

```powershell
$headers = @{ 'X-API-Key' = '<admin-key>' }
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/backup' -Headers $headers -ContentType 'application/json' -Body '{}'
```

返回示例：

```json
{
  "backup_file": "D:\\P-Memory\\backups\\pmemory-2026-12-19T...Z.sqlite3.enc",
  "manifest_file": "D:\\P-Memory\\backups\\pmemory-2026-12-19T...Z.sqlite3.enc.manifest.json",
  "database_sha256": "...",
  "encrypted_sha256": "..."
}
```

管理台“创建加密备份”按钮调用同一接口。备份/恢复期间服务会主动关闭并重建自身连接，建议在低并发时执行，不要与大批量写入并行。

## 4. 校验备份

```powershell
.\scripts\verify-backup.ps1 -File .\backups\pmemory-2026-12-19T...Z.sqlite3.enc
# 等价于
python -m pmemory.cli backup verify --file .\backups\pmemory-2026-12-19T...Z.sqlite3.enc
```

HTTP（admin）：

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/backup/verify' `
  -Headers @{ 'X-API-Key' = '<admin-key>' } -ContentType 'application/json' `
  -Body '{"file":"D:\\P-Memory\\backups\\pmemory-...sqlite3.enc"}'
```

成功时 `valid: true` 且 `integrity: "ok"`。如果 `.secrets/backup.key` 与备份不匹配或文件损坏，返回 422 `VALIDATION_ERROR`（不会覆盖当前数据库）。

## 5. 恢复备份

**恢复确认短语必须严格为 `RESTORE OVERWRITE`。** 恢复前建议先验证备份并保留当前数据库/Key 的另一份副本。

### 5.1 服务运行中（推荐，在线恢复）

管理员调用 `POST /api/backup/restore` 或使用管理台“恢复备份”：

```json
{
  "file": "D:\\P-Memory\\backups\\pmemory-2026-12-19T...Z.sqlite3.enc",
  "confirm_phrase": "RESTORE OVERWRITE"
}
```

执行顺序：

1. 校验路径必须位于 `PMEMORY_BACKUP_DIR` 内、解密、校验 SHA-256、验证 `memories` 表与 `PRAGMA integrity_check`；
2. 通过 `VACUUM INTO` 创建 `backups/pre-restore-<UTC时间戳>.sqlite3` 安全副本（这是当前数据库的明文完整副本，请妥善保管）；
3. 关闭本服务所有线程的 SQLite 连接（generation 递增，后续请求自动重连）；
4. 用 SQLite `backup` API 把解密后的数据库页写回 `data/pmemory.sqlite3`（保留 WAL/SHM 一致性，不直接删除正在使用的文件）；
5. 重新执行 schema/meta 初始化，返回 `restored_from`、`restored_database_sha256`、`safety_backup`、`restart_required:false`；服务随后追加 `backup.restore` 审计记录。

恢复后建议立即：`GET /api/health` 确认 `healthy`/`fts5=ok`，用 `memory_search` 抽查一条记忆，并检查 `versions` 是否与备份时间点一致。

### 5.2 服务停止后（离线 CLI / 脚本）

```powershell
.\scripts\stop-server.ps1
.\scripts\restore-backup.ps1 -File .\backups\pmemory-2026-12-19T...Z.sqlite3.enc
.\scripts\start-server.ps1
```

`restore-backup.ps1` 会检查端口 `8787` 是否仍有监听，若有则拒绝执行；等价 CLI：

```powershell
python -m pmemory.cli backup restore --file .\backups\pmemory-...sqlite3.enc --confirm-phrase "RESTORE OVERWRITE"
```

离线 CLI 恢复同样会先生成 `pre-restore-*.sqlite3` 安全副本并通过 SQLite backup API 写回目标库。

## 6. 灾难恢复（新机器 / 数据库损坏）

1. 安装 Python 3.10+ 与 `requirements.txt` 依赖，复制项目代码。
2. 把离线保管的 `.secrets/backup.key` 放回 `D:\P-Memory\.secrets\backup.key`。
3. 把加密备份（及可选 `issued-keys.json`）放回项目：
   - 若 `issued-keys.json` 保留：原 Key 继续有效；
   - 若只保留备份文件：启动后执行 `python -m pmemory.cli init --label local-admin`（空 `issued-keys.json` 时会初始化新库和 admin Key；随后立即恢复备份，使用新签发的 Key 访问恢复后的记忆）。
4. 把备份文件放到 `backups/` 内，执行：

   ```powershell
   python -m pmemory.cli backup verify --file .\backups\<backup>.sqlite3.enc
   python -m pmemory.cli backup restore --file .\backups\<backup>.sqlite3.enc --confirm-phrase "RESTORE OVERWRITE"
   .\scripts\start-server.ps1
   ```

5. 检查 `/healthz`、`/api/health`、`bootstrap`、一条已知记忆及 `history`。

重要：`backup.key` 是解密备份的唯一密钥；丢失后无法通过本项目恢复加密备份。请把 `backup.key` 与备份文件分开离线保存（例如密码管理器 + 另一块离线介质）。更换 `backup.key` 会让旧备份无法解密，除非保留旧密钥并手工解密迁移。

## 7. 定时备份

服务本身不内置调度器；可用 Windows 任务计划程序每天运行 `scripts\backup.ps1`，例如（管理员 PowerShell 中按实际路径调整）：

```powershell
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
  -Argument '-NoProfile -ExecutionPolicy Bypass -File "D:\P-Memory\scripts\backup.ps1"'
$trigger = New-ScheduledTaskTrigger -Daily -At 03:30
Register-ScheduledTask -TaskName 'PMemory Backup' -Action $action -Trigger $trigger -Description 'Daily encrypted P-Memory backup'
```

默认未创建该计划任务；请确认任务账户对 `.secrets/` 与 `backups/` 有读写权限，并定期把加密备份与 `backup.key` 复制到离线位置。
