# 加密备份、校验与恢复（纯 Go）

备份由原生 Go 服务或 `pmemory-go.exe backup` 通过 SQLite 一致性快照生成，使用 Fernet 认证加密，并由 SHA-256 与 SQLite `integrity_check` 双重校验。

## 1. 备份包含什么

备份包含 SQLite 数据库中的全部业务表：`memories`、`versions`、`sources`、`conflicts`、`closeout_entries`、`closeout_entries_fts`、`memory_fts` 及触发器、`usage_events`、`evolution_ledger`、`credentials`（正文仍是 Fernet 密文）、词表、工作区绑定、`instruction_docs`、`instruction_doc_versions`、`clients`、`audit_log`、`meta`。

不包含：`.secrets/issued-keys.json`、`.secrets/backup.key`、`.secrets/credentials.key`、`.env`、日志、`run/`。

因此：

- 恢复数据库后原 API Key 仍有效（`issued-keys.json` 未被替换/删除时）；
- `credentials` 表随数据库备份，但恢复后 reveal 必须使用原始 `.secrets/credentials.key`；
- 新机器灾难恢复必须另行保管 `issued-keys.json`、`backup.key` 与 `credentials.key`，三者都要与备份分开离线保存。

## 2. 备份文件格式

备份目录默认 `D:\P-Memory\backups`，每次生成：

- `pmemory-<UTC时间戳>.sqlite3.enc`：Fernet 认证加密密文；解密后是 canonical JSON，包含 `manifest` 与 `database`（SQLite 文件字节 hex）。
- `pmemory-<UTC时间戳>.sqlite3.enc.manifest.json`：明文清单，包含格式版本、系统版本、schema 版本、`database_sha256`、`encrypted_sha256`、创建时间，以及 `include_secrets`、`credential_count`、`credentials_included`、`credentials_encrypted:true`、`credential_master_key_included:false`、`restore_requires_original_credential_key:true`。

`database_sha256` 是解密后 SQLite 文件字节的 SHA-256；`encrypted_sha256` 是密文文件字节的 SHA-256。校验时同时验证：

1. Fernet 解密/认证成功；
2. `database_sha256` 一致；
3. 临时写入的文件通过 SQLite `PRAGMA integrity_check` 且存在 `memories` 表。

默认保留最近 30 份加密备份及清单（`--backup-retention` / `PMEMORY_BACKUP_RETENTION`）；`pre-restore-*.sqlite3` 安全副本不自动清理，请人工定期归档/清理。

## 3. 创建备份

```powershell
cd D:\P-Memory
.\scripts\backup.ps1
# 等价 CLI
.\bin\pmemory-go.exe backup create --root D:\P-Memory
```

HTTP API（需要 admin Key）：

```powershell
$headers = @{ 'X-API-Key' = '<admin-key>' }
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/backup' -Headers $headers -ContentType 'application/json' -Body '{}'
```

返回示例：

```json
{
  "backup_file": "D:\\P-Memory\\backups\\pmemory-2026-12-21T...Z.sqlite3.enc",
  "manifest_file": "D:\\P-Memory\\backups\\pmemory-2026-12-21T...Z.sqlite3.enc.manifest.json",
  "database_sha256": "...",
  "encrypted_sha256": "..."
}
```

备份/恢复期间建议低并发执行，避免与大批量写入并行。备份也支持 `backup list --root D:\P-Memory` 或 `GET /api/backups`（admin）。

## 4. 校验备份

```powershell
.\scripts\verify-backup.ps1 -File .\backups\pmemory-2026-12-21T...Z.sqlite3.enc
# 等价 CLI
.\bin\pmemory-go.exe backup verify --root D:\P-Memory --file .\backups\pmemory-2026-12-21T...Z.sqlite3.enc
```

HTTP（admin）：

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/backup/verify' `
  -Headers @{ 'X-API-Key' = '<admin-key>' } -ContentType 'application/json' `
  -Body '{"file":"D:\\P-Memory\\backups\\pmemory-...sqlite3.enc"}'
```

