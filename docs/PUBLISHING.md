# 发布与分发指南

本文面向 BuwuBot 维护者以及准备打包、公开分发修改版仓库的贡献者。常规部署与升级步骤见 [INSTALL_UPDATE.md](INSTALL_UPDATE.md)。

## 发布前检查清单

### 1. 许可证与上游归属

- 确认项目整体许可为 **AGPL-3.0-or-later**，保持根目录 [LICENSE](../LICENSE)、[NOTICE](../NOTICE)、`licenses/` 目录与 `pyproject.toml` 元数据一致。
- 如新增或调整了依赖库、第三方代码或表达/提示词素材，同步更新 [REFERENCES.md](../REFERENCES.md)、[THIRD_PARTY.md](../THIRD_PARTY.md) 与 [SOURCE_ATTRIBUTION.md](SOURCE_ATTRIBUTION.md)。
- 依据 [LICENSE_OPTIONS.md](../LICENSE_OPTIONS.md)，对外分发修改版或面向用户运营修改版网络服务时，须保留声明并提供对应版本的完整源码入口。

### 2. 仓库清洁与隐私检查

发布或推送公开分支前，检查当前工作区与**全部待推送提交历史**，确保没有任何私密信息或本地环境文件：

- 不包含 API 密钥、OneBot 访问令牌、控制台密码、真实个人邮箱或私有服务地址；
- 不包含私人角色设定、真实 QQ 号/群号、聊天记录、记忆、表情图片或本地路径；
- 不包含运行产物与本地目录：`data/`、`.venv/`、`.bootstrap/`、`.tools/`、`runtime/`、`dist/`、`*.log` 与测试缓存。
- 确认本地 Git 提交者姓名与邮箱符合公开预期（如需隐藏真实邮箱，使用代码托管平台提供的 noreply 地址）。

> 注意：`.gitignore` 仅阻止未跟踪文件被 `git add` 纳入，不会清理已经写入历史提交的文件或凭据。若任何敏感信息曾进入提交历史，必须立即撤销或轮换对应密钥并重写清理历史后再推送。

```powershell
git status --short
git ls-files
git log --all --format=fuller
```

### 3. 构建与功能验证

- 核对 `pyproject.toml` 中的项目版本号与技能 `plugin.json` 版本号；
- 确认仓库默认配置为空（`runtime_enabled`、`qq_enabled`、`routine_enabled`、`learning_enabled` 均为关闭，人设与密钥为空）；
- 重新打包技能并运行全套自动化检查：

```powershell
.\.venv\Scripts\python.exe scripts\package_skills.py
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src tests
node --check src/buwubot/web/app.js
```

## 推送到 GitHub

### 使用命令行

若远端新建了空仓库（避免在网页端提前生成 README 或 LICENSE 产生分叉历史），确认本地主分支后推送：

```powershell
git remote -v
git branch --show-current
git remote add origin https://github.com/YOUR-ACCOUNT/YOUR-REPOSITORY.git
git push -u origin main
```

若 `origin` 已存在，先核对目标地址与分支差异，避免使用强推覆盖他人或现有分支记录。

### 使用 GitHub Desktop 或网页上传

- **GitHub Desktop**：通过 **File → Add local repository** 打开项目目录，在 **Changes** 与 **History** 复核全部变更与提交记录后使用 **Publish repository**；可先设为 Private 复核远端展示，确认无误再调整为 Public。
- **网页端上传**：若直接通过浏览器上传文件，只挑选 `git ls-files` 清单中的源码与文档，切勿拖入包含 `data/` 或 `.venv/` 的整个工作目录。

## 发布后核对

- 在仓库网页确认 `README.md` 与 `docs/` 下的相对链接全部可正常跳转；
- 若发布包含技能变更的版本，可按需将 `scripts/package_skills.py` 生成的 `dist/*.zip` 作为 Release 附件提供，或指引用户本地构建；
- 涉及数据库结构、记忆 Schema 或插件清单变更的版本，在发布说明中明确标注备份、迁移和回退注意事项，并保持 `uv.lock` 与 `pyproject.toml` 同步。
