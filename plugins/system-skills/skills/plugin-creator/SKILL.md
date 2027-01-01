---
name: plugin-creator
description: "新建、修改、调试或发布可安装的 DriFox 插件。覆盖工具与按需发现、会话事件和交接、命令、技能、钩子、模型、网关、MCP、主题、启动动画等。完整 UI 插件由本技能负责骨架、清单、能力和验证，界面部分交给 ui-plugin-creator。安装版内直接使用 plugin_workspace，无需源码或开发环境。"
license: GPL-3.0-or-later
metadata:
  short-description: "用 plugin_workspace 开发和调试 DriFox 插件。安装版可直接建草稿、查接口、检查和试运行。"
  compatibility: "DriFox 内置插件制作工具和随包公开接口"
allowed-tools: plugin_workspace, tool_search, tool_execute, Read, Write, Edit, question
---

# 制作 DriFox 插件

## 0. 安装版工作范围

- 带「插件扩展」制作引用的灵感位任务直接使用 ui-plugin-studio。遵循引用中的文件流程，只读该任务，只写 work，不另建草稿。
- 其他插件统一使用内置工具 plugin_workspace 和随包接口。用户无需宿主源码、Git、系统 Python 或市场仓库。即使当前目录碰巧是开发仓库也不读取、搜索或修改它，不查其他插件实现，不运行终端、不要求下载开发工具。
- 只读用户指定的作品副本、制作工具返回的草稿目录及随包公开说明，只写该作品草稿。文档中的宿主内部路径、开发者命令和案例来源仅为背景，不访问也不执行。
- **禁止使用 QFW（QFluentWidgets）及其变体**。禁止直接或动态导入、声明依赖、内嵌副本、兼容层和回退。迁移旧插件时一并移除这些路径，保留原交互。原生 UI 用 PyQt5 和 `drifox_zero.sdk`，网页用 SDK `WebView`（Servo）。
- 新插件用 `api_version: 2` 并声明最少能力。宿主状态走能力池，不直连 backend、窗口内部信号、私有模块或全局单例。先看 references/manifest.md 和 references/sdk-api.md，原生控件等临时接口查 references/sdk-provisional.md。
- 业务状态归属会话，跨线程操作先保留目标。定时任务、交接、后台会话与历史定位读 references/session-lifecycle.md。
## 1. 制作步骤

需要 HTML/CSS/JavaScript 自制整套 Web 聊天前端时，使用 plugin_workspace 的 guide 和 create，传 ui=web-frontend。原生桥已提供会话能力，作者只写页面。

独立对话前端、自建输入框和消息气泡、通过能力池替换聊天界面时，用 `plugin_workspace` 的 `{"action":"guide","ui":"frontend"}` 查询协议，再用 `ui="frontend"` 创建空白草稿。仅通过会话能力访问后端。新建整套 UI 默认按独立前端指南用 ui/designs.json 和 api.design 设计多案，compare 实测并看对照图，再 choose 选优。用 `describe` 查签名及示例。获得运行授权时在每次修改后用 `{"action":"trial","ui":"frontend","name":"插件短名"}` 验证。失败时读取返回的现场图、控件尺寸、原始异常和对应文件，自己修复后复测。通过后停止。试运行使用本机回环应答，报告中与真实模型对话分开说明。

保留当前窗口布局，给原控件换肤、绘制玻璃气泡、波纹、动态壁纸或输入框描边时，先用 `plugin_workspace` 的 `{"action":"guide","ui":"surface"}`。以 `ui="surface"` 创建草稿，按语义目标用 `ui.surfaces` 绘制。用同一模式 check，可信草稿用 trial 拿宽窄图和绘制统计。无需宿主源码或其他插件实例。

重排现有控件、替换整个 UI、全窗接管或保留原输入框重做桌面时，通过 `plugin_workspace` 查询 `{"action":"guide","components":["ui"],"ui":"desktop"}`。同样用 `ui="desktop"` 创建独立用户插件草稿，声明布局服务并自己实现原生 Qt 视图。

