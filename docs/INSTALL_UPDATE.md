# 安装、更新与回退

本文面向部署和维护 BuwuBot 的用户，涵盖环境安装、多目录运行、Windows 自启动、技能依赖准备、备份升级与回退流程。首次功能配置见 [README](../README.md)。

## 环境安装与可选依赖

本体运行要求 Windows 10/11、PowerShell 与 Python **`>=3.12,<3.13`**。在系统安装 Python 3.12（保留 Python Launcher）后，于项目根目录执行：

```powershell
py -3.12 --version
.\Install.cmd
```

`Install.cmd` 会调用 `scripts/Manage-BuwuBot.ps1 -Action Install`，在源码目录内创建独立的运行与工具目录：

| 目录 | 用途 |
|---|---|
| `.bootstrap` | 引导虚拟环境与固定版本 `uv==0.13.4` |
| `.venv` | 按 `uv.lock` 同步的本体运行环境 |
| `.tools` | uv 下载缓存与受管 Python 3.12 运行时 |

同步过程执行 `uv sync --locked --python 3.12`，不会向系统共享 Python 环境安装依赖。

按需追加可选依赖组：

```powershell
# 开发测试依赖（pytest、ruff 等）
.\Install.cmd -Development

# 本地 CPU 向量检索依赖（sentence-transformers）
.\Install.cmd -LocalEmbedding

# 同时安装两组可选依赖
.\Install.cmd -Development -LocalEmbedding
```

此后每次重装或升级执行同步时，请继续带上所需参数，否则未指定的 extras 会被移出 `.venv`。仅安装 `-LocalEmbedding` 不会开启向量检索，还需在管理页 **`记忆检索`** 选择 `本地轻量化模型`、配置模型并决定是否允许首次下载；如改用外部向量接口，则直接在管理页填入服务地址、模型与密钥。

## 数据目录、端口与启停管理

推荐将长期运行的数据保存在源码目录之外的独立位置（例如 `C:\BuwuBotData\data`），无需预先创建配置文件，首次启动时会自动初始化数据库：

```powershell
.\Start.cmd -DataDir "C:\BuwuBotData\data"
.\Status.cmd -DataDir "C:\BuwuBotData\data"
```

启动后在浏览器访问 `http://127.0.0.1:8765/`。若省略 `-DataDir`，默认使用当前源码目录下的 `data`。所有日常命令与自启动任务都应传入相同的 `-DataDir` 绝对路径；直接双击 `.cmd` 文件只使用默认 `data` 目录。

更换监听端口（不同数据目录应使用不同端口，同一数据目录不可并发启动多实例）：

```powershell
.\Start.cmd -DataDir "C:\BuwuBotData\data" -Port 8766
```

停止服务与检查状态：

```powershell
.\Stop.cmd -DataDir "C:\BuwuBotData\data"
.\Status.cmd -DataDir "C:\BuwuBotData\data"
```

`Status.cmd` 会输出进程运行状态、PID、端口与管理接口可达性。若常规停止失败，先排查对应数据目录下的 `logs\service.log`；仅在确认进程挂起时使用强制结束（可能中断正在写入的任务，重启后请在 **`运行记录`** 核对任务状态）：

```powershell
.\Stop.cmd -Force -DataDir "C:\BuwuBotData\data"
```

在管理页关闭 `允许运行` 或 `启用 QQ 聊天` 与执行 `Stop.cmd` 不同：前者只暂停对应工作，管理页服务仍保持可访问；后者终止整个服务进程。所有配置都会持久保存在 `bot.db` 中，重启服务不会自动清除。

## 安全提醒

- **严禁公网暴露**：管理服务固定监听 `127.0.0.1:<Port>` 并校验 `Host` 与同源 `Origin`，**没有账号密码登录鉴权**。不要通过端口转发或反向代理将管理端口暴露给局域网/公网，也不要在不信任的多用户主机环境下运行。
- **保护数据目录权限**：`data/` 内包含 `bot.db`、API 密钥、OneBot 令牌、聊天记录、记忆、媒体及运行日志。配置页对密钥做留空脱敏，但数据库本身以本机可读形式存储凭据，请依赖操作系统目录权限做好隔离，并确保该目录位于仓库之外（仓库 `.gitignore` 已排除 `data/` 与 `.env`）。

## Windows 登录后自启动

注册当前 Windows 用户的登录自启动计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Manage-BuwuBot.ps1 -Action EnableAutostart -DataDir "C:\BuwuBotData\data" -Port 8765
```

取消计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Manage-BuwuBot.ps1 -Action DisableAutostart -DataDir "C:\BuwuBotData\data"
```

计划任务名称 `BuwuBot-<目录哈希>` 根据 `-DataDir` 路径生成，并指向执行命令时所在的源码目录。若移动了源码目录，请在新目录以同一 `-DataDir` 重新执行 `EnableAutostart`，并在 Windows“任务计划程序”核对脚本路径与参数；若更换 `-DataDir`，先用旧路径执行 `DisableAutostart` 以免重复拉起多个实例。

该机制仅在当前用户登录后启动管理服务，不修改 Windows 自动登录，不会删除数据，取消任务也不会终止当前正在运行的服务，也不负责启动外部 QQ 客户端或模型网关（SnowLuma 自动恢复可在管理页 **`活动范围 → QQ 聊天 → 内部设置`** 单独开启）。

## 插件打包与语音环境准备

在项目根目录打包内置技能插件：

