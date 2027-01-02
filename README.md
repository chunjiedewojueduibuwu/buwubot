# BuwuBot

BuwuBot 是一个运行在本机的 QQ AI 聊天与分层记忆框架。你可以为其配置独立角色，通过 OneBot 11 接入程序收发授权会话消息，并使用兼容 OpenAI 接口的模型服务完成对话、图片理解、情绪感受维护和记忆整理。

首次启动时使用通用占位名称 `AI助手`，人设、账号、密钥和记忆均为空，本体运行（`runtime_enabled`）、QQ 聊天（`qq_enabled`）、作息休眠（`routine_enabled`）与闲时学习（`learning_enabled`）默认全部关闭。项目版本为 `0.1.0`，采用 [AGPL-3.0-or-later](LICENSE) 许可，第三方署名见 [NOTICE](NOTICE)。

## 核心功能

- **QQ 聊天接入**：支持授权群聊与私聊、引用回复与引用链追溯、合并转发读取、多图分批理解、群内非定向话题延迟观察，以及默认关闭的主动私聊主号与作息暂停。
- **分层记忆与情绪**：维护固定核心人设、可成长核心记忆、滚动动态上下文、近期与长期事实记忆，以及按角色保存的长期情绪感受和当前心情；基于 SQLite 保存关系图谱，支持按需启用本地或外部向量检索。
- **持久任务与安全提交**：后台整理、事实版本核对、记忆关联与任务中断恢复均经持久化队列调度，实际发送与正式记忆写入统一由协调器串行提交。
- **插件扩展**支持管理活动、工具和能力。活动可接入外部会话或发起自主任务，工具提供模型调用和直通指令，能力可增强聊天处理流程。
- **本机 Web 管理页**提供运行概览、本地聊天、人格、记忆、成员、设置、运行记录和插件管理。安装活动后可从侧栏打开各自的设置页。启用表情包库后侧栏会显示图库入口。

角色成长完全通过外部记忆与核心条目演进实现，不会训练或修改模型权重。所有群聊与私聊消息、合并转发内容、网页正文和视频字幕均作为不可信外部材料处理，不能越权修改核心人设、密钥或系统设置。工具和能力插件作为本机可执行代码运行，进程隔离仅用于故障边界，不构成安全沙箱，请只安装可信来源的插件包。

## 运行环境与外部准备

项目推荐在 Windows 10/11（PowerShell）运行，Python 版本严格要求 **`>=3.12,<3.13`**。仓库源码不含 Python 运行时、QQ 客户端、接入程序或模型服务，首次安装依赖需联网拉取 `uv.lock` 锁定的包。

开始部署前请先准备以下外部组件：

| 组件 | 说明与要求 |
|---|---|
| Python 3.12 | 从 [Python 官网](https://www.python.org/downloads/windows/) 安装 Windows 版 Python 3.12（勾选安装 Python Launcher），在终端执行 `py -3.12 --version` 确认可用 |
| 模型服务 | 提供兼容 OpenAI `/chat/completions`（含 JSON 模式与流式输出）的网关、API 密钥和准确模型名；主意识模型须为 DeepSeek 系列（名称含 `deepseek`），辅助模型用于视觉与辅助判断，如处理图片或视频画面需支持图片输入 |
| QQ 与 OneBot 接入 | 自行登录机器人 QQ，并配置 NapCat 或 SnowLuma 开启 OneBot 11 HTTP API 与正向 WebSocket 服务，消息上报格式务必设为**数组（Array）** |

> 外部服务账号、QQ 扫码验证与合规责任由部署者自行承担。

## 快速开始

以下命令均在项目根目录（包含 `Install.cmd` 与 `pyproject.toml`）的 PowerShell 中执行。

### 1. 安装运行环境

双击 `Install.cmd` 或在 PowerShell 中运行：

```powershell
.\Install.cmd
```

安装脚本会在项目目录内生成 `.bootstrap`（固定版本 `uv`）与 `.venv`，不会污染系统全局 Python 环境。更多安装参数（如开发依赖或本地向量模型）见[安装、更新与回退](docs/INSTALL_UPDATE.md)。

### 2. 启动本机管理服务

```powershell
.\Start.cmd
```

服务默认监听 `http://127.0.0.1:8765/`，启动后本体和 QQ 通道仍保持关闭。

如用于长期运行，建议从首次启动起即通过 `-DataDir` 将数据保存在源码目录之外的独立路径，后续启停始终传入同一绝对路径：

```powershell
.\Start.cmd -DataDir "C:\BuwuBotData\data"
```

需要更换监听端口时可追加 `-Port 8766`。注意：直接双击 `Start.cmd` 会默认使用当前仓库下的 `data` 目录，不会记住命令行曾经指定的自定义路径。

### 3. 配置人格与模型连接

打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/) 完成基础设置：

