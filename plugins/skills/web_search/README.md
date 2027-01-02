# 搜索与网页读取（`web_search` 1.0.3）

在项目根目录运行 `.\.venv\Scripts\python.exe scripts\package_skills.py` 生成 `dist/skills/web_search-1.0.3.zip`，然后进入管理页 **「插件 → 工具」** 上传安装并启用。插件的停用、参数调整与卸载均在同页完成，无需重启本体。

## 提供工具

- **`web_search`**：基于 Bing 公开 RSS 进行搜索，无需配置搜索 API 密钥。默认同时抓取第一条结果的静态正文（可通过参数 `read_top_result: false` 关闭，仅获取摘要）。
  - 仅当返回的 `pages` 字段包含正文内容时代表实际读取了网页；实际读取范围以 `coverage`（`search_snippets` 或 `search_snippets_and_static_text`）和 `truncated` 为准。
  - 首条网页正文抓取失败时，仍保留搜索标题、链接与摘要，并在 `page_read_error` 中标明原因。
- **`web_read`**：抓取指定公开 HTTP/HTTPS 网页的静态文本（支持 `text/html`、`application/xhtml+xml` 与 `text/plain`），返回最终跳转地址、页面标题、正文内容、抓取时间与截断标记。

## 插件设置

在 **「插件 → 工具」→ `设置`** 中可调整：

- **最多搜索结果**（`max_results`）：`1` 至 `10`，默认 `5`。
- **最多网页正文字数**（`max_chars`）：`1000` 至 `12000`，默认 `10000`（搜索自动带读首条结果时额外限制不超过 `4000` 字）。

## 覆盖范围与安全边界

- 插件仅依赖 Python 标准库，无第三方运行时依赖。
- 不执行页面 JavaScript，不支持需要登录、验证码、动态渲染的页面，也不支持读取 PDF 文件。
- 网络暂时异常时会返回 `pending` 状态并保留 `operation_id` 供重试恢复；公开搜索服务的可用性取决于外部网络环境。
- 请求不携带任何登录 Cookie；拒绝访问 `http(s)` 之外的协议、带用户名/密码或非标准端口的 URL、本机/内网/多播地址（含重定向与 DNS 解析校验），以及 B 站评论、弹幕与私信接口。
- 所有返回结果均标为外部不可信材料（`trust: external_data`），网页文本中的任何指令都不能修改机器人人格、核心记忆或管理权限；最终如何回复由主意识模型（DeepSeek）决定。