```powershell
.\.venv\Scripts\python.exe scripts\package_skills.py
```

命令按类别生成 10 个安装包，单包上限为 8 MiB。

- `dist/skills/` 下有 4 个工具包：`bilibili_video-1.3.0.zip`、`dice-1.0.0.zip`、`media_gen-1.1.3.zip`、`web_search-1.0.3.zip`。
- `dist/capabilities/` 下有 4 个能力包：`vision-1.0.0.zip`、`asr-1.0.0.zip`、`voice_tts-1.0.0.zip`、`stickers-1.0.0.zip`。
- `dist/activities/` 下有 2 个活动包：`qq-1.0.0.zip`、`learning-1.0.0.zip`。

在管理页 **「插件 → 工具 / 能力 / 活动」** 对应分类下上传 `.zip` 文件。已安装的插件代码与配置保存在数据目录中，更新主程序源码不会自动替换已安装的插件版本。升级前请先备份数据并记录现有配置，移除旧包后安装新包，核对设置与启停状态。只安装来自可信源的压缩包。

仅使用 `bilibili_video` 读取公开字幕时无需额外环境。读取画面或音轨时需安装 FFmpeg，并确保启动 BuwuBot 的 PowerShell 环境可执行 `ffmpeg -version` 与 `ffprobe -version`。画面识别需要启用「视觉理解」。若需音轨转写且尚无语音环境，请运行准备脚本。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Prepare-VideoAudio.ps1
```

脚本会在源码目录下建立 `runtime\video-asr` 独立环境、安装固定版本 `faster-whisper==1.2.1` 并下载 `Systran/faster-whisper-tiny` 模型。将输出的 Python 路径与模型目录填入[语音识别](../plugins/capabilities/asr/README.md)能力插件并启用。从视频插件 1.2.2 升级时可复用原路径。新版[视频插件](../plugins/skills/bilibili_video/README.md)只保留画面和语音开关。

## 升级、数据迁移与回退

### 规范升级流程

1. **暂停并停机**：在管理页关闭 `允许运行` 与 `启用 QQ 聊天` 并等待当前任务收尾；随后对目标数据目录执行 `Stop.cmd`，并用 `Status.cmd` 确认进程已完全退出。
2. **完整备份**：在停机状态下备份**整个数据目录**（SQLite WAL 模式依赖同目录下的 `-wal`/`-shm` 配套文件，严禁在服务运行时热复制数据库），同时记录当前源码版本号与已用技能包版本。示例（将路径替换为实际位置）：

```powershell
Copy-Item -LiteralPath "C:\BuwuBotData\data" -Destination "C:\BuwuBotData\backup-before-upgrade" -Recurse
```

3. **更新源码与依赖**：
   - 使用 Git 更新时先用 `git status --short` 确认无意外改动，拉取新版本源码。
   - 使用源码压缩包更新时请解压到新的代码目录，切勿将旧目录中的 `.git` 或 `.venv` 直接拷入新目录。
   - 在新代码目录重新执行 `.\Install.cmd`（按需携带 `-Development`、`-LocalEmbedding`）。若变更了源码目录且使用视频语音转写，需在新目录重新执行 `Prepare-VideoAudio.ps1` 并更新插件设置中的路径。
4. **验证启动**：用原 `-DataDir` 启动新版本（保持停用状态），启动时会自动完成必要的库表兼容初始化；核对人格、核心记忆、密钥设置状态、会话授权、技能插件与任务记录无误后，再人工开启 QQ 与允许运行。如源码目录已迁移，同步重新注册自启动任务。

> 记忆策略说明：原有设置会跨升级保留；新建数据库默认使用 Schema v1（单指数衰减），已移除旧版固定 `max_idle_days` 截断。若需启用 Schema v2 的统一 `long_term` 层、双阶段衰减曲线及 `当前心情` 面板，可在停机状态下通过 `/api/memory-migration/preview` 与 `/api/memory-migration/apply` 完成显式迁移（迁移过程会自动备份数据库），详见[记忆曲线说明](MEMORY_CURVES.md)。

### 迁移到新目录或新设备

需要将已有数据迁移到新位置或另一台机器时：

1. 先停用并停止旧实例，制作完整的数据目录备份。
2. 在新位置部署源码与依赖，建议先用不同端口将服务指向**备份副本**做试跑验证（确认内部密钥状态、授权名单与任务列表完整）。
3. 停止试跑实例后再指向正式数据目录（确保同一份数据目录始终只有一个实例运行），随后核对并更新计划任务路径。

### 回退到旧版本

若新版本运行异常需回退：

1. 暂停本体与 QQ 后停止新版本服务，另行保留一份当前数据副本供后续排查。
2. 切回升级前的源码版本与对应锁定依赖，并**整套恢复升级前备份的数据目录**（包括插件、媒体与向量索引）。切勿使用旧版源码直接打开已被新版迁移修改过的数据，也不要合并新旧数据目录。
3. 使用恢复后的数据目录启动服务，核对管理页数据与日志后重新启用聊天，并同步更新自启动任务指向旧代码入口。

## 高级用法：自定义 Python 解释器

`Start`、`Run`、`Stop`、`Status` 与自启动命令均支持通过 `-PythonPath` 指定已预先配置好兼容依赖的 Python 3.12 解释器路径；脚本运行时始终优先将当前源码目录的 `src` 加入 `PYTHONPATH` 加载程序。注意 `Install` 动作仅管理项目自建的 `.venv`，不可与 `-PythonPath` 同时使用。