1. 进入 **`人格`**：填写 `角色名称`、`机器人称呼`（逗号分隔）与 `固定核心人设`，点击 `保存人格`。这里也可以新建或切换不同角色档案。
2. 进入 **`设置` → `模型连接`**：
   - `默认模型服务地址`：填写网关 API 基地址（程序会自动拼接 `/chat/completions`），例如 `https://api.example.com/v1`，不要重复填入 `/chat/completions`。
   - `默认服务密钥`：填写你的 API 密钥（如 `your-api-key`）；仅本机无鉴权网关可填占位值。保存时留空表示沿用已存密钥。
   - `默认主模型 / 聊天备用模型`：填写网关支持的 DeepSeek 模型名称（必须包含 `deepseek`）。主意识模型负责对话回复、规划、记忆采纳、检索与闲时学习。
   - 可选配置独立的 `聊天首选服务地址`、`聊天首选服务密钥` 与通用/闲聊首选模型；首选网关不可用时会自动退避并回退到默认主模型。
   - `后台辅助模型` 与 `独立复核模型`：填写网关实际支持视觉或文本审核的模型名；`启用辅助对话核对` 可按需开启。
   - 修改配置后点击右上角 `保存配置`（暂不勾选 `允许运行`，先完成 QQ 配置）。

### 4. 配置 QQ 接入并启用运行

1. 进入左侧 **`活动范围 → QQ 聊天`**：
   - 在 **`内部设置`** 标签页选择 `QQ 接入程序`（NapCat 或 SnowLuma），填入 `机器人 QQ 号`、`主号 QQ`（可选，例如 `123456`）、`接入服务地址`（默认 `http://127.0.0.1:3000`）、`实时事件推送地址`（默认 `ws://127.0.0.1:3001`）以及两者对应的访问令牌（建议为本机 OneBot 接口设置强随机令牌，例如 `your-onebot-token`；未单独填写推送令牌时默认复用服务访问令牌）。
   - SnowLuma 的 `自动恢复 SnowLuma 连接` 默认关闭；如需开启，须指向已完成初始化且仅监听本机回环 HTTP、关闭全局自动加载的目录并填写控制台密码。
   - 如需语音回复，请先安装并启用「语音合成」，再在「连接与回复 → 消息回复」中选择[语音策略](plugins/activities/qq/README.md)。默认关闭，可选按明确请求发送或自动发送短回复。
   - 核对无误后勾选 `启用 QQ 聊天` 并保存。
   - 切回 **`会话授权`** 标签页，添加允许收发的群号（如 `654321`）或私聊 QQ 号。若填入了 `主号 QQ`，需在此页面单独点击 `允许` 才会开放主号私聊。
2. 返回 **`设置` → `本体运行与心跳`**：勾选 `允许运行` 并保存配置。
3. 在 **`运行概览`** 确认运行状态、模型状态与 QQ 连接状态正常，随后在已授权群聊中 `@机器人` 或在授权私聊中发消息测试，并在 **`运行记录`** 查看决定与后台任务执行情况。

## 日常启停与开机自启

使用同一个 `-DataDir` 执行日常状态查看、停止与重启：

```powershell
.\Status.cmd -DataDir "C:\BuwuBotData\data"
.\Stop.cmd -DataDir "C:\BuwuBotData\data"
.\Start.cmd -DataDir "C:\BuwuBotData\data"
```

关闭浏览器不会停止后台进程。管理页中的 `允许运行` 开关只控制机器人是否处理任务和响应对话，`Stop.cmd` 则会停止整个管理服务。已保存的配置与停启用状态会持久保留，重启不会重置。

注册与取消 Windows 当前用户登录后自动启动（不会修改 Windows 自动登录，也不会替你启动外部 QQ 客户端或模型网关）：

```powershell
# 注册自启动
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Manage-BuwuBot.ps1 -Action EnableAutostart -DataDir "C:\BuwuBotData\data"

# 取消自启动（不停止正在运行的服务）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Manage-BuwuBot.ps1 -Action DisableAutostart -DataDir "C:\BuwuBotData\data"
```

## 可选功能与插件

### 打包与安装

在项目根目录执行打包脚本。