1. 用一句话确认用途，已有明确要求就直接做。只在答案会影响成品时用 question 问一个问题，技术选型和目录由你处理。
2. 先调用 plugin_workspace。未出现在工具列表时，用 tool_search 按工具名查询，通过 tool_execute 调用。缺少工具时说明需要启用内置技能库的制作工具。不要让用户找仓库。
3. 用 `{"action":"guide"}` 查看组件名和入口。按需查一种组件，例如 `{"action":"guide","components":["tools"]}`。返回的是本版本随包说明。只使用文档明确的公开 API。
4. 新建时调用 `{"action":"create","name":"text-helper","title":"文字小助手","components":["tools","commands"]}`。只在它返回的绝对目录完成各个功能。含 ui 的组合可选 position 和 ui，原生填 native，网页填 web，虚拟长列表可填 web-list。其他组件的入口由你按说明实现。
5. 续作用 `{"action":"list"}` 找草稿，按同一短名继续。不得重建覆盖。修改已安装 UI 作品优先从插件扩展的「修改已有插件」进入，其他插件只修改指定的工作副本。
6. 用 `{"action":"check","name":"text-helper"}` 检查，按返回的文件名与原因修复再查。修改后须重新检查。检查不会导入草稿。

**触发词表**（详解决策见 references/components.md 对应组件章节）：

| 你说 | 任务类型 | 去向 |
|------|---------|------|
| "做个新插件""创建插件" | 新建 | plugin_workspace 或灵感位，详见 references/workflow.md |
| "加个 /xx 命令" | Commands | references/components/commands.md |
| "做个 @xx 智能体" | Agents | references/components/agents.md |
| "做个技能""写 SKILL.md" | Skills | references/components/skills.md |
| "加个钩子""事件驱动" | Hooks | references/components/hooks.md |
| "配置 MCP 服务器" | MCP | references/components/mcp.md |
| "配置 LSP 语言服务器" | LSP | references/components/lsp.md |
| "启动动画""启动开场" | 独立进程绘制 | references/components/startup-animation.md |
| "做个主题""改配色""换区域放视频背景""主题带音乐" | Themes | references/components/themes.md |
| "做 UI 卡片""浮动卡""顶部 tab 注册自定义列表" | UI | → 调用 ui-plugin-creator 技能 |
| WebView 混合插件首开、滚动或高频刷新卡顿 | 混合 UI 性能 | `plugin_workspace` 用 `{"action":"guide","components":["ui"],"ui":"web-list"}` 查随包示例与验收方法 |
| "界面用 HTML/JS 写""内嵌网页""接 xterm/播放器/图表库" | 混合 UI | references/hybrid-web-ui.md |
| "替换整个对话区/模块级改宿主布局" | UI 模块级替换 | references/components/ui-modules.md |
| "加个工具""工具发现/延迟加载""工具结果视图""PTC 并行" | Tools | references/components/tools.md |
| "加个服务商""接新模型厂商" | Providers | references/components/providers.md |
| "做团队模板""预设 @角色组合" | Team Templates | references/components/team-templates.md |
| "hook 策略""控制 hook 触发" | Hook Policies | references/components/hook-policies.md |
| "循环策略""控制工具循环轮数" | Loop Policies | references/components/loop-policies.md |
| "主智能体运行时""自定义推理循环" | Agent Runtimes | references/components/agent-runtimes.md |
| "对话引擎""插件里跑一轮对话" | Engines | references/components/engines.md |
| "换会话存储""自定义存储引擎" | Storages | references/components/storages.md |
| "消息序列化""新协议序列化" | Serializers | references/components/serializers.md |
| "接新消息平台""通讯网关" | Gateways | references/components/gateways.md |
| "模型协议适配" | Model Adapters | references/components/model-adapters.md |
| "接新协议""流事件消费""上下文降级层""预算怎么算" | Transports / Stream Sinks / Context Tiers / Budget Resolvers | references/components/protocol-layer.md |
| "运行时注册命令/技能/智能体""接子代理执行器""窗口级服务" | Runtime Registries | references/components/runtime-registries.md |
| "metadata 写什么""hide_sidebar""primary_entry""protect/no_prune" | Metadata 键 | references/components/metadata-keys.md |
| "改 plugin.json""设置页配置" | Manifest | references/manifest.md |
| "能 import 什么""装机环境能依赖什么""SDK 有哪些""别人怎么写插件的" | 插件可用面 / 生态实测 | references/plugin-surface.md、references/ecosystem-report.md |
| "做设置卡""设置页配置卡""测试连接按钮" | 设置卡 | references/settings-card.md |
| "验证""不工作""不加载" | 验证 | plugin_workspace 的 check 和实际运行反馈 |
| "发布到市场" | 明确要求发布时 | references/publishing.md |

