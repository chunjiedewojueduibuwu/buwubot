# 源码归属与适配范围

本项目整体采用 **AGPL-3.0-or-later** 发布，完整版权与通知见 [NOTICE](../NOTICE) 和 [LICENSE](../LICENSE)。本文档记录各参考项目的具体归属与适配边界。

## 保留的来源材料与适配

| 来源与参考版本 | 本项目位置 | 适配范围与处理 |
|---|---|---|
| BaiShou-Next `cb3bd91d07830b74d3563c73085143df47510bfb`（`AGPL-3.0-or-later`） | `src/buwubot/memory_graph.py`、`src/buwubot/memory_prompts.py`，及 `consolidation.py` / `memory.py` 中的对应 Schema 与路由 | 保留 10 类实体、6 类关系的分类排列以及 `search` / `neighbors` / `timeline` / `network` 四种图查询组织模式；随仓库保留固定版完整许可、Foxletters 版权及修改说明，本项目选择与其兼容的 AGPL-3.0-or-later。 |
| fishtalk `bb621c3da31052e7e52b6307db3e27c508e4d502`（`MIT`） | `src/buwubot/chat_cliches.py` | 盖章式接话、总结腔与对仗类反例词条集合存在具体交集；保留完整 MIT 许可与原版权通知并在目标文件内标注来源。未采用其评论语料、LCS 实现或统计阈值。 |

针对 `BaiShou-Next`，对比范围涵盖 `packages/database/src/schema/graph.ts`、图遍历、图 RAG、实体对齐/抽取提示与身份工具。BuwuBot 的具体实现增加了 QQ 账号/会话/人格范围隔离、正式事实修订绑定、独立审核与适配本项目的 SQLite 结构，身份哈希、遍历预算和回退顺序亦与上游不同。上述差异不改变分类体系与查询组织的来源事实，因此完整保留对应版权与许可通知；通用图算法或相同 API 名称本身不归为受限派生内容。

对应固定版本许可与版权原文保存在 `licenses/` 目录：

- [BaiShou-Next LICENSE](../licenses/BaiShou-Next-LICENSE.txt)
- [BaiShou-Next COPYRIGHT](../licenses/BaiShou-Next-COPYRIGHT.txt)
- [fishtalk MIT](../licenses/fishtalk-MIT.txt)

上述源码许可均不授予上游项目的商标、官方角色设定或美术资产使用权，本仓库亦不包含这些内容。

## 功能与设计参考边界

以下项目仅提供思路或架构层面的设计参考，未直接复制或打包其源码：

- **QQ-agent**：沉默机制、真实发送动作、触发上下文及记忆追溯；本项目使用持久化 SQLite 任务队列与统一协调器，未采用其状态机实现。
- **DaFeiYu QQ Bot**：关系/情绪/任务分区与注入预算思路；未采用其跨插件评分实现。
- **蓝色大肥鱼**：同会话发送队列、回执以及稳定材料与动态材料分区；未采用其 Promise 队列或复读状态表。由于对应参考版本未确认根目录 LICENSE，本仓库不分发其任何文件。
- **Herein / dsh-fish-tone / dsh-fish**：表达规则、角色分区与成长思路；未分发其完整人格卡、随机口癖或评论语料。
- **MaiBot**：情境化表达选择、直接来源过滤与可不选表达的流程设计；未复制其角色资产、随机风格或运行框架。
- **dsh-bili-scroll / dsh-bili-whale**：发现与深读分离、读取边界声明、断点续看与字幕/画面互补思路；本项目采用独立的任务调度、插件协议与声画解码实现，且严格限制不读取评论、弹幕与私信。
- **dsh-persona-plugin / DeepSeek Harness**：人格文本与工具权限隔离、稳定前缀与动态上下文分离思路。
- **Dify**：知识库分区与检索工作流研究，未引入其服务端或代码实现。

各参考项目的仓库链接与版本哈希见 [REFERENCES.md](../REFERENCES.md)。

## 材料范围说明

`AgentSoul` 与 `Silvie` 仅参考公开 README 说明；“小凌工程”仅参考公开展示图中的记忆维度拆解概念；`dsh-bili-humanism` 仅列入相关生态参考。以上条目均无源码引入或直接模板复用。

若贡献者后续在项目中新增第三方片段、提示词模板或素材，须按具体文件与参考版本同步补充对应的版权、许可和适配范围记录。运行时依赖及外部程序说明见 [THIRD_PARTY.md](../THIRD_PARTY.md)。
