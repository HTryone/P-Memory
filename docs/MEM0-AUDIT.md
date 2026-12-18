# Mem0 官方项目审计报告（阶段一）

审计日期：2026-12-19（本地审计快照）；GitHub 版本信息核对日期：2026-12-16。

## 1. 审计对象与方法

- 官方仓库：`https://github.com/mem0ai/mem0`（`mem0ai/mem0`）
- 许可证：Apache-2.0（`_research/mem0-2.2.1/LICENSE`，`pyproject.toml` 中 `license = "Apache-2.0"`）
- 审计快照：`_research/mem0-2.2.1/`（由官方 Python 发布标签 `v2.2.1` 源码包解压，`pyproject.toml` 版本 `2.2.1`）
- 版本事实：审计时最新 Python 发布标签为 `v2.2.1`，对应 tag commit `94c3fe9f238f3dbf29c9ce98643bd71eb13077cd`；`main` 最新提交为 `01e71093f862b7a76d83384433f7be3a955da06e`（2026-12-16）
- 审计方式：静态阅读官方源码、部署配置与文档，并在当前主机核对可运行条件；没有安装或运行 Mem0 服务，没有导入任何真实个人数据
- 当前主机：Windows 11（10.0.26200），Python 3.14.3，SQLite 3.50.4（FTS5 可用）；未安装 Docker/WSL

说明：GitHub 的 tag/main 提交信息来自审计时的查询结果；本地 `_research/mem0-2.2.1/` 是可离线复核的 v2.2.1 源码快照，不参与 P-Memory 运行。

## 2. Mem0 自托管版实际组成

| 项目 | 审计发现 | 证据 |
| --- | --- | --- |
| 许可证 | Apache-2.0 | `LICENSE`、`pyproject.toml` |
| Python 版本要求 | `>=3.10,<4.0` | `pyproject.toml` |
| 官方自托管部署 | Docker Compose：Mem0 FastAPI + PostgreSQL `pgvector/pgvector:pg17` + Next.js Dashboard | `server/docker-compose.yaml`、`server/README.md` |
| 必需外部配置 | 快速开始要求至少设置 `POSTGRES_PASSWORD` 和 `OPENAI_API_KEY`；默认 `MEM0_TELEMETRY=true` | `server/README.md`、`server/docker-compose.yaml` |
| 认证 | Dashboard JWT 登录/刷新；每用户 API Key（哈希存储、可撤销）；`ADMIN_API_KEY` 或 admin 角色可执行管理操作 | `server/auth.py`、`server/routers/api_keys.py`、`server/routers/auth.py`、`server/models.py` |
| REST 能力 | `/memories` 增查改删、`/search`、`/memories/{id}/history`、`/reset`、`/configure`、`/entities`、`/api-keys`、请求日志 | `server/main.py`、`server/routers/*.py` |
| 管理台 | 请求日志、记忆浏览、实体列表、API Key、运行时 LLM/embedder 配置、账户设置 | `server/README.md`、`server/dashboard/` |
| 历史记录 | SDK 用 SQLite history 库记录 ADD/UPDATE/DELETE 等事件；自托管 server 暴露 history 接口 | `mem0/memory/main.py`（`history`、`add_history`）、`server/main.py` |
| 检索 | 以向量存储/embedder 为主，支持多种向量库与可选 reranker；未提供经验证的中文全文分词索引 | `mem0/vector_stores/*`、`docs/components/vectordbs/*`、`server/main.py` |
| MCP | `server/` 自托管 FastAPI 服务内未发现 MCP 端点；MCP 实现位于 `integrations/*-plugin`、`cli/*` 等编辑器/代理插件中 | `rg "mcp\|MCP" server/` 无结果；`integrations/*/core/mcp_server.py` |
| 遥测 | 默认开启（`MEM0_TELEMETRY=true`），源码含 telemetry 相关实现 | `server/docker-compose.yaml`、`server/telemetry.py` |

## 3. 对照需求逐项评估

