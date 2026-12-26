# -*- coding: utf-8 -*-
"""assistant_hub — 智能体助手中心（系统插件）

参考 OpenHanako core/agent.ts + server/routes/agents.ts 的"助手（assistant /
persona / pinned）"数据模型。三层记忆支持在助手中心搜索，亦可按本轮问题补充到会话。

设计要点
=========

1. **助手 vs 智能体（双层抽象）**
   - **智能体（agent）**：DriFox 既有概念，由 plugins/system/agents/*.md 决定，
     决定 LLM 的工具/权限/参数/系统提示；保留为**系统层级**不变，供子智能体调用。
   - **助手（assistant）**：本插件新引入的用户层概念。一个助手是
     "人格 + 私域记忆" 的封装，本质上把一个 assistant_id
     注入到一个**动态派生的 subagent** 来跑，原 build 智能体保持纯系统层不变。

2. **存储布局**
   每个助手存放在 ``<app_data_dir>/assistant_hub/<assistant_id>/``：
   - assistant.yaml               — 元数据（name / yuan / color / 主助手标记 / 工具档位 / 记忆开关）
   - AGENTS.public.md             — 对外人格（无须内部细节时使用）
   - pinned.md                    — 人工提示（手动添加，永不衰减）
   - entries/                     — 全局记忆事件与版本历史（跨项目）
   - MEMORY.md                    — 全局记忆的 Markdown 阅读视图
   项目记忆随项目走，存 ``{项目根}/.drifox/memory/<assistant_id>/``：
   - MEMORY.md                    — 项目长期笔记
   - YYYY-MM-DD.md                — 每日执行日志，整理后改名为 YYYY-MM-DD.distilled.md
   上述两层按需生成 ontology.json（实体和关系）及 feedback.json（使用和纠正记录）。
   头像随助手存放。
   - avatars/assistant.{png,jpg,…} — 头像（被 QSS 渲染为圆形）
   人格（persona）分两层：内置人格存 ``plugins/assistant_hub/personas/<id>/persona.md``
   （随版本发布，只读）；用户自建存 ``<app_data>/assistant_hub/personas/<id>/persona.md``
   （跟云同步走，软件更新不会覆盖）。新增人格走 persona-creator 技能，不做 UI 编辑。

3. **UI 入口**
   full 容器浮动卡 ``assistant_hub``（上方助手弧形卡片堆叠，下方单列分区：
   基本信息 / 人格切换 / 记忆（全局+项目+日志））以 ``metadata.sidebar_group
   = "custom"`` 收进左侧栏「插件扩展」区，不派生标题栏常驻 tab；点开卡片时
   由 full 卡显隐事件挂可关闭的临时 tab。

4. **运行时**
   主助手即不 @ 时的默认身份（``AssistantManager.active_id()`` 恒等于
   主助手 id），切换主助手会同步
   AgentManager：注册一个动态 agent（name = ``assistant_<id>``，mode=subagent），
   把 personas/<yuan>/persona.md 拼成 prompt（人格 + 人工提示 + 记忆段）。这样子智能体上下文里"调用助手"
   实际就是调用 ``subagent_para(name="assistant_<id>")``。
   原 build 智能体的 markdown 加载路径 / PluginHostService 完全不动。
"""
