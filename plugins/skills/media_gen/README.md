# 生图与视频（`media_gen`）

为助手提供图片与视频生成能力，支持**直通指令**与**自然语言工具调用**两种方式。

## 支持用法

### 1. 直通指令（无需经过大模型规划）
- **生图**：`.img` / `.draw` / `.画图` / `.生图`（兼容中文句号 `。`）
  - 示例：`.img 一只戴宇航员头盔的橘猫在月球上`
- **生视频**：`.vid` / `.video` / `.视频` / `.生视频`（兼容中文句号 `。`）
  - 示例：`.video 宇航员橘猫在月球表面漫步`

### 2. 自然语言调用
直接和助手聊天提出画图或生成视频需求，助手会自动调用 `generate_image` 或 `generate_video` 工具并将结果发送回会话。

## 配置说明
安装并启用后，在插件配置中填写：
- **接口地址（`api_base_url`）**：OpenAI 兼容网关地址（如 `http://127.0.0.1:3065/v1`）
- **接口密钥（`api_key`）**：对应网关的 Bearer Token
- **生图模型名（`image_model`）**：默认 `gemini-3.1-flash-image`（走 `/images/generations`）
- **生视频模型名（`video_model`）**：默认 `gemini-video`（走 `/chat/completions`，自动解析内嵌 MP4/WebM）
