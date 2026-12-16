# BuwuBot 公开仓库 AI 协作交接文档

> 本文档面向接入本仓库（`buwubot-public/`）进行功能开发、Bug 修复、代码审查或重构的 AI 助手与协作者。文档仅包含公开架构与工程规范，不含任何私有配置、凭据或个人数据。

## 1. 项目概览

- **定位**：本地优先的 QQ 陪伴/聊天机器人与管理后台，具备持久化任务队列、分层记忆系统、表情包管理与技能插件机制。
- **许可证**：`AGPL-3.0-or-later`（见根目录 `LICENSE`、`NOTICE`、`THIRD_PARTY.md`）。
- **技术栈**：
  - 后端：Python `>=3.12,<3.13`、FastAPI、Uvicorn、Pydantic v2、HTTPX、WebSockets、SQLite（WAL + FTS5）。
  - 前端：无构建依赖的原生 HTML / CSS / ES 模块（`src/buwubot/web/`）。
  - 包管理与工具链：`uv`（`pyproject.toml` + `uv.lock`）、`pytest`、`ruff`。

## 2. 仓库边界与配置加载机制

本仓库设计为**可脱离私有运行数据独立开发与测试**的公开代码区：

1. **外部化本地数据目录（`LOCAL_DATA_DIR`）**：
   - 启动时通过 `src/buwubot/site_config.py` 解析配置与数据目录。
   - 若设置了环境变量 `LOCAL_DATA_DIR`，程序优先从该目录加载 `.env`、`site-config.json` 与 `data/`。
   - 若**未设置 `LOCAL_DATA_DIR`**（即在本公开仓库内直接开发/测试），自动回退到 `mock/site-config.json` 与空默认配置（`runtime_enabled=False`、`qq_enabled=False`、`owner_id=""`、`persona=""`），默认进入安全等待配置状态，不连接外部 QQ 或模型网关。
2. **严禁提交私有与环境内容**：
   - 不得在源码、测试、脚本或文档中硬编码真实 API Key、Token、密码、QQ 号/群号、真实个人昵称/人设、私有服务地址或本机绝对路径（如 `C:\Users\...`、`D:\tools\...`）。
   - `.gitignore` 已拦截 `.env*`、密钥、`*.db*`、`data/`、`/runtime`、`/models`、`.venv/`、模型权重与日志；本地大体积无隐私资源（`runtime/`、`models/`）可通过零复制目录联接（Junction）挂载至仓库根目录且不纳入版本控制。
   - 协作边界：遇到必须依赖真实隐私数据才能完成的排查或整理任务时，应交给受信任的官方订阅代理处理，获取脱敏结果后再继续公开仓库开发。

## 3. 核心代码地图

| 路径 | 职责 |
| --- | --- |
| `src/buwubot/app.py` | FastAPI 应用入口、`LOCAL_DATA_DIR` 绑定、本机访问边界中间件、`/api/status` 与 `/api/site-config` |
| `src/buwubot/site_config.py` | `LOCAL_DATA_DIR`、`.env`、`site-config.json` 与 `mock/` 回退加载逻辑 |
| `src/buwubot/config.py` | Pydantic 配置模型（`Settings`、`MemoryPolicies`），公开默认值须全部保持关闭/为空 |
| `src/buwubot/store.py` | SQLite 持久化、表结构初始化与索引迁移（含 `jobs_response_parent` 等） |
| `src/buwubot/engine.py` | 主运行时引擎、任务调度（扫描/回复/记忆/闲时整理/表情包/学习） |
| `src/buwubot/coordinator.py` | 串行写入协调、幂等发送与回复历史查询 |
| `src/buwubot/models.py` | 多模型路由、流式解析、超时控制与超时冷却（统一使用 `model_timeout_seconds`） |
| `src/buwubot/memory.py` | 分层记忆读写、检索、教导规则、每日维护与终态旧 `jobs` 延迟分批清理 |
| `src/buwubot/stickers.py` | 表情包管理：`curated`（精选，豁免淘汰与重审）与 `auto`（自动收集）分区、回复候选相关性与权重排序 |
| `src/buwubot/admin.py` | 本地管理后台 REST API（配置、人格、记忆、表情包导入/分区、运行记录、技能插件） |
| `src/buwubot/web/` | 原生管理端前端（`index.html`、`app.js`、`app.css`、`icon.svg`） |
| `scripts/Manage-BuwuBot.ps1` | Windows 安装、启动、停止、状态与自启管理脚本（配合根目录 `Install.cmd` / `Start.cmd` / `Stop.cmd` / `Status.cmd`） |
| `mock/` | 无 `LOCAL_DATA_DIR` 时的中性默认配置占位 |
| `plugins/` | 内置插件源码（`skills/` 技能插件：`bilibili_video`、`web_search`、`dice`；`activities/` 活动插件：`qq`） |
| `tests/` | 完整单元与集成测试套件（含 `test_public_defaults.py`、`test_site_config.py`） |

