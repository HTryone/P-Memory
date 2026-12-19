# 尚未实现的功能与已知限制（v0.4.0）

本清单记录当前边界，避免把设计目标当成已交付能力。

## 远程访问与安全

- 默认只监听 `127.0.0.1:8787`；未内置公网级 TLS 终止、证书申请/续期，远程访问需配置 uvicorn TLS 或 Caddy/Nginx/隧道。
- 真实 Android / 公网 VPS 访问未实测；需要额外配置防火墙、证书与反向代理。
- 单用户单库（`library_personal_001`）。工作区作用域防止跨业务误读误写，但不是强安全 ACL：持有 Key 的调用者可省略工作区或发显式域覆盖；按 Key 绑定允许域权限的强隔离尚未实现。
- 主数据库、来源正文、`.secrets/client-keys.txt` 为本地明文文件，依赖 Windows 账户权限/磁盘加密；只有备份文件加密。
- 限流为进程内内存实现，重启清零；认证失败限流信任 `X-Forwarded-For`，不可将后端端口直接暴露给不可信客户端。
- 审计日志与历史在同一个 SQLite 中，非防篡改 WORM；普通成功读取不逐条审计。
- 管理台通过 API Key 操作，无独立登录、2FA、CSRF 会话；Key 仅保存在页面内存。
- 客户端注册为自报身份，不是硬件绑定或远程证明。

## 记忆与检索

- 无内置云端 LLM 抽取/自动摘要流水线；由接入 AI 判断并调用 `memory_add_candidate`，自动提取效果取决于客户端遵循。重复合并与 importance 演化由服务端规则完成，不做语义重写。
- 仅关键词全文检索（中文单字 + 二元组、英文 token/前缀），不是语义/向量检索；同义改写、跨语言长问句可能召回不足。
- 自动冲突判定覆盖同 `domain + entity + category + key` 的强弱证据；跨 key 的语义矛盾仍不自动裁决。
- 自动合并仅在知识类目内处理归一化完全重复或字符 bigram 高相似文本（默认 0.86）；不做向量聚类，短值、日志、待办与运行时状态不自动合并。
- bootstrap 的 `compact_index` 默认最多 100 条且按约 8000 字节预算截断；超出时 `compact_index_truncated=true`，需用 `memory_search` 或显式 `memory_get_recent` 获取更多。完整词表定义/示例也不进默认上下文。
- 触发写入/纠错规则依赖客户端实际调用工具；服务端无法强制验证 AI 是否遵守。

## 数据与删除

- 默认逻辑删除，`hard=true` 可彻底删除，但 SQLite 空闲页、WAL 或旧备份可能残留字节，不是法证级擦除。
- 来源为只读明文，读取按工作区作用域过滤；无工作区兼容调用或显式域覆盖仍依赖持有 `read` Key 的调用者自律；`redacted` 仅为标记，不自动脱敏内容。
- 历史版本有 `snapshot_sha256`，但无外部签名链/锚定。
- 周期 importance 演化只调整有效值与审计报告，不逐次生成记忆版本；人工 `importance_base` 不会被自动改写。后台线程是单进程内调度器，多实例同时部署仍依赖 SQLite 写锁，不会提供分布式租约。
- 恢复整库覆盖到备份时间点，不支持单条恢复、PITR 或增量备份；`pre-restore-*.sqlite3` 为明文安全副本且不自动清理。
- `last_sync_at` 是 `MAX(updated_at)`，不是增量同步游标。

## DB 指令文档

- 指令文档正文支持 `{{client_id}}` 占位符；`GET /api/instructions/{doc_key}` 同时返回渲染后 `text` 与原始 `template`，编辑时请使用 `template`。
- 修改指令文档需要 `admin` Scope；普通客户端只读。更新后客户端需重新 bootstrap 或重新运行全局安装脚本才能看到最新全局内容。
- 仓库不再保留重复客户端规范文档，但 DB 指令文档依赖生产数据库备份；恢复旧备份会回退指令文档到备份时版本。
- 全局规则文件中的托管块是安装时快照；记忆库正文更新后需重跑 `scripts\install-client-instructions.py`（或依赖每会话 bootstrap 获取最新规则）。

## MCP 与运维

- MCP 共 21 个工具；删除、批量修改、冲突裁决、Key/备份/索引管理仍主要走 REST/管理台/CLI。
- HTTP MCP 为 JSON-RPC POST 适配器，不支持 SSE、resources/prompts 等全部 MCP 能力；推荐 `python -m pmemory.mcp_stdio`。
- stdio 桥接当前依赖 `--workspace` / `PMEMORY_WORKSPACE` / 进程真实 cwd，不处理动态 MCP `roots/list`；固定 cwd 或共享连接必须每次传绝对 `workspace`。路径为词法规范化与大小写归一，不解析 symlink/junction 的目标别名。
- 无内置定时备份/异地复制/告警；`backup.key` 与 `issued-keys.json` 不在数据库备份中，需离线单独保存。
- 单进程 SQLite WAL 架构，不支持多实例水平扩展、读写分离或高可用；未做数十万条/长期高并发压力测试。
- 未在真实第三方桌面 AI 客户端中完成全部 GUI 配置实测；协议层已用独立 MCP stdio 进程验证跨客户端共享。