## 2. 渐进加载表

| 阶段 | 读取 | 何时使用 |
|------|------|---------|
| 路由决策 | 本 SKILL.md（只读这一个） | 任务进入时 |
| 脚手架与流程 | references/workflow.md | 新建插件、迭代循环、版本策略（SemVer） |
| 组件实现 | references/components.md | 开发任一组件（模板+约束+真实案例） |
| 混合 UI | references/hybrid-web-ui.md | QWidget 壳 + SDK WebView（Servo）+ QWebChannel 桥 + 前端 JS |
| manifest 与配置 | references/manifest.md | 新建/修改 plugin.json、config_schema/E1 契约 |
| 设置卡 UI | references/settings-card.md | 自绘设置卡（布局口径/联动/回显/折叠/连通性测试） |
| 测试验证 | references/testing.md | 仅限主动要求外部测试的开发者 |
| 发布 | references/publishing.md | Fork→PR 上架官方市场 |
| 排障 | references/troubleshooting.md | 报错、不加载、CI 失败 |
| 参考成品 | examples/ 与 ui-plugin-creator/examples/（浮动卡/欢迎 tab） | 工具插件、config_schema 最小骨架；UI 骨架在对方包 |

## 3. 插件解剖速览

通用草稿在工具返回的 `plugin-drafts/<name>/`，清单固定在 `<name>/.drifox-plugin/plugin.json`：

```
your-plugin/
├── .drifox-plugin/plugin.json   ← manifest（必需，插件身份证）
├── commands/*.md                ← 斜杠命令
├── agents/*.md                  ← @智能体
├── skills/<name>/SKILL.md       ← AI 技能
├── hooks/hooks.json + *.py      ← 事件钩子
├── themes/<name>/*.yaml         ← 配色
├── startup_animation/__init__.py ← 独立进程绘制（paint）
├── ui/__init__.py + *.py        ← UI 组件（register_ui）
├── web/ + <core_pkg>/           ← 混合 UI：前端资源 / 业务包（禁 import PyQt，须进 module_prefixes）
├── services/__init__.py         ← 作用域服务（apply(ctx) 或 register_services(pool)）
├── tools/*.py + icons/          ← 工具（register(registry)）
├── providers/*.py + icons/      ← 服务商（register(registry)）
├── team_templates/*.yaml        ← 团队模板
├── hook_policies/*.py           ← hook 触发策略（register(registry)）
├── loop_policies/*.py           ← 循环策略（register(registry)）
├── storages/*.py                ← 会话存储引擎（register(registry)）
├── serializers/*.py             ← 消息序列化器（register(registry)）
├── agent_runtimes/*.py          ← 主智能体推理循环（register(registry)）
├── subagent_executors/*.py      ← 自定义子代理执行器（入口注册能力）
├── interaction_entries/*.py     ← 随包交互启动入口（受信装配）
├── engines/*.py                 ← 对话引擎替换（进阶）
├── gateways/*.py                ← 消息网关平台适配器
├── model_adapters/*.py          ← 模型协议适配器
├── transports/*.py + stream_sinks/*.py   ← 协议传输器 / 流事件消费器（register(registry)）
├── context_tiers/*.py + budget_resolvers/*.py ← 上下文降级层 / 预算解析器（register(registry)）
├── .mcp.json / .lsp.json        ← MCP / LSP（插件根）
└── README.md / __init__.py      ← 说明 / 包标记（可选）
```