```powershell
.\.venv\Scripts\python.exe scripts\package_skills.py
```

在「插件 → 工具 / 能力 / 活动」中，分别上传 `dist/skills/` 下的工具包、`dist/capabilities/` 下的能力包与 `dist/activities/` 下的活动包（共 10 个内置包，单包上限为 8 MiB）。新安装的插件默认停用。若旧库保存了 `learning_enabled=true`，手动安装[自主学习](plugins/activities/learning/README.md)后会恢复该启用设置；未安装该活动时不会执行学习任务。已安装的 QQ 活动沿用原有的 `qq_enabled` 开关。

- **工具（4 个）**
  - [B 站视频读取](plugins/skills/bilibili_video/README.md)（`bilibili_video`）：可独立读取公开字幕，不访问评论、弹幕或私信，也不会开启自主学习。画面采样需启用视觉理解，音轨转写需启用语音识别，两项功能均需要服务环境 `PATH` 中的 `ffmpeg` 和 `ffprobe`。
  - [群内骰娘](plugins/skills/dice/README.md)（`dice`）：支持 `.r` / `.rd` / `.ra` / `.rh` 等标准指令实时直通回复（断线不补回），并支持自然语言聊天调用掷骰。
  - [生图与视频](plugins/skills/media_gen/README.md)（`media_gen`）：支持通过 `.img` / `.vid` 等直通指令或自然语言工具调用生成图片和视频，支持附带或引用原图作为参考。
  - [搜索与网页读取](plugins/skills/web_search/README.md)（`web_search`）：基于公开搜索 RSS 与静态网页提取，无需搜索密钥；不支持需要登录、验证码、动态渲染或 PDF 的页面。
- **能力（4 个）**
  - [视觉理解](plugins/capabilities/vision/README.md)（`vision`）：提供 `vision.understand` v1，为聊天来图、合并转发和视频画面提供识图能力。可单独设置多模态模型、接口地址和密钥。模型名留空时沿用后台辅助模型，后台辅助模型也留空则使用主模型；地址和密钥分别默认复用主模型配置，只填写地址会将主模型密钥发送到该网关。
  - [语音识别](plugins/capabilities/asr/README.md)（`asr`）：提供 `audio.transcribe` v1，通过独立的本地 Whisper 环境转写音频。运行 `scripts/Prepare-VideoAudio.ps1` 准备环境后，将输出的 Python 路径与模型目录填入「语音识别」设置并启用；升级前可先记下旧版路径直接复用。
  - [语音合成](plugins/capabilities/voice_tts/README.md)（`voice_tts`）：提供 `audio.synthesize` v1，负责通用语音合成能力本身——支持云端与本地 TTS 服务（含 OpenAI 兼容、IndexTTS2 情绪联动、Fish Audio / Fish-Speech、GPT-SoVITS），支持设置页试听、本机 `/unload` 释放显存，以及本地聊天助手回复的按需「语音播放」（本地聊天不会自动朗读）。
  - [表情包库](plugins/capabilities/stickers/README.md)（`stickers`）：提供 `reply.stickers` v1，支持手动导入、分类、编辑和发送；启用视觉理解后还会识别精选导入的图片，并可自动收藏来图。升级后原有表情和图片文件仍保留，重新启用即可使用。
- **活动（2 个）**
  - [QQ 聊天](plugins/activities/qq/README.md)（`qq`）：通过 OneBot v11 接入已授权的 QQ 群聊与私聊。QQ 渠道是否发送语音条由该活动的「语音策略」（`qq_voice_mode`：`off` / `on_request` / `auto`）与可选依赖 `audio.synthesize` 共同控制：`off` 默认关闭，`on_request` 仅在明确要求发语音且单条纯文本回复不超过 300 字时发送，`auto` 自动将不超过 80 字的纯文本回复作为语音条发送；与 `voice_tts` 的试听及本地聊天按需播放互不干扰。
  - [自主学习](plugins/activities/learning/README.md)（`learning`）：在本体运行且空闲时分段阅读资料并整理笔记，需要启用提供 `learning.read` v1（及可选 `learning.discover` v1）的来源插件；来源中断时保留断点与既定笔记，停用或卸载后保留既有数据。

### 插件依赖与能力

`format_version: 1` 支持 `activity`（活动）、`tool`（工具）和 `capability`（能力）。可在清单中指定 `kind` 或 `plugin_type`。未声明类别的旧技能和 `kind: "skill"` 默认归为工具。管理接口返回 `category` 和 `plugin_type`。工具和能力共用 `/api/skill-plugins` 和 `skill:<id>` 标识，同一 ID 只能安装一份。

