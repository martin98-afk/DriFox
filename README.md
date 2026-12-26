<!-- README.md -->
<p align="center">
  <img width="16%" align="center" src="images/drifoxlogo.png" alt="logo">
</p>
<p align="center">
  <img width="40%" align="center" src="images/drifoxtext.png" alt="logo">
</p>

<div align="center">

![Python](https://img.shields.io/badge/Python-3.14%2B-blue)
![License](https://img.shields.io/github/license/martin98-afk/DriFox)
![Stars](https://img.shields.io/github/stars/martin98-afk/DriFox)
![Downloads](https://img.shields.io/github/downloads/martin98-afk/DriFox/total)
![Last Commit](https://img.shields.io/github/last-commit/martin98-afk/DriFox)
![Version](https://img.shields.io/badge/version-0.8.0-brightgreen)

</div>

<h1 align="center">DriFox 飘狐 — AI 智能体团队编排平台</h1>

<p align="center">
  <b>不是聊天框，是一间只有你一个员工的 AI 公司。</b><br>
  Leader 派单 · 团队单标签 · 团队任务板 · 多团队并存 · 跨团队协同 · 任意 OpenAI 兼容模型
</p>

---

## DriFox 是什么

DriFox 是一个桌面 AI 智能体工作台。它把「一支 AI 团队」装进了你的电脑。

**每支团队在侧栏只占一个标签。** 在输入框上方点「成员」查看分工和实时状态，点击成员卡或搜索名字即可切换。每位成员拥有自己的消息、模型、工具权限和输入草稿。Leader 拆需求、按 P0/P1/P2 三级协议派单；成员在各自页实例里并行推进，通过文件邮箱回报结果；你只负责定方向、做验收。整场协作摊在一块任务板上：共享任务清单记录谁领了什么、做到哪一步，消息泳道按时间画出每一次派单、处理与回报。同一台机器上可以并行跑多支团队，跨团队消息带来源与去向标记，随时一键恢复任何一次团队协作的完整对话现场。

这个项目的出发点很朴素：把工程团队真实协作中那些被验证有效的实践——派单、并行、评审、交接、断点恢复——整套搬进 AI 智能体场景，而不只是做一个「能聊天的框」。

「分工」在 DriFox 里是动词：每个成员的工具权限都透明可见、实时可调。团队靠分工明细的工具权限释放不同身份智能体的能力——测试成员不该碰部署命令、探索成员拿不到写权限——而你在任何时候都能看到谁握着哪些工具、随时收紧或放开。权限调整即时生效，不重启、不重建会话。

作为工具，它是完备的：多智能体编排、团队任务板、工具权限实时控制、Git worktree 管理、定时任务、文件树与成果栏、多平台 IM 接入、40 个内置插件、13 套主题、MCP 协议与任意 OpenAI 兼容端点。

作为搭档，它是顺手的：工具权限随时可见、随手可调；消息卡片自带审查 / 分支 / 复制，待办与计划内嵌；长对话自动交接，换会话不断档，旧会话原始转录可随时回查。

## 功能特性

**查找会话** · 点击侧栏「新建对话」右侧的「···」，选择「搜索会话」即可输入关键词。标题匹配的会话优先显示，输入至少 3 个字符还会搜索消息正文。按回车打开排在首位的普通会话，按 Esc 收起搜索框。历史会话统一在左侧会话树中查找。

**新对话首页** · 完成或跳过首次使用指引后，小狐狸、问候语和输入框居中显示。启动时会先为首页预留位置，加载欢迎页插件时输入框保持居中。新建会话入口保留在侧栏。启用欢迎页插件后，页签显示在输入框下方。切到「助手」「更新」等页面时，输入框随页签一起下移并展开，切回首页后恢复居中，未发送的草稿和附件会保留。插件页内容较短时贴近输入区，较长时从顶部开始滚动。插件页之间切换时，正文淡入淡出，输入框保持原位。发出首条消息后，页签淡出，输入框移至底部。开启减少动态效果时直接切换。点击小狐狸，气泡淡出，狐狸从蜷坐姿势探头舒展，在头像内顺时针追着尾巴跑一圈。回到原位时，尾巴轻轻收起，气泡随之淡入。开启减少动态效果时使用静态图标。

**消息输入框** · 项目和分支菜单会按窗口空间调整可见行数，列表可以滚动，常用操作并排显示在菜单底部。输入消息时圆形发送按钮亮起。模型按钮默认省略服务商前缀，悬停可查看完整 ID，发送请求时仍使用完整 ID。启用分级思考后，点击模型旁的强度刻度可循环切换档位，悬停可查看原始值。聚焦后暂停提示语轮播，输入 `@` 可引用项目文件。

**AI 回复** · 执行时间线显示操作总数与失败次数，悬停标题可查看摘要，点击可展开过程。进行中的任务置顶显示，全部完成后自动收起。正文下方按需显示任务列表、成果、更改和子代理。点击标题可展开明细，收起后仍能查看进度、成果缩略图和文件增删行数。

**回复页脚** · 生成时显示流动波形和耗时，开启减少动效后波形保持静止。回复结束后可在左侧复制回复或从该条消息创建分支。点击模型名可切换到对应配置，悬停耗时和生成速度可查看详情。生成速度由轨迹插件提供。

**新建对话** · 不同项目分别保留未发送的文字和附件，切回项目可以继续编辑。未选择模型时，点击输入框下方的「选择模型」即可添加供应商或选择已有模型。

**对话操作** · 点击对话页右上角的「···」可重命名、置顶或取消置顶、分享、创建聊天分支、归档或删除当前对话。归档后可在「历史会话」的「归档」页恢复；永久删除需要再次确认。

**团队编排** — 同一支团队共用侧栏入口，成员通过文件邮箱通信，Leader 按 P0/P1/P2 三级协议派单（紧急打断 / 任务变更 / 普通补充）。团队共享一份任务清单：任何成员都能建任务、指派或认领、上报进度、标记完成，改派留下交接记录。支持多团队并存（run_id / team_label）、跨团队邮件放行与打标、一键恢复团队 + 每个成员的历史消息。

**团队任务板** — 以团队成员身份从顶部打开。**团队任务**视图是全队共享清单：负责人、进度、完成人、改派与交接记录都在一处，待认领任务可被任意成员领走，多人同时认领只有第一个成功。**消息泳道**视图按时间还原本次团队运行：谁发给谁、何时回复、收件人从开始处理到结束的时段、失败重试。派单时带上任务编号，点开泳道中的邮件即可跳到对应任务。看板只读邮箱快照，不影响成员收件；打开先取最近 64 封，可继续向前翻页；字号跟随全局设置。入口只在当前窗口确实是团队成员时出现，每个会话独立记住视图、筛选、选中任务和滚动位置。

**多智能体系统** — 9 个内置智能体：build（编码）/ plan（规划）/ explore（探索）/ review（审查）/ code-reviewer / leader（团队领导）/ task-executor / compaction / title。支持并行派发、DAG 工作流编排（失败级联跳过）、per-agent 工具白名单与模型隔离，可自定义、可插件扩展。

**工具权限实时控制** — 每个会话和团队成员都有独立的权限控制器，全部工具的开关与策略一览可见。单工具可设「直接拒绝」或「询问用户」（执行时弹确认框）两种关闭策略；任何调整即时生效，立即作用于下一次工具调用，无需重启。智能体或团队角色激活时，按其权限模板接管工具集（白名单 / deny / ask 逐条声明）——不同身份的成员岗位，获得按分工裁剪的工具能力；输入框常显危险 / 安全工具计数与当前控制方，模板接管时按钮高亮标识，一键「恢复」回用户偏好；用户手动开启的工具优先于模板，不会被静默剥夺。

**助手中心** — 多款内置人格一键切换（墨工 / 黄油 / 花子 / 阿明 / 毒蛇，或关闭人格）。每个助手拥有双层长期记忆（跨项目全局笔记 + 项目笔记 + 每日工作日志，由模型自主读写）、专属经验库（跨会话沉淀踩坑与工作习惯）和五档工具预设（全量 / 只读 / 极简 / 仅搜索 / 无工具）。选「仅搜索」时，模型先看到搜索和执行入口，用到某项工具时再获取它的参数。

开启助手的「项目笔记」后，从 Git 仓库子目录开始聊天会按工作树根到工作目录加载项目指令。每层优先读取 `AGENTS.override.md`，其次读取 `AGENTS.md`。正文合计最多 32 KiB。

安装后可以直接在聊天框问「怎么接入自己的模型？」「如何从上次的回答分支？」或「为什么看不到团队任务板？」。也可输入 `/drifox-help` 调出随软件分发的[DriFox 使用指南](plugins/system-skills/skills/drifox-help/SKILL.md)。工作树管理页的「回合改动」支持记录、预览和按文件恢复。操作步骤见[查看和恢复回合改动](plugins/system-skills/skills/drifox-help/references/harness.md)。

**上下文管理** — 8 层 tier cascade 降级链：图片剥离 → 去重 → 工具结果截断 → 超限落盘 → 参数截断 → 摘要化 → 尾保留 → LLM 压缩。阈值与开关全部可视化配置，Token 预算环形图实时反馈。

**模型接入** — 12 家内置服务商：DeepSeek / 智谱 AI / 阿里云 DashScope / 百度千帆 / 火山方舟 / MiniMax / SiliconFlow / Google Gemini / GitHub Copilot / CodeBuddy / OpenCode Zen / OpenCode Go。Copilot 与 CodeBuddy 支持 OAuth 登录；任意 OpenAI 兼容端点可加为自定义服务商；模型元数据从 models.dev 动态同步，服务商编辑卡的每个模型可手动声明多模态 / 思考开关 / 思考参数与强度 / 上下文长度 / 输出上限（声明优先于自动识别）；同名模型在不同服务商下的参数完全隔离。模型参数卡的「接口入口」可按模型手选协议通道：自动（gpt 主版本号 ≥5 判定）/ Responses API / 已注册协议插件；第三方网关不一定提供 `/v1/responses`，手选后 404 请回退自动。

**MCP 系统** — 完整 Model Context Protocol 支持，含 OAuth 2.1 授权流（元数据发现 / PKCE / 动态客户端注册 / token 自动刷新），Notion 等需授权的服务一次登录即可使用；MCP 工具自动并入工具池。

**插件系统** — 40 个内置插件（29 个系统组件插件 + 11 个功能插件）。插件可贡献：工具、命令、智能体、技能、主题、Hook、MCP、模型适配器、存储引擎、网关平台、UI 组件（浮动卡片 / 内容渲染器 / 消息工厂 / 独立窗口 / 设置卡 / 侧栏入口 / 输入区按钮）。官方市场一键安装，watchfiles 热更新，即改即生效。

**安全** — API Key 三档保存：系统钥匙串（本机凭据库保存，云端私有仓库同步明文）/ 密码加密（云端同步密文，换机输同一密码解出）/ 明文（配置和云端均为明文）；OAuth token 走系统凭证库。安全中心提供命令解壳判定、路径白黑名单、网络外传检测、删除审批（删除类命令强制审批）、垃圾桶软删除（删除文件自动移入垃圾箱，误删可找回）、进程资源配额，全部可视化配置；企业网络的 TLS 拦截场景自动委托系统信任链校验。审批策略可配（审核处理）：人工审批（可设超时与超时处理：拒绝 / 允许 / AI 审核）或 AI 审批（由所选审核模型自动判定放行 / 拒绝，失败回落人工审批）。

**首次使用** — 引导页可添加服务商、选择聊天模型，也可配置账户云同步、选择 API Key 保存方式、调整工具安全设置或切换插件启动模式。在「系统设置 → 外观」可选择浅色、深色或跟随系统。切换后，已打开的侧栏、设置页和插件窗口同步换色，后台对话在切回时更新。界面字体和对话字体可分别设置。首次安装时两项均使用系统界面字体，升级后原有字体保留为对话字体。

**界面与交互** — 点击标题栏分支名可在左侧边栏查看当前工作树，分享记录在右侧工作台打开。无边框窗口 + 自定义标题栏，系统托盘常驻，全局热键（`ALT+Z`，可自定义）全局唤起 / 隐藏；工作台挤压折叠（拖拽落定智能让位、压穿自动折叠、按原宽恢复、per-tab 宽度记忆）；消息卡片支持审查（diff 统计）/ 分支 / 复制 / 内嵌待办与计划卡；ECharts 交互图表、词云生成、Markdown / HTML / 图片原生渲染；13 套主题、深浅自动适配。

**长回复选取** — 在助手回复中按住鼠标左键，滚动滚轮或用触控板上下滚动，即可跨屏选择文字。拖到聊天区上沿或下沿会自动滚动，越靠近边缘越快。移回中间暂停，松开左键完成选择。自动滚动时也可以反向滚动滚轮，缩小选区。

**截图标注** — 双击输入框正文或附件栏中的图片即可预览。预览与聊天图片共用窗口内的看图模式，支持滚轮缩放和拖动平移。点「标注」可用画笔、矩形或箭头标记位置，或选「文字」后直接在图上输入注释。点「应用到输入框」后，草稿会引用按原始分辨率保存的标注副本；按 Esc 可取消。

**通知快捷回复** — 在设置中开启「智能体完成通知」后，DriFox 在后台完成回复时会显示通知。在 Windows 通知中输入文字并点击「回复」即可继续原会话，聊天框中的草稿和附件会保留。点击通知正文可打开对应标签页。

**提问导航** — 悬停聊天区右缘的短刻度可展开当前会话的提问列表，点击条目跳回原消息。也可用 Tab 聚焦刻度，按 Enter 展开、方向键选择、Enter 跳转，Esc 收起。列表覆盖在正文上，不改变消息宽度。

**会话与产物** — 历史 / 归档 / 搜索；消息级分支（从任意消息分叉新对话）；会话分享一键发布为在线 HTML 页面；消息卡片成果栏展示工具产出的文件；file-tree 与 Git worktree 页常驻侧栏；文件撤销。

**多平台网关** — 企业微信 / 钉钉 / Telegram / Discord / 飞书 / Slack / WhatsApp 平台框架，QQ 与微信机器人适配器见社区插件仓 [`drifox-plugins2`](https://github.com/martin98-afk/drifox-plugins2)，让 AI 团队在你常用的 IM 上随时响应。

**账户云同步**：系统配置 → 个人信息，选择 Gitee 或 GitHub，通过浏览器 OAuth 登录。未启用授权的平台不要求用户填写令牌。可手动同步或每小时自动同步。

## 与 Claude Code / DeepSeek Harness 的核心差异

> **比较时点**：2026-08-17（竞品列）；DriFox 列已更新至 v0.7.11。
> Claude Code Agent Teams 为 **research preview / experimental**（需 `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` 启用）。
> DeepSeek Harness 为 **developer preview**（2026-08-13 发布）。

| 维度 | **DriFox** | Claude Code (Agent Teams) | DeepSeek Harness (`dsh`) |
|---|---|---|---|
| **核心定位** | 多团队并存 + Leader 派单 | 单团队多 worker + 1 orchestrator | 插件编排 + 可调用 Claude Code / Codex 作 subagent |
| **多团队并存** | ✅ **run_id / team_label**（M1，同进程跑多个团队） | ❌ 单会话单团队 | ⚠️ plugin-based，无显式多团队概念 |
| **跨团队互通** | ✅ **跨团队邮件放行 + from_run_id/to_run_id 打标** | ❌ | ❌ |
| **协作过程可视化** | ✅ **团队任务板**：共享任务清单 + 消息泳道，任务与邮件互相跳转 | ⚠️ CLI 任务列表，无泳道视图 | ❌ |
| **团队模型** | 团队单标签 + 独立成员会话 + 文件邮箱（原子 JSON 写） | `.claude/teams/<id>/inbox/`（`<teammate-message>` 注入） | Cordis plugin + `@deepseek-ai/dsh-tool-subagent*` |
| **子智能体↔子智能体通信** | ✅ 邮件 peer-to-peer（leader 通过话术协议兜底） | ✅ sendMessage（agent↔agent 直发 + 广播） | ✅ continuable activation + `relay` form |
| **可继续子智能体** | ✅ 单子智能体支持跨轮追问、按轮分叉、检查点恢复 | ⚠️ cold resume 支持 partial | ✅ continuable activation（FIFO inbox + cold-resume） |
| **打断机制** | ✅ **协议层 P0/P1/P2**（写在 agent prompt 里） | ⚠️ 平台 API `interrupt_agent` | ✅ 平台 API `SubagentRuntime.interrupt` |
| **Agent Persona 隔离** | ✅ per-agent `prompt`/`description`/`color`/`temperature`/`model` | ✅ 子智能体独立 system prompt | ✅ `deployment.persona` 影子模板 |
| **工具隔离** | ✅ per-agent `tools` 白名单 + `PermissionResolver` | ✅ `allowedTools` in `.claude/agents/*.md` | ✅ `toolFilter`（`tools.restrict()`） |
| **工具权限实时控制** | ✅ **每成员独立面板 + 即时生效**：逐工具开关 + deny/ask 策略，改完下一次调用即生效；智能体接管时按分工裁剪能力，用户手动调整优先于模板 | ⚠️ 改 `allowedTools` 需重启会话 | ⚠️ `toolFilter` 定义于构造期 |
| **输出结构化** | ✅ 邮件 dict 契约（`from_agent`/`to_identifier`/`status`/`result`/`run_id`） | ❌（无原生 schema） | ✅ `outputSchema` + `assertObjectJsonSchema` |
| **委派深度限制** | ❌ | ❌ | ✅ `depthLimit`（descriptor 校验） |
| **会话内容级恢复** | ✅ **一键恢复团队 + 每个成员的历史消息** | partial（session resume，不含内容恢复） | ✅ cold-resume |
| **多模型后端** | ✅ **原生 OpenAI 兼容**：DeepSeek / 智谱 / DashScope / 千帆 / 火山方舟 / MiniMax / SiliconFlow / Gemini / GitHub Copilot / CodeBuddy / OpenCode Zen / OpenCode Go 共 12 家内置 + 自定义端点 | ⚠️ 需 proxy（claude-code-proxy / claude-code-openai-wrapper / Bifrost gateway） | ✅ plugin-based，可接入任意 LLM 适配器 |
| **开源协议** | GPL-3.0-or-later | 闭源（商业） | MIT |
| **技术栈** | Python 3.14+ / PyQt5 | TypeScript / Node | TypeScript + Cordis 插件框架 |
| **开发成熟度** | v0.7.11（持续迭代） | 研究预览（v2.1.32+） | 开发者预览（2026-08-13） |

### DriFox 最值得说的五件事

1. **多团队并存（M1）**——同一进程跑产品 / 后端 / 前端 / 测试等多个团队，跨团队消息放行 + `from_run_id/to_run_id` 打标可追溯。Claude Code / Harness 都不支持。
2. **协议层 P0/P1/P2 打断**——通过 `plugins/system-agents/agents/leader.md` 的话术协议实现，不需要平台 API 改造，加 P3/P4 改一行字就全员生效。Claude Code / Harness 都用平台 API（更结构化但扩展成本高）。
3. **会话内容级恢复**——`_on_team_restore_requested` 按 run_id 查 SQLite 收集成员会话，逐 agent 建页实例并注入历史消息，恢复的不是空页而是**完整对话上下文**。
4. **工具权限实时控制**——UI 面板逐工具开关（deny / ask 双策略），改动即时作用于运行中的会话；团队分工通过角色权限模板落地，不同成员按岗位获得不同工具能力，用户手动调整始终优先于模板。
5. **协作过程可视化**——一次团队运行在任务板上摊成两个视图：共享任务清单记录任务、负责人、进度与每次改派，消息泳道画出派单、对方处理时段与重试。复盘时不必逐个翻成员对话。

---

## 团队编排深度说明

### 团队入口和成员切换

每次运行在侧栏列表和工作区树中各显示一个团队入口。首次进入时优先选择 leader，之后记住上次查看的成员。同一模板可并行启动多次，重名成员用窗口编号区分。

- 点输入框上方的「成员」展开或收起列表。队长固定在左侧，其他成员可用滚轮、触控板或拖动底部细条横向浏览。点当前成员名打开全员搜索，方向键选择，回车切换。右键成员可操作单个会话。
- 挂载团队抽屉时，「排队」和「成员」共用一块展示区域。队列清空后恢复原来的成员列表状态。其他成员需要确认或发生错误时，点提醒即可切过去。撤销按钮和倒计时仍可直接使用。
- 插件入口按优先级排列，放不下的收进「更多」。接入方法见 [输入托盘插件](docs/plugins/ui-slots.md#输入托盘插件)。

普通会话通过团队工具发起组队后，点输入框上方的「我的团队」查看关联的运行。选中团队可给 Leader 单独派单、查看回执或进入成员对话。进入团队后，点窗口顶栏的「团队」打开看板。待确认与出错的团队优先显示。关联按会话保存，原会话仍打开时可从成员栏或看板直接返回。

同名团队显示队长窗口编号。成员使用 `team_manage` 增删人员时默认只操作本次运行。同名团队需在 `team_name` 中填写 `run:完整运行ID`，可通过 `action="list"` 查询。新建任务仅切换当前团队，并继承本队的发起会话、模板、项目和工作目录。

「回执」显示该团队最近一次外部派单的 Leader 回复，最多保留 4096 个字符，完整内容可到成员会话查看。回复不会自动写入发起会话的模型上下文。关闭或禁用团队看板插件后仍可查看成员和派单。

### 独立成员会话与文件邮箱

```
~/.drifox/teams/
├── default/                     ← 团队目录（每个团队一个目录）
│   ├── team.json                ← 团队元信息 + 成员列表
│   ├── tasks/                   ← 共享任务清单（每任务一个 JSON，编号固定）
│   └── mailboxes/{window_id}/   ← 每个成员的消息邮箱（JSON 文件）
│       ├── {mail_id}.json
│       └── ...
├── team_product/                ← 另一团队（M1 多团队并存）
└── ...
```

- **每次团队运行共用一个侧栏标签**，内部按 `window_id` 定位成员
- **每个成员 = 1 个独立 Agent 身份**（per-agent 工具白名单 / 提示词 / 模型）
- **邮件** = 团队目录下的 JSON 文件（原子写：tmp + `os.replace`）
- **Leader** 通过 `team_send_message(to_agent, message)` 派单，成员处理完自动通过 Stop hook 回复结果

### Leader 的三级打断协议（`plugins/system-agents/agents/leader.md`）

| 标记头 | 级别 | 适用场景 | 成员预期行为 |
|---|---|---|---|
| `【⚠️ 紧急打断 P0】` | 最高 | 用户指令变更、安全/数据风险、全局阻塞依赖 | 立即暂停当前子任务 → 优先处理 → 秒回确认 |
| `【🔁 任务变更 P1】` | 高 | 依赖变化、需求调整、上游成果修正 | 完成当前原子步骤后优先处理（不中断中途工具循环） |
| `【📝 补充 P2】` | 普通 | 进度询问、接口约定同步、非紧急澄清 | 不打断；在自然暂停点（子任务完成/回合间隙）回复 |

每条打断消息必须含六要素：**标记头 / 来源原因 / 受影响任务编号 / 具体指令 / 预期响应 / 恢复计划**。
防滥用规则：**P0 仅限三类**（用户指令变更 / 安全数据风险 / 全局阻塞依赖）；**每任务 P0 ≤1 次**；**能重派不打断**。

### 多团队并存（M1）

- **run_id** 标识一次团队运行；**team_label** 标识团队对外名
- `TeamManager.get_member_run_id(window_id)` 反查成员所属团队
- **跨团队邮件放行 + 打标**：`mail dict` 写入 `from_run_id` / `to_run_id`，历史面板可追溯
- 顶层 `team_members` 快照与 `members` 双写，恢复时优先快照

### 团队任务板：把协作摊开

![团队任务板](images/团队任务板.png)

同一块看板两个视图，数据来自团队邮箱与共享清单的只读快照，看板不参与收发：

- **团队任务**：全队一份清单。`team_task(action="create", title=..., assignee=...)` 建任务并指派；负责人留空即进入待认领池，成员用 `action="claim"` 领取，多人同时认领只有第一个成功。`progress` 上报整数百分比，标为 `completed` 时自动记下完成人与时间。任务编号在团队内固定且永久保留，删除后也不再复用；改派记录操作人、时间与交接双方，完成后锁定标题、负责人、状态和进度。
- **消息泳道**：横轴是成员，纵轴是时间。每条邮件画出从发送到对方处理的区间，处理中的时段连续可见，未结束的区间延伸到当前末行，重试单独标记。打开先加载最近 64 封，可点击「加载更早消息」继续向前翻。标题被截断时悬停看摘要，点击行读正文。
- **任务与邮件的关联**：派单时带 `task_id`，在泳道里选中这封邮件即可跳到对应任务；日常沟通只留在泳道，成员各自的 `todowrite` 仍归个人会话。

入口只对当前窗口的真实团队成员显示，退出团队或切到普通会话即收起；换成另一团队再打开，看到的是那个团队的任务与邮件。每个会话独立记住选中的视图、状态筛选、选中任务和滚动位置。看板字号跟随全局缩放，成员名被列宽截断时悬停可看完整名字与窗口 id。

### 一键恢复团队 + 历史会话

在「历史会话」里找到团队条目，悬停后点「恢复团队」。DriFox 恢复一个团队标签，分别载入各成员的历史消息。这次恢复拥有独立的团队运行 ID（`run_id`），每个成员也获得新的会话 ID（`session_id`），可与其他团队并行工作。

### 派单最佳实践（来自 leader.md）

- **并行优先、流水线作业、最小化总完成时间**
- 首波无依赖任务一次性同时派出（不要分开发）
- 收到汇报即派下一波（不要"先验收再派发"两步串行）
- 探索类子任务与修改类子任务并行（若有 explore 角色）
- 失败不卡死：派给备用成员或拆分后重派

---

## 记忆系统

每个助手都有一套跨会话的长期记忆。DriFox 的路线是「模型主权」：不做后台自动编译管线，而是给模型专用的记忆读写工具与一套门禁纪律——模型自己决定记什么，系统保证记忆不会烂掉。

### 三层结构（每助手独立）

| 层 | 位置 | 上限 | 用途 |
|---|---|---|---|
| 全局记忆 | `<app_data>/assistant_hub/<助手>/MEMORY.md` | 默认 4000 字符 | 跨项目的稳定偏好与最珍贵经验，准入极严 |
| 项目记忆 | `<工作目录>/.drifox/memory/<助手>/MEMORY.md` | 默认 3000 字符 | 当前项目的坑、决策与易错点，随目录走、随 git 管 |
| 每日工作日志 | `<工作目录>/.drifox/memory/<助手>/YYYY-MM-DD.md` | 单条 400 字符，append-only | 实质工作的原始沉淀，蒸馏的原料 |

### 读写与注入

- 模型通过 `memory_read` / `memory_write` 两个专用工具自主维护记忆：日志追加、项目/全局笔记整体更新；写路径全部原子替换 + per-path 锁，日期参数严格校验防路径穿越。
- 每个新会话自动注入记忆块与近 7 天日志索引；记忆超限时截断并附整理指令，逼模型先整理再写入。
- 写入完成后不主动失效 system prompt 缓存：新记忆随时可读、新会话自然生效，不浪费 API 前缀缓存。

### 蒸馏门禁

记忆防腐的防线不是定时任务，而是一道「新日门禁」：新的一天首次写日志时，只要存在未蒸馏的旧日志，写入会被暂时拒绝，并返回一张完整工单——逐日读取原文 → 校对去伪 → 并入项目记忆 → 严选全局记忆 → 逐日打标。打标即重命名（`YYYY-MM-DD.md` → `YYYY-MM-DD.distilled.md`），档案保留可查、幂等可续作；全部打标完成后重试写入自动放行。超期 30 天未蒸馏的日志还会在系统提示中持续提醒。

### 配套

- **置顶记忆**：人工提示，会话启动注入，永不衰减，UI 逐条增删。
- **经验库**：从近期记忆反思提炼工作心得，超水位自动压缩合并，分类沉淀。
- **开关与上限**：助手级配置；关闭记忆后写入暂停、读取仍可用；字符上限助手级可调。
- **云同步**：助手配置与记忆纳入 云同步，跨设备即用。

### 架构图

```mermaid
flowchart TD
    A["会话中的模型"] -->|"memory_write 写入"| G{"新日首写门禁"}
    G -->|"存在未蒸馏旧日志：拒绝并派发蒸馏工单"| D["模型执行蒸馏<br/>校对 → 并入项目 → 严选全局 → 打标"]
    G -->|"无待蒸馏：放行"| S
    D -->|"打标后重试写入"| S
    subgraph S["长期记忆存储（每助手一套）"]
        S1["全局记忆 MEMORY.md<br/>跨项目 · 4000 字符"]
        S2["项目记忆 MEMORY.md<br/>绑定工作目录 · 3000 字符"]
        S3["每日工作日志<br/>append-only · 打标后归档"]
    end
    S -->|"memory_read 按需读取"| A
    S -->|"新会话注入：记忆块 + 近 7 天日志索引"| C["system prompt"]
```

---

## 截图

![软件界面](images/软件界面.png)

![团队任务板](images/团队任务板.png)

![软件介绍](images/软件介绍.png)

![Release Poster](images/release-poster-v0.6.0.png)

使用中遇到问题欢迎加入技术支持群反馈：

![技术支持](images/技术支持.jpg)

---

## 快速开始

### 环境要求

- Python 3.14+
- PyQt5 >= 5.15.0

支持 Windows / macOS / Linux。

### 下载安装

从 [Releases](https://github.com/martin98-afk/DriFox/releases) 下载对应平台的安装包：

- **Windows**：`.exe` 安装包（Inno Setup）
- **macOS**：`.dmg`（Apple Silicon / Intel）
- **Linux**：`.AppImage`

### 源码运行

```bash
git clone https://github.com/martin98-afk/DriFox.git
cd DriFox
pip install uv
uv sync
# 可选依赖组
uv sync --group dev        # 开发工具（pytest / ruff / mypy）
uv sync --group build      # 跨平台打包（PyInstaller）
uv sync --all-groups       # 全部安装
```

```bash
python main.py
```

macOS 直接运行 `python main.py` 时，默认使用 `MallocSpaceEfficient=1`。首次进入脚本时会用同一 PID 重新执行一次 Python，让分配器在初始化时读取配置。调试器或外部启动器接管时跳过自动重启。可用 `MallocSpaceEfficient=0 python main.py` 关闭，显式设置的值会保留。

> 通讯平台（企业微信 / 钉钉 / Telegram / Discord / 飞书 / Slack 等）的平台适配器已迁至社区插件仓
> [`drifox-plugins2`](https://github.com/martin98-afk/drifox-plugins2)，SDK vendor 在插件 `deps/` 内，主程序不携带。

### 后台自测（源码版）

用 `uv sync --group dev` 安装开发依赖，启动源码版后直接在聊天框输入 `/selftest` 并按回车。无需选择模型。自测在独立进程里复用一个离屏窗口，用临时数据和 Qt 控件事件操作界面，不占用桌面鼠标和键盘。

| 命令 | 用途 |
| --- | --- |
| `/selftest` | 依次检查项目草稿和附件、无模型发送、临时会话、设置搜索与侧栏搜索 |
| `/selftest history` | 只检查从「新建对话」右侧的更多菜单搜索并打开会话。也可选 `draft`、`temporary` 或 `settings` |
| `/selftest status` 和 `/selftest stop` | 查看进度或提前停止。同一进程同时只运行一轮，超过 120 秒自动停止 |
| `/selftest report` | 在浏览器中打开本次运行的本地报告，可查看截图、分项耗时、JSON 结果和日志 |

Agent 获得工具权限后可调用 `ui_selftest`，默认等待本轮结果，也可用 `action` 指定 `start`、`status`、`stop`。命令行可运行 `uv run python -m tools.ui_selftest`，加 `--case history` 可单独验证侧栏搜索。报告保存在系统临时目录。打包版不包含测试组件。

### 首次配置

首次启动时，在引导页添加服务商，通过 API Key 或 OAuth 登录，再选择聊天模型。也可跳过引导，稍后在设置中配置。模型元数据启动时从 models.dev 自动同步，24 小时缓存，增量合并。

引导页的「账户与安全」可以按需配置：

- **API Key 保存方式**可选系统钥匙串、密码加密或明文。使用密码加密后，可在另一台设备上用同一密码解锁同步的密钥。
- **账户云同步**：登录后首次同步，之后每小时检查一次，可关闭定时或点击「立即同步」。同步本人私有 `DriFox_settings` 仓库中的完整供应商配置、全部 API Key、模型参数及常用偏好，配置文件上限 128 KiB。密码加密模式上传 API Key 密文，钥匙串和不加密模式上传明文，因此后两种模式的私有仓库文件包含可直接读取的 API Key。新设备登录后会拉取配置，密码模式下输入同一密码恢复密钥。OAuth 账号需在新设备重新授权。设备路径、OAuth 登录凭据、插件和会话不参与此配置同步。自动同步关闭时请点「立即同步」。首次同步以云端已有配置为准。

  发布方：GitHub OAuth App 启用设备流，构建时提供 `DRIFOX_GITHUB_CLIENT_ID`（私有仓库需要 repo 权限）。Gitee 回调 `http://localhost:18923/callback`，提供 `DRIFOX_GITEE_CLIENT_ID` 和 `DRIFOX_GITEE_EXCHANGE_URL`（发布方 HTTPS 服务接收授权码或刷新令牌 JSON，向 Gitee 换取令牌，返回 OAuth JSON）。仅源码开发可在本地设置 `DRIFOX_GITEE_CLIENT_SECRET`，禁止打入发行包。终端用户不填写开发者参数。
- **安全中心**分为「执行限制」「审批规则」「备份与恢复」。审批规则内可以启用执行前检查，并选择人工或 AI 审批。
- **macOS 系统沙箱**使用系统自带的 Seatbelt。在「执行限制」中可选只读、工作区可写，或工作区可写并禁网。命令沙箱开启期间，删除交由受限进程处理。
- **Windows 执行限制**可将内置文件工具设为只读、仅工作区可写或当前用户权限（默认），即时应用于新建、编辑和批量编辑。终端命令按当前账户权限运行，可在「审批规则」中启用执行前检查。「执行限制」还可设置受管进程的内存、进程数和 CPU 时间上限。
- **插件启动模式**可切换到仅加载系统插件的安全模式，确认后重启生效。下次从桌面正常启动时恢复正常模式。

在「系统设置 → 通用 → 系统通知」可为回复完成、提问和人工授权选择提示音。除系统默认和静音外，还有 8 种内置音效。点击「试听」可直接播放，不会发送通知。开启「窗口在焦点时不通知」后，聊天窗口在前台时不会提醒。崩溃通知单独控制下次启动时的提示横幅。

「通用」里的消息身份行会随开关即时更新。纯 Qt 渲染作用于新加载的助手消息，单实例限制在重启后生效。开机自启和锁屏远程目前仅支持 Windows。

在系统设置左侧输入「对话字体」「回车」「模型缓存」或「API Key」可筛选相关页面，也可以用空格组合关键词，按回车打开首个结果。「插件与集成 → 插件设置」默认显示有配置项的插件。插件列表上方可搜索名称和配置字段，或按配置状态与组件类型筛选。选择「待配置」可集中补齐缺项，选择「全部」可查看无配置项插件。详情右上角可切换「配置」「权限」和「关于」。左上角的「显示设置导航」和「选择插件」可在两个目录之间切换，并保留当前插件表单。

---

## 架构概要

```
┌──────────────────────────────────────────────────────────────┐
│                    DriFox v0.7.11 架构                      │
├──────────────────────────────────────────────────────────────┤
│  UI 层      标签页宿主 / 消息卡片 / 工作台 / 输入区                │
│             标题栏 + 侧栏 / 设置面板 / 浮动卡片 / 系统托盘     │
│  渲染层     Markdown→HTML / ECharts / 图片 / 代码高亮         │
│             差分渲染 / 惰性消息释放                          │
│  引擎层     对话引擎 / 工具执行 / 插件管理 / 团队系统          │
│             Agent 管理 / Hook / 上下文 Pipeline / Gateway     │
│             MCP / LSP / 定时任务 / 记忆 / 单实例控制           │
│  存储层     会话 SQLite / 记忆系统 / 日志持久化 / 配置云同步   │
└──────────────────────────────────────────────────────────────┘
```

引擎层通过插件化契约暴露扩展点：模型适配器、循环策略、存储引擎、消息序列化器、上下文分级策略（tier cascade）、网关平台、UI 组件，全部经注册表热插拔。

---

## 智能体系统

按 `mode` 声明分层（Markdown + YAML frontmatter 定义）：可作为主智能体 / 仅子智能体 / 隐藏。

| 类型 | 内置 Agent |
|------|-----------|
| **主智能体（mode: all）** | build（编码）、plan（规划）|
| **仅子智能体（mode: subagent）** | explore（探索）、leader（团队领导，P0/P1/P2 三级打断）、review / code-reviewer（审查）、task-executor（任务执行）|
| **隐藏（hidden）** | compaction（压缩）、title（标题生成）|

- 在助手中心的「子代理」页创建、编辑和删除可复用预设。主代理也可以用 `subagent_create` 创建，用 `subagent` 派发。独立任务可分多次并行派发。
- 在「子代理」插件配置中选择统一模型，或开启按难度分级并分别选择顶级、高级、中级、基础模型。预设和单次派发均可选档。[模型选择规则与 ACP 插件接入](docs/plugins/subagents.md)
- **子线程**：打开任务的「子智能体会话」，可以追问、从当前轮分叉、暂停、恢复、停止或重试。升级前的任务仍可查看日志。新派发的任务同时返回 `task_ids` 和 `thread_ids`。前者标识某次执行，后者用于持续交谈。主对话创建分支后，可用复制到分支里的派发记录追问已结束的子任务。首次追问从分支历史中最后可见的子任务轮次创建独立子线程，原对话和新分支分别保留后续回答。
- 主智能体可调用 `subagent_thread(action="send", thread_id=…, message="再检查调用方")`。执行中收到的消息按到达顺序在模型调用边界送达；完成后追问会从最新轮次继续。即使会话卡停在旧轮次，普通追问也会发给当前线程。`fork` 可指定历史 `turn_id`，分支复用该轮检查点，并继续使用原模型和工作目录。`history` 按事件序号分页，`status` 和 `wait` 可查询指定轮次。
- 暂停或停止在模型请求和工具调用的边界生效。重启后，回到原会话用「恢复」从最近已保存的检查点继续；「重试」从本轮起点重新执行。工具对文件和外部系统的修改可能已经生效，恢复或重试前应核对。
- 子智能体用 `send_parent(kind="report", message=…)` 汇报进展，用 `kind="question"` 提问并在本批工具结束后等待。父会话收到问题时，用 `subagent_thread(action="send", thread_id=…, question_id=…, message=…)` 定向回答。重启中断时可在原会话回答遗留问题；最后一个问题得到答复时自动从检查点恢复。若工作目录或模型配置已变化，可按返回的原因修正后重新恢复。
- 完成结果、进展和问题写入派发会话的持久收件箱。回到原会话会自动补投，按事件 ID 在会话历史中确认。主智能体可用 `subagent_thread(action="wait", thread_ids=[…], after=cursor, timeout=10)` 等待任意一个线程的新事件；首次省略 `after`，之后传回上次返回的 `cursor`。
- **per-agent 工具隔离**：YAML 中声明 `tools: { read: true, write: true, bash: false }`，`PermissionResolver` 按 agent 身份校验
- **per-agent Persona**：`prompt` / `description` / `color` / `temperature` / `model` 均为 agent 身份独立配置
- 插件可注册新 Agent（如助手中心的顾问人格、代码评审套件），与内置 Agent 同一机制

---

## 插件系统

```
plugins/system-*/         # 29 个系统组件插件（随应用打包）
plugins/<功能插件>/        # 11 个内置功能插件
~/.drifox/plugins/        # 用户安装的社区插件（watchfiles 热扫描，热更新）
```

**40 个内置插件**：

| 类别 | 插件 |
|---|---|
| 系统组件（29） | agents / cleaner / commands / context / core / diagnostics / handoff / hook-policies / hooks / im / interact / loop-policies / mcp / message-output / model-adapters / providers / question / serializers / skills / storages / stream-sinks / subagent / team / team-templates / themes / timer / title-generator / transports / web |
| 功能插件（11） | assistant_hub（助手中心）· plugin-marketplace（插件市场）· worktree-manager（工作树）· file-tree（文件树）· history-manager（历史）· artifacts-manager（成果栏）· agent_trace（轨迹）· share-history（分享记录）· shortcut-manager（快捷键）· team-board（团队任务板）· welcome_changelog（更新日志）|

**扩展点**：tools / commands / agents / skills / themes / hooks / mcp / gateways / model_adapters / storages / serializers / loop_policies / context_tiers / budget_resolvers / stream_sinks / transports / team_templates / ui（浮动卡片、内容渲染器、消息工厂、独立窗口、设置卡、侧栏入口、输入区按钮、右键菜单、页脚信息项）。

**13 套主题**：azure, bordeaux, crema, fallout, graphite, laven, lumia, minta, obsidian, ocean, rosee, sakura, true-black

**21 个内置技能**：brainstorming / diagnose / tdd / writing-plans / executing-plans / to-prd / to-issues / plugin-creator / ui-plugin-creator / skill-creator / drifox-dev / github-ops / find-skills / grill-me / visualization 等

在聊天中可以直接问「假设缓存命中耗时 20 ms、未命中耗时 100 ms，让我拖动命中率看看平均延迟」。可视化技能会据此选择交互组件；查看趋势或追踪流程时也可以使用 ECharts 或 Mermaid。[可视化技能与示例](plugins/system-skills/skills/visualization/SKILL.md)

**33 个内置命令**：`/team`、`/theme`、`/compact`、`/branch`、`/worktree`、`/subagent_dag`、`/wordcloud`、`/webresearch`、`/release`、`/verify`、`/remember`、`/todos`、`/share`、`/lsp-install`、`/receive-review` 等

---

## 工具系统（28 个内置）

| 类别 | 工具 |
|------|------|
| **文件** | read, write, edit, multi_edit, grep, list, glob, scan_repo, stage_files |
| **终端** | bash, background_task |
| **交互 / 技能 / MCP** | question, skill, manage_skill, mcp_manage |
| **子智能体 / 团队** | subagent_para, subagent_status, subagent_thread, team_send_message, team_manage, team_task |
| **诊断** | lsp |
| **任务与计划** | todowrite, todoread, update_handoff |
| **定时** | timer |
| **网络** | websearch, webfetch |
| **MCP** | `mcp__server__tool`（常驻开启的 MCP Server 自动注入）；`mcp_manage`（列出全部服务器含已关闭的 / 临时开启 / 关闭临时开启）|

Windows 上，`bash` 可直接运行 Git 和构建程序，管道与重定向采用 `cmd.exe` 语法。查看最近十条提交用 `git log -n 10 --oneline`。查文件内容用 `grep` 的 `path` 和 `include` 缩小范围，读取命中位置用 `read` 的 `startline` 和 `endline`。已启用 `win-powershell` 插件时，可直接调用 `powershell` 执行对象管道，例如 `Get-Content -LiteralPath app.log -Tail 20`。

> 另有插件贡献的工具（助手中心记忆 / 经验库、worktree 管理等）随已装插件并入工具池。
> **websearch API key 配置**：环境变量 `TAVILY_API_KEY`（Tavily）或 `TINYFISH_API_KEY`（TinyFish，Tavily 不可用时回退）；两者均未设置时返回「搜索失败：无可用搜索引擎」。

---

## 快捷键与命令

| 快捷键 | 功能 |
|--------|------|
| `ALT+Z` | 全局热键唤起 / 隐藏主界面 |
| `/command` | 所有系统 / 插件命令统一通过 `/` 触发 |

---

## 路线图

| 阶段 | 状态 | 关键能力 |
|---|---|---|
| **v0.3.x** | ✅ 已发 | UI 插件系统（浮动卡片 / 渲染器 / 消息工厂）、团队协作、Leader、差异双栏视图 |
| **v0.4.x** | ✅ 已发 | 云同步、性能优化 |
| **v0.5.x** | ✅ 已发 | 多团队并存（M1）、跨团队邮件放行、P0/P1/P2 协议、会话内容级恢复 |
| **v0.6.x** | ✅ 已发 | 上下文 tier cascade、MCP OAuth、TLS 信任链、12 家服务商、工作台挤压折叠、消息级分支、助手中心双层记忆 |
| **v0.7.x** | ✅ 已发（v0.7.7） | 团队任务板（共享任务清单 + 消息泳道）、系统消息输出插件、消息内联分组、插件按需加载、Windows 原生回复通知 |
| **v0.8** | 📋 规划 | 委派深度限制（`max_depth`）、协作 interrupt（按 P0 协议优雅退出）、SessionEvent 可重放 timeline、meta-leader 模板 |

---

## 更新日志（近版本亮点）

| 版本 | 亮点 |
|------|------|
| **v0.7.7** | 团队任务板（共享任务清单 + 消息泳道）、系统消息输出插件与内联分组、插件按需加载、设置页检索、Windows 原生回复通知 |
| **v0.6.8** | TLS 信任系统（企业网自签证书链全链路修复）、MCP OAuth 2.1 登录、移除预览打字机提效 |
| **v0.6.7** | 工作台挤压折叠 + per-tab 宽度记忆、共享线程池（关窗提速）、per-model 能力 |
| **v0.6.6** | 助手中心双层记忆重做、侧边栏卡片区、工作区树 v2、移除 OpenCode 免费链路 |
| **v0.6.5** | GitHub Copilot 认证接入、系统菜单重做（一键收集环境信息提 Issue）、服务商管理重做 |
| **v0.6.4** | 服务商模型编辑器（保序去重 / 合并替换 / 批量粘贴 / 误过滤找回）、插件 sparse clone 安装 |
| **v0.6.3** | Gemini Code Assist 接入、权限审批三档作用域、上下文 tier cascade 落地 |
| **v0.6.2** | 消息级分支、消息身份系统、页脚指标（吞吐 / 速度 / 用时）、会话分享 EdgeOne 在线发布 |
| **v0.6.1** | 插件 `get_provider_config` 服务、模型参数服务商级隔离 |
| **v0.6.0** | API Key 三档加密（keyring / 密码 / 明文）、CodeBuddy 服务商、长会话内存治理 |

更早版本详见 [CHANGELOG.md](CHANGELOG.md)。

---

## 技术栈

| 技术 | 用途 |
|------|------|
| PyQt5 + DriFox UI | GUI 框架 |
| Servo 0.8 + DriFox Rust 宿主 | 聊天正文、Mermaid、ECharts、插件网页视图 |
| ECharts 5 | 交互式图表、词云 |
| SQLite | 持久化存储 |
| OpenAI Python Client | LLM API 调用 |
| MCP SDK | Model Context Protocol |
| pygls / lsprotocol | LSP 代码智能 |
| watchfiles | 插件热更新 |
| truststore | 企业网 TLS 信任链 |
| keyring | API Key 系统钥匙串存储 |
| loguru | 日志 |
| uv | 包管理 / 构建 |
| PyInstaller | 跨平台打包 |

---

## 平台支持

| 平台 | 状态 |
|------|------|
| Windows | 已支持（PyInstaller + Inno Setup 安装包）|
| macOS (Apple Silicon) | arm64 DMG |
| Linux (x86_64) | tar.gz，内嵌视频使用 X11 或 XWayland |

---

## 开发

```bash
uv sync --all-groups                     # 全平台依赖（Windows）
ruff check . && ruff format --check .    # 代码检查（行宽 120）
pytest tests/ -x                         # 单元测试
pytest tests/perf -v                     # 性能基准（默认不收集）
pytest tests/ui -m ui                    # 全链 UI 测试（默认不收集）
python tools/fetch_servo_host.py      # 下载 CI 构建的网页宿主到 native/bin
python build.py                          # 构建原生组件并打包当前平台
```

安装包内置 Servo 宿主，用户运行时无需安装 Rust。B 站视频标签在 Windows 使用系统 WebView2 Runtime，在 macOS 使用 WKWebView，在 Linux 使用系统 WebKitGTK 4.1、Python GI 和 GStreamer 解码器。离线公式从包内的 `app/resources/web/vendor/katex` 加载 WOFF2 字体。

CI：`.github/workflows/release.yml`（tag 触发三平台构建）、`.github/workflows/marketplace.yml`（插件市场自动同步）。

---

## 贡献

欢迎提交 Issue 与 PR。提交信息遵循 `feat|fix|docs|chore|refactor|test: scope - summary` 约定，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 许可证

GPL-3.0-or-later © 2025~2026 Martin98-afk

---

## Star History

<a href="https://www.star-history.com/?repos=martin98-afk%2FDriFox&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=martin98-afk/DriFox&type=date&theme=dark&legend=top-left&sealed_token=Mj0svdTPVm6s6qDntASYYQqJLSX5AfawcRyiwnc0DgeiouRtmfVM0ntXBFKOoHCj87QFuUZ68P5R5PsiJysn6K3lQpuStvpIkT09ogKvzsC_7mwNN06FPMDvipYnQ0nJQzYPh6rnlzhnDrhPVuPritcgSRsTZpfbERXnVQorhFjVfy-PUKfSwLGLaOTF" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=martin98-afk/DriFox&type=date&legend=top-left&sealed_token=Mj0svdTPVm6s6qDntASYYQqJLSX5AfawcRyiwnc0DgeiouRtmfVM0ntXBFKOoHCj87QFuUZ68P5R5PsiJysn6K3lQpuStvpIkT09ogKvzsC_7mwNN06FPMDvipYnQ0nJQzYPh6rnlzhnDrhPVuPritcgSRsTZpfbERXnVQorhFjVfy-PUKfSwLGLaOTF" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=martin98-afk/DriFox&type=date&legend=top-left&sealed_token=Mj0svdTPVm6s6qDntASYYQqJLSX5AfawcRyiwnc0DgeiouRtmfVM0ntXBFKOoHCj87QFuUZ68P5R5PsiJysn6K3lQpuStvpIkT09ogKvzsC_7mwNN06FPMDvipYnQ0nJQzYPh6rnlzhnDrhPVuPritcgSRsTZpfbERXnVQorhFjVfy-PUKfSwLGLaOTF" />
 </picture>
</a>