第三方运行依赖在清单 dependencies.pip 中声明。优先使用宿主已有的公开能力。安装和对外发布要另行确认。

组件速查（字段细节、代码模板 → references/components.md）：

| 组件 | manifest flag | 触发方式 |
|------|--------------|---------|
| Services | `services: true` | 为其他插件发布服务，见 references/components/services.md |
| Commands | `commands: true` | 用户输入 `/xxx` |
| Agents | `agents: true` | 用户输入 `@xxx` |
| Skills | `skills: true` | AI 自动匹配 description |
| Hooks | `hooks: true` | DriFox 事件触发 |
| MCP | `mcp: true` | DriFox 启动注入 |
| LSP | `lsp: true` | DriFox 启动注入 |
| Themes | `themes: true` | 设置 → 外观 → 主题风格中点选切换 |
| Startup Animation | `startup_animation: true` | 用户启用并在外观页选中，下一次启动生效 |
| UI | `ui: true` | 启动加载 + `/<card_id>` 命令 |
| Tools | `tools: true` | AI 工具调用 |
| Providers | `providers: true` | 用户选择模型/服务商 |
| Team Templates | `team_templates: true` | `/team --load=<name>` |
| Hook Policies | `hook_policies: true` | 引擎声明 hook_policy_id 生效 |
| Loop Policies | `loop_policies: true` | 引擎声明 loop_policy_id / 全局 set_active |
| Agent Runtimes | `agent_runtimes: true` | 驱动宿主提供的推理、工具执行与回复步骤 |
| Subagent Executors | `subagent_executors: true` | 智能体 kind 匹配已授权执行器入口，见 references/components/agents.md |
| Interaction Entries | `interaction_entries: true` | 随包交互启动入口；需受信装配契约，普通插件不能越权注册 |
| Engines | `engines: true` | 替换主窗口对话引擎（进阶） |
| Storages | `storages: true` | 设置卡选择存储后端 |
| Serializers | `serializers: true` | ModelAdapter 的 serializer_id 命中 |
| Gateways | `gateways: true` | 平台连接后收发消息 |
| Model Adapters | `model_adapters: true` | worker 按 llm_config 打分 resolve |
| Transports | `transports: true` | ModelAdapter 声明 transport 时接管请求发出；缺省回退 `openai_chat` |
| Stream Sinks | `stream_sinks: true` | transport 吐出的 StreamEvent 驱动 worker 状态机 |
| Context Tiers | `context_tiers: true` | 上下文 cascade 按 order 逐层降级，达标即停 |
| Budget Resolvers | `budget_resolvers: true` | 算 cascade 的输入预算（按模型上下文容量） |

## 4. 硬停止与兼容判断

- 不得引入禁用 UI 库。检查不通过时先移除依赖和旧实现，再验证。GUI 线程禁止网络、磁盘和进程等待。
- 目标宿主的公开 SDK、能力目录及组件契约优先于技能快照。没有源码时查随包参考、离线目录和目标版本的公开接口。未收录只能说明尚未确认。无法核实则说明缺口，禁止捏造接口、越权或直接导入宿主内部实现。
- 只修改插件时不改宿主。无法验证的环节明确列出。市场校验失败不得发布。

## 5. 验证与闭环

- 交付时告诉用户做成了什么、试哪个操作、预期看到什么。清楚区分已写好、静态检查通过、已运行、已安装。未验证的行为直接说明。
- 灵感位按当前提交的 result.json 判断是否加载，安装留给用户在面板里确认。其他类型检查完成后只交付独立草稿，说明启用后会运行什么和所需权限，未经用户确认禁止写正式插件目录、启用或对外发布。
- 普通制作不执行技能包自检、市场校验、宿主开发测试或同步任务。需要更详细的组件契约时仅使用本技能随包的 references。
