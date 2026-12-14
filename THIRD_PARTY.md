# 第三方组件与外部依赖

本项目使用 `uv.lock` 锁定 Python 依赖版本；下表记录当前锁文件中的版本与对应分发包元数据中的许可证（仓库源码本身不打包或分发这些依赖代码）。如升级依赖版本或引入新包，请同步重新核对许可证，传递依赖仍受其各自协议约束。

## Python 依赖清单

### 核心与传递运行时依赖

| 包名 | 锁定版本 | 许可元数据 | 说明 |
|---|---:|---|---|
| [fastapi](https://pypi.org/project/fastapi/) | `0.156.4` | MIT | Web 管理后端框架 |
| [uvicorn](https://pypi.org/project/uvicorn/) | `0.54.0` | BSD-3-Clause | ASGI 服务运行器 |
| [httpx](https://pypi.org/project/httpx/) | `0.28.1` | BSD-3-Clause | HTTP 异步/同步客户端 |
| [websockets](https://pypi.org/project/websockets/) | `16.1.1` | BSD-3-Clause | OneBot WebSocket 客户端 |
| [pydantic](https://pypi.org/project/pydantic/) | `2.14.1` | MIT | 配置与模型数据校验 |
| [mem0ai](https://pypi.org/project/mem0ai/) | `1.0.11` | Apache-2.0 | 向量检索集成支持 |
| [qdrant-client](https://pypi.org/project/qdrant-client/) | `1.19.1` | Apache-2.0 | 随 `mem0ai` 引入的传递依赖 |
| [tzdata](https://pypi.org/project/tzdata/) | `2026.5` | Apache-2.0 | 时区数据库 |
| [pillow](https://pypi.org/project/pillow/) | `12.3.0` | MIT-CMU | 图像与视频拼图处理 |
| [psutil](https://pypi.org/project/psutil/) | `7.2.2` | BSD-3-Clause | 进程识别与启停管理 |

### 可选依赖（按需安装）

| 包名 | 锁定版本 | 许可元数据 | 所属 Extra |
|---|---:|---|---|
| [sentence-transformers](https://pypi.org/project/sentence-transformers/) | `5.7.0` | Apache-2.0 | `local-embedding`（`-LocalEmbedding`） |
| [pytest](https://pypi.org/project/pytest/) | `9.1.1` | MIT | `dev`（`-Development`） |
| [pytest-asyncio](https://pypi.org/project/pytest-asyncio/) | `1.4.0` | Apache-2.0 | `dev`（`-Development`） |
| [ruff](https://pypi.org/project/ruff/) | `0.17.1` | MIT | `dev`（`-Development`） |

## 外部程序与可选模型

以下程序或模型由部署者自行安装与配置，不随本仓库提供，使用前请分别遵守其对应许可与条款：

- **QQ 客户端 / NapCat / SnowLuma / 模型网关**：外部接入与模型推理服务，需独立安装、登录并配置。
- **FFmpeg / FFprobe**：B 站视频读取插件的画面解码与抽帧依赖，不随仓库分发；不同发行构建可能涉及 LGPL 或 GPL 条款，请按所用版本自行核对。
- **`faster-whisper` 与 `Systran/faster-whisper-tiny`**：可选本地语音转写组件（通过 `scripts/Prepare-VideoAudio.ps1` 单独准备），代码与模型权重的许可需分别遵守。
- **`sentence-transformers` 与 BGE 本地模型（默认 `BAAI/bge-small-zh-v1.5`）**：默认关闭且不加载；启用本地向量检索并允许首次下载前，请自行核对模型仓库与底层库许可。

## 仓库内置前端资源

管理页前端（`src/buwubot/web/`）仅使用原生 HTML、CSS、JavaScript 与内置简易 SVG 图标，不捆绑任何第三方图标库、字体文件、人物立绘、视频截图或表情包素材。测试套件仅包含合成夹具数据。

关于项目整体 `AGPL-3.0-or-later` 许可及 `BaiShou-Next`、`fishtalk` 的来源保留声明，见 [NOTICE](NOTICE) 与 [源码归属与适配范围](docs/SOURCE_ATTRIBUTION.md)。
