---
description: 插件组件文档索引——按组件加载对应文件
---

# 组件文档索引

> **渐进加载**：处理某类组件任务时，只读对应组件文件，不要全量加载。
> 每个文件含：文件位置、最小模板、关键约束、组件排障、真实样例路径。

| 组件 | 文件 |
|------|------|
| [Commands（斜杠命令）](components/commands.md) | `commands.md` |
| [Agents（@智能体）](components/agents.md) | `agents.md` |
| [子代理执行器](components/subagent-executors.md) | `subagent-executors.md` |
| [交互启动入口](components/interaction-entries.md) | `interaction-entries.md` |
| [Skills（AI 技能）](components/skills.md) | `skills.md` |
| [Hooks（事件钩子）](components/hooks.md) | `hooks.md` |
| [MCP（服务器配置）](components/mcp.md) | `mcp.md` |
| [LSP（语言服务器）](components/lsp.md) | `lsp.md` |
| [Themes（主题配色）](components/themes.md) | `themes.md` |
| [Startup animation（启动动画）](components/startup-animation.md) | `startup-animation.md` |
| [UI（界面组件）](components/ui.md) | `ui.md` |
| [UI 模块级替换](components/ui-modules.md) | `ui-modules.md` |
| [Metadata 键总表](components/metadata-keys.md) | `metadata-keys.md` |
| [Tools（工具插件化）](components/tools.md) | `tools.md` |
| [Providers（服务商插件化）](components/providers.md) | `providers.md` |
| [Team Templates（团队模板）](components/team-templates.md) | `team-templates.md` |
| [Hook Policies（hook 触发策略）](components/hook-policies.md) | `hook-policies.md` |
| [Loop Policies（循环策略）](components/loop-policies.md) | `loop-policies.md` |
| [Engines（对话引擎）](components/engines.md) | `engines.md` |
| [Storages（会话存储引擎）](components/storages.md) | `storages.md` |
| [Serializers（消息序列化器）](components/serializers.md) | `serializers.md` |
| [Gateways（消息网关平台适配器）](components/gateways.md) | `gateways.md` |
| [Model Adapters（模型协议适配器）](components/model-adapters.md) | `model-adapters.md` |
| [Protocol Layer（transports / stream_sinks / context_tiers / budget_resolvers）](components/protocol-layer.md) | `protocol-layer.md` |
| [Runtime Registries（命令/技能源/智能体/子代理执行器/窗口服务）](components/runtime-registries.md) | `runtime-registries.md` |

## 通用流程（跨组件）

| 主题 | 文件 |
|------|------|
| 脚手架与迭代流程 | [workflow.md](workflow.md) |
| manifest 与 config_schema | [manifest.md](manifest.md) |
| 测试与热更新验证 | [testing.md](testing.md) |
| **无源码环境怎么开发与自测**（装机用户必读） | [no-source-dev.md](no-source-dev.md) |
| **无源码怎么 vibecoding**（闭环 + 自检工具模板） | [vibecoding.md](vibecoding.md) |
| **UI 插件怎么验证**（截图给 AI 看 + 控件树 + 交互） | [ui-testing.md](ui-testing.md) |
| **灰度加载工具**（外部目录开发，链接进软件，随时移除） | `assets/dev_plugin.py` |
| **开发探针插件**（装一次，AI 用它测任何插件） | `assets/devtools/` |
| 插件可用面（能 import 什么） | [plugin-surface.md](plugin-surface.md) |
| SDK 符号签名与用途 | [sdk-api.md](sdk-api.md) |
| 发布与市场 PR | [publishing.md](publishing.md) |
| 真实插件生态实测数据（越界 import / 踩坑分布 / 契约缺口） | [ecosystem-report.md](ecosystem-report.md) |
| 通用排障（manifest/热重载/发布） | [troubleshooting.md](troubleshooting.md) |

## 触发点速记（策略/引擎类）

- 引擎会话：`services["create_engine_session"](name, hook_policy_id=…, loop_policy_id=…)`
- worker 侧事件（工具级/Stop/消息级）：ChatWorker 按 hook policy 过滤
- 引擎侧事件（SessionStart/BuildSystemPrompt/PreUserMessage）：EngineSession 按 hook policy 过滤