成功时 `valid: true` 且 `integrity: "ok"`。`.secrets/backup.key` 不匹配或文件损坏时返回 422 `VALIDATION_ERROR`，不会覆盖当前数据库。

## 5. 恢复备份

**恢复确认短语必须严格为 `RESTORE OVERWRITE`。** 恢复前先验证备份，并保留当前数据库与 `.secrets/` 的另一份副本。

### 5.1 服务运行中（在线恢复）

管理员调用 `POST /api/backup/restore`：

```json
{
  "file": "D:\\P-Memory\\backups\\pmemory-2026-12-21T...Z.sqlite3.enc",
  "confirm_phrase": "RESTORE OVERWRITE"
}
```

执行顺序：

1. 校验路径位于 `PMEMORY_BACKUP_DIR` 内、解密、校验 SHA-256、验证 `memories` 表与 `PRAGMA integrity_check`；
2. 通过 `VACUUM INTO` 创建 `backups/pre-restore-<UTC时间戳>.sqlite3` 安全副本；
3. 用 SQLite backup API 把解密后的数据库页写回 `data/pmemory.sqlite3`；
4. 重新执行 reconcile 与凭据扫描：`ReconcileForgottenCredentials()` + `ScanCredentials("", nil)`，结果写入 `credential_reconcile` 与 `credential_scan`；
5. 返回 `restored_from`、`restored_database_sha256`、`safety_backup` 等字段并写入 `backup.restore` 审计。

恢复后建议立即检查 `GET /api/health`（`fts5=ok`）、`memory_search` 抽查与 `versions` 数量；如有凭据，确认原始 `credentials.key` 在原位并用 `memory_scan_credentials` 检查剩余明文扫描计数。

### 5.2 服务停止后（离线 CLI / 脚本）

```powershell
.\scripts\stop-server.ps1
.\scripts\restore-backup.ps1 -File .\backups\pmemory-2026-12-21T...Z.sqlite3.enc
.\scripts\start-server.ps1
```

`restore-backup.ps1` 会检查端口 `8787` 是否有监听，有则拒绝执行；等价 CLI：

```powershell
.\bin\pmemory-go.exe backup restore --root D:\P-Memory `
  --file .\backups\pmemory-2026-12-21T...Z.sqlite3.enc --confirm-phrase "RESTORE OVERWRITE"
```

离线恢复同样先生成 `pre-restore-*.sqlite3` 安全副本，恢复后执行 tombstone reconcile 与凭据扫描。

## 6. 灾难恢复（新机器 / 数据库损坏）

1. 复制 `D:\P-Memory` 的程序文件（`bin\pmemory-go.exe`、`scripts\`、`docs\`），无需安装任何解释器或依赖。
2. 放回离线保管的 `.secrets\backup.key`；如果备份 `credential_count > 0`，同时放回原始 `.secrets\credentials.key`。
3. 放回 `.secrets\issued-keys.json`（保留时原 Key 继续有效）；若丢失，启动后运行 `install-client --sync-known --provision-key` 重新签发本机共享 AI Key 并更新 `client-keys.txt`。
4. 把加密备份放入 `backups\`，执行：

```powershell
.\bin\pmemory-go.exe backup verify --root D:\P-Memory --file .\backups\<backup>.sqlite3.enc
.\scripts\stop-server.ps1
.\bin\pmemory-go.exe backup restore --root D:\P-Memory --file .\backups\<backup>.sqlite3.enc --confirm-phrase "RESTORE OVERWRITE"
.\scripts\start-server.ps1
```

5. 检查 `/healthz`、`/api/health`、`/api/bootstrap`、一条已知记忆及 `history`。

重要：`backup.key` 是解密备份的唯一密钥，丢失后无法恢复加密备份。`credentials.key` 是解密备份内凭据表的唯一密钥，丢失或更换后旧凭据无法 reveal/rotate/forget。请将 `backup.key`、`credentials.key` 与备份文件分开离线保存。更换 `credentials.key` 使用 `POST /api/credentials/reencrypt` 以旧密钥重加密到新密钥文件，再原子切换配置并重启服务。