| 需求 | Mem0 自托管版实际情况 | 结论 |
| --- | --- | --- |
| 不依赖本地 LLM | 不强制 Ollama，但检索/抽取依赖 embedder 与 LLM；快速开始需要 `OPENAI_API_KEY`，可用云端模型 | 基本符合，但强依赖外部云模型/向量服务 |
| 基础关键词搜索不依赖模型 | 自托管 server 的 `/search` 通过 Mem0 记忆实例执行，核心是向量检索；未提供经过验证的中文分词 FTS | 不满足“中文关键词准确检索”的验收标准 |
| Compact/Detailed/原始证据三层 | 记忆主要为文本 + metadata；没有强制的类型化 `compact_text`/`detail`/不可变原始来源归档 | 不满足 |
| FACT/PREFERENCE/GOAL/INFERENCE/UNKNOWN | 提示词与分类有事实/偏好等概念，但数据模型没有强制 type 分层，也没有“低置信度 FACT 不得自动成为事实”的入库约束 | 不满足 |
| 分类体系 | 依赖 `user_id`/`agent_id`/`run_id` 与自定义 metadata，没有内置需求中的 17 类分类目录 | 不满足 |
| 首次接入自动初始化协议 | 有 Dashboard 注册/登录、`/setup-status`、`make bootstrap` 创建管理员和首个 API Key；但没有面向 AI 客户端的 `memory_bootstrap`/`memory_register_client` 协议、客户端能力注册与读取规则分发 | 部分满足（管理员引导≠AI 客户端接入协议） |
| 14 个 MCP 工具 | 自托管 server 未内置；插件侧 MCP 工具集与需求不同，且不是本地自托管服务的一部分 | 不满足（需自带适配层） |
| 版本快照与回滚 | 有历史事件记录，但没有“恢复指定历史版本”的 API/工作流，也没有每条记忆不可变完整快照、原因、执行 Key/client 的统一审计 | 部分满足（有历史，缺可靠回滚与管理闭环） |
| 合并/去重/冲突工作流 | 由 LLM 决定 ADD/UPDATE/DELETE/NOOP；没有显式的重复合并、OPEN 冲突、管理员 accept/reject 工作流 | 不满足 |
| 原始来源不可变归档 | 没有独立 `sources` 表/内容 SHA-256/来源只读归档；记忆变更可能伴随原文本变化 | 不满足 |
| 读写权限分离 | API Key 属于某个用户（admin/user 角色），没有 `read` / `write_candidate` / `admin` 的接口级 scope 分离 | 不满足 |
| 操作日志 | 有请求日志（method/path/status/latency/auth_type）与历史记录 | 基本满足请求级日志，但非需求定义的业务审计格式 |
| 备份/恢复 | 官方 Compose 使用 Postgres volume；文档未提供内置加密备份/校验/恢复工作流 | 不满足开箱即用的加密备份恢复 |
| Windows 11 本机部署 | 官方快速开始是 Docker Compose + Postgres + Dashboard；当前主机没有 Docker/WSL | 部署门槛高，未在本机验证 |

## 4. 为什么没有直接部署 Mem0 作为主账本

1. **核心验收项缺口**：即使成功启动 Mem0 自托管版，也仍需自行补齐中文 FTS、类型分层、来源归档、冲突/合并/回滚、读写 scope、AI 客户端 bootstrap 协议与加密备份恢复；这些不是简单配置能开启的开关。
2. **部署依赖不符合当前主机**：官方自托管栈需要 Docker Compose、Postgres/pgvector、Dashboard 与云端 LLM/embedder Key；当前 Windows 11 主机没有 Docker/WSL。即使改为裸机部署，也还要安装并维护 Python 3.12 兼容依赖、Postgres 与独立前端，运维面显著更大。
3. **数据主权与长期可维护性**：本机 SQLite 单文件、零外部服务、FTS5 内建、版本与来源同库事务更新，更适合作为个人长期记忆主账本；未来若需要向量语义检索，可作为 P-Memory 的可选检索后端增量加入，而不替换主账本。
4. **没有复用 Mem0 代码**：P-Memory 为独立实现，未复制 Mem0 源码；Mem0 源码仅保留在 `_research/` 作为审计证据，已被 `.gitignore` 排除。

## 5. 结论

Mem0 是成熟的 AI 记忆 SDK/平台，但官方自托管版解决的是“向量记忆 + 用户/API Key + Dashboard + 运行时配置”，并不等价于本项目要求的“可审计、类型分层、中文全文关键词、原始证据不可变、可回滚、冲突可裁决、跨 AI 初始化协议”的完整个人记忆系统。按“先评估扩展、不要立即重写”的要求，上述缺口分布在其数据模型、检索层、权限层与工作流层，扩展成本与重写核心相当，且会引入 Docker/Postgres/外部模型依赖；因此决定不将 Mem0 作为主账本，而实现可独立验证的 P-Memory，并把 Mem0 审计快照保留为可复核证据。
