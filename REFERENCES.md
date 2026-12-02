# 参考来源与致谢

本文区分工程实现参考、设计理念启发与上游许可范围。表中列出的提交哈希为参考阅读时的具体版本，便于追溯来源；本仓库不包含上游完整源码、测试截图或个人运行数据。代码级归属与适配边界见 [源码归属与适配范围](docs/SOURCE_ATTRIBUTION.md)，运行时依赖见 [THIRD_PARTY.md](THIRD_PARTY.md)。

## 参考项目与阅读版本

| 项目 / 作者或组织 | 参考版本 | 参考范围与说明 |
|---|---|---|
| [QQ-agent](https://github.com/K0nd1us/QQ-agent) / K0nd1us（许可署名 Kondius） | `fdfd325e148d91845a0aeea3dfdff4cf92fc61a1` | 设计参考：沉默判断、真实发送动作、触发与历史分区、人物关联记忆及可回溯整理 |
| [DaFeiYu QQ Bot](https://github.com/nanbengxian-cyber/dafeiyu-qq-bot) / nanbengxian-cyber | `8009d1036e5a0a6fa2a2490429375ff4735c5b67` | 设计吸收：关系/情绪/任务分区、候选排序与注入预算（未移植其跨插件评分或完整自然度方案） |
| [蓝色大肥鱼](https://github.com/RelyLinYu/Xiaojingyu-QQbot) / RelyLinYu | `76f49511e556b82a7f1022fcefaa10d0350a5ab` | 设计参考：同会话发送队列、真实发送回执，以及稳定人格、动态上下文与工具事实分区 |
| [Herein](https://github.com/automaton59/Herein) / automaton59 | `a8d6560e22f7803c56accbffd7fdc56a9437cf2c` | 设计参考：人格模块化、受众与场景组织、后台窄任务与状态摘要 |
| [BaiShou-Next](https://github.com/foxletters-hq/BaiShou-Next) / foxletters-hq | `cb3bd91d07830b74d3563c73085143df47510bfb` | 适配参考：SQLite 实体与别名锚点、10 类实体/6 类关系组织、有界多跳、时间线及证据路径（见 [NOTICE](NOTICE)） |
| [dsh-bili-scroll](https://github.com/c1overzz/dsh-bili-scroll) / c1overzz | `1bfcf294efac5c842c485d0146f1235e91ee2efc` | 设计参考：发现与深读分离、明确读取范围、字幕与可选 ASR、临时缓存清理及最小权限约束 |
| [dsh-bili-whale](https://github.com/Alterssss/dsh-bili-whale) / Alterssss | `eee03c637190aebcbaff5ee8906a6baa49ca2d76` | 设计参考：持久学习任务编排、断点续看检查点、字幕与画面互补拼图（不接入评论、弹幕或私信） |
| [dsh-fish-tone](https://github.com/MX3a48c5/dsh-fish-tone) / MX3a48c5 | `b22b071644379ae8abb2640c412eef9ea2de49ee` | 表达规则参考：文体与事实保护分离、具体语用与套话检查（未复制统计阈值或随机口癖） |
| [fishtalk](https://github.com/Nozzi2455/fishtalk) / Nozzi2455 | `bb621c3da31052e7e52b6307db3e27c508e4d502` | 设计与词例适配：场景分组、示范与反例词条集合、自我重复检查（未引入评论语料） |
| [dsh-fish](https://github.com/ssamurias/dsh-fish) / ssamurias | `33cc1e21ae01fd54c7532d5b32ad105892567b75` | 设计参考：经历与倾向分离、有来源偏好、保留修正来由与预算控制 |
| [AgentSoul](https://github.com/yuhui-sama/dsh-agentsoul) / yuhui-sama | README | 概念参考：内容分区以及稳定人格与当前状态的分离 |
| [Silvie](https://github.com/teign07/Silvie) / teign07 | README | 概念参考：固定 constitution 与可变 persona 分离、经历整合后的核心一致性检查 |
| [dsh-persona-plugin](https://github.com/gulagala001/dsh-persona-plugin) / gulagala001 | `7627d0427a7a785d2c6ea83378202c0c0aa6a534` | 格式参考：身份、风格、沟通、表现分区，以及人格文本与工具权限隔离 |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) / deepseek-ai | `22ddee3792402c3e70ec5f86a63c3e3e895a2f60`（persona 材料） | 设计参考：稳定人格前缀与动态运行上下文分离（本项目并非基于其运行框架开发） |

## 其他设计启发

- **MaiBot**：在可成长表达倾向功能中借鉴其情境化表达选择、直接来源过滤与可不选表达的流程设计，未复制其角色资产、随机风格或运行框架。
- **“小凌工程”**：在记忆模型中参考其公开展示图关于意义、细节、可检索性、情绪残留、巩固、干扰分离及线索唤醒的维度思路；具体数学公式与调参系数为本项目独立实现，仓库内不包含原图或角色形象。
- **[dsh-bili-humanism](https://github.com/InariNGT-Official/dsh-bili-humanism)**：相关 B 站学习生态参考仓库，未作为代码移植来源。
- **[Dify](https://github.com/langgenius/dify)**：仅作知识库分区与检索工作流研究，未引入其服务端或源码。

## 许可与声明保留

- 上述参考版本中，`QQ-agent`、`DaFeiYu QQ Bot`、`dsh-bili-scroll`、`dsh-bili-whale`、`Herein`、`dsh-fish` 与 `fishtalk` 均以 MIT 许可发布；`BaiShou-Next` 以 AGPL-3.0-or-later 发布。如需引用任何上游代码，请以目标仓库对应版本的 `LICENSE` 文件为准。
- 经核对，`BaiShou-Next` 的实体/关系分类排列与四模式图检索组织、`fishtalk` 的部分反例词条集合进入了本项目的适配范围，具体边界见[源码归属核对](docs/SOURCE_ATTRIBUTION.md)。本项目整体采用 `AGPL-3.0-or-later`，并在 [NOTICE](NOTICE) 及 `licenses/` 目录完整保留两者原始版权与许可文本。
- 本仓库仅包含通用程序代码、测试与公开文档，不包含私人人设、运行记忆、凭据或任何第三方角色美术资产。