## 4. 近期重要架构与功能基线

接手开发时请注意以下已落地的核心行为，避免回退：

1. **数据库性能与清理**：
   - `store.py` 维护 `jobs_response_parent` 索引以支撑 `Coordinator.response_history` 查询，禁止在改动查询或索引时退化为全表扫描。
   - `MemoryService.cleanup()` 保留按 `retention_days` 清空终态 `jobs.payload` 的逻辑，并对超过 `max(retention_days, 30)` 天且未被 `outgoing` 引用的终态空壳行执行分批物理删除（`JOB_PRUNE_BATCH_LIMIT = 5000`）。
2. **表情包双库与回复候选排序**：
   - `stickers` 表区分 `collection`（`curated` / `auto`）；`curated` 不计入配额、永不参与 FIFO 淘汰且跳过后台策略重审。
   - 回复选图通过 `StickerService.select_for_reply()` 进行本地轻量语境相关性打分、类别均衡与 `curated` 轻微加权（默认 `0.6`），传给模型的字段仅保留 `id`、`category`、`meaning`、`tags`。
3. **统一模型超时配置**：
   - 所有模型调用（含闲时记忆整理 `consolidate`）统一读取 `Settings.model_timeout_seconds`（前端「设置 → 模型连接」可调），每次请求显式传入超时以支持热生效，并在超时阈值 `>= 60s` 触发超时后将模型加入本轮冷却。
4. **安全公开默认值**：
   - `tests/test_public_defaults.py` 强制约束：`Settings()` 默认无身份信息、无密钥、渠道与自动运行全关，且 `Manage-BuwuBot.ps1` 不含盘符硬编码路径。

## 5. 开发、测试与独立启动

在仓库根目录执行：

```powershell
# 1. 初始化/同步开发环境（已存在 .venv 可跳过）
.\Install.cmd -Development

# 2. 静态检查与语法校验
.\.venv\Scripts\python.exe -m ruff check src tests
node --check src/buwubot/web/app.js

# 3. 运行测试（全量或按模块）
.\.venv\Scripts\python.exe -m pytest -q tests/test_public_defaults.py tests/test_site_config.py
.\.venv\Scripts\python.exe -m pytest -q

# 4. 脱离私有数据的独立安全启动（使用独立临时目录，不连接 QQ）
.\.venv\Scripts\python.exe -m buwubot.app --data-dir .\.test-run-preview --port 18765
```

## 6. 协作与提交规范

- **分支开发**：新功能或修复建议基于 `main` 切出独立功能分支开发，完成后提交清晰原子 commit。
- **验收底线**：提交前必须确保 `ruff check src tests`、`node --check src/buwubot/web/app.js` 及相关 `pytest` 全部通过，且不破坏 `test_public_defaults.py` 与 `test_site_config.py`。
- **隐私红线**：严禁向本仓库引入任何真实账号、密钥、本机路径、私人提示词或真实聊天语料；若需新增本地专有配置项，请通过 `site-config.json` 或环境变量扩展并在 `mock/` 提供中性默认值。