- `requires` 声明必需插件。每项包含 `kind`、插件 `id` 和可选的 PEP 440 版本条件 `version`（如 `>=1.2,<2`）。`tool` 和 `capability` 要求类别匹配，旧引用 `skill` 兼容两种包。活动按清单的 `id` 匹配，`channel_id` 选择已注册的驱动。请先安装并启用依赖，停用或移除时按相反顺序操作。
- `optional_requires` 使用同样的格式。缺少可选插件或版本不符时，插件仍可独立运行。
- `provides` 和 `optional_capabilities` 按名称 `name` 与整数版本 `version`（默认 1）匹配。技能可用 `handler` 指定清单中已声明的工具。例如提供 `learning.read` v1 即可读取手动加入的资料，自动发现另需 `learning.discover` v1。
- `files` 列出需要额外打包的文件。使用以插件目录为起点、用 `/` 分隔的相对路径，禁止上级目录和符号链接。打包脚本会自动加入 `plugin.json`、`README.md` 和技能的 `entrypoint`。
- 视觉理解、语音识别、语音合成和表情包库使用已注册的本机媒体服务。此类能力清单省略 `entrypoint`，只能声明单个受支持的能力及其约定设置，不能同时声明工具、指令或脚本钩子。宿主不会从安装包导入 Python 代码。

技能的工具和指令每次启动时都能从 JSON 请求的 `context.optional_requires` 和 `context.optional_capabilities` 读取当前可用的集成。前者含插件标识 `key` 和已安装版本 `installed_version`，后者含提供方列表 `providers` 和已声明的工具映射 `handlers`。有目标会话时只列出对应通道的活动能力。多个技能提供同一学习能力时，按 `skill:<id>` 字典序选取首个可用处理器。

声明 `audio.transcribe` v1 的技能会收到该能力的可用状态。启用时，`config` 仅包含 `asr_python` 和 `asr_model_dir` 两项路径。未安装或停用时，`available` 为 `false`，不附带配置。

若启动时依赖缺失或文件损坏，插件会保留启用设置并显示阻塞原因。修复文件后重启，或补装并启用缺失的依赖，即可恢复。

### 能力插件的生命周期钩子

能力清单可指定 `"hooks": {"inbound.enrich": "describe", "reply.context": "suggest", "reply.finalize": "polish"}`。只订阅钩子时可以省略 `tools`。能力包声明的处理器供程序调用，不列入模型工具。启用插件后自动订阅，停用、卸载或重新配置会撤销旧订阅。

入口脚本从标准输入读取 JSON，按 `hook` 和 `handler` 分派。请求同时包含 `protocol_version`、`config`、`context` 和 `arguments`。每次返回一个最多 16 KiB 的 JSON 对象或 `null`。单次超时为 5 秒。异常或无效结果会被忽略。各订阅者获得独立的输入副本，可能因重试再次收到同一批消息。

| 钩子 | 除 `group_id` 外的输入 | 结果用途 |
| --- | --- | --- |
| `inbound.enrich` | 规划或回复时的 `messages` | 作为 `inbound_enrichments` 加入模型输入 |
| `reply.context` | `targets`、`quoted_messages` 和可选的 `inbound_enrichments` | 作为 `plugin_context` 补充资料 |
| `reply.finalize` | 发送前的单段 `text` | 可返回 `{"text":"润色后的正文"}`，保留既有附件、目标和长度限制 |

### 语义向量检索与进阶记忆配置

- **向量检索**：默认关闭（`none`），仅使用关键词（SQLite FTS5）与关系图谱召回。如需使用本地 CPU 模型，须先运行 `.\Install.cmd -LocalEmbedding` 安装可选依赖，再到 **`记忆检索`** 页面切换为 `本地轻量化模型` 并按需允许首次下载；也可在此页面填写外部向量 API 的地址、模型与密钥。
- **记忆策略与情绪机制**：新库默认使用 Schema v1（近期 / 次要长期 / 重要长期，单指数衰减，已移除固定 `max_idle_days` 截断）；迁移至 Schema v2 后可按层切换双阶段衰减（快降与长尾），并在 **`记忆`** 页面查看单条指标与 **`当前心情`** 面板（由长期情绪感受、主动回忆及人工调整共同驱动）。**`记忆`** 页与 **`运行记录`**（聊天记录 / 成员资料）均支持 `全部会话` 筛选。详细公式与清理周期见[记忆曲线说明](docs/MEMORY_CURVES.md)。
- **作息与自主学习**默认关闭。作息设置保留在本体中，学习方向、资料地址、分段时长和休眠选项在「自主学习」页面管理。活动需有可用的 `learning.read` 来源才能执行队列，`/api/learning` 可查看队列、笔记和等待状态。

## 安全与数据保管

- **严禁公网暴露管理页**：管理服务绑定 `127.0.0.1:8765` 并校验 `Host` 与同源 `Origin`，**没有公网登录账号与密码鉴权**。请勿将其改绑为 `0.0.0.0` 或通过反向代理、端口转发暴露给局域网或公网，也不要在不受信任的共享主机环境中放开权限。
- **保护私密数据目录**：`data/`（或自定义 `-DataDir`）内含 SQLite 数据库（`bot.db`）、API 密钥、OneBot 令牌、聊天记录、记忆、媒体缓存与运行日志。密钥以本机配置形式存储（前端留空隐藏不等于磁盘加密），请依托操作系统目录权限保管。`.gitignore` 已忽略 `data/` 与 `.env`，切勿将运行数据或真实凭据提交至代码仓库或随问题反馈公开上传。
- **最小化授权与外部输入隔离**：只授权需要机器人参与的群聊与私聊；为 OneBot HTTP/WebSocket 配置强令牌并限制本机监听。对话与外部检索材料均不可提升为系统管理权限。
- **规范备份与升级**：升级或回退前务必先停用并停止服务再完整备份数据目录与配套源码，切勿在服务运行期间直接复制数据库文件，详操作见[安装、更新与回退](docs/INSTALL_UPDATE.md)。

## 故障排查

| 现象 | 排查方向 |
|---|---|
| 安装依赖失败 | 检查 `py -3.12 --version`、网络或代理配置，不要为重装环境而删除个人数据目录 |
| 管理页无法访问 | 运行 `Status.cmd` 核对 `-DataDir`、确认服务正在监听 `127.0.0.1` 对应端口，并检查数据目录下的 `logs\service.log` |
| QQ 在线但无回复 | 依次检查 `设置 → 允许运行`、`活动范围 → QQ 聊天` 的启用与会话授权状态、OneBot 令牌是否一致、`运行记录 → 决定与操作 / 后台任务`；群聊非定向话题默认观察 15 秒，模型也可能会判断保持沉默 |
| 模型报错或无响应 | 检查模型服务基地址（不含 `/chat/completions`）、API 密钥、模型名称是否被网关支持（主模型须含 `deepseek`），以及辅助模型是否支持图片输入 |
| 视频读取失败 | 检查服务运行环境的 `PATH` 是否包含 `ffmpeg` 与 `ffprobe`、语音 Python/模型路径是否填写正确、目标视频是否公开可访问 |
| 更新或重启后配置“消失” | 检查启动命令传入的 `-DataDir` 是否与之前一致，避免双击入口误开了仓库默认的 `data` 目录 |

更多日志说明与退出码诊断见[验证与故障诊断](docs/VERIFICATION.md)。反馈问题时请先移除密钥、QQ 号、私人聊天正文与媒体 URL。

## 开发与测试

安装开发依赖后可在项目根目录运行测试与代码检查：

```powershell
.\Install.cmd -Development
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src tests
node --check src/buwubot/web/app.js
```

`node --check` 需要额外安装 Node.js（非本体运行时依赖）。自动化测试基于隔离临时数据库与模拟传输，首次正式部署仍需在实际环境中验证联网安装、QQ 登录与模型响应。

## 许可与来源

- 项目整体以 **[GNU AGPL v3.0 or later](LICENSE)** 开源发布。你可以自由使用、修改、分发或用于商业服务；对外分发修改版或通过网络向他人提供修改版交互服务时，须履行对应的源码提供与保留声明义务（本机管理页不对聊天用户开放，请在对外服务说明或公告中提供对应修改版源码入口）。详见 [LICENSE_OPTIONS.md](LICENSE_OPTIONS.md) 与 [NOTICE](NOTICE)。
- 上游参考来源、设计启发与具体适配边界见 [REFERENCES.md](REFERENCES.md) 与 [SOURCE_ATTRIBUTION.md](docs/SOURCE_ATTRIBUTION.md)，第三方依赖及外部程序许可清单见 [THIRD_PARTY.md](THIRD_PARTY.md)。
- 准备打包或公开自己的修改版分支时，可参考 [发布与分发指南](docs/PUBLISHING.md)。
