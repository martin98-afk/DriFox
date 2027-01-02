## [v0.8.7] - 2027-01-02

自上一版本（v0.8.6）以来的变更 | 提交数：22（不含合并与本日志提交） · 文件变更：207 · +7713/-1385 | 功能贡献者：ding ma, martin98-afk

### ✨ 新功能 (New Features)
- **移动远程对话**：支持自动恢复远程连接、改进连接状态反馈，以及随首条消息创建独立后台会话，避免空会话与桌面当前会话被意外切换（`6e12b6426` · `e760e23b6` · `503403323` · `7a5c39b9f`）。
- **远程文件与消息阅读**：当前会话绑定的项目默认提供只读文件访问，额外共享仍使用显式权限；支持富文本 Markdown 增量渲染、会话短预览、滚动与草稿恢复（`3e3251c79`）。
- **前端插件兼容性**：声明前端运行时，内置 UI 插件统一 PyQt5 兼容声明，支持规范化前端入口及旧入口回退，插件市场识别当前前端兼容性（`75a027d95`）。
- **会话与共享项目**：新增异步会话创建、绑定、选择与启动准备，完善团队项目作用域及共享项目管理（`c59ad3c08` · `453905d4e` · `789269578` · `1726e6334` · `a7b930d89` · `2e49cadc3` · `b0e7afd90` · `edae09e5a`）。

### ⚡ 性能优化 (Performance)
- **前后端异步化**：进一步移除日常会话与团队恢复路径中的同步 RPC，保留草稿与会话切换时序（`1edf9bc25` · `0a754b4b4`）。
- **远程同步**：通过紧凑会话消息投影、SSE 实时增量传输与旧客户端兼容回退、静态资源压缩及增量 DOM 渲染，减少历史同步体积和重复请求（`3e3251c79`）。

### 🐛 问题修复 (Bug Fixes)
- **AI 能力管理与 MCP**：修复作用域内能力刷新、MCP 启动许可及旧工具目录的问题（`122cc88b3`）。
- **团队通信**：梳理团队邮件处理和相关回归测试（`353f6d93a`）。
- **消息与子代理界面**：改进会话卡片滚轮与滚动行为、按权威历史批次索引恢复页脚，以及子代理卡片底部跟随（`9be1e3ace` · `e9e1c2529` · `449492da0`）。

### 🔧 其他 (Chores & Build)
- 统一版本号至 `v0.8.7`（`pyproject.toml`、`plugins/foundation/utils/config.py`、`uv.lock`、`dist/installer.iss`）。本版沿用 PyQt5 与 Servo 宿主。

## [v0.8.6] - 2027-01-02 (重新发布 #2)

自上一版本（v0.8.5）以来的变更 | 提交数：19 · 文件变更：204 · +8281/-2764 | 贡献者：ding ma, martin98-afk

### ✨ 新功能 (New Features)
- **子代理来信批量投递**：同一父会话的子代理来信按批聚合（单批最多 16 封、64KB），父会话空闲时仅第一封起回复、其余按 reply_group 连续追加引用块；来信写入或发布即触发 180ms 突发投递定时器，原 1s 心跳继续作为重启恢复与跨进程来社保底；新增十路子代理压测脚本与重启恢复校验（`f3df5dd20` · `e85275dfe` · `2772d2231`）。
- **定时调度服务**：qt_frontend 与 system-timer 插件新增 timer_scheduler 服务（`b9579239f`）。
- **草稿模型预连接**：输入区支持草稿模型预连接与实时编辑处理（`eb65093fe`）。
- **异步模型补全与 Zero 历史激活**：模型补全改为异步处理并接入服务，交互式历史激活经 Zero 异步提交并扩展到跨项目与运行中会话，保留同步兼容路径并按 generation 围栏在途导航（`36b8ab56a` · `304c9beab` · `2b6430dce`）。
- **会话与面板事件**：session_service 引入 scoped settlements 与按会话展示状态跟踪，system-follow-up 增强会话窗口管理与本地投影优先读取，system-subagent 新增 PanelEvents 任务通知订阅（`eb6fc2f93`）。

### 🐛 问题修复 (Bug Fixes)
- **团队视角保持**：成员离开后保留团队视角（`7e9c17b23`）。
- **异步临时与团队导航**：完成异步临时与团队导航并合并 Bot 检查点（`69dcb5db8`）。
- **分支更新扫描**：worktree 分支更新逻辑避免不必要的 workspace 扫描（`eb6fc2f93`）。

### 🔄 其他变更 (Other Changes)
- **桌面 IPC 与前端**：DesktopInbox / DesktopCallAudit 改进后端消息处理与调用审计，UI 插件注册表支持内联面板历史异步加载，消息批次虚拟回收降低内存，增强 webview 池管理与大帧/空闲回收（`f8cbe8e9b`）。
- **UI 插件注册表、内存治理与对话组件**：侧栏启动器徽标刷新不再重扫插件，内存治理器明确冻结时序，卡片图标预热，历史消息批次占位与渲染优化，子代理运行桥接任务投影管理（`c9aa2d4c4`）。

### 🔧 其他 (Chores & Build)
- **资源版本**：servo-host 与 qt_frontend 资源版本升至 `v1.0.5`（`9c8b148b8`）。
- **版本号升级**：统一升级至 `v0.8.6`（`pyproject.toml`、`plugins/foundation/utils/config.py`、`uv.lock`、`dist/installer.iss`）。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2
- **团队冷启动成员校验** (`27eae9638`): 冷启动尚无历史服务或持久化成员读取失败时不再误清理团队成员，仅补齐缺失的既有会话，不复活已离队成员、不重置活跃成员状态，补充启动清理守卫回归测试。
- **设置页加载占位** (`d3d7064ed`): 设置页在首个带内容的可见帧到达前保留加载占位，避免空容器测高压扁占位或提前撤销占位造成空白，补充设置页生命周期回归测试。
- **更新下载取消与安装器交接** (`784aa5391`): 支持协作式取消进行中的更新下载并隔离安装器交接，下载状态经界面同步暴露，沿用代理配置与 GitHub 下载跳转，补充更新投递与页签面板回归测试。

### 🔄 其他变更 (Other Changes) · 重新发布 #2
- **macOS 托盘右键与窗口激活** (`24e7687f0`): macOS 托盘右键直接派发 Qt 菜单动作、跳过原生按钮鼠标跟踪，Dock 重新激活时恢复主窗口，个人页标题支持内嵌 SVG 图标，补充托盘监听注销与生命周期回归测试，同步刷新 `uv.lock`。

## [v0.8.5] - 2027-01-01

自上一版本（v0.8.4）以来的变更 | 提交数：31 · 文件变更：667 · +23244/-6747 | 贡献者：martin98-afk

### ✨ 新功能 (New Features)
- **工作台全屏页签切换与状态记忆**：右侧工作台全屏时点击首个对话标签可在同一视图内切换对话与工作台页面，全屏对话只在标签上显示会话名，打开或关闭左侧插件时保持全屏与当前标签；「通用 → 启动与运行」新增「状态记忆」，默认开启，重启后恢复主窗口位置、大小、最大化或全屏状态、当前历史会话及左右侧栏开合。
- **系统机器人回复与成员协作**：重复分工对象只显示一次正文且不触发分派，空答复支持主对话内重新回答，能力接管确认框改为内嵌浮卡，增强成员沟通与选择（`03d8d112d` · `acfcc6e0c` · `82b99d465`）。
- **模型与设置能力**：模型清单补充生效条件与插件来源，桌面设置入口提示按授权动态注入，新增助手桌面设置/诊断能力与模型选择只读查询，移除纯 Qt 渲染通道自动选择（`5aba51c5a` · `0ebbabda1` · `d04bf7148` · `3797969f5`）。
- **原窗口装饰与插件能力**：新增 `ui.surfaces` 原窗口装饰能力，锁屏远程与登录自启支持 macOS/Linux，独立窗口插件拖拽收起源窗口（`0ee726926` · `22bb06298`）。
- **工具批次检查点**：工具结果配对后按原调用顺序提交到会话历史，并行工具未收齐时只写恢复副本（`ba2f19659`）。
- **工作台全屏与快捷键**：工作台全屏改为单窗格切换，快捷键分类筛选、徽标自绘键帽与整页滚动（`6d8f65729` · `b9e5cde59` · `327aeae18`）。
- **历史完整性与其他**：会话历史完整性、主助手对话连续性、桌面窗口状态持久化与 SQLite 事务安全加固（`63e8e7e6e` · `6145f2f7a` · `8923c7a72`）。
- **审查插件授权**：为审查插件提供 GitHub 账号复用和独立设备授权（`869e1b42e`）。
- **模型流式与工具进度**：插件补全可预览流式正文并报告失败原因，增强流式工具进度处理与消息处理（`9e66d7b3b` · `4cdc51e5c`）。

### 🐛 问题修复 (Bug Fixes)
- **正文代码围栏分片**：修复正文代码围栏及重复分工对象核对的流式边界（`c6b4d64ac`）。

### 🔄 其他变更 (Other Changes)
- **测试与基础设施**：补充历史存储、工具派发、分享卡与模型配置等测试，工具协议拦截与收尾兜底、历史存储契约统一（`9fd507c05` · `959cc9ce9` · `75040dc53` · `51738a2d7` · `6fe4b8479` · `c9c47c76a` · `970f2d4c0` · `f6f81b50b` · `fa7076430`）。

### 🔧 其他 (Chores & Build)
- **版本号升级**：统一升级至 `v0.8.5`（`pyproject.toml`、`plugins/foundation/utils/config.py`、`uv.lock`、`dist/installer.iss`）。

## [v0.8.4] - 2026-12-31 (重新发布 #5)

自上一版本（v0.8.3）以来的变更 | 提交数：36 · 文件变更：987 · +105228/-122233 | 贡献者：ding ma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)
- **移动端远程文件传输与分享**：移动远程插件新增文件传输能力，增强文件分享功能与界面（`8c8b3ebce` · `046b7f8a5`）。
- **审批模式与权限交互**：新增审批模式与跳过审批、聊天内权限按钮及授权页浏览器打开能力，调整审批消息与系统机器人交互（`0667fa94f` · `5a55816eb` · `b8780a5bd`）。
- **用量统计与成本追踪**：实现用量指标成本追踪与报告，增强用量追踪与上下文管理（`a2e3e98a3` · `e96c10bcd`）。
- **运行时统计设置**：消息卡页脚新增样式与指标显示设置，补充浅色/深色主题图标（`5afd906cf` · `b33e35f90`）。

### 🐛 问题修复 (Bug Fixes)
- **聊天样式更新**：更新 `chat.css` 版本并在文本域补充描边（`70a5e4b39`）。

### 🔄 其他变更 (Other Changes)
- **审批交互重构**：重构系统机器人的审批处理与界面交互（`c509d7226`）。
- **测试与资源编译**：重构 widget 工具栏测试，补充工作台页签更新测试并增强资源编译（`f1042af7e`）。

### 🔧 其他 (Chores & Build)
- **插件市场索引**：同步刷新 `marketplace.json`（`36c3fedc3` · `28ddfa605` · `df688727e`）。
- **版本号升级**：统一升级至 `v0.8.4`（`pyproject.toml`、`plugins/foundation/utils/config.py`、`uv.lock`、`dist/installer.iss`）。

### ✨ 新功能 (New Features) · 重新发布 #2
- **图片附件处理与序列化** (`89cd38202` · `c8986e827` · `d9fdcca92`): 上下文构建、会话管理与 OpenAI 序列化支持图片附件请求，新增图片文件读取与附件输入处理，完善模型交换与响应传输中的图片处理。
- **统一会话流程与传输** (`c8986e827` · `cd09e5748` · `040bb0e0f`): 新增 `turn_transport` / `response_socket` 承载模型请求与响应并补充传输会话指标；统一标签页、历史会话切换与回复流程中的会话管理，调整 Anthropic Messages / OpenAI Chat / OpenAI Responses 传输实现。

### 🔄 其他变更 (Other Changes) · 重新发布 #2
- **会话存储与历史管理** (`040bb0e0f` · `09d44b542` · `d183dfb8a`): 重构会话仓储、历史管理器与归档编解码，调整历史侧栏样式，补充统一会话与会话存储架构文档。
- **测试与基础设施** (`040bb0e0f` · `09d44b542` · `12fea2051` · `d183dfb8a` · `d9fdcca92`): 新增流式投递完整性、模型响应完成、会话尾页回放、历史传输完整性、并行重试完整性、工具加载与输出、统一会话流程及 UI 会话生命周期等回归测试；同步完善插件配置存储与异步生命周期处理。

### ✨ 新功能 (New Features) · 重新发布 #3
- **图片预览与标注** (`8ede52144`): 回复区接入 `ImageLightbox` 图片灯箱预览，完善输入图片标注支持并补充对应 widget 测试。

### 🔄 其他变更 (Other Changes) · 重新发布 #3
- **模型响应传输与运行时观测** (`36073b21e`): 调整 `response_socket` / `turn_transport` / `model_exchange` / `warm_channels` 的请求响应收发与指标上报，重构 `runtime_bridge` 连接与工具进度、观测服务，补充传输与会话回归测试。
- **前端消息卡与附件处理** (`36073b21e`): 改进 `message_card`、`card_viewers`、`markdown_block_viewer` 渲染与图片工具（`image_utils`），调整会话事件与回复流程。
- **成果交付与测试基础设施** (`36073b21e`): 重写 `artifacts-manager` 的可视化交付钩子并移除 `capture_preview` 工具，刷新插件清单与 `marketplace.json`，新增循环延迟基准文档与 `tests/perf/test_image_tool_loop.py` 等测试。

### ✨ 新功能 (New Features) · 重新发布 #4
- **插件组件重载回执** (`899c2cf0e`): 内核与 `extension_host` 暴露结构化插件组件 reload 回执，扩展 `runtime_status` 状态接口，补充 `docs/plugins/plugin-reload.md` 与插件运行时状态测试。
- **运行时组件预热与图标着色** (`017e60f1e`): 引擎会话启动前预热运行时组件（失败保留原有告警与回退），自定义标题栏页签图标按激活状态着色。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4
- **Linux 发布 ABI 与启动事件过滤** (`af4c3a3bf`): 新增 `tools/check_linux_abi.py` 与 `tests/test_linux_abi.py` 校验 Linux 发布 ABI，稳定启动事件过滤，同步调整 `release.yml`。
- **前端 HTTP 客户端断连** (`d096c71e4`): `frontend-gateway` 传输层优雅处理预期内的客户端断开，补充前端契约测试。

### 🔄 其他变更 (Other Changes) · 重新发布 #4
- **工作台文档与页签管理** (`af4c3a3bf`): 补充 `docs/plugins/ui-workspace.md`，调整 `tab_manager_window` 行为与测试。

### ✨ 新功能 (New Features) · 重新发布 #5
- **系统机器人面板重构** (`2dbebe5c1`): 新增活动、头像动效、语音播报、陪伴与定时聊天等前端模块（`system-bot/ui/{activity,avatar,speech,companion,chat_schedule}.py` 与对应 `web/*.js`），重写面板控制器与 WebView 交互。
- **会话后端与历史存储** (`2dbebe5c1`): 重构 `session_backend` 会话后端、`history_manager` 与 `session_store/session_repository` 的会话消息读写与去重，调整附件输入与回复流程、`desktop.py` 启动预热（新增 `utils/preheat.py`）。
- **存储与生命周期契约** (`2dbebe5c1`): 更新 `drifox_zero` 异步生命周期与 `system-storages` 的 SQLite 存储实现，补充统一会话与插件重载文档。

### 🔄 其他变更 (Other Changes) · 重新发布 #5
- **测试覆盖** (`2dbebe5c1`): 新增会话消息快照、事件投递、消息释放、机器人活动面板、启动生命周期、打包重载与桥接校验等回归测试，同步调整 widget / 插件测试夹具。

### 🔧 其他 (Chores & Build) · 重新发布 #5
- **插件市场索引** (`6243e0300`): 由 CI 自动重新生成 `marketplace.json`。

## [v0.8.3] - 2026-12-31

自上一版本（v0.8.2）以来的变更 | 提交数：56 · 文件变更：3115 · +73405/-45559 | 贡献者：ding ma, dingma, drifox-bot, mading, martin98-afk

### ⚠️ 升级提示
- 前端通过 `ui.slots` 提供窗口、浮动卡片、工作台等插槽。插件统一通过能力池注册，UIEntry 只公开列出的操作。
- 会话运行时与模型交互、工具执行解耦，更新运行时插件契约和编码工具。
- 使用新版插槽的插件要求宿主 0.8.3 或更高版本。升级时请先更新宿主。
- 新增桌面插件能力 `input.attach`，可把本地图片或文件加入现有草稿，不会自动发送。

### ✨ 新功能 (New Features)
- **插件体系拆分落地**：拆分 conversation_engine 与 tool_runtime 为领域插件，统一前端插槽门面并解耦会话运行时与编码工具（`818454615` · `2c23eb264`）。
- **插话与流式续写**：流式响应期间支持插入新消息，保持消息顺序与运行状态，补齐运行时插话与 UI 流程回归测试（`e16e45ad9` · `fd3f66dcc`）。
- **会话后端服务化**：新增 backend host 插件与 socket 通信，会话身份与操作追踪、分支与接续、只读预览数据契约及移动端远程会话（`6d5077416` · `48998276e` · `48ef6a6ea` · `3784a8490` · `6e819e118`）。
- **网关收件箱与恢复命令**：网关收件箱持久化恢复、投递回执与 `/last`、`/pending`、`/resend` 恢复命令，并抽出 drifox_coding 包（`17b6ba429` · `075e55747`）。
- **工具并发执行**：并行工具调用处理、终端审批流程与 Fox Runtime 并发执行控制（`b87d5a373` · `3a8a210c4` · `c459a083b`）。
- **运行时统计插件**：新增 runtime-insights 插件，消息卡页脚统计支持插件热挂载/热卸载与悬停实时刷新（`9c2e51ea2` · `a0ef71d75` · `fd3f66dcc`）。
- **其他新增**：安全设置界面与权限下发、文件变更能力与团队派发、技能选择与分组、会话摘要与交互路由、浏览器集成增强（`2ab043a30` · `defcbd68c` · `1fd5040cb` · `3cd9f8b00` · `93b2b1871` · `eb70de618`）。

### 🐛 问题修复 (Bug Fixes)
- **生命周期加固**：前后端生命周期、平台管理器关停与重载处理加固（`45bc3e17f` · `31bf37db1`）。
- **浏览器集成修复**：说明 Turnstile 通用失败码并提供官方诊断入口（`8970fb631`）；避免开发者工具重复采集网页控制台并标明未知状态（`51d4a3156`）。
- **历史阅读位置**：Qt 前端在揭示前稳定历史阅读位置（`37209af11`）。

### ♻️ 代码重构 (Refactoring)
- **后端集成重构**：进程池、服务管理与后端集成重构，移除 backend_host 旧引用（`54e564791` · `6d4ccefa6` · `6b42dab46`）。
- **会话后端服务重构**：服务层与依赖整理，移除未使用的偏好设置（`475337d33`）。
- **测试与文档整理**：测试用例收敛与文档可读性整理（`97c7e3ddb` · `c50719fa4` · `e79ec4850` · `dbf22e1b2`）。

### ⚡ 性能优化 (Performance)
- **会话投影与增量 IPC**：优化会话投影与增量 IPC 通道（`72d1fc6d1`）。
- **会话管理与存储**：会话管理、项目级 SQLite 存储与性能优化（`00d3d156a` · `055515f2d`）。

### 🔧 其他 (Chores & Build)
- **插件市场索引**：同步刷新 `marketplace.json`（`17354b665` · `597f1d6fc` · `f59e88c38` 等）。
- **版本号升级**：统一升级至 `v0.8.3`（`pyproject.toml`、`plugins/foundation/utils/config.py`、`uv.lock`、`dist/installer.iss`）。

## [v0.8.2] - 2026-12-30

自上一版本（v0.8.1）以来的变更 | 提交数：15 · 文件变更：73 · +2463/-314 | 贡献者：ding ma, martin98-afk

### ✨ 新功能 (New Features)
- **静态气泡与流式画布隔离合成**：合成静态气泡与背景，隔离短正文与流式画布渲染，减少长会话与流式输出时的界面刷新开销（`8f519c50d`）。

### 🐛 问题修复 (Bug Fixes)
- **聊天与历史加载响应优化**：减少聊天滚动、首次补全、任务收尾强制全堆回收及历史页面重复重载导致的界面阻塞，提前交接快滚正文、平滑流式文字，按帧续接历史补建（`bc2a5532d` · `25f1db28d` · `d575d2040` · `d93b29b8f` · `4191759cd`）。
- **交互与布局修正**：悬停/激活元素时保持预览打开；调整滚动弹性限幅与回弹行为；修复启动期间侧栏布局处理并补齐持久化状态测试（`8e2062362` · `12881a76e` · `194546bd5`）。
- **浏览器 Turnstile 验证失败引导**：提示验证失败时的打开方式并解释错误码，完善浏览器工具栏与开发者工具联动（`5a5afea6d`）。
- **仓库资源清理**：移除废弃二进制图片文件（`78dafc57d`）。

### 🔄 其他变更 (Other Changes)
- 新增下拉菜单 scrollspace 回归测试（`0f089fbab`）。

### 🔧 其他 (Chores & Build)
- 同步 Servo Host 版本至 `v1.0.3`（`native/servo-host/VERSION` 及运行时资源清单 `plugins/qt_frontend/resources/servo/VERSION`），更新提示音效资源（`21876872d` · `238790756` · `675ef0d34`）。
- 版本号统一升级至 `v0.8.2`（`pyproject.toml`、`plugins/foundation/utils/config.py`、`uv.lock`、`dist/installer.iss`，`b6006e71f`）。

## [v0.8.1] - 2026-12-30 (重新发布 #2)

自上一版本（v0.8.0）以来的变更 | 提交数：62 · 文件变更：2090 · +97123/-29603 | 贡献者：ding ma, dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)
- **跨语言原生界面与安全热重载** (`414f40a42` · `047a05ae4` · `30ccada07`): 新增 `typescript-ui`、`node-ui`、`swift-ui` 模板与 TypeScript MCP 开发者脚手架，界面业务通过 stdio 接入，支持事件、状态绑定、局部更新和试载失败回退；macOS 支持挂载单独授权的 AppKit 视图（`plugin build-view` 编译 Swift 视图并输出授权信息）；实现原子化桌面布局重载并优化 native stdio UI 与 OAuth 令牌缓存续期。
- **零桌面插件与服务/前端插件体系** (`8195c85b3` · `3fb25d225` · `0d80e06cb` · `ea567b986` · `4a438b8b0` · `56bd751e6`): 新增 `Zero Desktop` 插件（组合与服务注册）、可选前端插件支持、服务模板与校验、Node 绑定服务处理与校验强化、插件管理与运行时快照增强，完善开发者插件工具链与 UI 源码辅助函数。
- **LSP 服务管理** (`67a1e0bde`): LSP 服务器管理支持待确认状态与运行状态汇报。
- **滚动弹性与会话视口交互** (`91d887457` · `799db883b` · `ef1739816` · `05dbf0344` · `946fa281b`): 实现列表滚轮弹性反馈（elastic scroll）、增强跨组件滚轮事件处理与底部回弹恢复；重构聊天视口与回到底部按钮定位；历史会话标题占满整行宽度。
- **能力/工具总览与插件能力扩展** (`20b86686f` · `60f1330a2` · `fcf0e8c01`): 工具总览支持分组与预算管理增强、能力总览新函数与正则匹配增强；扩展插件能力与测试覆盖。
- **终端权限与系统 Bot 提示流程** (`871a38f75` · `dc0b08c96`): 调整终端权限模型与提示文案，强化 system bot 素材处理与评审提示词。
- **模型与供应商配置引导、附件输入增强** (`1e0f14b6d` · `ad61051ad` · `c97e05180`): 重构助手选择与历史导航，完善供应商配置引导；重构文件拖放并增强附件输入框能力；优化本地 Provider 模型目录与最近模型处理。

### 🐛 问题修复 (Bug Fixes)
- **插件重载与前端恢复** (`7a5df27e7`): 改善插件重载反馈、预检（preflight）与前端异常恢复机制。
- **项目移除菜单交互** (`7869ca6c1`): 修复项目移除子菜单交互异常；同步修复多处 UI 细节问题 (`bc8ff8bb7` · `986ee817c` · `30ccada07`)。
- **热重载交互一致性** (`414f40a42`): 修正热重载时输入顺序、撤销与重做、旧进程残留点击，以及连接超时后的误重放问题。
- **文件与界面稳定性**：在测试加固过程中同步修复多处 widgets、历史列表与模型选择等边界缺陷 (`2f57504fa` · `986ee817c`)。

### ♻️ 代码重构 (Refactoring)
- **供应商模型与 OAuth**：重构 Provider 模型管理及 OAuth 续期缓存层 (`c97e05180` · `30ccada07`)。
- **聊天视口与项目依赖**：重构聊天视口滚动行为 (`799db883b`)、项目管理中的服务依赖处理 (`56bd751e6`) 及文件拖放链路 (`ad61051ad`)。

### 📚 文档 (Documentation)
- 完善 `drifox-zero` 与跨语言托管扩展开发文档（新增示例与细节说明）、Pulse 请求重放示例与清单文档 (`56bd751e6`)。
- [跨语言原生界面开发指南](docs/plugins/managed-extensions.md) 和 [本地 ACP 助手接入说明](docs/plugins/subagents.md#外部执行器与-acp) 提供完整配置及验证步骤。

### 🔧 其他 (Chores & Build)
- 版本预升：代码、`pyproject.toml`、`uv.lock`、`dist/installer.iss` 版本号统一为 `v0.8.1` (`414f40a42`)。
- 插件市场清单自动同步 (`61c28ba33` · `0cc2ac83a` · `a91a214fe`)。
- **测试与基准扩充**：大幅补齐模型 Provider、插件脚手架、进程管理、UI 交互（主题、输入、滚动弹性、视图加载）与性能回归测试 (`f5a87f340` · `ccbc86a7a` · `6acf2cccd` · `f9cf0d505` · `1182f8caf` · `76f0ea77c` · `f91078d9e` · `2f57504fa` · `986ee817c` · `bc8ff8bb7`)。

### ✨ 新功能 (New Features) · 重新发布 #2
- **视频预览**：文件树和成果管理器支持提取视频封面，改善媒体播放，并在预览空文件时给出提示（`1bb853e14` · `469ee944e` · `c3e139c42`）。
- **历史会话与分支**：SQLite 可单独读取会话头，创建分支时可在后台预压缩消息快照；历史消息支持密集快照读取，切换会话时改进旧加载任务的取消逻辑（`06635fed2` · `da879d13c` · `7ce04318f` · `469ee944e`）。
- **聊天与输入**：改进输入框中的引用和内联面板管理，消息规范化时保留 `_output_phase`；按区间管理历史消息控件，减少滚动时的重复处理（`ec561b60b` · `f743170a9` · `a0266b211` · `fad6bd876`）。
- **插件分发**：`agent_trace` 迁至社区插件市场，并优化插件生命周期管理（`ce7c47288`）。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2
- **Linux 启动兼容性**：固定 Linux 构建环境，增加 ABI 和打包后浏览器检查，完善启动保护（`9ad43d45c`）。
- **媒体封面**：修正视频封面读取时的异常处理和 FFmpeg 命令参数格式（`7d78557bd`）。

### ⚡ 性能优化 (Performance) · 重新发布 #2
- **流式渲染**：减少长代码块、表格和公式的重复扫描，增量处理未闭合的 SVG 和图表，复用历史预览与卡片渲染结果（`d275a5925` · `f8c748967` · `519efba88`）。
- **桌面资源与热重载**：回收不再使用的渲染块和快照缓存，限制日志队列，优化滚动与数据库初始化；输入历史支持会话引用，完善 Zero 插件热重载校验与失败恢复（`152b77c6e` · `f8c748967` · `a7d57e4f7`）。

### 🔄 其他变更 (Other Changes) · 重新发布 #2
- 重构历史管理器与界面组件，补充控件交互、主题、Markdown、缓存和性能回归测试（`ac96cfa05` · `f5985a2bf` · `5f4f37ffe` · `5b3f6750c` · `ddf24720b`）。

### 🔧 其他 (Chores & Build) · 重新发布 #2
- Servo 宿主版本标记更新至 `v1.0.2`（`4889b5c57`）。

## [v0.8.0b4] - 2026-12-27

自 v0.8.0 以来的变更 | 提交数：82 · 文件变更：1195 · +124044/-39538 | 贡献者：dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)
- **独立会话与委派线程** (`app/core/conversation/delegated_threads.py` · `app/plugins/capabilities/providers/tool_core.py` · `git_worktree.py` · `f922d8d6` · `a4d28add`): 新增委派线程与独立会话管理、会话管理能力与超时处理；同步开放 capability 目录与插件离线测试工具包接口。
- **IM 平台集成与会话管理** (`plugins/system-im/` · `docs/plugins/gateway-platforms.md` · `runtime-engines.md` · `cc43df2c`): 增强 IM 平台接入与会话管理，更新网关与运行时引擎文档及插件开发技能参考。
- **模型请求稳定性与配额处理** (`9de49fbe` · 原未发布区): Anthropic Messages、OpenAI Chat 与 Responses 使用定长分块上传，支持上传、等响应头和读取回复时停止；主对话、子代理与单次摘要最多各发送 3 次（含参数降级与鉴权重发，写入超时仅补发一次）；配额耗尽错误处理增强并补测试。
- **模型错误提示与超时治理** (原未发布区): 区分上传、连接、代理、读取、鉴权、限流和服务端故障；缺少流式结束标记时提示连接中断，摘要和插件代答不接收残缺内容，AI 审核截断响应回落人工；工具选择超时归还名额并丢弃迟到结果。
- **插件能力池与设置直达** (`app/plugins/capabilities/` · `manifest_schema.py` · `app/plugins/sdk.py` · `1dbdc187`): 插件可通过 `ui.settings.open` / `ui.settings.close` 直达并关闭自身设置页；独立页支持占满高度与 `config_keys` 自管配置；新增输入事件订阅、保留附件的可撤销写回、只写剪贴板与打开网页能力。
- **插件工坊与插件试用 (plugin-hub)** (`plugins/plugin-hub/` · `app/plugins/ui_trial.py` · `card_dock_handle.py` · `29cbe5fd` · `f0cfdb9d` · `daebcf17` · `e296fca7` · `eb0929d4`): 新增插件试用卡片、试用 dock 把手与图标、标记点与批注、反馈面板、预览对比与动作编辑、固定与搜索；支持卡片/插件拖拽、完成 dock 形态转换、目标定位与元素交互。
- **插件开发与热加载能力** (`app/plugins/` · `889f96c7` · `f9a186a9` · `0f3fbb9c` · `8dd67950` · `aebf11f4`): WebUIPage 支持增量行更新与性能优化；文件处理与 UI 更新能力增强；完善热加载测试与平台状态断言。
- **会话交接 (handoff) 与能力索引增强** (`system-handoff` · `capability_hint.py` · `capability_learning.py` · `4f58bfce` · `40abe992` · `d8360568`): 交接指南与文档校验改进；交接内容处理与能力索引词条扩充；防止交接打断前台 UI 会话，支持后台上下文平滑交接。
- **缓存用量追踪与展示** (`cache_tracker.py` · `prompt_prefix.py` · `cache_usage.py` · `context_usage_ring.py` · `personal.py` · `e0ae091b`): 新增缓存命中用量跟踪与合约结构，升级上下文用量环、tooltip 与个人页缓存统计展示。
- **显式读取预取与上下文压缩策略** (`explicit_reads.py` · `context_pipeline.py` · `tool_loading.py` · `05dc6930` · `e9bcdb13`): 扩展显式读取预取并补齐长任务历史摘要基准；优化文件编辑与校验链路；`system-context` 增加 Codex 工具输出诊断预算配置与分层压缩策略。
- **Servo 共享画布与内存回收** (`app/widgets/servo_canvas.py` · `servo_view.py` · `6358f830` · `35869048`): 聊天卡片接入共享画布并跟随可见区域回收；会话画布会话管理与内存治理增强，diff 审查与快照展示链路优化。
- **查看器响应式尺寸与分割条拖拽** (`card_viewers.py` · `height_commit_batch.py` · `splitter_corners.py` · `6363b72b` · `183cfc46`): 增强查看器响应高度提交、分割条拖拽事件集成与重排性能，升级性能账本第 9/10 阶段指标。
- **工作台起始页、文件树与历史管理器** (`workbench_start_page.py` · `history-manager/` · `eee03296` · `6060e316`): 图片标注与裁剪、工作台起始页交互改进、文件树占位区新建按钮与空态提示优化；历史管理器 run state overlay、空态样式与增量高度布局成长测试。
- **Codex OAuth 用量提醒** (`plugins/system-providers/` · `5ede274d`): 新增 Codex Tibo 重置公告提醒、tooltip 下次重置时间展示，修正 Pro 窗口归类。
- **其他 UI 与交互增强**: 原生控件与设计令牌升级、图标与无障碍改进 (`bca059b8` · `aebf11f4`)；会话管理与工具反馈机制增强 (`12a13da0`)；启动动画时长与文案调整 (`fda4f9e7`)；Prompt / 规范人设指南与编码契约优化 (`478eaad0`)。

### 🐛 问题修复 (Bug Fixes)
- 多插件细节样式与交互修正 (`6060e316` 内嵌 fix/style)：修复 history-manager 空态渲染、shortcut-manager 分隔符颜色、team-board 泳道宽度与选中色、share-history 与 welcome_changelog 卡片样式、system-bot 空态布局、terminal 图标尺寸与 worktree 标签展示。
- 能力投递与会话状态细节修复 (`6060e316` · `9de49fbe`): 能力事件投递测试用例补齐；工具输出错误处理诊断增强 (`4451d3cb`); 阅读位置混合高度锚点滚动处理 (`643cfed0`).

### ♻️ 代码重构 (Refactoring)
- **清理浏览器旧内嵌模块与旧设置卡** (`4ef67c78` · `a31f3a80` · `df644f0c`): 移除 `native/browser-webview2` 及根模块、删除遗留视频播放器实现、旧浮动设置卡与过时 handoff 文档处理，精简依赖与测试结构。
- **工作台起始页与 worktree 组件重构** (`f6b08001` · `9c6b2f62`): 重构工作台起始页与搜索逻辑、worktree 管理面板与 UI 组件；同步调整 `anthropic_messages` 传输层 (`f6b08001`)。
- **上下文循环策略与工具参数处理** (`6dcb1fbe` · `e555966a`): 重构系统上下文与循环策略、工具参数处理与相关 UI 交互。
- **插件与测试结构重构**: 重构 `ui-plugin-creator` 与会话处理 (`0857fc73`)；大量测试模块导入路径、reload 生命周期、多编辑、定时器、沙箱命令路径与 UI 交互测试整理 (`d2014f34` · `ca357ca6` · `47c429bf` · `27286b2c` · `82de927a` · `df644f0c`)。

### 🔧 其他 (Chores & Build)
- **修复发版打包链残留引用**：恢复 `native/servo-host/VERSION` 与 `macos-runtime.txt`，清理 `build.py` 与 `release.yml` 中已删除 `native/browser-webview2` 的死引用。
- **版本号升级** (`97e19699`): `pyproject.toml`、`app/utils/config.py`、`dist/installer.iss`、`uv.lock` 同步升级至 `v0.8.0b4`；README 徽章已在前序重构中移除，无需改动。
- **插件市场清单自动同步** (`73bd7f69` · `994238af` · `c4923bb1` · `881e2c53` · `cf538c7d`): GitHub Actions 根据各插件 `plugin.json` 自动重新生成 `marketplace.json`。

### 🔄 其他变更
- token 用量追踪与 UI 插件创作体验增强 (`6a37e825`)。
- 扩充测试覆盖与基准测试 (`17d45155` · `407e1206` · `7163877d` · `6452fc49` · `fece8421` · `83dbfc58` · `07d7b438` · `b928b389` · `a3f8ac97` · `e7b2151d` · `9420e6c0` · `c905c35f` · `775624ec`): 新增 capability learning、deferred task queue、handoff、file search、插件 reload、图片与 widget 交互、滚动与主题等回归测试及性能基准；统一插件 UI 风格 (`17d1f93f`)。

## [v0.8.0] - 2026-12-25 (重新发布 #6)

自 v0.8.0b3 以来的变更（累计） | 提交数：376 · 文件变更：6029 · +443601/-124480 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)
- **fox-runtime 运行时** (`fox-runtime/`): 新增独立运行时包——会话引擎与事件处理、审批（approval）、能力租约（capabilities）、证据（evidence）、hooks、host、plugins、上下文审计与 transcript，以及 Drifox 工具适配器（`adapters/drifox_tools.py`）。
- **消息搜索** (`app/widgets/message_search.py` · `app/widgets/message_card.py` · `app/main_widget.py`): 聊天界面内消息搜索，支持高亮与结果导航。
- **会话历史增强** (`app/utils/history_manager.py` · `plugins/history-manager/` · `app/core/store/`): 临时会话与内容搜索；项目状态摘要；项目永久删除与侧栏分组折叠；新建页草稿隔离。
- **懒渲染与历史管理** (`app/main_widget.py`): 延迟卡片懒渲染处理、滚动锚点与历史首屏渲染优化。
- **子代理与团队** (`plugins/system-subagent/` · `app/core/team/team_manager.py` · `plugins/system-team/`): 子代理活动状态处理；成员短 ID 支持与团队识别改进。
- **消息卡片与错误处理** (`app/widgets/error_card.py` · `app/widgets/message_card.py`): 独立报错卡片与未读标记；错误处理时 footer 操作可见性控制。
- **历史窗口与权限审查** (`app/plugins/capabilities/permission_review.py` · `app/main_widget.py`): 历史窗口消息显示与插件权限审查。
- **后台工具结果与消息定位** (`app/core/conversation/backend.py` · `app/main_widget.py`): 后台工具结果处理与消息定位器。
- **上下文管理** (`app/core/context/request.py` · `app/core/conversation/service.py`): 消息窗口检索与上下文检查点处理；上下文摘要重试与压缩消息显示。
- **Servo 共享纹理** (`app/widgets/servo_iosurface.py` · `app/widgets/servo_view.py`): servo_iosurface 增强 dma-buf 处理与 OpenGL 帧缓冲管理，跨平台 GPU surface 处理与初始化逻辑。
- **文件工具指纹** (`plugins/system-core/tools/file_tools.py`): grep 指纹逻辑与内容指纹。
- **其他**: chart viewer 与 diff review 集成 chat servo owner；附件管理与历史管理器右键菜单；ProjectTray 按钮样式与 idle GC delay 转换。
- **多工作区与 worktree 管理** (`plugins/worktree-manager/ui/` · `app/utils/git_worktree.py` · `app/widgets/workspace_selector.py`): 支持附加工作区切换/创建与 worktree 菜单入口，工作区选择器显示当前分支；项目上下文去重重置；Codex OAuth 与传输行为同步调整。
- **模型选择** (`app/widgets/cards/settings/web_pages/models.py` · `app/main_widget.py`): 模型行选择逻辑优化并移除已废弃的自测工具；团队成员独立模型选择并持久化到空会话 metadata。
- **后台自测框架** (`app/core/conversation/backend.py` · `app/main_widget.py`): 新增带 UI 集成的后台自测框架。
- **未读会话与活动提示** (`app/widgets/activity_strip.py` · `app/widgets/tab_panel.py`): 未读会话处理与视觉指示；标签面板补充会话 ID 与活动跟踪。
- **会话存储与搜索** (`app/core/store/` · `plugins/history-manager/`): 会话存储初始化与启动响应优化；会话搜索索引重构并引入存储能力协议（`app/plugins/contracts/storage.py`）；FTS 索引增强；离线会话数据库压缩脚本（`scripts/compact_sessions_db.py`）；历史管理器增量状态更新与行高动画；空闲会话自动归档（`app/utils/session_auto_archive.py`）；临时会话关闭通知与工作目录管理。
- **消息卡片与附件** (`app/widgets/message_card.py` · `app/widgets/bottom_input_area.py`): 长粘贴内容自动转文本附件；附件处理与焦点跟踪；会话引用压缩保留工具调用摘要与助手回复；助手消息耗时统计与恢复跟踪；占位卡片处理。
- **Provider 扩展** (`plugins/system-providers/providers/`): 新增 Meta (OAuth) provider 与 Meta family adapter；新增多个服务提供商插件；MiniMax 能力声明与用量获取；多家 provider 用量/余额获取器；provider 卡片改 CSS grid 布局；provider/hook/MCP 列表增量渲染（`app/widgets/cards/settings/web_pages/`）；provider 拖拽管理。
- **Servo 共享纹理** (`app/widgets/servo_view.py` · `app/widgets/servo_iosurface.py`): 共享纹理重构与 worktree 加载优化；Windows SurfaceReceiver 缓存；run-state overlay 裁剪支持（`plugins/history-manager/ui/run_state_overlay.py`）；macOS 弹窗位置记忆。
- **能力管理** (`plugins/capability-manager/`): 滚动位置跟踪与详情视图持久化；配置导入 UI；设置全窗口模式与团队抽屉。
- **工作台** (`app/widgets/tab_manager_window.py` · `app/widgets/workbench_panel.py`): 标签管理与可见性；起始页排除 hide_sidebar 卡片；hover 预览防自动展开；双击标签自动关闭全屏。
- **更新与通知** (`app/update_checker.py`): 预发布版本自动 beta 更新；窗口聚焦时抑制通知配置。
- **主题与样式**: 主题 scheme 属性与调色板调整；主题预览与色板图处理；统一滚动条样式；拖拽 grip 改 HTML 元素（`app/widgets/web_drag_sort.py`）；effort 输入框自动增高 textarea。
- **其他**: TodoBridge 会话隔离与面板管理（`app/tools/task_state.py`）；输入草稿 draftTextChanged 信号；任务行合并与子代理行复用；文件工具 max_files/max_entries 截断提示；文件引用卡选择逻辑；子代理搜索分页；错误状态处理与归档按钮恢复；Servo Host 版本更新。

### 🐛 问题修复 (Bug Fixes)
- **消息搜索** (`app/widgets/message_search.py` · `app/widgets/message_card.py`): 修复搜索栏定位与覆盖问题；修复 PlainTextViewer 滚动条锁定。
- **消息投递** (`app/core/engines/ui/engine.py` · `app/plugins/capabilities/providers/ui_core.py`): 空闲会话消息投递防重复并启动新轮次；重发当前任务时保留用户输入。
- **会话处理** (`app/core/workers/chat_worker.py` · `app/main_widget.py`): 会话错误恢复；兼容旧团队 hook 检查器。
- **历史管理器** (`plugins/history-manager/`): 修复右键菜单重入。
- **会话切换响应起始时间** (`2c01cef3a`): 会话切换时准确处理响应开始时间。
- **图片预算超限** (`a6fa9c2bf`): 发送前图片总量预算与 413 兜底重试，防请求体超限。
- **插件市场权限审查** (`81d72798e`): 安装前权限审查显示真实能力清单。
- **Servo Windows 共享纹理** (`0bba0e126` · `7160a6b97` · `89bdf0be0` · `82a8b3c88`): Windows 禁用共享纹理；ANGLE 不支持缩放 blit 时丢弃旧尺寸帧等匹配帧；处理过期 GL 错误；硬件 ANGLE 路径优先 `glBlitFramebufferANGLE` 并启用 accelerated 图形后端。
- **模型搜索面板** (`ad19f57fa`): 搜索时锁定面板高度防滚动复位。
- **标签管理器** (`d29747b5a`): 更新前检查对象是否已删除，避免 RuntimeError。

### ♻️ 代码重构 (Refactoring)
- 移除 TrayManager 未使用的 notify 方法 (`app/tray_manager.py`)。
- **能力管理** (`363375983`): HookEditCard 改为内联 hook 编辑器。
- **技能同步** (`1c12c85d6`): 移除未使用的技能同步方法与相关代码。

### ⚡ 性能优化 (Performance)
- Servo macOS layout workers 调优 (`app/widgets/servo_view.py`)。

### 📚 文档 (Documentation)
- **WebUIPage 约束** (`4589fe64f`): 沉淀 WebUIPage 踩坑与约束（CSP 放行 https 图、kit.list 定高容器 flex、chips 压缩、字号行高、跨源 fetch 限制、大目录缓存）。

### 🔧 其他 (Chores & Build)
- 版本号更新（v0.9.15 / v0.9.16 / v0.9.18 / v0.9.20）；插件市场清单自动重新生成；SVG 图标更新与 provider 内联流程测试；图像画廊与 lightbox 测试；会话级提问生命周期测试。

### ✨ 新功能 (New Features) · 重新发布 #1 追加
- **OpenAI Codex OAuth 插件** (`plugins/codex-oauth/`): 新增独立插件，支持 OpenAI Codex OAuth 登录（Device Flow）、Codex Responses Transport 请求转发、明暗主题图标与接入说明文档，附 `test_codex_responses_transport` 测试。
- **外置插件 SDK 隐藏依赖收集** (`build.py` · `e285f628d`): PyInstaller `hidden_imports()` 纳入 `app.plugins.sdk` 懒加载符号引用的全部 `app.*` 宿主模块，避免外置插件经 SDK 懒加载时打包漏模块，附 SDK 依赖打包测试。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #1 追加
- **无人值守续轮耗时与消息身份保留** (`app/core/conversation/message_merge.py` · `bfb2bd205`): assistant 快照合并匹配时忽略会话侧补写的 `_identity` 差异，匹配后保留历史身份并补回缺失的 `elapsed` 耗时，避免续轮合并丢失耗时展示，附续轮与统一会话流测试。
- **贴底聊天展开待办不再撑满 + 历史菜单重入测试加固** (`plugins/system-core/ui/todo_panel.py` · `plugins/history-manager/ui/tree_menu.py`): 去掉任务列表布局尾部 stretch（会吸走贴底聊天布局剩余高度），展开待办时也立即计高展示，附贴底布局与历史菜单重入回归测试。

### 🔧 其他 (Chores & Build) · 重新发布 #1 追加
- **插件市场清单自动同步** (`marketplace.json` · `b02a1231d`): 由 GitHub Actions 根据 `plugin.json` 自动重新生成，收录新增的 `codex-oauth` 插件条目。

### ✨ 新功能 (New Features) · 重新发布 #2 追加
- **原生 UI 控件层与插件 SDK** (`app/ui/` · `app/plugins/sdk.py` · `8ece837b8` · `ed8e38fd2`): 新增 `app/ui` 原生 PyQt5 控件包（卡片与设置卡、开关、滑块、下拉框、菜单、`AppIcon`、`InfoBar`、`MaskDialogBase`/`FormDialog` 遮罩弹框等），宿主设置页与弹框迁移至原生组件；SDK 向插件开放原生 PyQt5 设置卡、菜单、控件与遮罩表单，保留遮罩、投影、拖动与淡入淡出效果并修复非原点窗口遮罩偏移，附原生 UI 测试。
- **能力索引、发现与学习闭环** (`app/core/services/capability_*.py` · `app/tools/capability_*.py` · `9aa5d7714` · `9715e8876` · `c322633b2` · `dbb7e729b` · `1a781021c` · `f2a58fb77`): 新增统一能力索引与语义检索（`capability_index`/`capability_embeddings`/`capability_semantics`）及按需能力提示（`capability_hint`）；引入能力学习、经验沉淀（lessons）、用户验收与质量评分反馈机制（`capability_learning`/`capability_quality`/`capability_experience`/`capability_acceptance`）；能力注册支持版本化（`capability_version`）与更细粒度索引。
- **工具按需加载与偏好固定** (`app/tools/tool_loading.py` · `app/core/context/pipeline.py` · `b007f4232` · `1e0338dd5` · `1719b52a3` · `2a4eb8467`): 新增工具加载模式 `auto`/`full` 与工具 pin/unpin 偏好（作用于新会话），提供 `fit_tool_budget` 按上下文预算裁剪按需快照且优先保留固定项与搜索入口；`tool_search` 支持按参数分页和查询工具定义；为 `subagent`/`web`/`background_task`/`worktree` 等工具补充 `discovery_intent` 元数据以提升检索命中率；明确 `programmatic` 调用上限报错提示。
- **MCP 连接反馈与发现状态管理** (`app/tools/mcp_tools.py` · `app/widgets/mcp_confirm_bar.py` · `app/widgets/cards/settings/mcp_setting_card.py` · `b6e0e6895` · `5bfdb81d1` · `49d85100a`): MCP 连接失败返回结构化原因与可执行操作建议，并在确认栏与状态 UI 中展示失败提示；按需工具发现索引仅收录已成功建立连接的服务元数据，避免注入不可用工具；能力管理器页与设置页联动显示工具/服务器加载状态与重查机制。
- **消息卡片底部交互、媒体预览与反馈** (`app/widgets/message_footer.py` · `app/widgets/card_viewers.py` · `c903c25cd` · `5bfdb81d1` · `e5694b0e3`): 新增 `message_footer.py`（`FooterActions` 与带 hover 动效的 `_FooterButton`），管理流式期间底栏操作按钮显隐与样式；消息/任务右键菜单支持直接评分反馈并为子菜单提供层级组织，媒体画廊支持 GIF 与视频预览播放。
- **下拉菜单智能方向定位与分支菜单对齐** (`app/widgets/cards/settings/web_pages/base.py` · `app/widgets/project_tray.py` · `2ce470afc` · `2c325510f`): 根据可视剩余空间自动选择上/下展开方向，避免设置页与模型选择器下拉列表超出窗口边界；修正项目托盘分支菜单定位对齐。
- **system-bot 技能分配与附件处理** (`plugins/system-bot/` · `4aeef4454` · `6a4035c90` · `dbdc68274`): 系统 Bot 增加技能分配与管理面板接口（`ui/skills.py` 等），增强消息轮次（`turn.py`）与前端面板的附件上传和处理交互。
- **worktree 分支菜单与会话交接增强** (`3b559ab67` · `1b69ea7c5` · `37b84e16d` · `0b13ac620`): worktree 分支菜单支持搜索并直接切换本地分支（无需新建 worktree），并列展示本地分支与已有 worktree；按 session ID 准确识别临时会话标签并复用已有会话管理器；`system-handoff` 与 `system-timer` 更新交接写入/注入及自动压缩钩子交互。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 追加
- **消息展开闪帧与开合稳定性** (`app/widgets/render/block_render.py` · `app/widgets/bottom_input_area.py` · `55e84abcd` · `b09f4235f`): 修复消息内容展开时的闪烁帧，优化长历史渲染、输入区高度提交（`height_commit_batch`）与历史会话分区开合逻辑，同步补记性能账本。
- **滚动条可见性与首页页头一致性** (`app/widgets/bottom_input_area.py` · `app/widgets/welcome_footer.py` · `6a04a9e49` · `d957ce18e`): 调宽输入区滚动条提高可见度，确保样式刷新后滚动条行为与策略正确；更新首页底部 `_HOME_HEADER` 布局数值保持首页排版一致。

### ♻️ 代码重构 (Refactoring) · 重新发布 #2 追加
- **宿主 UI 移除 PyQt-Fluent-Widgets 依赖** (`ed8e38fd2` · `defa8c18c` · `83e26829a` · `8652b97e4`): 桌面端继续使用 PyQt5 但移除 `PyQt-Fluent-Widgets` 依赖（`pyproject.toml` 改用 `PyQt5-Frameless-Window`，同步移除 `darkdetect` 等冗余传递依赖），删除兼容层 `app/core/infra/qfluentwidgets_compat.py`；插件统一从 `app.plugins.sdk` 导入 `MaskDialogBase`、`InfoBar`、`AppIcon` 等控件与图标，已有主题设置与云同步字段保持兼容；重构浮动卡片、内联面板、回复面板样式与批量高度提交逻辑，测试全面切换至 `app.ui` 组件。
- **上下文管线与子代理运行面板重构** (`app/core/context/pipeline.py` · `plugins/system-subagent/ui/run_panel.py` · `1e0338dd5` · `bc2d618aa` · `16d0be6e2` · `9460f31f5`): 拆分上下文管线的工具 schema 快照（`get_session_tools_schema`）与 Codex 压缩层级限额重置逻辑；子代理运行面板引入 `_ViewState` 状态记忆与恢复并新增详情折叠按钮；清理会话运行时废弃动作与合并/缓存旧路径，补充本地回环 URL 判断与工具发现文档。

### 🎨 样式改进 (Style) · 重新发布 #2 追加
- **能力管理器布局与溢出治理** (`plugins/capability-manager/ui/view.css` · `plugins/capability-manager/ui/view.js` · `ca5d03b0f` · `b8ec99faa`): 改进能力管理器长列表/详情布局、文本和按钮溢出处理与响应式排版，优化工具状态反馈色彩与加载态交互细节。

### 🔧 其他 (Chores & Build) · 重新发布 #2 追加
- **测试与文档同步** (`tests/` · `README.md` · `docs/plugins/` · `a36332c62` · `e0672019c` · `2c325510f`): 新增/扩充能力管理、冷启动与 lessons、工具加载偏好、MCP 连接重试与凭据状态、历史搜索项目过滤与异步定位、原生 UI 与滚动条等回归测试；同步更新 README、插件开发文档（`ui-slots.md`/`subagents.md`/`coding-tools.md`/`mcp.md`）与 `CONTRIBUTING.md`。
- **插件市场清单自动同步** (`marketplace.json` · `dd0bdde17` · `8d4b7a91d`): 由 GitHub Actions 根据各插件 `plugin.json` 自动重新生成市场索引。

### ✨ 新功能 (New Features) · 重新发布 #3 追加
- **内核解耦与 `drifox-zero` 独立内核** (`drifox-zero/` · `fox-runtime/` · `fb49d6e43` · `05d49c8e4` · `ee638a3d5`): 建立独立内核包（application / manager / context / distribution / loaders / capabilities），将原 `app/` 核心拆分为 `plugins/` 下独立插件（`qt_frontend` · `conversation_engine` · `foundation` · `extension_host` · `tool_runtime` · `session_storage` · `integrations` 等）；补齐社区插件的配置、窗口、工具与 IM 能力并验证授权隔离与生命周期。
- **Live Widget 实例绑定、迁移与实例持有** (`plugins/qt_frontend/live_ui.py` · `drifox-zero/` · `a43b076dd` · `9dbb82ea1` · `714141b84` · `96e6e60b3`): 实现跨会话/重载下 live widget 绑定与迁移、实例迁移与 hold 保留、新字段处理与刷新校验及错误恢复。
- **插件热重载与运行时状态管理** (`plugins/extension_host/` · `drifox-zero/` · `cda12660f` · `f8afb98d0` · `9bab8cef6` · `af7e06dd6` · `40aad09e4`): 增强服务重载逻辑、插件配置与会话版本隔离；完善插件运行时状态页与服务恢复，支持设置页、文件树搜索等交互在重载后保持状态。
- **Web 前端工作区与富文本/桌面能力** (`plugins/system-skills/` · `plugins/qt_frontend/capabilities/` · `3e36e86bc` · `6cda7078b` · `44ee8215e` · `9638bd4d5` · `f65a316a6`): 支持插件工作区 `web-frontend` 与桌面侧增强工具、富文本支持、全窗口接管与独立前端选项，新增偏好管理与会话审批能力。
- **子代理、协作与邮箱增强** (`plugins/system-subagent/` · `plugins/fox-runtime/` · `plugins/system-team/` · `8221aa512` · `1f34e6da0` · `b62d42167` · `23b749265` · `379e41bf1`): 子代理消息内联引用渲染、子代理邮件投递与上下文管理、团队邮件能力；成员工具审批交由原运行 Leader 审批（附全流程验证）。
- **会话记忆、读取预取与上下文策略（v0.8.0b4 阶段合并）** (`plugins/conversation_engine/` · `e9bcdb13` · `05dc6930` · `f922d8d6` · `a4d28add`): 委派线程与独立会话管理及超时控制、显式读取预取与长任务历史摘要基准、诊断预算与会话消息快照隔离。
- **GUI 交互增强合并**：Servo 共享画布与可见区回收（`6358f830` · `35869048`）；插件能力池设置页直达、输入订阅与剪贴板/自管配置（`1dbdc187`）；插件工坊 `plugin-hub` 卡片/插件拖拽与试用形态；会话交接 `handoff` 防打扰前台 UI（`d8360568`）；Codex Tibo 重置公告提醒与活动条/模型选择器优化（`5ede274d` · `e601a8445`）；缓存命中用量统计与上下文用量环升级（`e0ae091b`）。
- **插件市场批量更新** (`plugins/plugin-marketplace/ui/` · `ffe4ab93e`): 支持批量更新确认弹框与进度跟踪展示。
- **插件基础能力补强**: `tool_runtime` 等核心插件图标齐全化与 `cli` 开发契约校验加强 (`65b3cab0e`)；能力监控表格与运行时监控 UI (`16b9e9088`)；项目状态摘要与 `run_state_overlay` 渲染增强 (`484d2e8b5`)。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #3 追加
- **HTTP 429 与配额错误处理** (`plugins/conversation_engine/` · `7acf960d0` · `9de49fbe`): 完善 HTTP 429 状态码识别、错误提示与重试边界，增强配额耗尽场景诊断及回归测试。
- **会话版本隔离与注册表锁竞争** (`drifox-zero/` · `plugins/` · `c6386d07c`): 修复会话版本隔离、子智能体邮件回执丢失与能力注册表锁竞争问题，并完善多处 UI 交互细节。
- **read_source Windows 兼容性** (`plugins/` · `6bc19736e`): 改进文件状态检查逻辑，避免 Windows 下状态异常误判。
- **v0.8.0b4 阶段修复合并**: 清理工具输出错误降级、工具选择超时归还名额；修复标签页/工作区/历史渲染中 `6060e316` 处理的多插件空态、图标尺寸、泳道宽度和阅读位置锚点混排滚动问题。

### ♻️ 代码重构 (Refactoring) · 重新发布 #3 追加
- **导入路径与依赖清理** (`plugins/*` · `d28226638` · `816b118b8` · `7cd7401f3`): 清理跨模块旧 `app.*` 导入与冗余依赖，worker 测试初始化方式规范化，`system-subagent` 服务与 UI 管理解耦。
- **web 前端、可视化配方与插件运行时** (`6cda7078b` · `797d41d65` · `47636b8f5` · `0504e3edc` · `a4f994111`): 重构可视化方言与 WebGL 配方、桌面与 Web 插件能力接口及多模块运行时工具加载与流处理。
- **UI 控件与样式重构合并** (`bca059b89` · `17d1f93f` · `f6b08001`): 工作台起始页与 worktree 面板重构，原生控件与设计令牌统一。

### ⚡ 性能优化 (Performance) · 重新发布 #3 追加
- **组件改动钩子与渲染流处理开销优化** (`plugins/extension_host/` · `plugins/qt_frontend/` · `0504e3edc` · `a4f994111`): 清单快照差量计算、组件项元数据复用、流式 sink 批处理与事件源扫描减少重复开销，补齐性能成本对比测试。

### 🎨 样式改进 (Style) · 重新发布 #3 追加
- **插件图标与多插件视觉一致性** (`plugins/*/icon*.svg` · `65b3cab0e` · `e62f5c9e1`): 补齐 `tool_runtime`、`conversation_engine`、`cli` 等核心插件深浅色图标，完善文件树、快捷键与设置页视觉细节。

### 📚 文档 (Documentation) · 重新发布 #3 追加
- **drifox-zero 内核与社区插件接入文档** (`drifox-zero/README.md` · `docs/plugins/drifox-zero.md` · `9a3615342` · `bae9494f9` · `fb49d6e43`): 新增睡狐标志与深浅主题字标、`drifox-zero` 内核说明与社区插件隔离/网关重绑接入验证文档。

### 🔧 其他 (Chores & Build) · 重新发布 #3 追加
- **版本号升级** (`4c5ea3e0a`): `pyproject.toml`、`plugins/foundation/utils/config.py`（原 `app/utils/config.py` 迁移目标）、`dist/installer.iss`、`uv.lock` 同步升级至 `v0.8.0`；README 已采用顶部横幅无版本号徽章。
- **CI Release 工作流适配新目录结构**: 修复 `.github/workflows/release.yml` 对已删除 `app/` 目录的残留引用，`ruff check` 指定迁移后的核心包目录、导入校验改为 `drifox_zero`，`build_variant` 注入路径改为 `plugins/foundation/utils/config.py`，避免 check 阶段必败跳过三端构建。
- **插件市场清单自动同步** (`marketplace.json` · `7183102c3` · `34886adf5` · `024140e20` · `4d931fe67` · `a47b357b3` · `cf538c7d` · `73bd7f69`): 由 GitHub Actions 按各插件 `plugin.json` 自动重生成。
- **大规模测试扩充与导入路径迁移**: 覆盖 `drifox-zero` 内核、`fox-runtime`、团队协作、live widget 迁移、插件热重载、契约检查及桌面/Web 组件的离线与 UI 回归测试（`6c64a62b1` · `2400346c6` · `22c5b24bd` · `2352b163c` · `89014749a` · `07d7b4386`）。

### ✨ 新功能 (New Features) · 重新发布 #4 追加
- **追问预测重试、取消与历史缓存** (`plugins/system-follow-up/ui/` · `3b5e171e6` · `68628982e` · `9cd314737` · `c89a02276`): 追问预测对瞬时错误增加重试与缓存机制，完善预测取消与预取处理，新增 `history_cache.py` 并补齐追问 UI/插件回归测试。
- **能力与会话管理交互增强** (`plugins/capability-manager/` · `plugins/history-manager/ui/view.js` · `plugins/conversation_engine/core/workers/chat_worker.py` · `4ac4941e8`): 能力管理页、历史管理器分节折叠、插件页与消息卡片导出/显示改进，会话重试与流中断处理补齐测试。
- **工具与设置卡片增强** (`plugins/qt_frontend/widgets/cards/settings/` · `plugins/extension_host/loaders/` · `plugins/system-transports/transports/anthropic_messages.py` · `a0443038a` · `c75617621`): LLM/MCP 设置卡片、工具预检与流分割、Anthropic 传输层调整；新增 zero-module 规模/需求基准数据，更新插件热加载文档与 `system-browser` shell。
- **上下文、能力学习与证据投递** (`plugins/tool_runtime/runtime/` · `plugins/conversation_engine/core/workers/` · `8d8c3eaac`): 延迟工具空闲缓存、能力索引与嵌入、能力学习与投递证据机制增强，上下文管线与 `prompt_prefix` / `runtime_strategy` 同步调整。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4 追加
- **重试与流中断边界** (`plugins/conversation_engine/services/clients.py` · `tests/core/test_retry_stream_interrupted.py` · `3b5e171e6` · `4ac4941e8`): 瞬时错误重试与流中断场景行为修正并补回归测试。
- **界面交互细节** (`plugins/qt_frontend/widgets/` · `plugins/agent_trace/ui/` · `plugins/system-cleaner/ui/cards.py` · `68628982e` · `c89a02276`): 修复底部输入区、卡片容器、标签页窗口、左右卡片开关、MCP 确认条与信息栏等处交互问题。

### ♻️ 代码重构 (Refactoring) · 重新发布 #4 追加
- **终端工具输出压缩** (`plugins/system-core/tools/terminal_tools.py` · `8d8c3eaac`): 重构终端工具输出压缩逻辑并与上下文策略对齐。
- **PyInstaller 打包路径分析** (`build.py` · `Drifox-release.spec` · `256aa7e4c`): 增强打包路径分析，修正构建脚本与 release spec 中的路径处理。
- **组件与测试结构整理** (`plugins/qt_frontend/` · `plugins/agent_trace/` · `c89a02276` · `a270a4062` · `04a4b67a9`): 重构多个随包插件 UI 与前端组件，大量测试结构与基准 harness 整理扩充。

### 🔧 其他 (Chores & Build) · 重新发布 #4 追加
- **插件市场清单自动同步** (`marketplace.json` · `ecff16959` · `48fbde498` · `ff357d545`): 由 GitHub Actions 按 `plugin.json` 自动重生成。
- **基准数据与文档** (`benchmarks/harness/` · `docs/plugins/` · `c75617621` · `a270a4062`): 新增 fox 场景、frontier 与 zero-module 基准数据及 harness 脚本，更新插件与工作区文档。
- **版本号**：`pyproject.toml`、`plugins/foundation/utils/config.py`、`dist/installer.iss` 保持 `v0.8.0`，重新发布无需改动；README 无版本号徽章。

### ✨ 新功能 (New Features) · 重新发布 #5 追加
- **网络错误代理处理与重试** (`plugins/foundation/utils/model_http.py` · `plugins/conversation_engine/services/clients.py` · `plugins/conversation_engine/core/workers/chat_worker.py` · `subagent_worker.py` · `8a4c4f43c`): 对话引擎与子代理网络错误新增代理处理与重试逻辑，同步更新请求控制契约与运行时引擎文档，补齐模型请求控制与流中断重试测试。
- **错误卡片与重试状态提示** (`plugins/qt_frontend/widgets/error_card.py` · `plugins/qt_frontend/widgets/message_card.py` · `21e43f2f4`): 错误提示新增配色，错误卡片功能改进并加入重试状态组件，补齐错误卡片与消息卡片懒加载控件测试。

### ✨ 新功能 (New Features) · 重新发布 #6 追加
- **插件 UI 位置管理** (`plugins/qt_frontend/plugin_places.py` · `ui_plugin_registry.py` · `widgets/tab_panel.py` · `plugins/plugin-hub/ui/` · `plugins/desktop-studio/ui/__init__.py` · `drifox-zero/drifox_zero/capabilities/pool.py` · `context.py` · `c2bc79642`): 新增 `plugin_places.py` 按插件聚合全部 UI 扩展点与布局（含无独立侧栏入口的插件）；`UIPluginRegistry` 支持布局挂载点注册；标签面板显示含无标准入口在内的插件总数；服务调用上下文记录调用方插件；补齐 `test_plugin_places` / `test_plugin_hub` 与 capabilities/desktop-studio 文档。
- **插件批量注册与重载错误详情** (`plugins/qt_frontend/ui_plugin_registry.py` · `widgets/workbench_panel.py` · `widgets/cards/settings/plugin_runtime_monitor.py` · `drifox-zero/drifox_zero/loaders/live_source.py` · `e46777e2c` · `ba9e77750`): 工作台标签页支持批量注册以提升多次注册性能；插件运行时监控反馈部分更新（成功/待定项）；已删除定义报错回链旧源码行号；live source 重载失败给出具体原因与行号并补测试。
- **项目托盘与标签面板交互** (`plugins/qt_frontend/widgets/project_tray.py` · `widgets/tab_panel.py` · `widgets/modules/title_bar_module.py` · `4846f00a2`): `TrayMenu` 支持锚点定位，`ProjectTray` 按锚点打开菜单，`_ProjectMenu` 箭头状态优化；新建对话行「更多」按钮替换为搜索按钮；右键菜单适配会话切换。
- **卡片预览拖拽** (`plugins/qt_frontend/widgets/cards/card_dock_handle.py` · `widgets/tab_panel.py` · `01b28baef`): 卡片预览拖拽交互与界面响应优化。
- **文件提及与非模态选择弹层** (`plugins/qt_frontend/widgets/bottom_input_area.py` · `widgets/servo_select_popup.py` · `widgets/servo_view.py` · `widgets/card_viewers.py` · `dab23cb40` · `22305d9cb`): 非模态选择弹层新增过滤；文件提及交互与聊天工具布局响应优化。
- **附件处理与媒体支持** (`plugins/qt_frontend/widgets/attachment_preview.py` · `conversation/attachment_input_mixin.py` · `widgets/bottom_input_area.py` · `e663d55c2`): 重构附件处理并改进行内文件恢复，输入刷新时恢复缺失文件提及与附件展示。
- **会话悬停预览** (`plugins/history-manager/ui/` · `plugins/qt_frontend/widgets/tab_hover_card.py` · `widgets/tab_panel.py` · `plugins/tool_runtime/toolkit/tool_loading.py` · `ca3c46175`): 会话悬停预览新增摘要与用户触发时间，相关组件一致性调整。
- **插件市场本地任务排队** (`plugins/plugin-marketplace/ui/controller.py` · `view.js` · `48b4bdecc`): 本地任务处理采用独立通道与排队系统。
- **记忆写入 dry-run 预览与校验** (`plugins/assistant_hub/core/memory/store.py` · `prompts.py` · `tools/memory_tools.py` · `assistant_manager.py` · `544986000` · `136938e70`): 记忆写入支持 dry-run 预览与校验，改进记忆草稿 dry-run 处理，同步文档与测试。
- **Hook 内容检查精确化** (`plugins/conversation_engine/core/conversation/message_content.py` · `dbc0d9099`): hook 内容检查改为仅匹配 `<system-reminder>` 标签，新增 hook 迁移测试。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #6 追加
- **UI 插件加载 `sys` 导入时机** (`plugins/qt_frontend/ui_plugin_registry.py` · `tests/ui/test_mixed_chat_latency.py` · `79d6069a3`): `import sys` 移到加载 try 块之前，回滚路径访问 `sys.modules` 始终有绑定；混合聊天延迟测试增加首尾四分之一中位数输出。

### 🔄 其他变更 · 重新发布 #6 追加
- **消息卡 footer 与标签管理** (`plugins/qt_frontend/widgets/message_card.py` · `widgets/tab_manager_window.py` · `widgets/workbench_panel.py` · `b21509578`): 消息卡 footer 统计改用弱引用防内存泄漏，footer 插件动作注册与派发修复；会话切换时批量更新工作台标签页。
- **附件与媒体处理重构** (`plugins/qt_frontend/widgets/attachment_media.py` · `attachment_preview.py` · `widgets/message_card.py` · `plugins/storage_backend/store/input_history_repo.py` · `ca3d86f5a`): 空文本与空附件同时为空才跳过提交；消息卡正确展示视频附件并避免多余图片预览；输入历史允许纯媒体消息；媒体布局调整不影响草稿。
- **滚动与弹层行为重构** (`plugins/qt_frontend/widgets/conversation/scroll_follow_mixin.py` · `widgets/servo_controls.py` · `widgets/servo_view.py` · `1899b2224`): 手动停止后底部停靠与最小高度处理优化，贴底判定改用绝对距离；服务控件管理非模态选择弹层定位与关闭；补滚动收敛与收缩保持测试。

## [v0.8.0b3] - 2026-12-21

### 修复

- macOS 版随应用携带 Servo 所需的 GStreamer 动态库与插件，修复缺少 `libgstplay-1.0.0.dylib` 时聊天页面无法渲染的问题。
- Windows 共享宿主在 ANGLE 模式下复用图形设备，减少反复切换会话、创建和关闭消息卡时的内存与句柄增长。
- 升级 Servo Host 至 v0.9.12：开放全部 Servo 偏好配置（`--prefs` / `--prefs-json` / `DRIFOX_SERVO_PREFS` / `get_prefs` / `set_prefs`），同步官方 GStreamer 后端懒初始化等更新；渲染诊断日志增加累计挂接次数及 Windows 进程句柄数。
- Servo Host 升级至 v0.9.14：macOS 共享宿主每关闭五个视图后请求系统分配器归还空闲堆页，降低大 DOM 页面反复开关时的 RSS 增长。

## [v0.8.0b2] - 2026-12-20

自上一版本以来的变更 | 提交数：282 · 文件变更：1975 · +103775/-76687 | 贡献者：dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)
- **统一会话服务与并发会话** (`app/core/conversation/service.py` · `runtime.py` · `activity.py` · `events.py` · `backend.py` · `app/main_widget.py`): 新增会话级 ChatBackend runner 与统一服务核心（活动表/运行时/订阅/并行调度/冷却），事件桥把流式、权限、问答状态实时投影到活动表；并发上限提到 32 并加运行中会话 pin 保护；切会话不停流、流式中新建会话不再打断并发会话（旧会话转后台继续流，活动条可回切）；待发消息按会话归属、审批/问答按 UI 会话定向、子代理会话路由按会话 id 定向；交接自动新建会话继承当前工作树并保留待发消息；切回等待会话重建审批/提问浮层。
- **单窗口化与活动会话条** (`app/widgets/tab_manager_window.py` · `app/widgets/activity_strip.py`): spawn_tab 路由到唯一视图，TabPanel 行改为活动表投影（增加/更新/移除/激活/选中），活动条行补项目 icon。
- **main_widget 拆解** (`app/main_widget.py` · `app/widgets/conversation/`): 拆出历史首屏揭示与阅读位置、滚动贴底跟随、附件/输入历史/多模态组装三个 Mixin，main_widget 减约 1500 行；删除零引用死方法与 `_build_new_window`。
- **PTC 本地工具调用** (`plugins/system-ptc/tools/programmatic.py` · `app/core/tools/tool_executor.py`): 基于 QuickJS 的本地 programmatic tool calling，支持按会话权限编排任意工具、并行执行、search/defer、动态输出限制与截断警告、deferred jobs 批量轮询。
- **引用式快照文件编辑 V2** (`plugins/system-core/tools/_file_edit_v2.py` · `_file_read_v2.py` · `app/core/context/tool_prune.py`): 文件编辑改为引用式快照，区间编辑支持 anchor 行校验，schema 只暴露引用式协议，兼容宿主序列化的 edits/corrections，失败信息直接给出事务号。
- **云同步增强** (`app/core/sync/config_sync.py` · `provider_vault.py` · `repository.py` · `lww.py`): 支持完整供应商配置与模型参数合并、密钥包延迟解锁恢复、元素级集合合并、本地密钥删除前备份；同步密钥模式变化即时生效。
- **Servo 宿主升级** (`native/servo-host/VERSION` · `app/widgets/servo_view.py`): 宿主版本 v0.8.0-beta.2 → v0.9.10；新增系统代理设置、弹窗处理与动态尺寸、pointer lock 与光标管理、跨屏文本选择与滚动、IntersectionObserver shim、console 事件与帧指标、隐藏帧保留、RGBA 存储复用。
- **工作台浏览器** (`plugins/system-browser/ui/`): B 站视频页改由 Servo 原生播放；独立标签页打开与启动器命令；密码管理；favicon 处理与持久会话 owner；页签水平滚动与更多页签菜单；页签宽度限制与超长标题省略。
- **页面标注** (`plugins/system-browser/ui/annot.js` · `app/widgets/workbench_panel.py`): DOM overlay 与工具栏，可在文档中拾取元素并添加标注。
- **历史管理器** (`plugins/history-manager/ui/` · `app/utils/history_manager.py`): sticky headers 与标题滑动效果、增量行更新、会话加载去重、pinned sessions 与拖拽、last_user_ts 追踪与迁移、异步归档、项目重命名、run state overlay 状态指示。
- **团队与任务板** (`app/widgets/team_member_tray.py` · `app/core/team/team_manager.py` · `plugins/team-board/`): TeamMemberTray 成员抽屉；任务依赖与状态跟踪、压缩 Markdown 列表格式、邮件分页与过滤；团队标题跨会话同步。
- **上下文管理** (`app/core/context/` · `app/widgets/cards/settings/context_pipeline_page.py`): 预算解析与布局、replay/checkpoint、工具重复分层折叠、上下文管线页 diff 预览、请求参数同步。
- **插件市场 Web 化** (`plugins/plugin-marketplace/ui/`): 市场 UI 从 Qt widgets 迁移到 Web 页面，新增 WebUIPage 基类与设计 token，支持窗口拖动与取消流程。
- **会话级草稿与模型选择** (`app/main_widget.py`): 输入草稿按会话隔离；模型选择按会话保存（session.metadata）并在切会话显示时恢复。
- **其他**: SWE-bench Verified 推理 harness (`benchmarks/harness/` · `app/widgets/stream_scan.py`)；个人页动态背景与同步按钮加载动画；标题栏拖动；模型选择器改为 popup；欢迎消息更新；原生保存对话框；file-tree 大小写不敏感过滤；artifacts 描述字段。

### 🐛 问题修复 (Bug Fixes)
- **并发相关修复** (`app/core/conversation/` · `app/plugins/capabilities/providers/ui_core.py`): P0 hook 队列按会话归属、子代理收件箱投递覆盖后台会话；P1 终态事件 request_id 校验、pin 对齐 run_active、release 防误清重建 runner、工具会话归属、interrupt 定向；P2 审批/问答按 UI 会话定向、runner 并发加锁、终态事件合并 worker 快照、默认会话回退、executor 延迟清理队列加锁。
- **待发消息与取消** (`app/main_widget.py` · `app/core/conversation/action_queue.py`): 待发消息按会话归属，切会话不丢；drop_pending 清排队请求、cancel/stop 发布 RUN_STOPPED 释放并行槽、排队未启动标 queued；handoff 期间 expected_session_id 的 session rebase。
- **后台会话交接** (`app/main_widget.py`): 源会话不在前台时 new 不再因「不匹配当前会话」被丢弃，先切回源会话恢复项目/工作树/模型再新建会话继承；send 按 new 登记的映射改投新会话，避免继续指令定向派发回后台原会话循环续跑。
- **资源泄漏修复**: 动作队列、团队任务缓存、关窗映射、进程 Job、LSP 客户端。
- **低完整性宿主** (`app/widgets/servo_view.py`): 设置 XDG_CACHE_HOME 与临时存储目录，修复 GStreamer 临时文件不可写导致视频加载失败与低完整性宿主 panic。
- **内存闸门** (`app/core/infra/memory_governor.py`): 改用 macOS phys_footprint，完善云同步延迟解锁与配置合并。
- **UI 修复**: 附件条换行与高度计算按宽度自适应；file mention card 二级目录高度塌陷；用户气泡宽度计算；UIHost 允许实例状态写入（修复 UI services 投影失败）；活动条投影期 muted 保护；PlainTextViewer 滚动条样式；TabItem 样式刷新限定。
- **模型与请求**: 空 max_output 不再发送（避免网关错误）；默认会话引擎工厂不再重入 ensure_deferred_components。
- **同步**: 空 base hash 视为无删除意图；plan tiers 键存在性校验。
- **其他**: 防止角色泄漏与上下文恢复；新会话隐藏旧会话队列；历史面板切会话不再停流。

### ♻️ 代码重构 (Refactoring)
- **PTC runtime** (`plugins/system-ptc/`): 重构 programmatic tool handling 与脚本执行。
- **浏览器标签管理** (`plugins/system-browser/ui/`): 标签管理与 UI 更新、URL bar 重构。
- **终端 UI 与任务管理**、**历史管理器 UI 组件**、**模型选择器**。
- **移除 X11 surface 实现与构建脚本** (`native/servo-host/`)。

### ⚡ 性能优化 (Performance)
- **主线程阻塞源** (`app/core/infra/`): 修复 5 处主线程阻塞源，新增 8 个卡顿探针与图标缓存回归测试。
- **工具调用与上下文 token** (`app/core/tools/` · `app/core/context/`): 减少冗余工具调用与上下文 token。
- **Servo 帧缓冲** (`app/widgets/servo_view.py`): 帧缓冲容量分配优化、图像处理复用 RGBA 存储避免通道转换。
- **窗口 resize** (`app/widgets/tab_manager_window.py` · `app/main_widget.py`): resizeEvent 优化与 resize 防抖，历史会话 resize 性能探针。
- **历史管理器渲染** (`plugins/history-manager/`): text fitting 缓存与批处理、增量行渲染。

### 🎨 样式改进 (Style)
- **插件市场样式** (`plugins/plugin-marketplace/ui/`): 重构 UI 样式。

### 🔧 其他 (Chores & Build)
- **Servo host 版本升级**: v0.9.1 → v0.9.2 → v0.9.3 → v0.9.5 → v0.9.10；fetch_servo_host.py 支持 Windows zip 资产。
- **市场自动同步**: marketplace auto-regenerate 多次。
- **工具描述压缩**: 压缩工具描述、人格文案与 hook 契约文本。
- **可视化技能**: 更新 visualization skill 版本与 Servo 0.9 能力文档。
- **移除电脑控制插件**: 新增后移除。

## [v0.8.0-beta] - 2026-12-10 (重新发布 #6)

- 聊天、图表和插件网页使用 Servo 0.8。长消息按正文高度布局，按可视区域绘制，流式输出时随窗口宽度调整。
- 工作台浏览器对 B 站视频页调用系统视频控件。Windows 使用 WebView2，macOS 使用 WKWebView，Linux 使用 WebKitGTK 4.1，需要 X11 或 XWayland 和系统媒体解码器。
- 插件生成的本地 HTML 支持 Qt WebChannel。文件设计器可在文档中拾取元素和添加标注。
- Mermaid 在首次绘图时检测原生 JavaScript API，具备这些能力的引擎跳过 Chromium 83 的兼容脚本。
- 欢迎页的历史、面板和会话信息图标使用当前主题配色。帧数据从管道进入 Qt 图像时减少一次整帧复制。

自 v0.8.0-beta 首发以来的变更 | 提交数：121 · 文件变更：709 · +45197/-26554 | 贡献者：dingma, martin98-afk, DriFox, drifox-bot

### ✨ 新功能 (New Features)
- **工作台浏览器起始页** (`plugins/browser/ui/start_page.py` · `plugins/browser/ui/browser_window.py`): 新增搜索框、常用站点与最近访问三块。Servo 宿主对非 remote 视图只放行「文档自身 URL」的导航，页内 `<a href>`、`location.assign`、`element.click` 触发的跨页跳转一律被拒，因此所有跳转经 WebChannel 回调 Python 由卡片 `setUrl` 完成；数据用 `runJavaScript` 注入而非重建文档，避免清空用户已输入的搜索词。
- **macOS 原生文本编辑键** (`app/utils/mac_text_keys.py`): 应用级事件过滤器补齐 NSTextView 语义：⌘⌫ 删到视觉行首、⌘⌦ 删到行尾、⌃K 删到行尾、⌥⌦ 删下个词。有选区时任何删除键只删选区；行边界按 layout fragment 的视觉行而非段落。覆盖 qfluentwidgets 与插件内的 QLineEdit/QTextEdit/QPlainTextEdit 子类，其余按键与平台不拦截。
- **散点图渲染** (`app/resources/web/scatter.html` · `app/widgets/scatter_plot.py`): 新增 scatter 图表通道，接入 fence 扩展与高度上限约束，补 `test_scatter_draft`、`test_webview_height_cap` 回归。
- **Servo 触控板手势** (`app/widgets/servo_view.py`): macOS 捏合走 `ZoomNativeGesture`（有 `controlWheel` 接收方则转发，否则直接 `setPageZoom`），并拦截 TouchPad 类型的 QTouchEvent，避免原生捏合与原始触控坐标叠加成双倍缩放。

### 🐛 问题修复 (Bug Fixes)
- **工作台退出撑满后对话区不恢复** (`app/widgets/tab_manager_window.py`): 退出撑满改走 `_restore_splitter_after_fullscreen` 无条件重建三窗格尺寸，不再复用 `_set_wb_width_now`（它的「工作台宽度已等于目标」早退，在撑满期间被切页签等路径改写过宽度时会把对话区 0 宽的旧布局原样留下，要等下一次窗口 resize 才恢复）；撑满期间切页签保持撑满几何，不再按常规宽度落位；退出时按动画路径同样抑制卡片 resize 预览并在收尾恢复，避免正文被换成占位框。补 `test_fullscreen_survives_tab_switch` 与退出后对话区宽度断言。
- 修复 Servo 网页滚动条的左键拖动。移出网页后仍可沿滑轨方向调整位置，在外部松开即可结束拖动。
- **Servo 消息卡折叠错位与延迟** (`app/widgets/render/group_dom.py` · `app/widgets/card_viewers.py`): 长卡片固定定位正文绘制基准，避免焦点滚动叠加 Qt 分段偏移；折叠期间按 50ms 合并高度测量并将动画从 180ms 缩短到 120ms，减少整页布局读取和重复高度报告。
- **Servo 标签页切回空白** (`app/widgets/servo_view.py`): 暂停帧会将宿主 viewport 缩至 1×1；恢复时即使 Qt 控件尺寸没变，也强制先重发 viewport 尺寸再解除暂停，避免画面留在 1×1 直到窗口 resize。
- **Servo 长卡片不可见区域卡死** (`app/widgets/servo_view.py`): 原实现等 Qt `paintEvent` 才发 `presented` 释放共享缓冲，父控件裁剪会挡住不可见区域的更新，进而卡住整个 Servo 页面。改为像素复制完成即 `_send("presented")`，并移除 `_frame_pending` 状态。
- **macOS 原生视频子窗口拦截弹层点击** (`plugins/browser/ui/native_player.py`): Cocoa 的窗口遮罩不能阻止 WKWebView 接收被遮住区域的点击。弹层与视频重叠期间收起子窗口，关闭后恢复同一播放页面；错误态下保持子窗口可见。
- **等待工具时进度动画停摆** (`app/widgets/markdown_block_viewer.py` · `app/widgets/message_card.py`): `reconcile` 新增 `waiting_for_tools`，正文流式结束但工具尚未归位时进度行保持 active，不再提前收起动画。
- **子代理失败终态补投打断用户** (`plugins/system-subagent/manager.py`): 引擎空闲时不再为 `error`/`cancelled`/`stalled`/`interrupted` 开新轮，只标记已读；接管历史时按会话最后活动时间判断，用户已继续对话的任务不补发。同时迁移收件箱 schema 补 `created_at`。
- **系统清理卡片窄宽度挤压** (`plugins/system-cleaner/ui/cards.py` · `plugins/system-cleaner/ui/cleaner.py`): 内存列与状态区改 QGridLayout + `_ElidedLabel`，300px 停靠宽度下按钮不再被推出右缘；状态文字在 <270px 时让位（spinner 与行内「扫描中…」仍在）。
- **工具块点击目标错位** (`app/widgets/render_helpers.py`): 插件声明的 `preview_target` 从标题移到右侧预览文字。标题讲「做了什么」，预览才是操作对象的实体。
- **打包浏览器校验的 darwin 回调** (`tools/check_packaged_webview.py`): darwin 在首次导航回调前提交 JS，验证桥接层保留首次求值的回调；其他平台仍延迟 300ms。
- **发布流水线 checksum 与 tag 解析** (`.github/workflows/release.yml`): SHA256SUMS 用 `utf8NoBOM` + 显式换行写入（Linux 侧 `sha256sum -c` 不再因 CRLF/BOM 失败），正文提取改用 `RELEASE_TAG`，`workflow_dispatch` 手动触发时能取到入参 tag。

### 🎨 样式改进 (Style)
- **工具块扫光动画** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py`): pulse 改为 sweep 扫光，新增入场效果与计数时间线：计数首次出现才定起点，节点重建或新数字到达沿用同一时钟；`_SKELETON_CACHE_VERSION` 150。

### ♻️ 代码重构 (Refactoring)
- **ServoProcess 生命周期** (`app/widgets/servo_view.py` · `app/main_widget.py` · `app/widgets/card_render_core.py`): WeakSet 改普通 set 管理实例，应用退出时显式清理存活宿主，补配额与回收测试。
- **工具渲染与动画逻辑** (`app/widgets/card_viewers.py` · `app/widgets/render_helpers.py`): 折叠块懒注入、计数分项与动画时钟统一，散点与工具条共用同一套渲染路径。
- **探针清理** (`tools/` · `tmp/`): 删除已废弃的 webengine/webmatrix 内存探针与 tmp probe 脚本，保留 `diag_servo_memory`/`mem_snapshot`。

### 📚 文档 (Documentation)
- **Servo 可视化能力参考** (`plugins/system-skills/skills/visualization/references/servo-visual-capabilities.md`): 新增 162 行，说明 Servo 下 canvas/SVG/WebGL 的可用边界与降级路径，SKILL.md 与 `html-widget.md`/`svg-guide.md`/`templates.md` 同步挂载。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 追加
- **Servo bindgen 的 LLVM 版本不匹配** (`.github/workflows/release.yml`): Windows 构建安装 LLVM 22.1.8，满足 MSVC 14.52 标准库对 libclang 22 及以上的要求；Linux 改用 `clang-21` 与 `libclang-21-dev`，并经 `CLANG_PATH`/`LIBCLANG_PATH` 让 bindgen 用同一套 clang 与 libclang 解析头文件。

### 📚 文档 (Documentation) · 重新发布 #2 追加
- **Servo 构建环境说明** (`docs/plugins/ui-workspace.md`): 补充构建机装有多套 LLVM 时 `CLANG_PATH`/`LIBCLANG_PATH` 的指向要求，以及各平台发布任务使用的 LLVM 版本。

### ✨ 新功能 (New Features) · 重新发布 #3 追加
- **流式正文不再整块重建** (`app/widgets/render/blocks.py` · `message_render.py` · `block_render.py`): 字符统计从末块 `:cc` 后缀改为固定 key 的独立块；含 think/tool 协议标签的活动文本块按闭合段拆成「稳定段 + 活动尾」，新块插入时上方已定型正文 identity 不变，不再整块删除重建导致重排重绘。
- **隐藏视图暂停帧** (`app/widgets/servo_view.py` · `native/servo-host/src/main.rs` · `app/widgets/card_viewers.py`): ServoView 在 hide/show 事件切换 `PauseFrames`，宿主对隐藏页 `view.hide()` 停动画、降定时器下限、跳过绘制；暂停期 `_resize_page` 不下发尺寸，只释放帧映射（capacity=0）。子类可置 `_manage_hidden_frame_pause=False` 接管。
- **分组高度上报节流** (`app/widgets/render/group_dom.py`): 折叠动画期间高度上报按工具区过渡节奏节流，不再每帧上报让可见消息文本随 60 Hz 高度变化抖动。
- **Servo 网页剪贴板** (`native/servo-host/Cargo.toml`): 开启 servo `clipboard` feature，网页复制/粘贴走系统剪贴板，不再落到宿主进程内存的 fallback 假剪贴板。
- **Servo 宿主轻量构建脚本** (`tools/build_servo_host.py`): 增量构建 + 自检 + 冒烟，复用 `build.py` 的 cargo 调用与 feature 组合；自动处理 mozjs 归档截断、cc-rs `-out:` LNK1104、bindgen libclang 版本、`UV_CACHE_DIR` 失效四类已知环境坑。

### 🔧 其他 (Chores & Build) · 重新发布 #3 追加
- **Servo 变体体积探针** (`.github/workflows/servo-host-probe.yml`): 新增 workflow 测量各 feature 变体的宿主体积；bootstrap 步骤不带 `--locked`，让变体改过的 feature 列表能重算 lock（脚本内部 cargo 仍用 `--locked`）。

### ✨ 新功能 (New Features) · 重新发布 #4 追加
- **隐藏标签页批量卸载与共享宿主** (`app/main_widget.py` · `app/widgets/servo_view.py`): 聊天宿主由「每个会话标签一个进程」改为进程级共享属主，实测 4 页独立宿主 4 进程 296.7 MiB、共享宿主 1 进程 108.2 MiB。`hideEvent` 卸载可卸载批次并清空空闲池，`showEvent` 先按视口重建再校准滚动；正在加载或跳转时挂一次补做回收，不丢回收时机。
- **常驻图表骨架** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py`): 骨架节点不再参与整块重建，全量渲染只清其余子节点、新内容插到骨架之前，元素不脱离文档，CSS 动画相位连续。`_hasRealChartIn` 补认 `drifox-widget`/`html-widget`，widget 容器不再被判成「还没图」而让「图表生成中…」常驻。
- **widget iframe 跨重建保活** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py`): 围栏内容哈希写进 `data-html-key`，替换正文时按 key 用 `moveBefore` 把旧 iframe 搬进新壳，子页面与 CSS 动画不因 detach 重载；widget 基础样式与 mousedown 拦截让图表拖动交互不再触发整块文本选区。
- **有序列表编号自绘** (`app/widgets/card_render_core.py`): Servo 0.8 的 `<ol>` marker 不递增（三项实测全显示「0.」，`counter()` 同样不支持），改为 `data-n` + `::before{content:attr(data-n)}` 生成编号，支持嵌套层级与 `<li value>` 重置。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4 追加
- **流式围栏源码漏进正文** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py`): `_push_unrendered_tail_text` 补两道守卫 `_has_unclosed_chart_fence(snapshot)` 与 `_contains_render_fence(extra)`，快照切在围栏中间时剩余源码不再以纯文本回补到骨架下方。
- **折叠后卡片留白** (`app/widgets/render/group_dom.py` · `app/widgets/card_viewers.py`): 折叠终值高度延迟两个布局帧再上报，并在 500ms 沉降窗口内以 `offsetHeight`/`clientHeight` 为准，避免 Servo 返回旧 `scrollHeight` 让 Qt 外层卡片保留大片空白。
- **图表 tooltip 与鼠标错位** (`app/widgets/card_viewers.py`): 页面平移后不再靠 `console.log` 回执对齐，改在视口角画临时色块标记，收到带标记的帧再撤下、干净帧才属于新位置；`_paint_y` 无条件跟随，hover 坐标不再差一个平移量。

### ⚡ 性能优化 (Performance) · 重新发布 #4 追加
- **空闲页回收窗口 180s → 5s** (`app/widgets/webview_pool.py`): 池内页面仍持有 Servo WebView 与 DOM/JS 状态，长缓存让宿主工作集在卡片离场后居高不下；新增 `DRIFOX_WEBVIEW_POOL_IDLE_SECONDS`（默认 5，上限 300）可调。
- **暂停页 surface 缩到 1×1** (`native/servo-host/src/main.rs`): `PauseFrames` 时释放暂停页的 swap-chain backing store，恢复前 Python 先下发实际尺寸再解除暂停，可见页最终尺寸不变。
- **本地聊天宿主关闭 WebGL2/WebGPU** (`native/servo-host/src/main.rs`): 这两项偏好只对 `--remote` 远程网页宿主开启，聊天卡片走 2D canvas/SVG，不再无条件进入额外图形路径。
- **重建区域局部冻结折叠过渡** (`app/widgets/card_viewers.py`): 原实现动态增删全局 `<style>` 会让 Servo 重播完成动画，改为给重建根节点打一帧 `data-freeze-collapse`。

### 📚 文档 (Documentation) · 重新发布 #4 追加
- **可视化技能参考重整** (`plugins/system-skills/skills/visualization/`): `SKILL.md` 精简 153 行，`playbooks.md` 去掉旧配方表改为复合场景选择，`trigger-eval.json` 升到 3.2 并新增交互缓存与 SVG 动效用例，`html-widget.md`/`svg-guide.md`/`templates.md`/`servo-visual-capabilities.md` 同步补充交互桥接与 WebGL 边界。
- **性能台账** (`docs/perf/perf-ledger.md`): 补 2026-12-10 两条记录（消息卡片流式更新、隐藏页 surface 回收与本地图形能力），附 `tests/widgets/test_servo_chart.py` 的离屏回归口径。

### ✨ 新功能 (New Features) · 重新发布 #5 追加
- **系统浏览器 Chrome 风格外壳** (`plugins/system-browser/ui/tab_widget.py` · `plugins/system-browser/ui/url_bar.py` · `plugins/system-browser/ui/theme.py`): 新增带关闭按钮、右键菜单与主题适配的标签栏，地址栏支持 URL 规范化、加载指示与自动补全，并补 Windows 专用播放视图；测试同步到新的插件路径。
- **设置页 Web 化：服务商与模型管理** (`app/widgets/cards/settings/web_pages/providers.py` · `models.py` · `base.py`): 服务商区支持搜索与操作，模型区支持排序、过滤与批量动作，滚动时按可见性挂起/恢复视图。服务商编辑页改为 Servo 卡片，紧凑表单配模型表。
- **设置页 Web 化：MCP 与 Hooks** (`app/widgets/cards/settings/web_pages/mcp.py` · `hooks.py` · `app/widgets/cards/settings/hook_setting_card.py`): 新增两类条目组件与操作按钮，MCP SDK 改懒加载，补懒加载与页面行为测试。
- **设置页结构组件** (`app/widgets/cards/settings/web_settings_page.py`): 可折叠分区（计数与 chevron）、带懒加载的树结构、状态徽章、条目增删与数字输入处理，动态操作按钮与配置写入错误提示。
- **插件 WebView 与聊天视图隔离** (`app/widgets/webview_pool.py` · `app/widgets/plugin_webview.py` · `app/widgets/servo_view.py`): `_ServoProcess`/`_ChatServoProcess` 增加 `remote` 参数，插件视图由独立的全局宿主属主管理，池按聊天/插件分桶，插件页面与聊天页面不再互相挤占；补隔离测试。
- **Servo 帧处理与恢复** (`app/widgets/servo_view.py` · `native/servo-host/src/main.rs`): RGBA 帧直接拷入 QImage，省掉一次格式转换；解除暂停前即使控件尺寸未变也先重发 viewport 尺寸，避免画面停在 1×1。
- **代码块文本复制** (`app/widgets/card_viewers.py` · `app/widgets/servo_view.py`): `CodeWebViewer` 支持复制正文，`ServoView` 补齐键事件处理。
- **旧消息阶段推断** (`app/widgets/ui_helpers.py`): `_infer_history_phases` 按消息在批次内的位置，为缺少 `_output_phase` 的旧会话消息还原阶段，历史过程描述重新折叠、最终回答保留。
- **插件组高度统一提交** (`app/widgets/render/group_dom.py`): 插件组完成后在 DOM 更新后统一提交高度，避免测量早于布局。
- **工作台全屏切换** (`app/widgets/custom_title_bar.py` · `app/widgets/tab_manager_window.py`): 自绘标题栏新增全屏按钮，按状态调整工作台与对话区尺寸，补明暗图标与回归测试。
- **LLM 设置卡技能动作与行内图片** (`app/widgets/cards/settings/llm_settings_card.py`): 技能动作可点，正文支持行内图片。
### 🐛 问题修复 (Bug Fixes) · 重新发布 #5 追加
- **插话新卡与保留会话恢复错序** (`app/main_widget.py`): 插话消费新卡时立即同步批次账本并登记批次归属，隐藏标签页或切回重建时流式卡与问题卡不再错位；恢复保留会话改为按序前置插入并先隐藏欢迎卡；批次恢复定位跳过无归属的实时尾部卡。
- **设置页高度塌陷与内滚动丢失** (`app/widgets/cards/settings/web_pages/base.py` · `app/widgets/cards/settings/provider_edit_web_card.py`): 空文档或半渲染高度先延迟再应用，resume 占位到期后强制补报；`set_schema` 前保存内滚动位置，提交高度与控件实际高度不一致时仍重新应用。
- **模型列表排序与主题角标** (`app/widgets/cards/settings/web_pages/models.py` · `app/widgets/bottom_input_area.py`): 表头列可点切换升降序（空值始终靠后），表头复选框三态全选，移除排序下拉与行内删除按钮；动态/音乐角标改为黑底白色 SVG 并补 `aria-label`，切换主题风格时重建外观页同步音乐区块；输入框最小高度 44 并按字体度量兜底。
- **登录流程与批量栏** (`app/widgets/cards/settings/provider_edit_web_card.py` · `app/widgets/cards/settings/web_pages/models.py`): 修掉 login hook 的 `NameError` 与中止后仍可点击的按钮，登录按钮状态随流程更新，模型工具栏改紧凑、批量栏按上下文出现。
- **模型能力弹窗** (`app/widgets/model_capability_edit_dialog.py`): 新增接口/容量/能力/思考分组标题，宽度增至 640，重置只清空表单需保存生效，支持 Enter 保存，来源文本改省略号加 tooltip。
- **Web 设置页输入提示** (`app/widgets/cards/settings/web_pages/base.py`): 用叠层提示替代原生 placeholder，规避 Servo 聚焦时整行选中盖住 caret；模型表头价格列收进同一容器对齐。
- **标签管理器边距** (`app/widgets/tab_manager_window.py`): 调整布局边距，标签不再压到窗口边框。
- **崩溃处理限制磁盘占用** (`app/core/infra/crash_handler.py`): 新增 `_prune_dumps`，按 512MB 总预算从旧到新清理 `dumps/*.dmp` 且最新一份始终保留；WER `DumpCount` 由 50 降至 3，避免全内存 dump 累积到数十 GB。
### ♻️ 代码重构 (Refactoring) · 重新发布 #5 追加
- **MCP OAuth provider 与内存诊断** (`app/core/mcp_oauth/provider.py` · `app/core/workers/chat_worker.py` · `app/utils/http_client.py`): `PluginMcpTokenStore` 改为延迟导入，避免无谓加载 MCP SDK；token store 获取收进辅助函数；内存诊断改用 `DRIFOX_MEM_DIAG`/`DRIFOX_MEM_TRACE` 环境变量，并同步基准脚本与审计文档；删除废弃的 OpenAI 资源异步预加载。
- **终端外观跟随主题** (`plugins/terminal/ui/document.py` · `plugins/terminal/web/terminal.html`): 终端文档生成接收背景色参数，HTML/JS 动态应用主题色。
### 🎨 样式改进 (Style) · 重新发布 #5 追加
- **Web 设置页组件与样式** (`app/widgets/cards/settings/web_settings_page.py`): 新增紧凑列表、分段控件、带预览的主题色板与范围滑杆，body 加 max-height 与滚动，补可访问性与交互反馈。
### 📚 文档 (Documentation) · 重新发布 #5 追加
- **MCP 配置格式** (`plugins/system-skills/skills/plugin-creator/references/components/mcp.md` · `plugins/system-skills/skills/plugin-creator/references/troubleshooting.md`): 按新的 MCP server 配置结构更新示例与排障说明。
- **性能台账** (`docs/perf/perf-ledger.md`): 补插件组高度提交与工作台全屏切换两条记录。
### 🔧 其他 (Chores & Build) · 重新发布 #5 追加
- **Servo host 预编译二进制** (`build.py` · `.github/workflows/release.yml` · `native/servo-host/VERSION`): 构建支持拉取预编译二进制，发布工作流同步调整。
### ✨ 新功能 (New Features) · 重新发布 #6 追加
- **OneDrive 云同步替换 Gitee** (`app/core/sync/onedrive.py` · `app/core/sync/config_sync.py` · `app/widgets/cards/settings/personal_info_page.py` · `app/widgets/cards/settings/personal_account_row.py`): 下线 Gitee 账号与上传体系（删除 `app/core/auth/gitee.py`、`app/core/net/gitee_uploader.py`、`gitee_card.py`），改用 OneDrive 同步；新增个人信息页与账号行，展示最后同步时间，支持连接/断开与 API Key 加密选项。
- **工具插件会话生命周期扩展** (`app/plugins/session_events.py` · `app/main_widget.py` · `app/core/workers/chat_worker.py`): 插件在工具 metadata 声明 `session_event` 回调即可订阅会话 start/emit 事件，声明 `session.read` 才被派发，`session.interrupt` 能力可返回 stop 中断；窗口、线程与派发权保留在宿主。
- **能力管理器页** (`plugins/capability-manager/`): 新增能力管理页，按 tabs 分组、支持搜索、token 估算、详情视图可调宽度与关闭。
- **独立 worktree 模式** (`plugins/worktree-manager/hooks/independent_worktree.py` · `plugins/worktree-manager/ui/independent_worktree_chip.py`): 会话级隔离，hook 在每条用户消息前按会话标记注入「先建树」/「完成后合并并切回」提示，阶段状态自愈推进；switch 请求带 window_id。
- **标题栏会话下拉菜单** (`app/widgets/modules/title_bar_module.py` · `app/widgets/ui_helpers.py`): 会话标题改下拉菜单，项目标识改文件夹图标 + 项目名；项目 chip 复用 composer tray 句柄渲染，双击标题最大化修复。
- **静默更新下载** (`app/update_checker.py` · `app/widgets/tab_panel.py`): 自动检查发现新版本后后台静默下载，不弹提示；完成后侧栏底部出现「可更新」胶囊（icon + 版本号），点击即安装。手动更新与静默链互不干扰。
- **IME 事件追踪** (`app/widgets/bottom_input_area.py`): 新增输入法事件追踪，用于排查输入中断。
- **滚动条动态属性防护** (`app/utils/scrollbar_guard.py` · `main.py`): 处理动态属性变化事件，避免崩溃。
- **流式期间 iframe 保护** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py` · `app/widgets/render/group_dom.py`): 实时更新期间不再销毁 iframe，补探针测试。
- **聊天占位符与高度估算** (`app/main_widget.py`): 流式回复期间保留用户问题占位符；批量消息高度估算改进并补边界用例。
### 🐛 问题修复 (Bug Fixes) · 重新发布 #6 追加
- **撑满切页签与退出后的对话区宽度** (`app/widgets/tab_manager_window.py`): 退出撑满前先抑制卡片 resize 预览，`_restore_splitter_after_fullscreen` 重建三窗格后由 `_finish_wb_fullscreen_restore` 收尾恢复，避免正文被换成占位框；补 `test_workbench_fullscreen` 断言。
- **插件市场精选分组整页空白** (`plugins/plugin-marketplace/ui/cards.py`): 精选分组同步建首帧。
- **subagent 会话卡左侧导览点击不跳转** (`plugins/system-subagent/ui/session_card.py`): 修正导览点击命中。
- **标题胶囊 hover 背景** (`app/widgets/ui_helpers.py`): 补 hover 背景绘制与测试采样。
- **主容器 padding 适配自定义滚动条** (`plugins/capability-manager/ui/view.css`)。
### ♻️ 代码重构 (Refactoring) · 重新发布 #6 追加
- **移除 upload_file 工具** (`plugins/system-interact/tools/interaction_tools.py`): 删除 AI 工具 upload_file。
- **侧栏集成** (`app/widgets/` · `plugins/agent_trace/` · `plugins/assistant_hub/`): SessionBar 与侧栏布局调整，插件 metadata 更新。
- **插件工具 schema** (`app/plugins/loaders/plugin_tool_loader.py` · `app/core/lsp/lsp_client.py` · `plugins/*/tools/*.py`): 工具 schema 与测试重构。
- **实时文本渲染** (`app/widgets/card_render_core.py` · `app/widgets/card_viewers.py` · `app/widgets/render/group_dom.py`): live text 渲染路径重构与性能优化。
### ⚡ 性能优化 (Performance) · 重新发布 #6 追加
- **插件市场打开** (`plugins/plugin-marketplace/`): 预热离屏渲染、递归 polish、分组标题、来源 chip 与覆盖行高亮分支，超大图标后台渲染；打开市场首帧阻塞 150ms→42ms，打开阻塞 279ms→41ms。
- **Qt 渲染通道** (`app/widgets/` · `benchmarks/bench_scene_fluency.py`): 活动文本块拆段渲染去 O(n²)；超长单卡首帧建块分片，历史加载阻塞 1350ms→79ms；正文标签高度按宽度缓存；分片改时间预算。
- **基准设施** (`benchmarks/bench_scene_fluency.py`): 块控件与函数级插桩、布局链插桩、重排间隔分布与会话体量开关。
### 📚 文档 (Documentation) · 重新发布 #6 追加
- **性能台账** (`docs/perf/perf-ledger.md`): 插件市场卡顿台账（279ms→60.8ms）、Qt 通道流畅性优化报告、Qt 重排归因、布局链分解数据与四条否证实验。
- **对话页插件化评估** (`docs/plugins/`): 前提核实 + 四阶段路径 + 缺口清单。
- **可视化技能** (`plugins/system-skills/skills/visualization/`): SVG 渲染指南与动画约束更新。
### 🔧 其他 (Chores & Build) · 重新发布 #6 追加
- **插件市场自动重生成** (`marketplace.json`): 从 plugin.json 自动重生成 [skip ci]。
## [v0.7.11] - 2026-12-08 (重新发布 #4)
自 v0.7.10 以来的变更 | 提交数：13 · 文件变更：59 · +3946/-657 | 贡献者：dingma, martin98-afk
### ✨ 新功能 (New Features)
- **侧栏与页签徽标** (`app/plugins/contracts/ui_slots.py` · `app/widgets/tab_panel.py` · `app/widgets/custom_title_bar.py` · `app/utils/design_tokens.py`): 插件可在注册 metadata 写 `sidebar_badge` 在侧栏行与标题栏页签行尾显示胶囊，取值支持纯数字/文本，或 `{text, tooltip, tone, dot, color, bg}` 对象；`tone` 五档预设色、`dot=True` 只画圆点、`color`/`bg` 逐条覆盖。宿主按纯文本状态刷新，不重建控件。插件市场待更新计数由标题拼 `(N)` 改为胶囊，标题固定。
- **页签悬停信息卡** (`app/widgets/tab_hover_card.py`): 侧栏页签悬停弹出专用卡片，展示会话标题、项目、运行状态、Git 分支与工作树；顶层 owned 窗口，不占客户区、不抢焦点、可压住对话区 WebEngine。
### 🐛 问题修复 (Bug Fixes)
- **插件 deps 自带同名核心包导致进程内双份模块** (`app/plugins/deps_loader.py` · `plugins/plugin-marketplace/ui/deps_installer.py` · `app/utils/http_client.py`): 插件声明无上限依赖时装出第二份 httpx/httpcore，一侧对象交给另一侧 `isinstance` 失配，被当数值传给 `socket.settimeout` 抛 `TypeError`，再被 openai 包成 `APIConnectionError("Connection error.")`，表现为所有模型对话报连接错误且只能重启恢复。修复三层：安装器用 `--constraint` 把宿主核心包钉到宿主版本；deps 注入前占位宿主包并把含副本目录降级到 `sys.path` 末尾；建 client 时比对安装目录，跨副本告警一次。
- **流式响应静默卡死到 600s 读超时** (`app/core/workers/chat_worker.py`): 新增流式空闲看门狗，首字前 180s、已出字后 90s 无任何事件即判连接失效，异常复用 `httpx.ReadTimeout` 走既有重试；socket 挖掘属性表补齐 `_httpcore_stream`/`_network_stream`/`_response` 并改为显式栈 + visited（实测链路需 8 层），停止按钮对阻塞读恢复生效；重试前按「是否已收到内容」清理半截回复，避免重复段落。
- **uv.lock 被改写成阿里云 http 镜像** (`uv.lock`): 上一提交把全部源改成 `http://mirrors.aliyun.com` 并丢失 `size`/`upload-time` 字段，海外 CI 拉包会失败；按 v0.7.10 锁文件还原官方 PyPI 源，包版本清单逐项一致。
### 📚 文档 (Documentation)
- **工作台页贴边吃掉外框描边** (`plugins/system-skills/skills/ui-plugin-creator/`): 新增 §40 坑位（症状/原因/修法/验证），`checklist.md` 与 `templates-workbench.md` 同步要求页面根布局 `setContentsMargins(1, 0, 1, 1)`。
- **插件元数据与 UI 扩展点文档** (`plugins/system-skills/skills/plugin-creator/references/`): `metadata-keys.md`、`ui.md` 补充 `sidebar_badge` 键与用法。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 追加
- **排队消息卡二次编辑回填旧文本** (`app/widgets/cards/floating/queue_message_card.py`): 编辑按钮在构建时把当时文本闭包进 lambda，行控件按 `msg_id` 复用后再次编辑会回填首次入队内容；改为点击时从行属性取 `msg_id`、从标签 `tooltip`/`text` 取当前文本，`_begin_edit` 签名收敛为 `(row)`，附 `test_queue_message_card_incremental.py` 回归。
- **页签悬停卡过早弹出干扰切页** (`app/widgets/tab_panel.py`): 悬停延迟 400ms → 800ms，鼠标划过侧栏不再误弹；与标题栏 hover 滚动（250ms 起滚）错开，滚动先撤、卡片后到。
- **悬停卡字号被 pt 解释放大 40%** (`app/widgets/tab_hover_card.py`): `get_unified_font(size)` 内部按 pt 解释，本卡为纯 `QPainter` 自绘无 QSS 覆盖，14pt 行高 29px 远超侧栏行标题 19px；新增 `_card_font` 走 `setPixelSize(scale_font_size(size))`，与 `square_avatar`/`tab_panel` 头像同一写法。

### 📚 文档 (Documentation) · 重新发布 #2 追加
- **混合 Web UI 开发参考** (`plugins/system-skills/skills/plugin-creator/references/hybrid-web-ui.md`): 新增 513 行参考，覆盖 QWebEngine 承载的插件界面开发路径；`plugin-creator` 与 `ui-plugin-creator` 的 `SKILL.md` 同步挂载入口，`evals/trigger-eval.json` 补触发样例。

### ✨ 新功能 (New Features) · 重新发布 #3 追加
- **会话停止与预处理健壮性** (`app/core/conversation/executor.py` · `app/core/engines/ui/engine.py`): 停止线程通过 `_executor_finalizing` 标记独占 worker，取消操作在调用线程领取待收尾 worker，避免后台任务误取下一轮 worker 清空消息；worker 收尾加 `_executor_cleaned` 幂等守卫防重复清理。UIEngine 新增 30s 预处理看门狗与请求失效令牌，忙态发送、延迟发送、停止后消息归属与新会话保存均有回归覆盖。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #3 追加
- **内存治理与批量卸载保护** (`app/core/infra/memory_governor.py` · `app/main_widget.py` · `app/widgets/message_card.py`): 软卸载统一走 `_batch_must_stay_loaded` 判据，把正在接收回调的卡片、欢迎卡与缺少重建数据的临时槽位整批保留，卸完以实际 `_batch_cards` 为空计数，避免计数不回落；卸载距离改用视口区间预算。消息卡异常塌缩判定改用钉住高度作参照，布局高度钉住期间禁用结束态高度动画，防重建 40px 起步高被误判塌缩或滚动区瞬移。

### ✨ 新功能 (New Features) · 重新发布 #4 追加
- **上下文溢出自动裁剪重试** (`app/core/workers/chat_worker.py`): 新增 provider 上下文超限错误识别（覆盖 `prompt is too long` / `context length` / token 数超限等标记及数字比较模式），命中后保留系统提示与最新消息裁剪消息列表重试一次，避免整段对话直接失败；错误独立归类为「[上下文超限]」，不再与「工具参数」过长混淆。附 `test_prompt_token_overflow_reports_context_limit` 回归。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4 追加
- **图片附件缩略图丢失与序号错位** (`app/widgets/card_viewers.py` · `app/widgets/message_card.py` · `app/main_widget.py` · `app/core/workers/chat_worker.py`): 插话绕过 PreSendWorker 时在注入前补回 `_image_attachments` 持久化字段，否则历史/动态重建不建缩略图条、图片直接消失；兜底来源把内联 data URI 与 `image_ref` 落盘副本合成单序列，消除两套序列各自计数造成的错位；修复前落库但无标记的历史消息按 content 图片块顺序出图，并对 `image_ref` 路径做转义防护；缩略图来源不可用时正文保留图片占位符，避免附件静默消失。路径失效仍按序取兜底，注入块天然不进预览。附 `test_plan_skips_empty_path_without_shifting_fallback`、`test_plan_without_attachment_paths_uses_persisted_image_ref`、`test_plan_rejects_persisted_image_ref_path_escape` 回归。

## [v0.7.10] - 2026-12-06 (重新发布 #2)

自 v0.7.9 以来的变更 | 提交数：21 · 文件变更：116 · +5057/-1138 | 贡献者：dingma, drifox-bot

### ✨ 新功能 (New Features)

- **配置同步连接复用与视觉缓存** (`app/core/sync/config_sync.py` · `app/core/store/session_repository.py`): `ConfigSyncService` 改用共享 HTTP 客户端复用连接；视觉图片 revive 增加缓存，避免重复磁盘读取。
- **后台审查任务计算** (`app/core/workers/chat_worker.py` · `app/main_widget.py` · `app/widgets/bottom_input_area.py`): 新增 `_compute_review_task` 在后台汇总文件操作生成审查任务描述，不阻塞 UI；审查结果信号接入工具窗口，装饰层图片渲染改用 opacity 预乘，输入区 detail 同步的 debounce 时机调整，补充会话切换与错误路径测试。
- **错误分类读取异常根因** (`app/core/workers/error_handler/error_classifier.py`): 分类逻辑纳入 `__cause__`，SDK 包装后的连接类错误可定位真实原因，附回归测试。
- **聊天客户端凭证隔离** (`app/core/workers/chat_worker.py`): `OpenAIChatWorker` 客户端管理保证凭证正确处理与测试间隔离，补充生命周期测试。

### 🐛 问题修复 (Bug Fixes)

- **内容适配视口时的消息对齐** (`app/main_widget.py`): 内容不超视口时释放视口保持并正确对齐消息，新增 `test_scroll_shrink_hold.py` 回归。
- **上下文用量浮层字体缓存命名** (`app/widgets/context_usage_tooltip.py`): 修正百分比文字渲染中字体缓存变量命名。
- **文档术语统一** (`plugins/system-commands/` · `plugins/system-skills/`): 文档中「服务商」统一为「供应商」。

### ♻️ 代码重构 (Refactoring)

- **「服务商」术语改为「供应商」** (`app/cli.py` · `app/core/` · `app/widgets/cards/settings/`): 命令、模型声明、配置同步、聊天 worker、插件能力与设置卡片全面统一用词。

### 🔧 其他 (Chores & Build)

- **插件市场索引重生成** (`marketplace.json`): 从 plugin.json 自动重建。

### ✨ 新功能 (New Features) · 重新发布 #2 追加
- **插件前置依赖与加载门** (`app/plugins/plugin_deps.py` · `app/plugins/loaders/` · `app/plugins/managers/plugin_manager.py`): `dependencies.plugins` 声明前置插件与版本约束，缺前置、被禁用、被拦截或版本不符的插件不加载，并按拓扑序注册保证前置先就位；启用与禁用后立即重算门禁，安全模式同样过门。
- **市场递归安装前置插件** (`plugins/plugin-marketplace/ui/installer.py` · `plugins/plugin-marketplace/tools/marketplace_tools.py`): 安装前按拓扑序递归安装前置，已装但版本不满足约束的自动升级；市场源里找不到前置或前置被禁用时中止并说明原因。
- **子代理模型档案** (`app/plugins/contracts/subagent.py` · `plugins/system-subagent/` · `app/core/team/team_manager.py`): 新增档案管理设置卡，可增删档案并为每档指定模型，内置 `top`/`high`/`medium`/`basic` 兼容旧版档位；`subagent` 与 `team_manage` 支持 `model_profile`，团队成员窗口按档案应用模型，`subagent_list` 返回可用档案清单。
- **服务商与模型两级下拉** (`app/widgets/cards/settings/model_picker.py`): 单行「服务商:模型」合并下拉改为两级选择，选项统一走能力层 `provider.list` × `model.enumerate`，主程序与插件设置卡看到同一份清单；存储值仍是合并字符串，换服务商时按该服务商清单重填。
- **MCP 非内置来源启动确认** (`app/tools/mcp_tools.py` · `app/widgets/mcp_confirm_bar.py` · `app/core/tools/mcp_lsp_safety.py`): 非内置来源的 MCP 服务在执行启动命令前必须经用户确认，确认条与请求一一对应，连接超时或取消会一并撤销；拒绝只作用于本次请求，重试可再次确认。
- **插件设置页「涉及模型」筛选** (`app/widgets/cards/settings/plugin_settings_page.py`): 按 manifest 能力（含 `model.*` 通配展开）推断插件运行期是否取用大模型，新增对应状态筛选与计数。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 追加
- **用户插件热重载静默失效** (`app/core/services/plugin_host_service.py`): 开发环境插件路径为相对路径、watcher 侧为绝对路径，前缀永不相等导致变更被判为「不属于任何插件」而丢弃；归一化时先绝对化，空路径输入返回空串。
- **已关闭模型被「当前模型豁免」复活** (`app/core/modelmeta/provider_save_plan.py` · `app/core/modelmeta/selector_data.py` · `app/main_widget.py`): 新增 `is_model_disabled`，豁免只补「列表里漏写」，不把用户显式关闭的模型塞回选择器与工具下拉。
- **插件依赖门边界** (`app/plugins/plugin_deps.py` · `app/plugins/managers/plugin_manager.py`): 任意版本约束不再拒绝不可解析的目标版本；环检测区分真正的环成员与下游依赖方；恰好等于上限的声明不再误报截断；禁用或卸载被启用插件依赖时默认拒绝，需 `force` 放行。
- **输入框与卡片内滚步长偏慢** (`app/widgets/bottom_input_area.py` · `app/widgets/card_viewers.py`): `step_ratio` 由 0.4 提到 1.0，恢复 Qt 原生每格 60px，翻一屏从 12 格降到约 5 格。
- **普通输入框提示落回原生 QToolTip** (`app/widgets/simple_hover_tooltip.py`): 跳过类型只保留滚动区，输入框改走自绘提示，与按钮、标签样式一致。
- **长模型名撑宽下拉挤掉字段名列** (`app/widgets/cards/settings/model_picker.py`): 自绘省略 ComboBox，宽度交回布局并按可用宽度截断，完整值放 tooltip；已存但不在可用列表的模型标注「（不在可用列表）」。

### ♻️ 代码重构 (Refactoring) · 重新发布 #2 追加
- **MCP 确认条改为主线程信号桥** (`app/widgets/mcp_confirm_bar.py`): 任意线程的确认请求经 Qt 队列投递到主线程，每张确认条只回答创建它的请求，不再依赖 MCP 设置卡接线。

### 🎨 样式改进 (Style) · 重新发布 #2 追加
- **工作台 hover 预览高度** (`app/widgets/sidebar_hover_preview.py`): 预览浮层上限由 520px 提到 720px，常见窗口高度下基本铺满可用区；实际高度仍按窗口可用高度钳制。

## [v0.7.9] - 2026-12-05 (重新发布 #4)

自 v0.7.8 以来的变更 | 提交数：88 · 文件变更：972 · +80911/-58199 | 贡献者：dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)

- **子代理实体化与外部执行器** (`app/core/workers/subagent_worker.py` · `app/plugins/contracts/subagent.py` · `plugins/system-subagent/` · `plugins/assistant_hub/`): 子代理支持外部执行器声明与按任务难度分级派发；新增 `AgentThreadStore`（`plugins/system-subagent/ui/thread_store.py`，SQLite）持久化线程与消息，历史加载、会话卡与运行面板按线程恢复；`subagent` 工具与 `/subagents` 命令同步支持，补充失败路径、任务同步与沙箱测试。
- **全局确认条** (`app/widgets/mcp_confirm_bar.py`): 非内置来源的 MCP 启动改走窗口级确认条，不再依赖可能被弹窗遮挡的对话框。
- **工作台终端增强** (`plugins/terminal/`): 新增进程策略与窗口管理，后台命令跨页签存活；修正滚动条与拖动分隔条缩放行为；终端图标随明暗主题切换。
- **macOS 统一标题栏与宽侧栏** (`app/widgets/custom_title_bar.py` · `app/widgets/modules/title_bar_module.py`): 主窗口改用统一标题栏，会话菜单与工作台开关各自固定，正文从标题栏下方滚动；宽侧栏配紧凑图标栏，交通灯右侧分栏按钮始终可用，折叠时品牌行随宽度收起，动画中再次点击从当前位置反向。
- **侧栏折叠按钮并入页签栏** (`app/widgets/custom_title_bar.py`): Windows/Linux 的折叠按钮与页签同排对齐，取代原先的独立入口。
- **文件树差异视图** (`plugins/file-tree/ui/diffview.py`): 文件树插件新增 diff 查看，可直接对照改动。
- **输入区引用与页面自愈** (`app/widgets/bottom_input_area.py` · `app/widgets/tab_manager_window.py`): 输入区支持引用选中内容；页面渲染损坏时自动重载恢复。
- **分享历史导入导出** (`app/widgets/cards/floating/share_card.py` · `app/plugins/registries/ui_plugin_registry.py`): 历史记录支持导入，会话与项目导出事件携带明细数据；`UIPluginRegistry` 支持重置。
- **工件面板排序** (`plugins/artifacts-manager/ui/artifact_panel.py`): 面板新增选项按钮切换排序，可见性随控件状态同步。
- **消息卡搜索与可见性发布** (`app/widgets/card_render_core.py` · `app/widgets/card_viewers.py`): 消息卡支持站内搜索，卡片可见性统一发布；会话卡补充无障碍信息与消息数显示。
- **欢迎页交互** (`plugins/assistant_hub/ui/welcome_panel.py` · `app/widgets/render/web_skeleton.py`): hero 增加上下文标签，会话标题行为与按钮交互调整，空态视图布局在切页后正确恢复。
- **技能工具读取任意文件** (`plugins/system-interact/tools/interaction_tools.py`): 技能工具可读取技能目录内任意文件，错误提示更明确。
- **默认项目目录与失效工作区恢复** (`app/utils/config.py` · `app/utils/app_paths.py`): 新增默认项目目录设置，工作区失效时自动恢复。

### 🐛 问题修复 (Bug Fixes)

- **消息列表滚动回跳**: 从底部稍微上滚后，历史回复加载时又跳回最后一条；同一回复中的工具结果共用一张卡片的估算高度，滚动范围大幅收缩时保留阅读位置。
- **消息卡片高度塌缩与滚动占位** (`app/widgets/message_card.py` · `app/widgets/deferred_paint_stack.py`): 新增异常塌缩两阶段复核，避免 DOM 中间态写入高度或污染缓存；未落定批次使用估算占位，贴底收缩时释放视口垫高。
- **InfoBar 导致卡片层级永久丢失** (`app/widgets/message_card.py`): 从弹窗关键词中移除 InfoBar，轻量通知不再触发卡片降层；新增回归测试区分 InfoBar 与真实遮罩 Dialog。
- **主题刷新后标题栏 tab 文字不立即变色** (`app/widgets/custom_title_bar.py`): 文字色与字体同写 QSS，命中缓存键。
- **主题刷新后系统清理卡按钮样式被打回** (`plugins/system-cleaner/ui/cards.py`): 自管 QSS 的 qfw 控件从 styleSheetManager 注销，避免 lazy setTheme 的 dirty-qss 覆盖。
- **标题栏「更多」按钮 hover 不灵敏** (`app/widgets/custom_title_bar.py`): 扩大命中区域并修正 hover 判定。
- **欢迎卡片 resize 期间 WebEngine 未隐藏** (`app/widgets/message_card.py`): 缩放过程中先隐藏 web 视图，消除白闪。
- **切换回主仓库被幽灵 worktree 拦截** (`plugins/worktree-manager/`): 过滤失效工作树记录，恢复切换。
- **macOS 拖动窗口时刻度浮层滞后** (`app/widgets/edge_navigator.py`): 刻度与提问预览挂为 AppKit 子窗口，随窗口同步移动。
- **macOS 历史刻度外误弹提问预览**: 切换会话标签页后鼠标停在刻度外不再弹出预览。
- **macOS 工作台展开右上开关随聊天区左移**: 收窄折叠侧栏并为交通灯旁展开按钮保留空间，压缩侧栏顶部空白。
- **工作台展开时右边距与插件卡标题栏遮挡**: 会话菜单去除多余右边距，左侧插件卡片标题栏按钮不再被主标题栏遮住，压缩左上控制区下方留白。
- **MaskDialog 淡出动画期间模态锁死** (`app/utils/mask_dialog_guard.py` · `app/main_widget.py`): 新增关闭守卫，动画未结束时不再重复走模态流程。
- **图片附件与 tooltip**: 修正附件处理与提示更新。
- **标题兜底截断** (`plugins/system-title-generator/ui/generator.py`): 截断长度由 15 字提升至 30 字，统一由 `_TITLE_FALLBACK_MAX_CHARS` 控制。

### ♻️ 代码重构 (Refactoring)

- **会话标题条实心化** (`app/widgets/custom_title_bar.py`): 由悬浮层改为布局内实心控件，删除浮层、遮罩与 web hold，聊天区顶边靠 marker 收紧。
- **插件架构重构** (`app/plugins/registries/ui_plugin_registry.py` · `app/plugins/capabilities/`): 统一 UI 能力注册与页面构建流程。
- **子代理线程调度** (`app/core/conversation/agent.py` · `plugins/system-subagent/ui/`): 拆分运行桥、历史加载与消息派发。
- **同步服务记录结构** (`app/core/sync/config_sync.py`): 由固定 records 改为可扩展结构。
- **测试平台统一**: UI 测试改用 offscreen 平台构建 QApplication，提升稳定性。

### ⚡ 性能优化 (Performance)

- **侧栏折叠展开动画**: 聊天区每次调整宽度时，悬浮会话标题只按当帧最终布局定位一次，开合过程不再重复刷新浮层。
- **单工具调用路径** (`app/core/workers/chat_worker.py`): 简化工具执行链路，减少单工具回合的中间开销。
- **冻结标题/页签样式刷新**: hover 与选中态改由 QSS 统一驱动，避免逐个控件 repolish。

### 🎨 样式改进 (Style)

- **侧栏两处「⋯」弹窗统一**: 标题栏页面菜单选中行恢复铺满内容宽（自绘行与 QMenu 窗口宽脱钩）；新建对话菜单在 macOS 改走 Qt 自绘，圆角/字号/行高与页面菜单一致，右对齐锚点。
- **macOS 侧栏折叠细节**: 收紧交通灯与折叠按钮间距，折叠导航统一显示前三项和「更多」，为项目头像避让折叠按钮。
- **macOS 菜单统一** (`app/widgets/rounded_menu.py`): 新增 RoundedMenu，菜单圆角、字号与行高跨组件一致。
- **侧栏与标题栏 hover 统一** (`app/widgets/custom_title_bar.py`): 品牌行 logo 按栏高缩放，页签与图标按钮 hover 视觉统一。
- **标题栏留白与 scrim**: 标题行增加底部留白，按平台与状态条件显示 scrim 层。
- **CodeWebViewer 字号与布局**: 统一代码查看器字号与行距，页面更紧凑。
- **插件网格菜单**: 补充右键菜单与选中态样式。

### 🔧 其他 (Chores & Build)

- 插件市场清单随 `plugin.json` 自动重生成（4 次）。
- 图标资源更新（插件扩展图标、主题图标）。
- 补充标题栏命中区域、欢迎页、性能基准测试。

### ✨ 新功能 (New Features)
- **子代理工具精简** (`app/tools/registry.py` · `plugins/system-subagent/tools/subagent_tools.py`): 移除废弃的 subagent 工具与相关配置，同步更新工具注册、管理器与文档。
- **UIPluginRow tooltip 与搜索焦点** (`app/widgets/card_viewers.py` · `app/widgets/tab_panel.py`): 更新 UIPluginRow 的 tooltip 处理，增强搜索焦点行为。
### 🐛 问题修复 (Bug Fixes)
- **系统卡交互期间项目托盘可见性** (`app/main_widget.py` · `app/widgets/cards/settings/model_selector_card.py`): OpenAIChatToolWindow 在系统卡交互时管理 project tray 的隐藏与恢复，避免残留。
### ⚡ 性能优化 (Performance)
- **模型选择卡名称宽度测量** (`app/widgets/cards/settings/model_selector_card.py`): 改用探针复用字体度量并缓存宽度，消除缺失字族导致的重复字体解析开销，重复打开明显加速。
### 🔧 其他 (Chores & Build)
- 补充 Windows resize 事件按钮定位测试、模型选择卡性能回归测试、项目托盘行为回归测试，以及子代理线程与插件组件开关测试。
### ✨ 新功能 (New Features)
- **消息渲染流式支持与自定义视图工厂** (`app/plugins/contracts/message_layout.py` · `app/widgets/plugin_message_view.py` · `app/widgets/render/group_dom.py`): 消息渲染支持流式输出与自定义视图工厂集成，扩展插件消息视图契约与 DOM 分组。
- **聚焦摘要输出模式** (`app/core/conversation/executor.py` · `app/core/conversation/message_content.py` · `plugins/system-message-output/ui/focus.py`): 新增 focus-summary 输出模式，折叠执行过程只保留最终回复与续写文本；引入 `_output_phase` 元数据跟踪消息处理状态。
- **标题栏持久列表与上下文处理** (`app/widgets/tab_manager_window.py` · `app/widgets/tab_panel.py` · `app/plugins/registries/ui_plugin_registry.py`): 新增 `TitlebarListInfo` 管理页签关联列表，插件可注册/注销标题栏列表，增强上下文处理与错误管理，附会议记录示例插件。
### 🔧 其他 (Chores & Build)
- 插件市场清单随 `plugin.json` 自动重生成（1 次）；补充消息布局、标题栏替换卡与流式刷新的回归测试。

### ✨ 新功能 (New Features) · 重新发布 #4 追加

- **插件开发工具链** (`plugins/system-skills/skills/plugin-creator/assets/devtools/` · `assets/dev_plugin.py` · `references/ui-testing.md`): 新增 devtools 开发插件（`act` 交互工具 + `probe` UI 探针），配 480 行 UI 验证指南，插件界面改动可脚本化点按并回读状态。
- **工具调用插话处理** (`app/core/services/plugin_host_service.py` · `app/core/workers/chat_worker.py` · `app/main_widget.py`): 工具执行期间可插入用户消息并中止当前工具循环，消息卡按插话轮次对账，消除残留的「幽灵卡」。
- **插件热重载精确化** (`app/core/services/plugin_host_service.py`): watcher 按插件与组件派发变更，同批跨插件改动不再折叠成空插件名；安装同批抑制期保留原始路径，释放后按相同路径精准消费。`tools/*.py` 需有模块级 `register(registry)` 才触发工具组件重载，仅有辅助脚本或嵌套同名函数不再误判。
- **主线程工具执行告警** (`app/core/tools/tool_executor.py`): 工具实现落在主线程且超过 50ms 时输出 `[ToolOnMainThread]` 警告，暴露 UI 冻结来源。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4 追加

- **子代理在多实例下被误判为崩溃遗留** (`app/core/workers/subagent_worker.py` · `plugins/system-subagent/ui/thread_store.py`): `SubAgentExecutor.process_id` 从随机串改为 `<pid>@<进程启动时刻>`，线程库恢复时先校验该进程是否仍在运行，只对确认已退出的进程留下的活动轮次收尾。此前多实例共用同一个会话库时，后启动的实例把另一实例正在执行的轮次判成崩溃遗留：父会话收到「进程退出，轮次已中断」，而 execution 线程照跑且因收件箱封口失去全部交付通道（`send_parent` 报「该轮次已关闭」），子代理只能空转到窗口关闭。补充存活校验与多实例隔离回归测试（`tests/plugins/test_subagent_threads.py`）。
- **欢迎页引用按钮 hover 永不显示** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py`): 引用按钮改为仅用 `opacity` 控制显隐并保留占位，避免 `pointer-events:none`/`visibility:hidden` 在 Qt 5.15 WebEngine 下不参与 hover 命中链导致祖先 `:hover` 不触发；骨架缓存版本升至 123 强制旧缓存失效。
- **虚拟滚动回收重建循环** (`app/main_widget.py`): 补充消息批次恢复与布局索引计算，修复滚动中反复回收重建。
- **待办读取绕过工具链** (`app/main_widget.py`): 待办改直读 `ToolExecutor.window_state["todo"]`，不再经由 `_tool_executor.execute("todoread")` 连带触发 Pre/PostToolUse hook 与能力池重建。

### ♻️ 代码重构 (Refactoring) · 重新发布 #4 追加

- **core agent/config/provider 与 MCP gateway** (`app/core/` · `app/plugins/sdk.py` · `app/utils/design_tokens.py`): 重整上下文配置、消息内容与 provider 档案结构，扩展插件 SDK 与设计令牌；新增 `tools/gen_sdk_api_doc.py` 生成 SDK API 文档。
- **插件技能文档重建** (`plugins/system-skills/skills/`): `plugin-creator` 补齐 metadata-keys、protocol-layer、runtime-registries、ui-modules、sdk-api、plugin-surface 等参考，新增 no-source-dev 与 vibecoding 指南；`drifox-help` 增加架构与系统目录参考及触发评测集。

### ⚡ 性能优化 (Performance) · 重新发布 #4 追加

- **状态环 pen 创建缓存** (`app/widgets/tab_panel.py`): 复用 QPen 对象，减少每帧绘制开销，补几何回归测试。
- **插件市场工具** (`plugins/plugin-marketplace/tools/marketplace_tools.py`): 安装与状态查询路径减少主线程阻塞。

### 🔧 其他 (Chores & Build) · 重新发布 #4 追加

- 刷新 `uv.lock` 依赖版本。
- 补充热重载抑制、子代理线程、插件运行时组件、状态环几何与消息历史加载速度的回归测试。
- 插件架构文档补充热重载现状复核（2026-12）与生命周期边界说明。

## [v0.7.8] - 2026-11-30 (重新发布 #11)

自 v0.7.7 以来的变更 | 提交数：88 · 文件变更：475 · +29114/-10887 | 贡献者：dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)

- **工作台终端插件** (`plugins/terminal/`): 内置终端，工作台「终端」页签或 `/terminal` 打开，首个终端从项目工作目录启动（Windows 优先 PowerShell 7，其次 Windows PowerShell / cmd；macOS/Linux 用 `$SHELL`）。多终端并存，各自保留当前目录、环境变量与滚动记录；右键复制粘贴、点右侧轨道跳转历史、切页签或收起工作台不中断命令；shell 名称可展开会话菜单；页面与 xterm.js 5.3.0 / fit 0.8.0 离线随包（MIT 许可附于 `web/vendor/`）。
- **回合快照与回合变更** (`app/core/tools/turn_snapshot.py` · `plugins/worktree-manager/ui/turn_changes.py`): 用独立 git index 记录每个回合的工作树改动，工作目录卡新增「回合变更」入口，可预览并恢复选中文件。
- **差异审阅页** (`app/widgets/diff_review_tab.py` · `app/utils/diff_review_html.py`): 聊天会话内的临时差异审阅页，草稿与会话切换时正确回收。
- **Agent Trace 输入检查器** (`plugins/agent_trace/ui/request_inspector.py` · `field_inspector.py` · `inspector_tabs.py`): 发送前查看模型输入的目录与字段正文；三套 transport 增加 `supports_input_capture`，经 `request_observer` 上报请求数据。
- **单轮 CLI** (`app/cli_oneshot.py` · `app/cli.py`): 复用桌面聊天引擎的工具与会话格式，支持 `--output-schema` 做 JSON Schema 校验。
- **项目托盘** (`app/widgets/project_tray.py` · `app/widgets/render/web_skeleton.py`): 空会话输入框上沿的项目/分支栏，支持过滤与面板展开；标题栏、输入卡与托盘改由同一套布局管理。
- **点击焦点守卫** (`app/utils/click_focus_guard.py`): 统一接管按钮的鼠标焦点（FocusIn 释放鼠标焦点、保留 Tab 焦点），不再逐控件打补丁。
- **Windows 文件访问权限** (`app/widgets/cards/settings/security_center_card.py` · `app/tools/sandbox.py`): 安全中心新增内置文件工具写入权限（只读 / 仅工作区可写 / 当前用户权限）；沙箱在注册表读取失败时改为拒绝操作。
- **团队任务板** (`plugins/team-board/ui/board.py`): 表格与详情合并为一张圆角卡片，详情默认折叠、双击行展开、可关闭；视口透明让半透明底板透出；细滚动条悬停加粗，Shift+滚轮 / 横向滚轮平移泳道；泳道配色统一、隐藏窗口 id、邮件历史自动加载、刷新后保留横向滚动；任务状态筛选右对齐。

### 🐛 问题修复 (Bug Fixes)

- **切换会话标签闪白** (`app/main_widget.py` · `app/widgets/anim_background.py`): 淡出过程保留页面透明区域，主题背景图持续可见。
- **安全中心标签配色** (`app/widgets/cards/settings/security_center_card.py`): `sciTitle` / `sciEntry` / `sciHint` 配色提到卡级 QSS，进程限额三行与审批四行不再依赖行容器逐个套 `_row_qss`；此前深色主题下这些标签是黑字，几乎不可读。
- **附件与正文之间多一截空白** (`app/widgets/flow_layout.py`): `sizeHint` 宽度改为上次布局宽度，与按该宽度算出的高度自洽。此前上报「最宽单项」，外层 `QWidget::sizeHint` 用窄宽重算 `heightForWidth`，每多一个附件就算成多一行。
- **附件栏闪烁** (`app/main_widget.py` · `app/widgets/bottom_input_area.py`): 附件栏改为增量渲染，已有 chip 是目标序列前缀时只追加尾部；超过渲染上限后复用同一枚溢出 chip 就地 `set_counts`，不再每次全删全建。
- **长会话滚动白块** (`app/widgets/history_span.py` · `message_card.py` · `card_viewers.py`): 滑块经过未挂载消息时直接绘制视口内文字摘录；摘录背景与字体随即时状态更新，切换 web 内容后正确还原。
- **WebView 复用闪烁** (`app/widgets/message_card.py` · WebViewPool): 释放前先隐藏 viewer，空闲超时延长到 180 秒并清理过期实例。
- **终端首屏 fit** (`plugins/terminal/ui/page.py` · `web/terminal.js`): 按含内边距的内容盒计算网格，替代 FitAddon；`ResizeObserver` 的 fit 去抖，拖动分隔条不再反复回流。
- **工具结果持久化** (`ToolResultPersister`): 命令失败时按阈值记日志并生成预览，不再静默丢弃。
- **分享历史重复加载** (`plugins/share-history/ui/cards.py`): `records.json` 加签名比对，避免无谓重载。

### ⚡ 性能优化 (Performance)

- **历史首屏** (`app/main_widget.py` · `HistoryManager`): `get_user_round_ranges` / `group_messages_for_display` 合并快路径，显示会话时复用已备好的历史快照；滚动条按 damage 局部坐标绘制，避免巨大 damage rect。
- **历史恢复批处理** (`app/widgets/ui_helpers.py` · `RestoredHistoryBatches`): 历史消息分批恢复，减少一次性构建开销。
- **主题检测与批量 JSON** (`app/widgets/ui_helpers.py` · `CodeWebViewer`): 主题探测与 JSON 批处理合并到一次扫描。
- **动画背景** (`app/widgets/anim_background.py`): 只拷贝必要像素，显隐切换时立即停止预取。
- **diff 统计后台化**：统计移出主线程，退出时清理 WebViewPool。
- **模型目录同步**：滚动期间降低内存占用与 HTTP 响应开销。
- 新增 `benchmarks/bench_tool_exec.py`、`tests/ui/test_history_first_paint.py`、`tests/ui/test_history_idle_cpu.py`、`tests/ui/test_scroll_frame_pacing.py` 与 `docs/perf/perf-ledger.md` 基线。

### ♻️ 代码重构 (Refactoring)

- **消息布局** (`app/widgets/modules/chat_area_module.py` · `ChatMessageLayout`): 消息与输入区布局契约统一。
- **文件工具** (`plugins/system-core/tools/file_tools.py` · `plugins/assistant_hub/tools/tool_search_tools.py`): `list` / `glob` 支持 offset/limit 分页，`webfetch` 支持页面缓存与 offset 续读，工具检索同步优化。
- **输入区容器** (`app/widgets/project_tray.py` · `ComposerTray`): 项目、队列消息与撤销提示收进同一容器；队列消息卡改用滚动区，撤销删除卡交互对齐。
- **标题栏与工作台** (`app/widgets/`): 标题栏会话栏改为 QWidget；`WorkbenchPanel.open_card_tab` 支持自定义页签关闭回调。
- **Web 骨架** (`app/widgets/render/web_skeleton.py`): 骨架脚本随模板缓存与使用它的页面共用生命周期。
- **沙箱与 CLI** (`app/tools/sandbox.py` · `app/cli.py`): 错误处理与提示统一。

### 📚 文档 (Documentation)

- **drifox-help 技能** (`plugins/system-skills/skills/drifox-help/`): 新增 SKILL 正文与 cli / customization / harness / mcp / models / sessions / teams 七篇参考。
- **drifox-dev 技能** (`plugins/system-skills/skills/drifox-dev/`): 新增窗口调试指南与 `scripts/record_ui.py` 帧采集脚本。
- **插件开发文档** (`docs/plugins/coding-tools.md`): 新增编码类工具接入说明。

### 🔧 其他 (Chores & Build)

- 构建：新增 `Drifox-release.spec` 发行打包 spec。
- 依赖：msgspec 0.23.0、jsonschema 进包。
- 测试：新增 schema 角色裁剪、团队邮件裁剪、token 用量缓存字段、工具结果硬上限、`glob` 多模式去重、diff 审阅页生命周期、终端工作台、欢迎页布局、点击焦点守卫、FlowLayout 尺寸自洽等用例。
- 插件市场索引自动重生成（`marketplace.json`，CI）。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 追加

- **Windows 发行版终端缺少运行时二进制** (`Drifox-release.spec` · `plugins/terminal/README.md`): 发行打包 spec 补入终端依赖的可执行文件，安装版工作台终端在 Windows 下不再因缺少二进制而启动失败；README 同步写明依赖项。

### ✨ 新功能 (New Features) · 重新发布 #3 追加

- **边缘导航器插件能力** (`app/widgets/edge_navigator.py` · `app/plugins/capabilities/`): 新增 `ui.widgets.edge_navigator`，插件可在消息区右缘创建带预览与书签的历史刻度；`EngineFactory` 为用户消息补 `_turn_id`，重复插话消息在队列中不再重复入列。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #3 追加

- **问题刻度跳到相邻提问** (`app/widgets/question_edge_navigator.py` · `app/main_widget.py`): 点击刻度改为按「时间戳/内容指纹/出现序号」反查真实批次，刻度与展示批次刷新差一拍时不再跳到相邻提问，重复提问也能各自命中；按内容未命中时保留序号定位回退。
- **工作台宽度丢失** (`app/widgets/tab_manager_window.py`): 工作台宽度改为按会话记忆，拖拽宽度在收起、悬停预览与窄窗口临时压缩后仍能还原；宽度未变时不再重复 `setSizes`。
- **侧栏与工作台交互** (`app/widgets/sidebar_hover_preview.py` · `custom_title_bar.py` · `history_manager.py`): 会话列表状态、工作台可见性与侧栏折叠偏好跨窗口缩放保留，拖拽分隔条不再抖动；插件事件后输入内容与可导航回合保持不丢。

### 🎨 样式改进 (Style) · 重新发布 #3 追加

- **简洁模式分组对齐** (`plugins/system-message-output/ui/compact.py` · `app/widgets/render/group_dom.py` · `render_helpers.py`): 失败消息前导标点归还摘要色、只给计数与「失败」标红；工具行与思考行统一行高、内边距与竖线；展开后的分组整块补浅底，思考行不再叠出更深一档。

### ⚡ 性能优化 (Performance) · 重新发布 #3 追加

- **折叠工具块懒构造** (`app/widgets/render_helpers.py` · `card_viewers.py` · `card_render_core.py`): 折叠态 body 在所有模式下改为展开时经 tool_body 通道反查注入（骨架 v116），不再随整页重排重算；开合动画分档——超过 1200px 或刚注入的大 body（>60KB）直接落终态，小块 160ms 只动 height、opacity 交 CSS，`will-change` 只保留 opacity。

### ✨ 新功能 (New Features) · 重新发布 #4 追加

- **插件重启宿主能力** (`app/plugins/capabilities/catalog.py` · `app/plugins/capabilities/providers/ui_core.py`): catalog 登记 `app.restart`（HIGH / ui surface），插件首次可以重启宿主；`ui_core` 实现 `_app_restart`，主线程直接调用，后台线程拒绝并记日志（`restart_application` 要取 QApplication 并走 `app.quit()`，跨线程不安全）。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4 追加

- **非 git 目录探测开销与负缓存不自愈** (`app/utils/git_worktree.py`): 新增 `_find_repo_ex` 返回 `(found, definitive)`，区分「一路向上都没有 .git」与「.git 布局解析失败」，`find_repo` 转调它、4 处既有调用零影响；`detect_git` 对确定非 git 直接返回不再起子进程（冷探测 294ms → 0.29ms），负结果 TTL 由 300s 收到 2s，`assistant_hub` 自动 `git init` 后 2s 内自愈。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #5 追加
- **WebEngine 回调内信号分发闪退** (`app/widgets/card_viewers.py`): 打包版 ACCESS_VIOLATION（RIP=QtCore.pyd+0x14C342，QMetaObject::activate → PyQt 槽代理 → READ 0x0）根因是 Chromium `javaScriptConsoleMessage` 回调栈内同步 emit 几何信号、走 Qt 连接表派发到失效 receiver。height / group_height / body_geom / inner_scrollable / card_reading 五个高频信号改为弱引用 + `sip.isdeleted` 直投 viewer（语义等同 DirectConnection、帧时序不变），Qt 信号仅保留给外部观察者；销毁前注销直投目标。新增 `tests/widgets/test_geometry_direct_dispatch.py` 锁定「page 几何信号零 Qt receiver」。
- **底部上滚又被拽回底部** (`app/main_widget.py`): 卡片收高（`[dock-blank]` / 占位回收）会让滚动上界落到当前 value 以下，Qt 把视口钳到新上界。`_on_scroll_range_changed` 在钳位前量出收缩量，非跟随态且为单卡级收缩时用容器最小高度垫在列表尾部保住阅读位置，滚到底 / 发消息 / 切会话自动释放；新增 `[scroll-yank]` / `[scroll-shrink]` 现场日志与 `tests/widgets/test_scroll_shrink_hold.py`。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #6 追加
- **插件市场单卡被撑满整页** (`plugins/plugin-marketplace/ui/cards.py`): `QGridLayout` 作为 QWidget 顶层布局时 `setAlignment(AlignTop)` 不生效（只对作为子项的 layout 有效），内容不足视口高度时剩余空间被平均摊给各行，单行卡片被拉满整页。改在卡片与 footer 之后再占一行并 `setRowStretch(rows, 1)`，多余高度落到尾部空行；旧拉伸行先清零，否则行数变少后它会落在真实卡片行上。

### 📚 文档 (Documentation) · 重新发布 #6 追加
- **plugin-creator 补齐运行时依赖通道** (`plugins/system-skills/skills/plugin-creator/`): 技能此前只讲 `dependencies.pip`（PyPI 包），没有 `deps.prepare`（可执行运行时）通道，后续加 git-runtime / python-runtime 这类插件只能翻源码反推。SKILL.md 补两条通道并存的引用，`references/manifest.md` 补完整段落（`--platform/--dest/--check` 准备脚本协议、不覆盖 / 前置 vs 追加 / 幂等三条运行期约定、Windows 三个坑），细则指向 drifox-plugins 仓库 `docs/runtime-plugins.md` 只留指针防漂移。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #7 追加
- **项目搜索框无法输入中文** (`app/widgets/project_tray.py` · `tests/ui/test_welcome_layout.py`): 项目浮层原用 `Qt.Popup`，macOS 上它映射到 `canBecomeKeyWindow=NO` 的 QNSPanel（实测 canBecomeKey 恒 False），成不了 key window，AppKit 就不给窗口挂 NSTextInputClient 输入上下文——拼音与候选词全部丢失，只剩原始按键直接上屏成英文，`WA_InputMethodEnabled` 也无效。改用 `Qt.Tool | FramelessWindowHint` 并在 show 后 `activateWindow()`（同为 QNSPanel 但 canBecomeKey=YES）；popup 的「点外部关闭 + 吞掉关闭的那次按下」（原 `WA_NoMouseReplay`）改由 app 级事件过滤器实现，测试取菜单改用可见子对象（`activePopupWidget()` 不再命中）。

### ✨ 新功能 (New Features) · 重新发布 #8 追加
- **MCP SDK 首次导入死锁** (`app/core/services/mcp_sdk_bootstrap.py` · `app/plugins/managers/plugin_manager.py` · `app/tools/mcp_tools.py` · `app/widgets/cards/settings/llm_settings_card.py`): mcp 的 `__init__` 顶层就导入 `mcp.server`，两个线程同时首导 `mcp` 与 `mcp.server` 时 Python 3.14 直接抛 `_DeadlockError`（实测并发 40/40 复现，先 `import mcp` 再并发 0/30）。宿主插件（bili-scroll）在模块导入期就 `from mcp.server.fastmcp import FastMCP`，与 mcp-connect 后台线程首导一重叠即中招。新增预热服务：插件扫描（deps 注入 sys.path）结束后起后台线程做一次 `import mcp`，插件组件/UI 加载、MCP 连接与设置预热点统一等待它完成，首次导入永远只有一个线程；自带 deps 的插件仍能换上自己带的版本，预热超时退化为按需导入。
### 🐛 问题修复 (Bug Fixes) · 重新发布 #8 追加
- **macOS 全局热键反复刷警告** (`app/tray_manager.py`): keyboard 库在 macOS 解析不了字母键名、CGEventTap 监听还需 root/辅助功能权限，注册必然失败。改为直接跳过且只记一次 info 日志，5 分钟周期重试链也不再启动；托盘不受影响。
- **历史面板未就绪时刷新崩溃** (`app/main_widget.py`): 切换/新建项目时 `_history_popup_card` 可能为 None（history 服务未就绪），刷新请求前补空值守卫，后续新建会话流程不再被中断。
### 🎨 样式改进 (Style) · 重新发布 #8 追加
- **插件卡片摘要第二行被裁** (`plugins/plugin-marketplace/ui/cards.py`): QLabel 富文本内部的 QTextDocument 自带上下各 4px documentMargin（QLabel 不暴露关闭入口），`sizeHint` 只按字面两行行高算，大字号（19px 楷体等）下第二行底部被裁；补 8px 边距、另留 2px 给字形下伸部。
### 📚 文档 (Documentation) · 重新发布 #8 追加
- **命令 frontmatter 长行** (`plugins/system-commands/commands/quota-setting.md`): `description` 改为 YAML 折叠块（`>-`），长描述不再挤在一行。
### 🔧 其他 (Chores & Build) · 重新发布 #8 追加
- 依赖源与包地址切换到阿里云 PyPI 镜像（`uv.lock`）。
### ✨ 新功能 (New Features) · 重新发布 #9 追加
- **悬浮会话标题栏** (`app/widgets/modules/title_bar_module.py` · `app/widgets/modules/chat_area_module.py` · `app/main_widget.py`): 标题栏改为悬浮在消息视口上方的半透明会话栏，渐变取当前主题内容底色混入少量强调色，沿面板顶部圆角内缘铺满、标题后方加深、向下渐隐 12 像素，消息与网页图表可从标题下方滚过；渐变与滚动条放在独立无输入背景窗上，鼠标操作穿透到消息区；滚轮经 `scroll_wheel_to` 直通消息区；浅色/深色主题切换即时刷新；收起工作台时贴合右边缘，macOS 拖动主窗口由系统同步移动。
- **本地 MCP 连接绕过系统代理** (`app/tools/mcp_tools.py`): 新增 `_is_loopback_url` / `_loopback_httpx_client_factory` / `_http_client_kwargs`，127.0.0.1 / localhost / ::1 的 SSE 与 streamable HTTP 连接注入 `trust_env=False` 的 httpx client，macOS 开系统代理时连宿主 gateway 不再 `Server disconnected without sending a response`；外部 URL 保持 SDK 默认走代理。
- **插件市场解包保留可执行位** (`plugins/plugin-marketplace/ui/archive_downloader.py`): tar 成员带 0o111 时解包后恢复权限，node / python / git / uvx 等运行时不再因落盘变 644 而 `Permission denied`，chmod 失败不阻断解压。
### 🐛 问题修复 (Bug Fixes) · 重新发布 #9 追加
- **欢迎页正文顶部留白** (`app/widgets/modules/title_bar_module.py` · `app/main_widget.py` · `app/widgets/message_card.py`): 会话栏新增欢迎模式，欢迎页隐藏标题栏并清零视口与消息顶部边距，正文从视口顶部开始显示；切回普通会话恢复标题栏预留高度，欢迎卡片上边距归零。
### 🎨 样式改进 (Style) · 重新发布 #9 追加
- **消息列表滚动条随主题刷新** (`app/utils/scroll_tuning.py`): 原生滚动条样式改走 `bind_theme_qss`，深浅主题切换后滚动条配色即时更新。
### ⚡ 性能优化 (Performance) · 重新发布 #9 追加
- **长会话滚动与跟底** (`app/main_widget.py` · `app/widgets/modules/chat_area_module.py`): 上滚时分批加载可见消息卡片、等待期间留白；滚轮与触控板输入经 `set_wheel_input_hook(with_event=True)` 区分方向，小幅上滑即暂停自动跟底；懒加载批次落地不再把视口拽回底部，顶部载入更早消息时保留当前消息的屏幕位置。
### ♻️ 代码重构 (Refactoring) · 重新发布 #9 追加
- **长会话滑块摘录移除** (`app/widgets/history_span.py`): 删除滑块经过未挂载消息时绘制视口文字摘录的逻辑与 64 条摘录缓存，HistorySpan 只保留等高空白占位与网页首帧遮罩，滚轮输入直接交给视口。
- **输入框滚动条显隐** (`app/widgets/bottom_input_area.py`): Fluent 竖条直接跟随原生可滚动范围，删除 `_SCROLLBAR_MIN_MARGIN` 阈值与「已被 maxHeight 压住」判据，内容收回视口即隐藏。

### ✨ 新功能 (New Features) · 重新发布 #10 追加

- **撤销消息按文件还原改动** (`app/widgets/file_undo_review.py` · `app/main_widget.py` · `app/widgets/diff_review_tab.py` · `app/utils/file_operation_recorder.py` · `docs/plugins/ui-workspace.md`): 撤销或删除最后一轮消息时，工作台打开文件清单供勾选，按文件取撤销范围内最早快照，确认后逐文件恢复；文件在预览后被外部改动时标记不可还原。回归 `tests/ui/test_file_undo_review.py`。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #10 追加

- **消息历史残留空记录与重复提问** (`app/core/store/session_store.py` · `app/core/conversation/chat_session.py` · `app/widgets/ui_helpers.py` · `app/utils/history_manager.py`): 撤销或删除最后一轮消息、清空聊天时同步移除历史记录，仅剩会话启动提示视为空聊天；启动维护按库内正文删除旧版遗留的空消息，保留压缩上下文与 extras；读入会话时折叠旧快照重放的「提问前 hook + 提问」，手动中止后不再无法撤销。回归 `tests/widgets/test_undo_to_empty_sentinel.py` · `tests/core/test_consolidate_cache_bug.py`。
- **WebEngine 右键菜单阻塞渲染探针** (`app/widgets/card_viewers.py`): 菜单改 `popup` 非阻塞并在 `aboutToHide` 清理，打开期间渲染探针和导出时的 JS 测量不再收不到回音，退出菜单不再可能崩溃。
- **拖动主窗口时悬浮层滞后与残留** (`app/widgets/edge_navigator.py` · `app/widgets/tab_manager_window.py`): 边缘导航器原生层随窗口拖动经 `move_native_layers` 同步移动，拖动同步从会话标题栏扩展到问题刻度与悬停预览；最小化即收起，窗口不可见时不再浮出刻度。
- **PNG 导出阻塞与测量超时** (`app/widgets/message_png_export.py` · `app/widgets/card_viewers.py`): 抓取改为生成器逐帧推进，PNG 压缩与文件写入移交后台线程池并用 `QSaveFile` 原子落盘；导出期间正文高度回报被忽略，不再干扰聊天布局，也不再报「无法测量消息正文」。
- **PNG 导出排版变形与分段缺失** (`app/widgets/card_viewers.py`): 长消息改按 body 滚动逐段抓取、物理像素坐标拼接（2x 缩放、48px 重叠丢弃），CSS 只解除已展开区域限高并隐藏工具栏按钮；导出沿用当前卡片宽度与缩放，修复短消息底部留白与小数缩放末尾取整失败。回归 `tests/ui/test_message_png_export.py` · `tests/widgets/test_message_export.py`。

### ♻️ 代码重构 (Refactoring) · 重新发布 #10 追加

- **工具与 hook 描述统一** (`plugins/assistant_hub/tools/memory_tools.py` · `plugins/assistant_hub/core/memory/prompts.py` · `plugins/system-core/tools/terminal_tools.py` · `plugins/system-hooks/hooks/hooks.json` · `plugins/system-interact/tools/interaction_tools.py` · `plugins/system-team/tools/team_tools.py` · `plugins/system-timer/tools/timer_tasks.py` · `plugins/system-handoff/` · `plugins/worktree-manager/tools/worktree_tools.py`): 工具 schema 与 hook 提示措辞统一精简，行为与参数不变。

### ✨ 新功能 (New Features) · 重新发布 #11 追加

- **会话活动流与跨窗口控制** (`app/core/` · `app/plugins/`): 发布回复、工具、提问、审批与会话切换事件，提供订阅、历史快照与会话索引查询；动作队列增强会话校验、附件转发及窗口焦点、权限、提问控制，避免跨窗口误操作；会话活动发布改为携带会话对象并优化工具摘要，配置写入变更事件，会话聚焦支持重开；插件配置保存失败回显。
- **window.focus_main 插件能力** (`app/plugins/capabilities/`): 新增恢复并激活主窗口的插件能力，配套集成测试。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #11 追加

- **标题栏遮挡与滚动条** (`app/widgets/modules/title_bar_module.py` · `app/widgets/`): 修复对话标题和渐变背景遮住 InfoBar、菜单及弹窗；标题栏右侧控件避开原生滚动条，滚动条仅绘制滑块、轨道保持透明并避开更多按钮。
- **侧栏开合卡顿与历史刻度消失** (`app/main_widget.py` · `app/widgets/sidebar_hover_preview.py` · `app/utils/history_manager.py`): 修复左右侧栏开合时重复刷新会话浮层造成的卡顿，以及打开左侧插件卡后历史刻度意外消失；历史会话加载统一经后端设置当前会话。
- **项目标签点击行为** (`app/widgets/project_tray.py`): 点击项目标签切换历史会话卡与项目选择器。
- **行内动作按钮焦点样式** (`app/widgets/`): 更新行内动作按钮焦点样式，改善无障碍访问。

### 🎨 样式改进 (Style) · 重新发布 #11 追加

- **标题栏与面板宽度联动** (`app/widgets/modules/` · `app/main_widget.py`): 拖动分隔条或开合侧栏时会话标题与对话面板同步调整宽度，「…」按钮靠面板右侧对齐，消息滚动条从标题渐变下方开始。

### 🔧 其他 (Chores & Build) · 重新发布 #11 追加

- 标题层级修复，会话活动与插件能力文档同步；新增活动重放、定向发送复核、审批冷却、window.focus_main 与历史刻度可见性等集成测试。

## [v0.7.7] - 2026-11-28 (重新发布 #7)

自 v0.7.6 以来的变更 | 提交数：85 · 文件变更：675 · +42867/-19635 | 贡献者：dingma, martin98-afk, drifox-bot

### ✨ 新功能 (New Features)

- **系统消息输出插件** (`plugins/system-message-output/` · `app/plugins/contracts/message_layout.py` · `app/plugins/registries/ui_plugin_registry.py` · `app/widgets/card_render_core.py`): 新增独立插件，提供紧凑 / 原始两种展示模式与动态摘要；消息布局契约按消息类型给出折叠策略，UI 插件注册表据此选择渲染器，设置页可切换输出模式与摘要开关。
- **消息内联分组（compact mode）** (`app/widgets/render/group_dom.py` · `app/widgets/message_card.py` · `card_render_core.py` · `plugins/system-message-output/ui/compact.py`): 相邻同类消息按组合并渲染，组内动作图标与折叠组可见性动画统一；骨架缓存版本随结构递增，组高调整与展开请求走同一入口。回归 `tests/ui/test_compact_group_scroll.py`。
- **插件按需加载** (`app/core/services/plugin_host_service.py` · `app/plugins/managers/plugin_manager.py` · `app/plugins/registries/ui_plugin_registry.py`): 新增 `ensure_plugin_loaded`，UI 能力在插件尚未加载时先装载再解析，避免首次调用落空。
- **设置页检索与导航** (`app/widgets/cards/settings/llm_settings_card.py` · `plugin_settings_page.py` · `plugin_config_form.py`): LLM 设置卡新增搜索过滤与分组导航；插件设置页过滤时保留详情视图；通用设置页改为动态分区标题。
- **Windows 原生回复通知** (`app/utils/windows_reply_toast.py` · `app/tray_manager.py` · `app/main_widget.py`): 托盘通知改走系统原生 toast 并支持直接回复；聊天消息对齐规则统一。
- **附件缩略图按需解码** (`app/widgets/attachment_thumbnails.py` · `app/widgets/bottom_input_area.py`): 输入区附件用 `QImageReader` 按目标尺寸缩放取缩略图，长图不再整幅解码。
- **MessageCard diff 控件懒加载** (`app/widgets/message_card.py` · `card_viewers.py` · `modules/message_bubble.py`): diff 控件延迟创建，组高调整与切换请求集中处理；气泡边框渲染一致化。
- **插件市场**：精选、目录和搜索结果支持宽屏双列、窄屏单列。卡片展示图标、名称和两行简介，分类、版本和下载次数在页脚左对齐，已安装插件在原操作位以 ✓ 和 × 区分启用与禁用。双列列表每批加载八行，最后单出的卡片占满整行。浏览工具栏整合导航与搜索，来源、类型和排序按需展开。点卡片直接打开详情，主页与管理操作集中在详情面板；安装、更新和取消可直接在卡片上操作。
- **Build 对话效率**：常规问答直接回答，预期明确的修复直接定位、修改和验证。`/技能名` 自动注入的正文直接使用，其他所需技能按需加载。影响交付的独立问题可以一次问清。

### 🐛 问题修复 (Bug Fixes)

- **消息卡片图表滚动**：图表替换占位块或异步增高时，已滚到底部的卡片继续跟随最新内容。向上滚动阅读时保留当前位置。
- **底部吸附重试** (`app/main_widget.py`): 内容送达后的到底部吸附加一次重试，异步增高不再停在半途。
- **TabPanel 折叠状态恢复** (`app/widgets/tab_manager_window.py`): 折叠时补发状态信号，重建时还原面板可见性，折叠态切换标签页不再丢状态。
- **助手气泡对比度** (`app/widgets/modules/message_bubble.py` · `app/widgets/message_card.py`): 去掉 alpha 上限，按背景亮度选择前后景色，初始化与样式更新走同一路径。
- **背景动画 prefetch 停止条件** (`app/widgets/anim_background.py`): 显隐切换时正确停止预取，隐藏后不再继续渲染。
- **插件内置 UI 图标** (`plugins/file-tree/ui/` · `app/plugins/capabilities/providers/ui_core.py`): 插件自带图标改由能力池解析，打包环境不再因资源路径缺失丢图标。
- **LLM 设置分组布局** (`app/widgets/cards/settings/llm_settings_card.py`): 修正分组垂直居中与间距。
- **UI 测试初始化竞态** (`tests/ui/test_worktree_share_panels.py`): 断言前先等待 UI 初始化完成，消除假红。

### ♻️ 代码重构 (Refactoring)

- **字体处理统一** (`app/main_widget.py` · `app/utils/config.py` · `app/widgets/cards/session_card.py`): 聊天字体与 UI 字体解耦，`chat_font_family` 直接生效；补充字体步进器、身份头与折叠控件测试。
- **图标能力与测试基座** (`app/plugins/capabilities/catalog.py` · `providers/ui_core.py` · `app/tray_manager.py`): 断言从 `FluentIcon` 改为 `AppIcon`，补聊天菜单派发、归档删除与会话完整性用例。
- **worktree / share-history UI** (`app/widgets/workbench_panel.py` · `tab_manager_window.py` · `plugins/worktree-manager/` · `plugins/share-history/`): 组件可见性与交互对齐，补齐面板测试。
- **技能加载描述** (`plugins/system-hooks/hooks/inject_skills_content.py` · `plugins/assistant_hub/personas/build/persona.md` · `plugins/system-agents/agents/build.md`): 技能注入与提问规范措辞统一。
- **性能账本与 viewer 高度回归** (`docs/perf/perf-ledger.md` · `tests/perf/` · `tests/widgets/`): 记录新基线，补齐 viewer 高度与流式游标测试。
- **插件设置页滚动与布局** (`app/widgets/cards/settings/plugin_settings_page.py` · `llm_settings_card.py` · `tests/widgets/test_plugin_settings_page.py`): 设置页随窗口高度铺满内容区，左侧插件列表与右侧详情分别处理滚轮事件，滚动到边界时标题与筛选栏保持固定；页头与侧栏顶部对齐，新增页头 adopt / release 供布局接管，补齐页面控件与滚动行为用例，移除失效的滚动探针脚本。
- **分组面板跟随状态** (`app/widgets/render/group_dom.py` · `app/widgets/card_render_core.py`): 内容持续增长时保持跟随最新状态，滚动容差一并调整。
- **回复预览清理逻辑** (`app/utils/session_preview.py` · `tests/test_reply_preview.py`): 预览文本清洗规则增强，覆盖分支补单测。

### 🔧 其他 (Chores & Build)

- 插件市场索引自动重生成（`marketplace.json`，CI）。
- 版本号升至 v0.7.7（`pyproject.toml` / `app/utils/config.py` / `dist/installer.iss` / `README.md`）。

### ✨ 新功能 (New Features)

- **输入区图片标注与预览** (`app/widgets/image_annotations.py` · `app/widgets/image_lightbox.py` · `app/widgets/bottom_input_area.py` · `app/main_widget.py`): 输入区图片支持双击预览并直接标注；新增 `ImageAnnotations` 组件承载标注数据与绘制，`ImageLightbox` 展示已有标注。回归 `tests/widgets/test_input_image_annotation.py` · `tests/ui/test_screenshot_annotation.py`。
- **记忆存储原子化与设备级压缩** (`plugins/assistant_hub/core/memory/entries.py` · `view.py` · `tools/memory_tools.py`): 写入改走临时文件原子替换并加事务锁，中断不再丢数据；快照按设备归档，压缩按设备独立进行且不丢条目，批量追加支持单次原子提交。补齐压缩、注入优先级与工具路由用例。
- **Windows 命令诊断与替代指引** (`plugins/system-core/tools/terminal_tools.py`): cmd 缺 head/tail/grep 等 Unix 命令时在错误里补充替代工具说明；`bash` 工具描述按平台生成。
- **grep / glob 大仓库收敛** (`plugins/system-core/tools/file_tools.py`): 目录搜索先按文件名筛出候选再有界提交读取，不再为每个文件创建 Future；`glob` 改用 `iglob` 惰性遍历；结果按内容长度上限截断。
- **Worktree 页头动态插件图标** (`plugins/worktree-manager/ui/worktree_page.py`): 页头图标随插件动态解析，样式同步调整。

### 🐛 问题修复 (Bug Fixes)

- **read 行号偏移** (`plugins/system-core/tools/file_tools.py`): 带行号读取按真实行号输出，起始行不再错位。回归 `tests/tools/test_file_search_read.py`。
- **worktree 缓存失效** (`plugins/worktree-manager/tools/worktree_tools.py` · `ui/worktree_section.py`): 清理缓存改全清，避免残留条目刷新后命中旧数据；补契约用例。

### ♻️ 代码重构 (Refactoring)

- **简洁模式思考预览提取** (`app/widgets/card_render_core.py`): 预览改为按句评估，优先选已确认的结论，其次选决定或下一步，跳过试探性开场；模型给出小节标题时与选中句一起展示。`plugins/system-message-output/README.md` 同步说明。
- **首运行引导账号与安全设置** (`app/widgets/first_run_guide.py` · `app/main_widget.py` · `app/utils/safe_mode.py` · `app/widgets/cards/global_card_controller.py`): 引导流程补充账号与安全设置步骤，安全模式说明同步更新，设置卡可唤起引导；补 `tests/widgets/test_first_run_guide.py`。

### 🔧 其他 (Chores & Build)

- 重新发布 #2：纳入 2026-11-28 17:05~17:42 的 7 个提交，重建 tag 与 Release。

### ✨ 新功能 (New Features) (重新发布 #3 追加)

- **主题切换原地刷新** (`app/utils/theme_refresh.py` · `theme_manager.py` · `theme_mode.py` · `theme_style.py` · `design_tokens.py` · `app/widgets/tab_panel.py` · `workbench_panel.py` · `workspace_page_host.py` · `plugins/*/ui/`): 切换主题不再重建窗口，已打开的工作台、标签页与插件卡片就地重绘；YAML 未声明的主题 token 回落到类默认值，不再沿用上一主题的覆盖色。回归 `tests/ui/test_theme_mode_switch.py` · `tests/plugins/test_theme_batched_plugin_card_single_refresh.py`。
- **紧凑模式思考预览限两行** (`app/widgets/card_render_core.py` · `card_viewers.py`): 思考预览固定两行，超出部分折叠。

### 🐛 问题修复 (Bug Fixes) (重新发布 #3 追加)

- **插件事务化重载** (`app/plugins/managers/plugin_manager.py` · `loaders/runtime_component_loader.py` · `builtin_reloaders.py` · `registries/*`): 同组件目录的多个模块先在临时注册表导入并执行入口，全部成功后一次替换注册项；任一模块失败则返回失败状态、原注册对象继续可用。修改清单会刷新该插件全部现存组件并卸载已删除组件，同名插件按系统 / Claude / 用户来源与覆盖设置重新选择生效版本。回归 `tests/plugins/test_runtime_reload_transaction.py` · `tests/perf/test_plugin_reload_real.py`。
- **历史工具结果按消息投影** (`app/core/context/pipeline.py` · `plugins/system-context/context_tiers/`): 旧格式工具结果按所属消息投影，不再跨消息串位。
- **工具结果入库定型与路径守卫** (`app/core/tools/tool_result_persister.py` · `context/budget.py` · `workers/chat_worker.py` · `subagent_worker.py`): 工具结果写入即定型，会话 ID 含路径分隔符时转哈希，避免越级落盘；发送前预算估算只写本地诊断，不中断请求也不改写前缀。回归 `tests/core/test_context_prefix_cache.py`。
- **上下文层只作用于摄入阶段** (`plugins/system-context/context_tiers/tool_normalize.py` · `tool_shape.py` · `tool_prune.py`): 归一化、整形与裁剪限定在摄入阶段生效，重复处理不再逐步改写历史消息。
- **样式方法优先级与插件兼容** (`app/utils/theme_style.py` · `plugins/*/ui/cards.py`): 样式方法按优先级解析，插件卡片沿用自身样式不再被宿主覆盖。
- **欢迎态与标签管理器判断** (`app/widgets/message_card.py` · `tab_manager_window.py`): 欢迎模式条件收敛，标签管理器类型判断修正。
- **BOM 配置解析** (`tests/widgets/test_dock_card_display_contract.py`): 带 BOM 的文件按 `utf-8-sig` 解析。

### ⚡ 性能优化 (Performance) (重新发布 #3 追加)

- **渲染缓存按字节预算与图片流式落盘** (`app/widgets/markdown_block_viewer.py` · `app/core/store/session_repository.py` · `app/widgets/anim_background.py` · `app/utils/image_utils.py`): Markdown HTML 前缀缓存 2 MiB、段落块缓存 4 MiB 执行 LRU 淘汰，主题与字号仍参与匹配；图片边解码边写盘，同批重复图片只解码一次；动画背景按上一帧及缩放成品估算预读深度，目标 24 MiB、保留 1~3 帧。实测：约 3 万字回复追加 180 段，Qt 控件 RSS 增量 65.88 → 33.28 MiB、Python 堆 39.99 → 5.96 MiB；保存 24 个 1 MiB 图片块堆峰值 26.68 → 2.69 MiB；3840×2160 背景预读 94.92 → 31.64 MiB。基线见 `docs/perf/perf-ledger.md`，复测 `tests/perf/test_render_attachment_memory.py`。

### 📚 文档 (Docs) (重新发布 #3 追加)

- `docs/architecture/plugin-architecture.md` 明确工具消息处理与 JSON 归一化边界；`docs/plugins/runtime-engines.md` 补热更新失败恢复语义与重载性能测量方法。

### 🔧 其他 (Chores & Build) (重新发布 #3 追加)

- 重新发布 #3：纳入 2026-11-28 19:24~19:32 的 7 个提交（85 文件 / +1717-985），重建 tag 与 Release。

### 🐛 问题修复 (Bug Fixes) (重新发布 #4 追加)

- **会话切换后渲染卡超配额** (`app/widgets/message_card.py` · `card_viewers.py` · `app/main_widget.py`): 淘汰早于 viewer 落高时保留该卡并置等待标记，改由滚动空闲定时器合并复核，160 ms 节流的单次 `singleShot` 退场。两个各 20 轮的历史会话（含 4K PNG）交替切换 10 次，修复前留下 16–17 张卡片（配额 12），修复后两个独立进程均回到 12/12。复测 `tests/ui/test_ui_virtmem.py::test_session_switch_memory_rebounds`。
- **滚动期高度提交延后** (`app/widgets/message_card.py` · `tests/widgets/test_stream_height_noise_guard.py`): 滚动补偿期跳过流式高度提交，避免与 QWebEngine 高度调整争抢主线程；目标值保留，滚动活跃窗口结束后下一拍继续收敛。

### ♻️ 代码重构 (Refactoring) (重新发布 #4 追加)

- **上下文文本投影有界缓存** (`app/core/context/text_memo.py` · `plugins/system-context/context_tiers/tool_shape.py` · `tool_normalize.py`): 新增 `TextTransformMemo`，按对象同一性校验命中，每条目计入字符串驻留字节，每层上限 512 项、4 MiB，超预算结果直接返回不缓存；替换原先无上限的 `OrderedDict` 骨架缓存。回归 `tests/core/test_tier_memo.py`。
- **会话差异写入按行指纹比对** (`app/core/store/session_repository.py`): extras 基线改存行指纹，短于 32 字节的值直接比较、其余用 SHA-256，基线只保留最近 32 个会话；全部 SQL 成功后才发布新基线，任一步失败清空该会话基线与内容哈希，下次保存重新同步。数据格式与读回结果保持兼容，回归 `tests/core/test_session_extras_upsert.py`。
- **思考预览渲染统一** (`app/widgets/message_card.py` · `card_viewers.py` · `card_render_core.py`): 独立 reasoning 块与正文思考标签共用同一限高预览窗口，首段直接写入转义快照、后续合并到活动块刷新，标题行在流式态隐藏；骨架缓存版本升至 104。

### ⚡ 性能优化 (Performance) (重新发布 #4 追加)

- **token 估算与治理缓存即时释放** (`app/core/infra/token_estimator.py` · `memory_governor.py`): 估算完成即清空临时原文槽，新增 `clear_session_token_caches()` 一并清理调用线程的消息列表、前缀游标与进程级文本估算，修正内存治理清理调错对象导致的缓存常驻。实测 512 条约 40 KiB 工具日志走完四层 `ingest_tool_results`，RSS 增量中位数 39.36 → 2.90 MiB；四份 2 MiB 消息估算后执行会话清理，tracemalloc 驻留 8.00 → <0.01 MiB；32 会话各写约 256 KiB 压缩差异，8.27 → 0.02 MiB。基线见 `docs/perf/perf-ledger.md`，复测 `tests/perf/test_context_memory.py`。

### 📚 文档 (Docs) (重新发布 #4 追加)

- `docs/superpowers/specs/2026-11-27-stream-height-coalesce-design.md` 与 `plans/2026-11-27-stream-height-coalesce.md`：记录滚动期流式高度提交合并的设计与实施计划。

### 🔧 其他 (Chores & Build) (重新发布 #4 追加)

- 重新发布 #4：纳入 2026-11-27 15:58~2026-11-28 20:31 的 5 个提交（28 文件 / +936-447），重建 tag 与 Release。

### ✨ 新功能 (New Features) (重新发布 #5 追加)

- **团队任务板工作台页** (`plugins/team-board/` · `app/widgets/workspace_page_host.py` · `app/plugins/capabilities/facets.py`): 新增团队任务列表与成员消息泳道图，只读 `team.read` 邮箱快照渲染；工作台页 metadata 支持 `primary_entry` / `hide_sidebar` / `team_only`，成员身份变化时刷新顶部入口。回归 `tests/plugins/test_team_board.py`。
- **共享任务清单与增量消息时间线** (`plugins/team-board/ui/board.py` · `flow.py` · `app/core/team/team_manager.py`): 任务读写、版本化快照与邮件关联任务校验落地；消息泳道改为增量变更 + 分页加载 + 团队边界过滤，工作区视图缓存与团队标签同步更新。
- **跨团队消息路由** (`app/core/team/team_manager.py` · `plugins/system-team/tools/team_tools.py`): 角色名与 `*` 只投本团队，跨团队需显式 `角色@窗口ID`；`join_team` 记录 run_id/team_label，新增 `update_member_team`，邮件携带 from_run_id/to_run_id。回归 `tests/core/test_team_external_route.py`。

### 🐛 问题修复 (Bug Fixes) (重新发布 #5 追加)

- **思考块预览悬停 tooltip** (`app/widgets/card_render_core.py` · `tests/widgets/test_think_title_render.py`): 紧凑思考块预览行不再挂 `title` 属性，悬停不弹整段思考全文；标题样本仍统一转义。

### ♻️ 代码重构 (Refactoring) (重新发布 #5 追加)

- **问题刻度导航交互** (`app/widgets/question_edge_navigator.py` · `app/main_widget.py`): 刻度轨按固定区段导航，预览面板拆分 excerpt/排版与命中检测，新增书签标记与阅读位同步；滚动锁定与重新对齐链路补测试。
- **测试可读性与稳定性** (`tests/core/test_team_mail_real_message.py` · `tests/ui/test_history_first_paint.py` · `tests/widgets/test_question_edge_navigator.py`): 直接断言行标题，补充长历史轨与窄屏预览、滚动锁定、占位高度与问题导航用例。

### 🔧 其他 (Chores & Build) (重新发布 #5 追加)

- 插件市场清单自动重生成（`marketplace.json`，GitHub Actions bot）。
- 重新发布 #5：纳入 2026-11-28 21:47~22:51 的 5 个提交（39 文件 / +2723-648），重建 tag 与 Release。

### ✨ 新功能 (New Features) (重新发布 #6 追加)

- **任务指派闭环与补投** (`app/core/team/team_manager.py` · `plugins/system-team/tools/team_tools.py`): 指派邮件随任务清单原子落盘到发件箱，重试复用同一邮件 ID 以保留已消费邮件状态；新增 `retry_assignment_notifications`，由成员邮箱监听定时器补投（含进程重启前已提交的指派）。负责人每次变更写入 `assignment_history`，旧负责人另收解除指派通知，避免按旧分工继续执行。回归 `tests/core/test_team_mail_lost_recovery.py`。
- **任务认领与进度上报** (`plugins/system-team/tools/team_tools.py` · `plugins/system-commands/commands/team.md` · `plugins/system-hooks/hooks/hooks.json`): `team_task` 支持 claim 认领待认领项、更新整数 progress、completed 锁定并记为 100%、按编号 delete；旧清单加载时按状态回填 progress 与 `last_id`。`already_completed` 回执需读原 `completed_by`/`completed_at`，避免重复认领与重复发报。
- **看板泳道处理时段** (`plugins/team-board/ui/flow.py` · `board.py`): 新增 `LaneSpan`，记录从「开始处理」到结束事件跨过的行区间；未结束的时段延伸到可见末行，多行处理在泳道上连续可见。
- **团队协作指引改版** (`plugins/system-agents/agents/leader.md` · `plugins/system-hooks/hooks/hooks.json` · `stop_guidance.py`): 按任务编号组织协作，明确指派、认领、进度、完成锁定的操作顺序与 P0/P1/P2 打断级别响应；Stop 阶段指引改为核对本任务状态与进度是否已更新。

### 🐛 问题修复 (Bug Fixes) (重新发布 #6 追加)

- **多窗口模型选择串味** (`app/main_widget.py` · `app/widgets/tab_manager_window.py` · `tests/widgets/test_model_selection_isolation.py`): 窗口创建时锚定模型选择快照，已解析过选择的窗口不再跟随全局 `llm_selected_model`（其语义是「最近一次在任意标签页选中」）；配置视图未就绪时收到其他标签页广播，保留本窗口已定选择而不回退全局。空模型名改为从源视图补全具体模型名，消除长期跟随全局配置模型名称的隐性通道，并新增重载改写选择的诊断日志。
- **团队邮件 round 口径漂移** (`app/core/conversation/message_content.py` · `app/widgets/question_edge_navigator.py` · `app/widgets/ui_helpers.py` · `tests/core/test_team_mail_display.py`): 按内容是否被 `<team-mail-hook>` 包裹区分两种 TeamMail——流式 hook 注入形态不渲染卡片、不进刻度、不占 user round，且其触发的回复不再挂到上一个真实提问的预览；非流式的普通任务邮件是真实用户消息，照常渲染并占 round。此前单一 `_hook_event` 判据让渲染、撤回与差异统计三处口径漂移，表现为撤回静默失败与 `cannot determine valid round_index`。
- **工具块标题重复 tooltip** (`app/widgets/render_helpers.py` · `tests/widgets/test_tool_block_desc_title.py`): 标题位不再挂 `title` 属性，悬停不再把可见文案重复弹一遍。
- **同名工具多调用串行** (`app/core/workers/chat_worker.py`): 串行判据在「交互型工具」之外补上 `ordered_calls` 元数据——同一工具名在一轮里出现多次且声明了顺序依赖时也串行执行，避免并发乱序。
- **看板字号缩放** (`plugins/team-board/ui/appearance.py` · `board.py`): 表头高度、状态 pill、成员标识与列宽按全局字号缩放，切换字号后重算行高列宽而非沿用固定像素；成员名被列宽截断时悬停显示完整名字与窗口 id。

### 🎨 样式改进 (Style) (重新发布 #6 追加)

- **插件市场卡片下载量位置** (`plugins/plugin-marketplace/ui/cards.py`): 下载量从 footer 元信息行移到卡片右上角与标题同行，窄卡片下不再被版本号挤掉。

### 🔧 其他 (Chores & Build) (重新发布 #6 追加)

- 重新发布 #6：纳入 2026-11-28 22:55~2026-11-29 00:44 的 7 个提交（26 文件 / +1447-412），重建 tag 与 Release。

### ✨ 新功能 (New Features) (重新发布 #7 追加)

- **问题刻度导航** (`app/widgets/question_edge_navigator.py`): 刻度贴齐对话面板左边界，宽屏利用左侧留白、窄屏收为贴边浮层，正文沿用完整可用宽度；长会话按固定区段导航，滚轮可在区段内逐问预览，悬停时短线平滑伸展并显示该问题与本轮回复摘要；点击跳回原文，预览右上角书签可标记常回看的问题。
- **记忆工具作用域校验** (`app/core/conversation/memory_manager.py` · `app/core/infra/memory_governor.py`): 写入按作用域校验模式——项目笔记支持追加与整体替换，全局条目支持按 ID 阅读、修改与删除，批量整理先全量校验再一次提交。
- **全局记忆展示顺序** (`app/core/conversation/memory_manager.py`): 会话开始时全局记忆在分区内优先展示置顶与最近更新条目，项目笔记按完整章节或自然段取舍；日常写入只追加事件日志，显式压缩支持按设备归档。
- **问题刻度点击与日志** (`app/widgets/question_edge_navigator.py` · `tests/widgets/test_question_edge_jump_recovery.py`): 点击处理补交互日志，新增问题批量导航与结构同步的鲁棒性用例。
- **README 团队任务板** (`README.md`): 团队任务板章节重写，明确任务指派、认领与进度上报的操作方式。

### 🐛 问题修复 (Bug Fixes) (重新发布 #7 追加)

- **多实例同步模型串味** (`app/main_widget.py` · `app/plugins/capabilities/providers/ui_core.py` · `app/widgets/modules/bottom_toolbar_module.py` · `tests/widgets/test_model_selection_isolation.py`): 双实例同步配置时，已打开的聊天标签页与团队成员不再意外切换服务商或模型；新增选择隔离回归用例，模型跟随语义用例同步修正。

### ♻️ 代码重构 (Refactoring) (重新发布 #7 追加)

- **对话区宽度下限统一** (`app/main_widget.py` · `app/widgets/modules/chat_area_module.py` · `app/widgets/tab_manager_window.py` · `app/widgets/workbench_panel.py`): 对话滚动区改为 `setMinimumSize(1, 1)`，与 ChatAreaModule 同口径；移除按「窗口总宽 − 左 dock 最小需求」在 320/0 之间切换的 resizeEvent 逻辑与 `dockSplitter` 查找缓存，中间窗格锁 1px，拖动分割条不再出现下限跳变与回弹。
- **侧栏面板宽度常量** (`app/widgets/tab_manager_window.py`): 左边栏宽度常量与 docstring 对齐。

### ⚡ 性能优化 (Performance) (重新发布 #7 追加)

- **首屏批次默认开启** (`app/main_widget.py`): `DRIFOX_FIRST_PAINT_BATCHES` 默认 0 → 2，首屏只建最近 2 个批次、其余占位撑高并逐帧补建。实测切换同步中位数 97.4ms → 43.1ms（-55.7%），滚动条不再先缩后涨；`=0` 可回退。
- **渲染配额硬上限** (`app/main_widget.py` · `tests/widgets/test_render_quota_enforcement.py`): 新增 `_enforce_render_quota()`，按距视口远近保留配额内批次、强制卸载更远批次（含已持有渲染器的部分渲染批次），历史批次加载完成后重新触发配额检查。24 批次实测 QWebEngineView 22 → 8，主进程 RSS 630.6 → 560.3MB，web 子进程 501.0 → 303.7MB；`DRIFOX_RENDER_QUOTA_HARD=0` 回退。
- **后台任务输出落盘** (`app/tools/bg_manager.py`): 内存窗口从 10000 块降到 500 块 deque，每块无损追加到 `<app_data>/cache/bg_output/<task_id>.jsonl`；`get_logs(lines)` 不足时从磁盘补读，返回内容不变，任务回收时关闭并删除文件。
- **撤销快照落盘** (`app/main_widget.py` · `app/widgets/cards/floating/undo_delete_store.py`): 文件快照改存 `<app_data>/cache/undo_snapshots/<sid>/<uuid>.bin`，恢复时读回，pop/evict/clear 释放文件，超过 48h 惰性清理；写入失败回退内存。20×5MB 快照 RSS 357.1MB，与无撤销基线持平（原常驻约 100MB）。
- **subagent 日志上限** (`app/core/workers/subagent_worker.py`): `_logs` 改为 200 条 deque，长任务不再无界增长。
- **消息卡高度提交批处理（默认关闭）** (`app/widgets/message_card.py`): 同帧多次高度上报合并为一次 `setFixedHeight`（3 卡 × 10 次实测 10:1 合并），静默 150ms 自动结束；`DRIFOX_HEIGHT_COMMIT_BATCH` 默认 0。
- **会话切换延迟销毁（默认关闭）** (`app/main_widget.py`): `_clear_chat_area` 支持把 `setParent(None)` + `deleteLater()` 推迟到下一 tick，cleanup/hide/removeWidget 仍留在切换帧内；`DRIFOX_SWITCH_DEFER_DESTROY=1` 启用。

### 🔧 其他 (Chores & Build) (重新发布 #7 追加)

- **启动预算门跨平台** (`tests/perf/test_startup_budget.py`): 祖先链与入口实例检测改用 psutil（原 `ps`/`pgrep` 在 Windows 直接 FileNotFoundError，预算从未真正执行），阈值分平台：macOS/Linux 1500ms、Windows 2200ms（本机实测 1727/1739/1713ms）。
- 重新发布 #7：纳入 2026-11-29 00:45~03:12 的 13 个提交（21 文件 / +1223-251），并把「未发布」中的刻度导航、记忆工具作用域校验等条目一并归档，重建 tag 与 Release。

## [v0.7.6] - 2026-11-27 (重新发布 #2)

自 v0.7.5 以来的变更 | 提交数：26 · 文件变更：133 · +17622/-3690 | 贡献者：mading, martin98-afk, dingma

### ✨ 新功能 (New Features)
- **性能基准、预算门禁与测量规程** (`tools/perf/benchmark_core.py` · `measure_gate.py` · `check_plan_coverage.py` · `tests/perf/`): 新增核心性能基准、测量规程、证伪清单与下一轮优先项文档；加入启动/内存预算门、插件加载冒烟、AST 与 code cache 安全测试。顺带修复 AST 门禁缓存绕过、会话 CAS 静默失败、缓存泄漏与动画源回收遗漏；优化设置页懒建、主题探测、日志 formatter、插件编译缓存及 renderer 回收。

### 🐛 问题修复 (Bug Fixes)
- **触控板像素直通与滚动期动画降载** (`app/utils/scroll_tuning.py` · `app/widgets/card_viewers.py` · `message_card.py`): Qt5 `QAbstractSlider::wheelEvent` 只认 angleDelta，pixelDelta 被整段丢弃（离屏实测 pixelDelta=-10 连发 6 次滚动条只走 0~1px，mac 触控板发涩根因）。pixelDelta 非空时按像素 1:1 setValue，细分 angleDelta 按 120→step×lines 折算并保留小数残差；新增 `scroll_wheel_to` 统一转发入口（直调 `area.wheelEvent` 会绕过 viewport 过滤器）；短过渡 QTimer 改懒创建，`smooth_ms=0` 的滚动区不再常驻；滚动活跃 120ms 内跳过装饰动画帧。测试 `tests/utils/test_scroll_tuning.py` 9 例（修复前 0px / 修复后 60px）。
- **重建卡首报补偿改用稳定布局偏移** (`app/widgets/message_card.py` · `app/main_widget.py`): 虚拟滚动重建卡片时首报 mapTo 在布局未传播时读到 y=0，方向误判成「上方」把 value 拽走 120~300px。新增 `_layout_offset_before` 按插入位置前累计高度一次性判定，写入一次性令牌 `_rebuild_above_px`，消费后清除恢复常规几何判定；纯 Qt 渲染器高度同步落定，首报即解除占位钉死。回归 `tests/widgets/test_rebuild_scroll_compensation.py`。
- **滚动输入识别与 Mac 删除快捷键** (`app/utils/scroll_tuning.py` · `app/main_widget.py` · `plugins/file-tree/ui/tree_widget.py`): 滚动接管器新增输入回调，覆盖卡片转发滚轮，避免用户滚动状态漏判导致视口被拽回底部；file-tree 支持 Delete、Backspace+Cmd/Ctrl 删除，排除 Shift+Backspace 误触。附记忆压缩/注入优先级/项目记忆预算测试。
- **子智能体 400 MissingSessionID** (`app/core/workers/subagent_worker.py` · `app/main_widget.py`): 斜杠命令派发路径 `_execute_subagent_task` 未传 session_id，空会话标识让 `resolve_extra_headers` 跳过 `x-opencode-session`，OpenCode Zen/Go 首轮即 400。派发时锁定当前会话 ID，worker 新增 `_request_session_id` 缺失时以 task_id 兜底（覆盖插件经 `subagent.run` 自行派发路径）。测试 `tests/core/test_subagent_session_header_fallback.py` 4 例。
- **多标签页会话串台** (`app/utils/history_manager.py` · `app/main_widget.py` · `app/widgets/ui_helpers.py`): HistoryManager 新增 `_history_lock`(RLock)，结构变更持锁；新增 `update_session_by_id` 按 session_id 重新定位，避免下标漂移误写他条记录；三处保存路径以 `session.session_id` 为权威，缓存 id 不一致时告警并纠正。回归覆盖下标漂移、并发插入、多线程交叉写入。
- **切主题后已开标签页聊天区背景不刷新** (`app/main_widget.py`): 批量刷新路径 `_apply_runtime_ui_settings` 颜色块补调 `apply_chat_surface_opaque`（与 `refresh_theme` 两处缺一不可），源码级测试锁定两条路径。
- **Artifact 头部 hover 背景解析** (`plugins/artifacts-manager/ui/artifact_panel.py`): `QColor(Colors.HOVER_BG)` 换 `parse_color`，修复主题色为 rgba 字符串时 alpha 丢失。

### 🔧 其他 (Chores & Build)
- 版本号升至 v0.7.6（`pyproject.toml` / `app/utils/config.py` / `dist/installer.iss` / `README.md`）。

### ✨ 新功能 (New Features)
- **历史会话首屏渐进渲染 (History First Paint)** (`app/widgets/message_card.py` · `app/main_widget.py` · `app/core/history_core.py`): 新增 `HistoryFirstPaintGate` 管理历史会话首屏展示，确保加载期间无缝体验；集成主题变化与会话状态处理；取消切换会话时的前次加载；归档流程直接调用新会话归档方法；移除过时测试并更新现有测试；覆盖欢迎卡与长短会话场景。
- **Tab 管理器动画与尺寸过渡** (`app/widgets/tab_manager.py` · `_DockSideWrapper`): 卡片动画期间禁用最小尺寸提示；左侧卡片区域平滑宽度过渡；改进面板展开/折叠体验。
- **Backdrop 检测扩展 window 区域与视频背景** (`app/main_widget.py` · chat theme): backdrop 检测逻辑纳入 window 区域并支持视频背景。
- **SQL 查询优化与会话计数** (`app/core/store/session_repository.py`): 优化 SQL 查询与会话计数逻辑；新增项目查询单元测试。
- **统一消息注入 OpenAIChatWorker** (`app/core/workers/chat_worker.py`): 所有流统一消息注入；新增消息处理回归测试。
- **UI 能力与动画处理增强** (`app/main_widget.py`): 增强 UI 能力与动画处理；新增上下文管理与内存测试。
- **SlideTabAnimator 动画稳定性** (`app/widgets/slide_tab_animator.py`): 增强动画处理与稳定性；新增可见文本节奏与内存性能测试。
- **参数化 compact stream geometry 测试** (`tests/...`): 参数化 `test_compact_stream_geometry` 覆盖折叠行为；改进元素测量逻辑。

### 🐛 问题修复 (Bug Fixes)
- **骨架缓存版本更新与图表占位动画** (`app/...`): 更新骨架缓存版本并改进图表占位动画。
- **聊天容器尺寸策略调整** (`app/widgets/...`): 调整聊天容器尺寸策略改善布局处理。
- **聊天工具与 Tab 管理器 resize 处理** (`app/widgets/...`): 改进 resize 处理。
- **工作台拖动与窗口状态切换聊天卡片闪空** (`app/main_widget.py` · `message_card.py`): 修复拖动与状态切换时聊天卡片闪空。

### ♻️ 代码重构 (Refactoring)
- **代码结构重构** (`app/`): 重构代码结构提升可读性与可维护性。

### 🔄 其他变更 (Other Changes)
- **UI 测试覆盖**: 新增 user bubble viewport edge、workbench drag pixels、history first paint 测试套件。
- **消息卡片底部面板折叠动效与键盘交互优化** (`app/widgets/message_card.py`): 优化折叠动效与键盘交互。
- **首批正文出字节奏与工具完成框原位过渡优化** (`app/...`): 优化出字节奏与完成框过渡。
- **综合测试覆盖**: 新增 token estimation、rendering、UI behavior 测试。

### 🔧 其他 (Chores & Build)
- 版本号升至 v0.7.6（重新发布 #2）（`pyproject.toml` / `app/utils/config.py` / `dist/installer.iss` / `README.md`）。



自 v0.7.4 以来的变更 | 提交数：17 · 文件变更：95 · +8706/-748 | 贡献者：drifox-bot, mading

### ✨ 新功能 (New Features)

- **文件树全局面板 + 引用到输入框** (`plugins/file-tree/ui/global_preview.py` · `preview.py` · `quote.py` · `cards.py` · `.drifox-plugin/plugin.json` 0.7.0): 新增遮罩式非模态 `GlobalPreviewDialog`，图片与文本共用同一面板（同一时刻只留一个，切换与卸载时释放）；`_ImageView` 支持滚轮/键盘缩放与拖拽平移并实时显示缩放百分比；树右键与预览区右键统一菜单（预览 / 全局预览 / 引用到输入框 / 复制路径 / 用默认程序打开 / 重新加载），引用把文件路径或选中文字（带行号）写进对话输入框；插件接管主程序里工具卡文件地址的点击预览。踩坑记录：`QAction.triggered(bool)` 会把 checked 当实参覆盖 lambda 默认参数，必须用 `lambda *_, p=item_path` 吃掉，否则动作静默失灵。
- **安全模式（`--safe-mode`）** (`app/utils/safe_mode.py` · `app/plugins/managers/plugin_manager.py` · `app/plugins/loaders/_roots.py` · `app/tray_manager.py` · `app/utils/app_restart.py`): 只加载系统插件，跳过用户插件目录与 Claude 插件缓存；扫描根 / 热重载 / 插件工具预加载 / 全局 hooks / `plugin_host_service` 五处统一收口，热更新也不得把用户插件重新拉回来。安全模式既不读也不写发现缓存——缓存 key 只含磁盘目录签名、与加载范围无关，落盘后正常启动会命中「仅 system」缓存并丢用户插件。测试：`tests/plugins/test_safe_mode_plugin_loading.py`。
- **session.send 支持 window_id 定向** (`app/plugins/capabilities/providers/tool_core.py` · `app/core/workers/chat_worker.py` · `subagent_worker.py` · `plugins/system-handoff/hooks/auto_compact_trigger.py` · `inject_handoff.py`): chat_worker / subagent_worker 在 hook context 里注入 `window_id`（hook 内 `caps_for` 无 ctx 会回落到活跃窗口），`send()` 新增 `window_id` 参数按 id 解析目标窗口。修掉交接文档多窗口串窗：A 窗口超阈值、补写提示被发进用户正看的 B 窗口。`auto_compact_trigger` 另加磁盘防重入标记（`plugin_data/system-handoff/active/<key>.json`，key=`session_id`，缺失退窗口 id），并明确子智能体不参与交接。测试：`tests/plugins/test_session_send_window_targeting.py` 4 例、`test_handoff_plugin_hooks.py` 11 例。
- **Timer 队列任务等窗口空闲再发** (`plugins/system-timer/ui/scheduler.py`): queue 模式先探测目标窗口是否在途（engine 真实状态优先，回退 UI 标志与延迟发送计数），忙则本 tick 不消耗任务（`firing` 复位、`fire_at` 保持到期），下个 tick 再看。原行为下主程序 drain 是 while 循环，同批多条 send 从第二条起撞上 engine 已流式 → 回滚 UI 并降级为 interject，表现为「后几条定时被并进上一轮回答」。skip / hook 语义不变。
- **记忆系统成本口径与分区配额角标** (`plugins/assistant_hub/assistant_manager.py` · `core/memory/entries.py` · `view.py` · `prompts.py` · `tools/memory_tools.py` · `ui/sections.py`): 条目成本统一按「正文 + 行头 id」口径计（id 剥离后再算），`memory_read(scope=sections)` 只报真正装不下的区——某区超自己平分额度但同侧池仍有余量时不报警，不逼模型删条目；分区 chip 底部新增「已用 / 配额 字」角标，超配额转红，滑杆拖动只改文案不重建卡片；prompts 增补四条记忆自检规则（一题一条 / 一事实一处 / 同区不重复 / 禁标签与事实描述）。
- **外观页动效逃生口「始终播放动效」** (`app/utils/design_tokens.py` · `app/utils/config.py` · `app/widgets/cards/settings/llm_settings_card.py`): 新增 `UI.MotionAlwaysOn`（默认 False = 尊重系统辅助功能偏好）。系统「减少动态效果」常被优化工具/精简镜像改成关闭，用户看不到任何过渡动画时需要显式开关；开启后 `motion_enabled()` 不查系统开关直接返回 True（状态反馈保留、只去运动过程），系统检测结果进程内缓存一次。
- **主题音乐设置卡** (`app/widgets/cards/settings/theme_music_card.py` · `llm_settings_card.py`): 外观页新增音乐卡（无音乐的主题整卡隐藏），展开可看歌单、单曲开关与当前播放；音量配置项级监听，配置文件与云同步改动都能同步到播放器。同时修掉「拖动音量顺手展开/收起卡片」：qfluentwidgets `HeaderSettingCard` 对任何 MouseButtonRelease 都点 `expandButton`，新增 `_HeaderSlider` 补齐 press/move/release 的 `accept()`，并给 handle 装 release 事件过滤器。

### ⚡ 性能优化 (Performance)

- **项目笔记 git 采集签名短路** (`plugins/assistant_hub/hooks/project_notes.py`): 本机实测 `git --version` 1030ms、`git status --porcelain -uall` 4683ms、4 条并发墙钟 4951ms，且每次用户发送都付一次（原只有 5s TTL，两条消息间隔超 5s 就白跑）。改为先取工作树签名（4 次 stat ≈ 0.1ms，零子进程，支持 linked worktree 的 `gitdir:` 指针），签名一致直接复用上次结果；叠加 30s 工作树 TTL、300s HEAD 侧 TTL 与 5s 失败退避，纯内容修改最迟 30s 内反映，`git add`/新建文件走签名变化立即反映。
- **git worktree 零子进程探测** (`app/utils/git_worktree.py` · `app/utils/thread_guard.py` · `app/widgets/webview_pool.py` · `plugins/worktree-manager/`): 新增纯文件探测（读 `.git` 目录/文件与 `gitdir:` 内容，不起 git 进程），`DRIFOX_PURE_FILE_GIT` 环境变量可切回旧路径；缓存按新检测方式失效；`WebViewPool` 空闲回收延迟 60s → 180s；`_CodeView` 主题应用提前返回，避免无意义的 `setStyleSheet` 重刷。测试：`tests/widgets/test_file_tree_theme_early_return.py`。
- **命令源签名短路 + 探针基建** (`app/core/commands/builtin_commands.py` · `app/core/infra/telemetry/perf_probe.py` · `benchmarks/` · `main.py`): `reload_all_commands(only_if_changed=True)` 按（路径 + mtime）签名短路，加载历史会话不再每次全量重解析 60+ .md（实测 30~150ms 白花在主线程），插件装载/热重载路径保持默认全量；新增 `DRIFOX_PERF_PROBE=1` 单一开关的轻量探针（启动分段耗时写 JSONL，内存采样需 `DRIFOX_PERF_PROBE_MEM=1`，关闭态不开线程不建目录）与 `benchmarks/` 启动/操作基准及探针运行器。

### 🐛 Bug 修复 (Bug Fixes)

- **打包版诊断探针门卫收口** (`app/core/infra/telemetry/perf_jsonl.py` · `app/utils/_startup_probe.py` · `tests/core/test_packaged_probe_gate.py`): 两处各自加 `packaged()` 硬门（`sys.frozen` / `sys._MEIPASS` 为真即恒 False），环境变量撬不开。`perf_jsonl.env_flag` 一处覆盖 CPU / GC / HANDLE / GOVERNOR / RENDER / WATCHDOG_JSONL / EL_METRICS，`_startup_probe` 的 mark / dump / faulthandler / `DRIFOX_STARTUP_PROBE_EXIT_MS` 全部挂在 `_ENABLED` 上。测试 5 例。
- **历史卡片列表被压扁、滚轮失效** (`plugins/history-manager/ui/history_card.py`): `QScrollArea(widgetResizable)` 只在 resize / 布局请求时按 `qSmartMinSize` 结算一次内容尺寸，页面若在「未显示 / 尺寸未结算」阶段完成分批渲染，内容就停在 viewport 高，之后最小高度涨上去不再结算 → 几十个条目被等比压到十几像素、滚动条 range 恒 0（实测 content=826 / minimumSizeHint=1546 / range=0..0，条目 45px → 19px）。新增 `_ensure_content_fits()`：把内容最小高度显式钉到布局最小高度一拍触发重结算，下一拍放开临时 min。
- **模型列表右键「移除所选」点了没反应** (`app/widgets/model_list_edit_dialog.py` · `tests/widgets/test_model_list_editor_batch.py`): `QAction.triggered(bool)` 直接连 `_remove_names(names)`，`False` 被当名字列表传入 → `TypeError: 'bool' object is not iterable`，被 excepthook 记日志后吞掉。改为 `lambda: self._remove_names(names)`；回归测试走真实 `act.trigger()` 而非直接调槽。
- **只读 bash 命令不再触发收尾** (`plugins/system-hooks/hooks/stop_guidance.py`): 按 `;` `|` `&&` 与换行分段判定，首命令命中白名单（ls/cat/grep/head/git status 等）且无重定向与命令替换才算只读；任一写命令照旧打标，拿不准一律返回 False（宁可多提醒也不漏收尾）。
- **WebEngine 重建期视口跳动** (`app/widgets/message_card.py` · `app/widgets/card_render_core.py`): 重建前记录卡片总高与 viewer 之外的固定开销，新 viewer 初始约 40px 时 pin 住卡片高度，避免长回复数千 px 高度瞬间塌陷、滚动 value 被钳制后视口跳动数百 ms；先断 viewer 信号再销毁，防延迟信号打到新 viewer 或已删控件。另加渲染通道 reason 打点（`DRIFOX_RENDER_REASON=1` 转 INFO），用于排查「这张卡为什么走了 WebEngine」。
- **初始化未完成即关窗** (`app/main_widget.py`): `_initialization_in_progress` 为真时只跳过「保存会话 + 后台 finalize」并停掉延迟队列，信号断开 / `backend.cleanup` / 缓存释放照原流程，避免依赖尚未就绪的 backend 状态。
- **会话内容指纹降级路径口径** (`app/core/store/session_repository.py`): 极端结构（depth>6 / nodes>2000）原按 `str(val)[:1024]` **字符**截断，与 UTF-8 字节口径不等价（1024 字节 ≈ 341 个汉字）。改为 3KB 以内整串 blake2b（零碰撞），更长取长度 + 头/中/尾各 1KB 哈希，只有三窗与长度都相同才可能漏判，取向保持「宁可多写一次」。

### 🔧 其他 (Chores & Build)

- **测试沉淀与迁移工具** (`tests/widgets/test_tab_no_geometry_memory.py` · `test_team_arrange_count.py` · `tools/perf/migrate_base64_vision.py` · `vision_scan_common.py`): 窗口几何持久化改为显式「不记忆」断言（旧 `test_tab_geometry_roundtrip.py` 删除），覆盖 `_pending_arrange_count` 异常路径的减计数与重排；新增 base64 内嵌图片迁 CAS 文件引用的迁移工具（含安全校验与备份），扫描器同时支持全文与块级统计。
- **marketplace.json 自动重生成** (`marketplace.json`): 由 GitHub Actions 按各插件 `plugin.json` 同步，`[skip ci]`。
- 版本号升至 v0.7.5（`pyproject.toml` / `app/utils/config.py` / `dist/installer.iss` / `README.md`）。

## [v0.7.4] - 2026-11-18 (重新发布 #3)

自 v0.7.3 以来的变更 | 提交数：132 · 文件变更：299 · +24555/-6114 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)

- **文件树快捷预览：树下方常驻预览面板** (`plugins/file-tree/ui/cards.py` · `plugins/file-tree/ui/preview.py`): 树页顶栏新增眼睛按钮，开启后树下方展开快捷预览面板（可拖拽分隔条调高度），选中文件即渲染文本（语法高亮 + 行号）或图片（自适应缩放），不必双击进入全屏预览页；选中变化 120ms 防抖合并加载（连按方向键只加载最后一屏），目录 / 不支持类型给一行说明，磁盘变更（watcher）自动重读当前文件，进全屏预览时面板让位、返回时恢复高度与内容，换项目清空。复用 `FilePreviewPage` 渲染链路（新增 `set_header_visible`），面板自身不持有选中状态；分隔条贯穿整宽（不留左右缩进），鼠标悬停延迟点亮。
- **splitter 角点联动 + 悬浮延迟高亮（VSCode 式）** (`app/widgets/splitter_corners.py` · `app/widgets/tab_manager_window.py`): 新增全局 `SplitterCornerController`（QApplication 级事件过滤器，只在 `QSplitterHandle` 上工作）：横向与纵向 splitter 的 handle 几何交叉处构成角点，悬停变对角光标、按住拖动可同时调整两个 splitter 的尺寸（以拖动起点为基准不漂移，受窗格最小尺寸约束）；handle 悬停 140ms 才点亮（动态属性 `splitterHot`，移出立即熄灭），避免鼠标快速划过时分割线闪蓝；角点光标按两条线的相对位置取 nwse / nesw 对角箭头（与 VSCode 一致）。主程序 dockSplitter / sidebarSplitter / chatVsplitter 与插件里的 splitter 一并生效（无需逐个注册）；样式改为 `QSplitterHandle[splitterHot="true"]` 属性选择器，handle 样式仍下沉到自身（不触发 splitter 子树 repolish）。测试：`tests/widgets/test_splitter_corners.py` 5 例（双向角点识别 / 容器留白内仍命中 / 双轴拖动与回拖不漂移 / 最小尺寸约束 / 热态属性开关）。
- **工作台插件页无缝填充** (`app/widgets/workbench_panel.py` · `app/widgets/tab_manager_window.py`): 去掉工作台面板与 `#workbenchFrame` 的内边距（原 `10/8/8/8` 与 `6` 两层叠加），插件页内容直接贴圆角边框；边距只保留给顶部页签条自身，避免页签贴边。frame 的 min/max 宽补偿暂保持原值（多出的 12px 只放宽上限，不影响贴边）。

### 🔧 行为调整 (Changed)

- **团队外部消息统一经 leader** (`plugins/system-team/tools/team_tools.py` · `team_send_message`): 非成员窗口（发送方标识 user）的任何消息不再直投内部成员——单发成员自动改投 leader 邮箱（正文标注原目标与原目标清单），由 leader 转交/分发；发给 leader 本身仍直投（leader 即外部入口）；群发（数组/`*`）整体打包一封改投 leader；团队未登记 leader 时回退直投并提示（避免外部消息死路）。团队内部成员间自由交流不受限。schema description 同步新语义。测试：`tests/core/test_team_external_route.py` 6 例（改投/直投/群发改投/内部直发/无 leader 回退/未知目标）。

### 🐛 Bug 修复 (Bug Fixes)

- **主题切换崩溃（NameError: self 未定义）** (`app/main_widget.py` · `tests/widgets/test_main_widget_smoke.py`): `_execute_batched_theme_refresh` 是 `@classmethod`，b8f685db 在其中插入 `self._snapshot_theme_transition()` → 每次切主题抛 `NameError: name 'self' is not defined`，且异常点在 `Colors.refresh()` 之前，整条批量刷新链（配色 / setTheme / EV 派发 / 逐窗刷样式）全部跳过，表现为切主题无反应并刷 traceback。改为遍历 `window_registry.alive_window_instances()`、按顶层窗口去重后逐实例调用快照（Tab 模式下多窗口共享同一顶层，去重防同一 top 重复 grab 叠多层遮罩），整体 try 包裹保证快照失败不阻塞主题切换。测试：`test_no_self_in_class_and_static_methods` AST 守卫，扫描类内全部 `@classmethod`/`@staticmethod` 体内的 `self` 引用。
- **历史卡片打开卡顿修复：team_run_id 缺索引 + 删除废弃 canvas_id 迁移** (`app/core/store/session_store.py` · `tests/core/test_session_team_index.py`): 打开历史会话卡片时主线程阻塞 544ms（MainThreadWatchdog），栈停在 `get_team_first_question_candidates` 的 `fetchall`。根因：sessions 表只有 updated_at / project 索引，团队首问候选查询 `WHERE team_run_id = ? ORDER BY updated_at DESC` 退化为全表扫描（EXPLAIN: `SCAN sessions USING INDEX idx_updated`）——实测 527MB / 2607 行库单次 15.7ms，卡片为 122 个团队 run 逐个查询（N+1）合计 1779ms。补 `(team_run_id, updated_at DESC)` 复合索引后同一循环 4.3ms（真实库 8.3ms），查询计划转 `SEARCH`，`get_by_team_run_id` 同受益。同时按「不再迁移」决定删除 canvas_id 列迁移（该列 2026-05 起已从建表移除；其 DROP+重建表路径既丢索引又漏团队列，留着只会制造特例）。测试：`tests/core/test_session_team_index.py` 2 例（新库存在 idx_team_run / 首问候选查询计划命中该索引而非 SCAN）。
- **Anthropic 提示缓存命中率恒为 0 修复** (`plugins/system-transports/transports/anthropic_messages.py` · `app/core/workers/protocol_dispatch.py`): Anthropic 前缀缓存是 opt-in——请求里没有 `cache_control` 断点，服务端既不写也不读，命中率必然 0，而此前全仓无一处发送该字段（新增的 automatic caching 仍要求顶层有一个 `cache_control`）。现按官方推荐在位阶最低的两处挂断点：`tools` 末项（覆盖整段工具定义，system 每轮变动时这一段仍命中）与最后一条消息的最后一个非空 content block（覆盖 tools+system+历史，多轮逐轮累积），断点数 ≤2（官方上限 4）；无 tools 有 system 时退化为 system 单块断点（system 须为块数组才挂得上）。端点拒绝该字段（400 且报错点名 `cache_control`）时自动剥除断点重发一次并告警，不因中转不支持而失败；模型配置写 `提示缓存=false` 可永久关闭（缺省开启）。协议分派补一条兜底：`认证方式=anthropic` 的配置改走原生 `anthropic_messages` 通道（此前落到默认 `openai_chat`，OpenAI 兼容层没有该字段的位置），优先级低于「协议入口」手选与 adapter 声明。新增 `[AnthropicCache]` DEBUG 打点（断点数 + usage 的 prompt/read/write），用于区分「代码没发断点」与「渠道吞了断点」。测试：`tests/plugins/test_anthropic_messages_transport.py` 补 7 例，新建 `tests/core/test_protocol_dispatch.py` 6 例。

- **通用弹框长文本上下被裁切修复** (`app/widgets/common_dialogs.py`): ConfirmDialog / SingleInputDialog / InfoDialog / ChoiceDialog 的内容自适应原先只靠 `adjustSize()`，而含 wordWrap 文本的 widget 其 `sizeHint` 高度按「理想宽度」换行估算——理想宽度超过 `maximumSize` 被截短后，同一段文本实际需要更高的高度（「加载团队模板」确认框：sizeHint 按宽 647 估内容高 85px，实际宽 600 需 129px），layout 把内容 label 压缩后文字垂直溢出、首行/末行各露半截字。新增模块级 `_fit_dialog_widget`：`adjustSize()` 后按截短后的实际宽度用 `heightForWidth` 重求高度再 `resize`，四处调用点统一替换；短文本场景仍按 `DEFAULT_HEIGHT` 保底不膨胀。测试：`tests/widgets/test_common_dialogs.py` 新增 4 例（长文本不裁 / 高度按内容撑开 / 短文本保底 / InfoDialog 长文本不裁）。

### ✨ 新功能 (New Features) (重新发布 #2 追加)

- **模型列表编辑器重做：表头排序 + 多选批量启停 + 元信息行合并** (`app/widgets/model_list_edit_dialog.py` · `tests/widgets/test_model_list_editor_batch.py`): 列头可点排序（名称 / 启用态 / 四个价格列，同列切换升降、换列重置升序，当前列箭头以 accent 色高亮；无价格项恒垫底），排序直接改变 listWidget 实际顺序 → `get_models()` 即新序 → 保存落盘。行选择改多选（Ctrl 点选 / Shift 范围 / Ctrl+A 全选），右键菜单批量启用/禁用，一次性改关闭集并逐行同步开关态而不重建列表；正按启用态排序时顺序同步跟随。能力胶囊从原 313px 固定列下移到行内元信息行（上下文灰字 + 胶囊 + 铅笔，左对齐串成一行），名称列拿回全宽，行高按实测自然高改 62。测试 232 行（批量启停 / 价格与名称排序 / 启用态筛选）。

### 🐛 问题修复 (Bug Fixes) (重新发布 #2 追加)

- **归档项目下次启动以 0 会话空壳复活** (`app/core/store/session_store.py` · `tests/core/test_session_extras.py`): `force_cleanup_project` 只清 `sessions` / `project_workdir` 两张 UNION 源表，而 `ProjectWorkdirRepository._migrate_from_key_documents` 每次启动首次 `ensure_table` 会把 `key_documents.is_working_dir=1` 的行回灌进 `project_workdir`，被归档的项目随即复活。现同步清 `key_documents`（仅 `is_working_dir=1` 行，极老库缺表则跳过不拖垮整体清理）与级联子表 `session_msg_extras`。测试覆盖归档后不留残留、老库缺表降级、非工作目录行不受影响。
- **内存滞留多处清理** (`app/core/workers/chat_worker.py` · `app/core/conversation/message_content.py` · `app/core/conversation/chat_session.py` · `app/widgets/scene_layer.py` · `app/utils/utils.py`): ① vision 图像注入前先把 data URI 落盘为 `image_ref`，失败降级保留原块，消除 base64 在 API 请求缓存副本里的长驻（内嵌 data:image 实测 20.5MB 级）；② consolidate 投影新增 `invalidate_consolidate_cache` 登记失效列表，ChatSession 替换/释放消息时各线程下次入口自清 TLS 旧投影（登记表容量封顶，超限任意挤出）；③ `SceneLayer.apply_config` 切 None / 纯色壁纸时立即 clear 进程级位图缓存组（最高约省 254MB）；④ `clear_todo_list` 改为一次性销毁旧面板、subagent executor finished 后自动 `deleteLater`、hover 预览定时器挂到 overlay 父对象；⑤ `get_app_data_dir` 拆到 `app/utils/app_paths.py` 纯路径模块，避免无 GUI 场景（core.store）被拉起 AppKit（+134MB → +25MB RSS），全仓调用点与测试同步迁移。测试：T8/T17 vision 注入持久化 / TLS 失效登记 / run_id 裁剪。
- **team_manager run_id 映射无界增长** (`app/core/team/team_manager.py` · `tests/core/test_team_run_mapping_prune.py`): run_id 三层映射（templates / projects / workdirs）新增按 keep 集合（成员 ∪ 顶层 ∪ 本次写入）裁剪，封顶 32 条，裁剪在写入之后执行保证本次记录不被误删。
- **流式卡已贴底却停止自动跟随** (`app/widgets/card_render_core.py` · `app/widgets/card_viewers.py` · `tests/widgets/test_stream_bottom_follow_release.py`): 骨架 JS +1（v87）。根因是内容在 scroll 事件派发前增长，`atBottom` 判定失真后跟随标志被误置为「上滚阅读」并永久卡住。现 `scroll` 监听只认上滚方向置位、下滚记录本次可滚基准并连续数帧检测贴底解封、自动置底前按几何自愈、内层标志翻转即时上报、复用清理复位容器 expando。回退路径：`_SKELETON_CACHE_VERSION` 递增使旧缓存失效。
- **正文工具块只剩标题行（懒加载误用）** (`app/widgets/render/block_render.py`): `lazy_body` 的前提是「用户看不见」（折叠区 / 历史卡），但 `keep_in_content` 的工具块归正文，构造出来立刻可见，懒化后 body 永远等不到「展开工具区」那次注入。改为仅当 `_tool_home(block, ctx) != HOME_CONTENT` 时才懒化。
- **原生滚动条切换后永久隐藏（侧边栏自定义插件区 / tab 列表滚动条消失）** (`app/utils/scroll_tuning.py` · `app/widgets/tab_panel.py` · `tests/widgets/test_scroll_native_bar_policy.py`): `SmoothScrollDelegate.__init__` 用实例属性劫持了 `setVerticalScrollBarPolicy`（内部强制 AlwaysOff，只联动已隐藏的 qfw 悬浮条），调用点随后任何一次 `AsNeeded` 都会把原生条打回永久隐藏。现切换时 `delattr` 恢复类方法，policy setter 回到原生语义；自定义插件区滚动条改 `AlwaysOn` 恒占位，避免条出现/消失导致 viewport 宽度跳变 8px（用户感知为「横向移动的滚轮」）。
- **顶栏与对话列表左右边距不齐** (`app/widgets/tab_panel.py`): 顶栏右内边距 4（叠 handle 4 = 8px，比左 10px 窄 2px）改 6 与左同拍；列表右 2 改 6，行块右缘与左侧留白一致，去掉「列表外部 pad 太多」的观感。
- **Gemini 收 OpenAI 专有参数整请求 400** (`plugins/system-providers/providers/gemini.py` · `plugins/system-transports/transports/openai_chat.py` · `app/core/workers/chat_worker.py`): Gemini 原生 `generateContent` 无 penalty 概念，OpenAI 兼容层把未知字段透传给 protobuf 解析，返回 `Unknown name ... Cannot find field` 并拒掉整个请求（连正常内容一起）。现在 provider 插件在 `capabilities.unsupported_params` 声明不收的字段（Gemini 声明 `frequency_penalty` / `presence_penalty`），transport 通用剔除，不按 provider 硬编码；worker 新增该错误分类，且判定排在「参数过长」之前——其文案含 `Invalid JSON payload`，会被 payload 关键词误捕成参数过大，把用户引向「拆工具参数」的错误方向。测试：`test_gemini_provider_unsupported_params` / `test_openai_chat_transport` / `test_bad_request_error_classification`。

### ⚡ 性能优化 (Performance) (重新发布 #2 追加)

- **会话重载首屏上下文快照移出主线程** (`app/main_widget.py` · `tests/widgets/test_reload_ctx_async.py`): `_restore_meta_from_batch` 首次计算（`project_for_ui` 8 层 tier + 全量 token 估算）长会话实测 500ms+ 阻塞首帧，栈落在 MainThreadWatchdog。现丢共享线程池后台算，结果经 `_reload_ctx_ready` 信号（gen / sid 双校验）回主线程回填缓存并补刷可见 assistant 卡；同会话任务单飞不重复派发，本次渲染先不显示 total（不显示假值），离屏卡由回收重建路径自然带 total。

### 🔧 其他 (Chores & Build) (重新发布 #2 追加)

- `uv.lock` 依赖锁定同步刷新（2556 行）。

### ✨ 新功能 (New Features) (重新发布 #3 追加)

- **全局记忆事件化（v2 存储）** (`plugins/assistant_hub/core/memory/entries.py` · `tests/plugins/assistant_hub/test_memory_entries.py`): 全局记忆从「整篇 markdown 覆盖写」改为按条目追加事件日志：`entries/journal/<device>.jsonl` 逐设备落盘，`snapshot.jsonl` 存压缩基线，`legacy.jsonl` 保存迁移时无法归类的原始段落；条目 ID 用 `m` + 6 位 Crockford 字母表（`0123456789abcdefghjkmnpqrstvwxyz`），字段含 section/text/origin/source/rev/pinned/last_used_at/use_count；设备标识放在同步目录之外（避免两台设备共写一个 journal）；每路径一把线程锁，写盘走 tmp + `os.replace` 原子替换。支持 update/delete/merge/move/pin 五类事件，put 保留旧版本进 `versions`（superseded 不丢），`replay` = snapshot 覆盖 + 跳过已覆盖 seq，坏行容忍跳过。事件压缩 `compact()` 把当前状态落成快照后只保留最近 7 天 journal（时间解析失败的行一律保留）。跨设备并发写同一 id 且 updated_at 落在 24 小时窗口内自动标 `conflict`；`active_entries()` 按 pinned + updated_at 排序输出。
- **记忆工具条目级操作与视图渲染** (`plugins/assistant_hub/tools/memory_tools.py` · `plugins/assistant_hub/core/memory/view.py` · `tests/plugins/assistant_hub/test_memory_tools_contract.py`): `memory_write` 新增 id 模式——update 按 id 生成新版本（旧版进 versions）、merge 多源合一条、plan 批量补丁先在内存态校验全部 op 全通过才逐条落盘、delete 软删可恢复；`render_markdown()` 输出带生成标记与条目 id 的阅读视图，跳过空分区、隐藏已删/已 superseded 条目、单列历史遗留段；`pack_injection()` 按分区配额装**整条**，装不下整条不进、绝不裁剪半条，并报告全部 omitted 条目。`diff_replace()` 把整篇文本与现有条目做文本匹配（保留/新增/软删），不做隐式物理删除。说明书 prompt 同步改为条目语义（不再要求整篇替换）。
- **全局记忆读路径切事件视图并自动迁移** (`plugins/assistant_hub/assistant_manager.py` · `plugins/assistant_hub/core/memory/migrate.py` · `tests/plugins/assistant_hub/test_memory_write_v2.py`): 首次读取触发 v1 MEMORY.md → v2 事件的幂等迁移，解析失败或无法归入既有分区的段落整段进 `_legacy`，保留原文不参与注入与配额；阅读视图落盘 MEMORY.md 供人工查看，检测到用户手改时先导入事件再覆盖，不丢内容；清除记忆同时清事件层与项目目录（清除前强制快照可恢复），快照恢复把内容重新导入事件；分区改名搬运条目。记忆版本指纹改用 journal + snapshot 内容摘要（任一事件变化即变，与视图渲染无关），project 记忆仍用文件 stat。
- **`file.open` 能力与 file-tree 工作台兜底** (`app/plugins/capabilities/catalog.py` · `app/plugins/capabilities/providers/ui_core.py` · `plugins/file-tree/ui/__init__.py` · `tests/plugins/test_capability_file_open.py`): 新增 `file.open` 能力（catalog 92→93 项，medium 风险，`value_style="value"`）：提供方 `_file_open` 门面暴露 `open/register_opener/unregister_opener/openers`，`register_file_opener` 按 `declared_allows` 做授权门控（未声明全放行、声明了按清单、校验异常按最严拒绝），`window.workbench` 增加 `page(key)`；file-tree 与 artifacts-manager 在 manifest 声明该能力，成果区双击/菜单改走 `caps_for`，宿主未注册 opener 时降级 `QDesktopServices`。file-tree 另加宿主注册表兜底：拿不到 v2 service 时回退 `_HOST_REGISTRY` 查 workbench 页，避免「装了插件但没有工作台入口」。
- **成果栏折叠态单行画廊** (`plugins/artifacts-manager/ui/artifact_panel.py` · `docs/superpowers/specs/2026-11-19-artifact-gallery-design.md`): 折叠态由列表改为 `QFrame#artifactStripCard` 单行画廊（64px 高缩略图 + 可选摘要行），槽位按容器宽度计算（放不下才把最后一格让给 `+N`，只计图片，点击进完整列表），非图片走「另有 N 个文件」摘要行；缩略图按尺寸分缓存 key（拉小图放大不再互相污染），折叠/展开两条队列分帧解码（每拍一张，4K PNG 不卡 UI），`resizeEvent` 只在槽位数变化时重建；类型徽标改 `IMG/VID/HTML/TXT/FILE` + 人类可读名，拖拽导出优先用 64×48 具名 pixmap（避免 `row.grab()` 直角/透明角黑边）。

### 🐛 问题修复 (Bug Fixes) (重新发布 #3 追加)

- **成果栏画廊三连修：抖动、留白与块宽** (`plugins/artifacts-manager/ui/artifact_panel.py` · `tests/plugins/test_artifacts_manager.py`): ① 展开动画从 0 起步、折叠收到 0 才切画廊，`maximumHeight` 只钳 height 不钳 `sizeHint`，第一帧宿主就把卡片拉到全高（标题先跳后动画）；现以画廊占高作动画起终点做等高交接，动画中手算 `sizeHint`（`header + spacing + 钳后列表高`），宿主补偿取 `max(sizeHint, height)`，reduced-motion 直落终值。② 固定 112/72 块宽在竖图/横图上留白明显，新增 `_strip_thumb_width()` 按 `QImageReader.size()` 元数据算宽（32~160 限幅，不解码）。③ 槽位上限 3→12 并降级为病态超宽兜底，可见数改由宽度决定；列表容器改 `QFrame#artifactListCard` 与画廊共用卡片样式，`maximumHeight` 补间 + 逐帧 `_emit_height_chain()` 让宿主跟随。④ 折叠态统一 64 方格、`KeepAspectRatioByExpanding` + 居中裁 + `QPainterPath` 自绘圆角（QSS 不裁 pixmap），解码按 DPR 乘目标尺寸；边框在合成底对比 <1.5 时按明暗递进最多 40 档校正（部分主题下边框几乎不可辨）；解码失败占位由无解释 `✕` 改为类型徽标 + 「文件已不存在」tooltip。
- **设置卡重建期列表跳位** (`app/widgets/cards/settings/expand_height_mixin.py` · `app/widgets/cards/settings/plugin_components_card.py`): 插件组件卡重建要「清空旧小节 → 再挂回」，中间帧布局高度偏小，外层滚动区 `maximum` 随之缩小，Qt 立刻把 `value` 钳到新上限，内容挂回后高度复原但 value 不回填（表现为滚轮没动、列表自己跳到中间）。mixin 新增 `_height_guard` 与 `begin_height_guard()/end_height_guard()`：保护期内 `_expanded_height()` 返回 `max(实测, 记录下限)`，释放时按实测定格一次（应对搜索过滤真变矮）；折叠完成路径显式清下限，卡片侧等全部批次挂完（`done`）才释放。
- **extras 并发静默丢行 + 发送前缺字段** (`app/core/store/session_repository.py` · `app/main_widget.py` · `tests/core/test_session_lazy_extras_open.py`): ① `write_extras` 的「读基线→diff→SQL→写回基线」非原子，A 删行后 B 按旧基线 diff 会永久失配、后续 diff 不再重插；现临界区持 `_cache_lock`（与内容哈希缓存同锁，RLock 可重入），锁序固定 cache_lock → db_write_lock，无反向路径。② E14 后台分批补载未完成的毫秒窗口内发送，上下文投影会缺字段（翻页有守卫、发送链没有）；新增 `_sync_flush_pending_extras()` 在发送前按 idxs 定向查询并 merge，失败放行发送但告警留痕。perf-ledger 另记 C3（游标不随 configs 失效）/C4（`invalidate_prompt_injections` 无生产接线）两张跟进票。
- **聚合网关 Gemini 模型整请求 400** (`plugins/system-transports/transports/openai_chat.py` · `tests/plugins/test_openai_chat_transport.py`): 原按「provider 声明或模型名含 gemini」判定 Gemini 特化，对 opencode.ai/zen 等聚合网关同样下发顶层 `google` 扩展字段，被拒 `400 google: cannot be represented by google; use scoped provider_options`。现改为只认官方端点（`generativelanguage.googleapis.com`），聚合网关保持原请求形状；`include_thoughts` / `thinking_budget`→`reasoning_effort` 重写同样只对官方端点生效。
- **团队 run 复用老数据与临时会话 workdir 污染** (`app/core/team/team_manager.py` · `app/main_widget.py` · `tests/core/test_team_project_isolation.py`): ① 单团队时代只写顶层 `project`（无 `projects_by_run_id`），升级后同项目会凭空多出一个团队框；现顶层项目命中且顶层 run 仍有成员时安全复用。② 临时对话页工作目录是 `tmp-sessions/{window_id}`，原逻辑会把它写进团队级 workdir 污染整个团队的统一工作树；`_is_temp_scope` 为真时传空 workdir 解析 run。③ 团队标签页 run 解析抽出 `resolve_run_id_for_project`，按 `_current_project` 取 run、未命中回退项目名，避免任意项目并进最近一次团队运行。
- **Gemini 原生 provider 的顶层思考预算字段被拒** (`plugins/system-providers/providers/gemini.py`): Gemini 原生 `generateContent` 无预算类顶层字段，`thinking_param` 下发 `thinking_budget` 会被 protobuf 拒（`Unknown name`）；改按 provider profile 走 `reasoning_effort`（官方 low/medium/high 映射），与 openai_chat 传输层「只对官方端点特化」配套。

### ♻️ 代码重构 (Refactoring) (重新发布 #3 追加)

- **diff 视图拆分子模块与 WebEngine 惰性导入** (`app/utils/diff_html.py` · `app/utils/diff_viewer.py` · `app/core/infra/webengine_profile.py`): `diff_viewer` 内 1751 行 HTML 生成逻辑拆到 `diff_html.py`（原文件只留 QtWebEngine 侧并 re-export，减小主链 import 体积）；`webengine_profile` 的 `QWebEngineProfile` 改函数内导入 + `TYPE_CHECKING`，避免启动链顶层 import 提前拉起 WebEngine。

### ⚡ 性能优化 (Performance) (重新发布 #3 追加)

- **历史会话打开：读链后台化 + 首屏懒载 extras** (`app/core/store/session_repository.py` · `app/core/store/session_store.py` · `app/main_widget.py` · `tests/core/test_session_lazy_extras_open.py`): 首屏只查视口行 idx（一次 IN 批量查询，不逐行查），窗外哨兵行进 `_extras_pending_idxs` 由后台分批补载；读链整体挪后台线程，回主线程前做 gen/sid 双校验再建卡，并发双会话懒读互不串行；首屏 + 全部 pending 补载后与 `get_full_messages` 逐字段一致（对拍测试锁定）。
- **流式拍跳过 extras 抽取与写库** (`app/core/store/session_repository.py` · `tests/core/test_session_streaming_offload.py`): 尾条带 `_partial` 的流式拍，blob 存全量、extras 表不写（窗外字段未变），进程崩溃后从 blob 可完整恢复；落定拍恢复剥离与 extras 写入。新增消息仍在保活窗内同样跳过，超窗/截断才走全链。
- **extras 改为 (sid, msg_idx) 行级 upsert 差量写** (`app/core/store/session_repository.py` · `tests/core/test_session_extras_upsert.py`): 由「全删全插」改为按 `(session_id, msg_idx)` 逐行 diff：未变 tick 零 SQL，同 idx 内容变化 upsert 覆盖（应对 compaction 漂移），截断与删除清掉超界行不留孤儿；多拍 save 往返逐字节一致、崩溃重开可恢复均有测试锁定。
- **会话保存增量回填 provider 与 user 标志** (`app/main_widget.py` · `tests/core/test_session_save_incremental_backfill.py`): provider 回填加游标只扫新增尾部（首轮扫过的旧消息不再重扫），精确匹配失败 + 多服务商模糊命中仍跳过；「是否有用户消息」布尔首扫后缓存到会话对象（换会话自然重置），无用户消息会话继续跳过保存。
- **流式游标块级 append 与协议状态机增量扫描** (`app/widgets/message_card.py` · `app/widgets/render/block_render.py` · `tests/widgets/test_stream_cursor_e6.py`): `append_text/append_reasoning` 只 O(1) append 进块内 `_pend` 片段列表，不再逐 chunk 拼整段（390KB 回复旧实现累计约 160MB 内存流量）；协议未闭合检测改增量状态机，每批只扫「新段 + 劈开 carry」，不再对块全文跑 4 个 O(n) 检测；读权威方（渲染/导出/落定/block-key）进入前经 `_solidify_text_blocks` 固化，任意时点读取与逐 chunk 直拼逐字节等价。
- **启动期后台预热 `resolve_context_limit`** (`main.py` · `tests/test_main_context_limit_prewarm.py`): 首次发送时该链路要触发 13 个 provider 插件惰性 import + AST 审计，实测 96~108ms 主线程尖峰；`_deferred_startup` 在 `_sync_models_dev` 之后起 daemon 线程预热（取不到模型配置直接返回，异常吞），预热后首发送约 48ms。
- **上下文层与预算解析去重复计算** (`plugins/system-context/context_tiers/tool_shape.py` · `plugins/system-context/context_tiers/tool_normalize.py` · `plugins/system-context/budget_resolvers/builtin.py` · `app/core/context/usage.py` · `tests/core/test_tier_memo.py` · `tests/core/test_unified_usage_snapshot_store.py`): ① tool_shape/tool_normalize 加记忆化（键 `(id(text), len(text))` + LRU 512，命中零 parse/正则，id 复用靠 `orig is text` 检测）；② 用量快照合并为 `_unified_snap_store` 单写入口（键含 session/messages 版本/末条 id/model/ratio/budget/from_api/system_prompt 摘要，LRU 64），hooks 与 UI 共用一次投影；③ system token 加 `(id, len)` 身份短路；④ 内置预算解析器的 `_cached_system_tokens` 快路径同步。
- **token 估算前缀游标** (`app/core/infra/token_estimator.py` · `tests/core/test_prefix_cursor_token_estimation.py`): 无 usage 回传的 provider 走 thread-local 前缀游标（键 `(id(messages), model, tools_sig)`，保留 4 条）：命中前缀 id 一致 + 末条重算比对即复用前缀和、只算新增段，末条变化再回全量兜底；50 轮增量对全量 >5 倍加速。另加超大文本抽样外推（>50KB 走 9 窗口分层采样，×1.05 保守系数，避免 6×250KB 全量 finditer 的 103ms）。
- **schema 浅克隆替代全量 deepcopy** (`app/tools/__init__.py` · `app/tools/registry.py` · `app/core/infra/token_estimator.py`): 每轮 LLM 调用把 35+ 工具 schema 全量深拷贝，是主线程热点；改为两层浅克隆（新 list + 顶层 dict + `function` 子 dict，parameters/description 叶子共享），唯一已知写点都落在克隆层。
- **消息气泡形状路径缓存与渲染指纹回写** (`app/widgets/modules/message_bubble.py` · `app/widgets/markdown_block_viewer.py`): 流式光带 50ms/帧重建 `addRoundedRect + united` 路径是采样 TOP1，改为几何不变即复用（`resizeEvent` 失效），填充与描边合并成一次 `drawPath`（抗锯齿栅格化减半）；`reconcile_widgets` 原位更新后把新指纹写回 `keys`，消除同块每帧重复 `update_content`（code 块重复 pygments + setHtml 曾占流式 CPU 大头）。
- **插件配置与技能目录读缓存** (`app/plugins/managers/plugin_config_store.py` · `app/core/context/config.py` · `app/utils/utils.py` · `tests/plugins/test_plugin_config_store.py`): ① 配置读盘按 `mtime_ns` 缓存（`_READ_CACHE_MAX=128`），写/删/损坏路径主动失效；`cfg()` 走模块级单例，单次上下文投影原要调 10~20 次。② 技能动态源签名纳入 30s TTL 缓存（键含 project_dir + 分区元组），`invalidate_skills_cache` 主动清；折衷是 TTL 窗口内手动放入的新技能最长 30s 不可见。
- **LSP 符号操作轮询就绪与文件保活** (`app/core/lsp/lsp_client.py` · `app/core/lsp/lsp_manager.py` · `tests/core/test_lsp_symbol_op_ready.py`): `did_open` 后按 25ms 步进轮询 server 就绪（总超时 0.3s，超时照常执行操作，绝不更慢/挂死）；同一文件的连续符号操作走引用计数保活（窗口内只 `did_open` 一次，到期 `did_close` 一次），保活期间文件被外部修改补 `did_change`，异常路径同样释放。
- **引擎会话 hook 注入缓存** (`app/core/conversation/engine_session.py` · `tests/plugins/test_engine_session_prompt_cache.py`): `BuildSystemPrompt` 注入按会话缓存，一轮内多次取用只跑一次 hook 链（返回防御性拷贝，调用方 extend 不污染缓存），`PreUserMessage` 保持每轮实时；提供显式失效入口（agent/技能/项目笔记热变场景）。
- **子智能体状态查询与 API 消息增量缓存** (`plugins/system-subagent/manager.py` · `app/core/workers/subagent_worker.py` · `tests/core/test_subagent_api_cache.py`): ① 归档冻结集合 `_archived_frozen`：落库成功的任务不再重复写、`get_finished_tasks` 跳过、日志 dirty 判定只看未冻结任务；② `_api_messages_cache` 增量维护（5 处写点 append 新增段，全量只在 loop 基线重建），`_set_api_messages_cache` 为唯一写入口并做 vision 块级快筛，无 vision 时 `_materialize_for_send` 零拷贝直通。
- **渲染与池化细节四处** (`app/core/tools/tool_executor.py` · `app/widgets/card_viewers.py` · `app/widgets/webview_pool.py`): ① `PostToolUse` 复用 `PreToolUse` 段算出的 `current_message_text`（None 时回退就地重扫，MCP 分支显式传 None）；② 图表尾边界判定改尾向 `isspace` 跳空白 + `endswith/search(0,end)` 在原串上做尾窗判定，全程零拷贝（原 `rstrip` 在尾部有空白时会拷贝整串）；③ 三处入图检测由 join/拼接改逐块短路 `any()`；④ webview_pool 复用取卡时重评 `_render_v2`（消除「页面关闭后重新打开 v2 永久失活」）。
- **内存治理排除会话无关缓存** (`app/core/infra/memory_governor.py` · `tests/core/test_memory_governor_icon_cache_scope.py`): 全局 LRU 清理不再失效图标缓存（`invalidate_icon_cache` / `invalidate_provider_icon_cache`），图标与具体会话无关，清了只会让下次渲染重解码。
- **启动与序列化耗时观测补盲** (`main.py` · `plugins/system-serializers/serializers/openai.py` · `tests/plugins/test_serializer_diag_mark.py`): ① `main.py` 顶层新增 `StartupMark` stderr 直写通道（`os.write(2, ...)`），补 loguru 初始化之前的壳前盲区（巨型 import、兼容补丁、异常钩子安装、数据迁移）；② responses 路径序列化加耗时打点（条数与毫秒数，`PROBE=0` 可关，产物不变）。
- **性能基线测试改真实回收口径** (`tests/perf/test_recycle_efficacy.py` · `tests/perf/test_ui_memory_baseline.py`): 原按卡片数断言，淘汰链从未到达 `_unload_batch` 也判绿；改用高命中性 viewer 桩 + 「空槽数与记账渲染数」同步口径，并补回收后稳态基线场景（60 未渲染 / 100 已渲染采样 / 5 会话 × 50 消息）。

### 📚 文档 (Docs) (重新发布 #3 追加)

- **性能台账与设计文档** (`docs/perf/perf-ledger.md` · `docs/superpowers/specs/2026-11-19-artifact-gallery-design.md`): 新增 E12/E14 实施台账（会话保存与历史打开的量化基线与验收口径），成果栏单行画廊设计文档记录折叠/展开布局公式、等高交接与 reduced-motion 直落。

## [v0.7.3] - 2026-11-16 (重新发布 #3)

自 v0.7.2 以来的变更 | 提交数：92 · 文件变更：268 · +28899/-8000 | 贡献者：dingma, drifox-bot, mading

### ✨ 新功能 (New Features)

- **侧栏会话标题悬停滚动播放（marquee）** (`app/widgets/elided_label.py` · `app/widgets/tab_panel.py`): `_ElidedLabel` 新增可选 `hover_scroll`：悬停且全文宽于可视宽时不让位给省略号，改由自绘把全文横向来回滑动（0 → 尾部 → 0，两端各停 0.9s；基准 45px/s，超长文本按「一趟 ≤ 8 秒」提速），移出 / 换文本 / 隐藏即复位为常规省略；滚动实例干脆不挂 tooltip（全文自己滚出来），并在起滚瞬间调 `QToolTip.hideText()` 收掉起滚前就已弹出的那个（系统 tooltip 延迟可能短于 350ms 起滚延迟），残留的 `QEvent.ToolTip` 请求仍被吞掉兜底。带搜索高亮（富文本 `<span>`）的实例不滚，自绘纯文本会丢高亮区间。行为写死、不新增系统设置项，只由构造参数 `hover_scroll` 逐实例决定（默认不开），全仓其余 `_ElidedLabel` 调用点行为不变。左侧标签页会话标题改为**右侧省略**（会话名前段辨识度最高，尾部多为可丢信息）并开启该效果。测试：`tests/widgets/test_elided_label.py` 补 11 例（默认不建定时器 / 滚动实例不挂 tooltip / 非滚动实例保留 tooltip / 起滚收掉已弹出 tooltip / 起滚推进 / 未溢出不起滚 / 移出复位 / 零偏移复位也重绘 / 换文本复位 / 高亮不滚 / QSS 颜色自绘）；逐帧量测 offset 与「全文左移后裁剪」地面真值完全一致，墨迹不越出控件。
- **主程序打开本地文件可被插件接管（file_opener 扩展点）+ 文件树接管可预览文件** (`app/plugins/registries/ui_plugin_registry.py` · `app/widgets/workbench_panel.py` · `app/main_widget.py` · `plugins/file-tree/ui/`): 新增 UI 扩展点 `register_file_opener(plugin_name, opener_id, can_open, open_file, priority)` 与统一询问入口 `try_open_local_file(path)`：宿主在交系统默认程序之前按优先级降序问各接管项，`can_open` 命中即调 `open_file`，返回 False 视为放弃、继续问下一家，全都没接才走 `QDesktopServices`；单插件抛异常只让它自己出局（不影响后续接管与最终降级），插件卸载时接管项随之清理。`file-tree` 注册「可预览文件」接管项：点击工具完成框里的文件地址时，代码 / md / json / 图片直接开在工作台文件树页预览（文件在当前项目树内时顺带展开祖先并选中，返回树页能看见自己的位置；项目外文件只进预览不动展开状态），不可预览的类型或预览失败（超大 / 二进制 / 损坏）仍交系统默认程序，行为与改动前一致。首次打开工作台时页刚构建、根扫描尚未落地，树内定位改为异步推进：记住待定位路径，根条目落地与每层目录扫描完成后各推进一步（深层文件逐层扫描祖先），返回树页或扫完即补上选中，不再出现「点开过文件但树里没有任何选中」。配套新增 `registry.open_workbench_page(page_id)` / `get_workbench_page(page_id)` 与 `WorkbenchPanel.get_plugin_page(page_id)`，供插件向其它插件的页定向投递内容；文件树页新增公开入口 `FileTreeCard.preview_path(path) -> bool`。
- **工具完成框里的文件地址可点击打开** (`app/widgets/render_helpers.py` · `app/widgets/card_viewers.py` · `app/main_widget.py`): 折叠头右侧路径、以及 read/grep/list/glob 单行卡预览里的路径片段渲染为可点元素（默认无装饰，hover 变主题强调色 `--accent` + 实线下划线，悬停 title 显示完整路径），点击由骨架 click 委托在折叠头之前抢断，转 `open_file` 消息交宿主按会话 workdir 解析后用系统程序打开；路径不存在给 InfoBar 提示（原实现静默吞异常）。显示文本仍是首尾缩短版，`data-open-path` 存完整原始路径。骨架版本 v79 → v81。
- **团队框统一任务标题 + 成员行身份头像** (`app/widgets/tab_panel.py` · `app/widgets/tab_manager_window.py` · `app/widgets/elided_label.py`): 团队框 header 不再显示团队名，改显示整个团队唯一的任务标题（run 内最早生成的真实标题，按 `created_at` 取最早；未生成时回退团队名，历史回查带 5s TTL 缓存），header 项目图标改为标准尺寸（与普通 Tab 同档 20px），header 聚合 badge 整体停用（人数不需要，状态也不再堆到 header），hover 按钮只保留「新建任务」「解散团队」两个（快速新建成员的 hover 按钮去掉，入口保留在团队框右键菜单），团队成员行不再显示单个关闭按钮（保持列表齐整，右键菜单「关闭标签页」仍可关）；成员行标题让位给行尾语义文案——空闲显示最后活动时间（`session.last_updated` 相对时间），生成中/待回答/出错显示状态文案且配色与头像状态环同一套，时间退到 tooltip；行内容为「角色单字母彩色头像 + 角色名（普通文字，彩色胶囊去掉）+ 行尾文案」，折叠态与展开态共用同一套单字母头像，流式/待答光效画在该头像外侧（行层不再给角色名套环——早期把环画在胶囊/角色名外沿，视觉上像一个框套住全名，与头像环重复）；折叠态 tooltip 补「角色 · 任务标题」以区分成员；长角色名（root-cause-analyst / regression-guard）用 `_ElidedLabel` 左省略保留尾段（…analyst / …guard）并占剩余宽度，不再把行撑出面板可视区（时间与 header hover 按钮恢复可达）；`_ElidedLabel` 新增 `elide_mode` 参数（默认 Middle 行为不变），角色名原文单独存 `_role_text`，避免省略后取首字母画头像。
- **群发权限放开：任意成员可全队群发** (`plugins/system-team/tools/team_tools.py` · `app/core/team/team_manager.py`): `team_send_message` 群发分支不再做 leader 门禁（`_leader_gate` 仅保留给 remove_member），发件人从「team.json 顶层 leader_window_id 反查」改为调用方窗口（`send_task_broadcast` 新增 `from_window` 参数，缺省回落 leader 登记以兼容旧调用），exclude_self 语义同步改为「跳过发送者自身」。预置/模板团队（join 路径不回写 leader 登记）此前全员含 leader 本人均被拒群发的死锁由此解除。remove 的 leader 门禁不变。
- **项目上下文注入去重（未变化不重复注入）** (`plugins/assistant_hub/hooks/project_notes.py` · `plugins/assistant_hub/hooks/hooks.json`): `PreUserMessage` 的项目上下文（路径规则 + git 分支/工作树/stash/最近 commits）此前每轮都往 `session.messages` 追加一份，长会话里堆出几十份相同内容白烧 token。改为按内容指纹去重：主智能体同一会话内上下文实质未变时返回空、跳过注入，变了才注入；指纹先抹平 git `%cr` 相对时间（`(4 minutes ago)` / `(4 分钟前)`）的时间漂移，否则每分钟都会判成「变了」。去重只作用于主智能体（子智能体每次都是全新上下文，始终注入），状态按 `(session_id, 项目根)` 记在 hook 进程内、上限 256 条，进程重启或 hook 热重载后重新注入一次。新增 SessionStart `clear|compact` hook `reset_context_dedup` 清空指纹：历史被清空或压缩摘要后旧注入已不可见，必须允许重新注入。
- **Stop 阶段指令条件化注入** (`plugins/system-hooks/hooks/stop_guidance.py` · `plugins/system-hooks/hooks/hooks.json`): 原三条静态 prompt hook（`builtin_stop_cleanup` 71 字符 / `builtin_stop_followup` 269 / `team_member_notify` 54）每轮无条件注入 `session.messages` 并永久驻留，80 个大会话统计共 4340 条 / 986,115 字符，其中 95% 逐字节重复。规则正文上移到编码契约 `builtin_global_contract`（进 system prompt，会话内恒定、不随历史被压缩），Stop 只留一条 python hook 发「现在该做什么」的时机信号，正文 110 字符（团队场景）/ 约 70（非团队），且三条合成一条消息省掉两套消息包装。注入条件：收尾检查仅当本轮 `PreToolUse` 命中过 `Bash|Edit|Write|MultiEdit`（`record_write` 记标记，`reset_round` 在每轮 `PreUserMessage` 清残留）；追问预测仅当本轮回答 ≥150 字符（短确认不再触发续命，省一次完整 API 请求）；团队回报告仅 `is_team_member` 为真。三条都不命中 → 返回空串，不注入也不续命。`team_member_notify` 原 `#team_member` matcher 合入 `completed`：取消/出错轮不再催报告。再补 leader 判定：宿主 `chat_worker._check_team_leader()` 在 Stop context 注入 `is_team_leader`（与 `is_team_member` 同口径，取默认团队 `leader_window_id`），leader 自己不再收到「回报告」指令（只汇总成员报告，`team_send_message` 发给自己属无效动作），团队启动指引同步补「leader 例外」一条，避免去掉 Stop 提示后 leader 仍照团队铁律发邮件。



- **生产三级告警体系** (`app/core/infra/alert_manager.py` · `app/core/infra/memory_governor.py`): RSS 斜率预警默认生效、闸门动作弹 InfoBar 提示、governor 每次动作结构化落盘可追溯；告警带防轰炸限频，不会在高压时刷屏。

### 🐛 问题修复 (Bug Fixes)

- **Anthropic 通道新模型拒收采样参数（top_p/temperature/top_k 4.7+ 弃用）** (`plugins/system-transports/transports/anthropic_messages.py`): `build_request` 把配置里的温度/top_p/top_k 原样透传进请求体，而 Claude 4.7+ 起采样参数整体弃用（官方文档：设为任何非默认值即 400，4.6 及以下不受影响），实测报 `top_p is deprecated for this model.`。修法按模型名分代（复用既有 claude 版本正则，含旧命名 `claude-3-5-sonnet` 与日期后缀防误判口径）：≥4.7 整组不透传（与 thinking 分代 4.6 边界不同，独立判断），4.6 及以下行为不变。测试：`tests/plugins/test_anthropic_messages_transport.py` 补 5 例（4.7/5.x 剔除三参数、开思考同样剔除、4.6 与旧命名照常透传、日期后缀 4.0 不误判），共 22 例全过。
- **Anthropic 通道新模型开思考必 400（thinking.type.enabled 已被拒）** (`plugins/system-transports/transports/anthropic_messages.py`): `build_request` 把思考参数硬编码为 `thinking={"type":"enabled","budget_tokens":N}`，而 Claude 4.7+ / 5.x 只认 adaptive（官方 thinking-troubleshooting：4.5 及以下仅 enabled、4.6 两种都收、4.7+ 发 enabled 直接 400），实测 `claude-sonnet-5-5`（OAIPRO）开思考即报 `"thinking.type.enabled" is not supported for this model`。修法按协议分代分流：caps 链 `thinking_enable_value` 显式声明优先（对齐 openai_chat），缺省时从模型名解析 claude 版本（≥4.6 → adaptive，兼容中转别名/点号分隔/日期后缀——minor 限 1~2 位数字防把 `20250514` 当 minor=20；旧命名 `claude-3-5-sonnet` 单独正则）；adaptive 发 `thinking={"type":"adaptive"}` + `output_config.effort`（思考等级经 `normalize_reasoning_effort` 按 caps 档位归一，无档位数据用协议全集 low/medium/high/xhigh/max），不发 budget_tokens 也不抬 max_tokens；enabled 老路径原样保留。测试：`tests/plugins/test_anthropic_messages_transport.py` 17 例（分代形状/日期后缀不误判/caps 声明优先/effort 归一/关思考行为不变），真实 caps 链下用户模型请求体形状核验通过。
- **hook 跨函数状态不共享，Stop 收尾指令永不注入** (`plugins/system-hooks/hooks/stop_guidance.py` · `plugins/assistant_hub/hooks/project_notes.py`): `HookWorker` 以「函数路径」为缓存键，同一文件的每个 hook 函数会被各自 `exec` 成独立模块，模块级 dict 互不可见。实测后果：`record_write` 在 PreToolUse 记了写操作标记，`hook` 在 Stop 读到的是另一份空表 → 写了文件也收不到「收尾」指令（会话 `9107ca60bd` 实测：write 落盘后 Stop 零注入）；`reset_context_dedup` 同理清的是另一份空指纹表，clear/compact 后去重失效。修法：状态改挂 `sys.modules` 固定键（`_drifox_stop_guidance_state` / `_drifox_project_notes_dedup_state`），`sys.modules.setdefault` 保证并发首建只留一份。验证按 HookWorker 的真实加载方式复现（同一文件不同函数各 exec 一次）：修前跨实例标记丢失，修后 `record_write→hook`、`reset_round→hook`、`hook_context→reset_context_dedup` 三组跨实例读写全部打通。
- **启动后首次对话的技能/子智能体清单不完整（占系统提示词 / 缺智能体列表）** (`app/core/services/plugin_host_service.py` · `app/core/conversation/agent.py`): 清单从 `BuildSystemPrompt` 拆到 `SessionStart` 后，启动后第一次对话表现异常，手动新建一次会话才恢复。两类同源症状，根因都是 agents+hooks 全量 reload 排在 `PluginHostService` 的 idle 延迟队列（delay 2s），而窗口 showEvent 的 critical 任务立刻 `create_session` 并触发 `SessionStart`：① hooks 尚未注册时 `HookManager.trigger_event` 首行 `if event_name not in self._hooks: return []` 静默空返（无日志），会话消息里两个清单都没有 → 首条消息退回 `inject_skills_content` 的 system prompt 兜底注入并随 `session.system_prompt` 持久化（实测差额 3731 字符，两次启动稳定复现）；② hooks 已注册但 agents 尚未解析时 `inject_subagent_info` 拿到空 `list_subagents` → 整块 `<available_subagents>` 不输出，而技能清单走 `config.read` 不依赖 AgentManager，表现为「有技能列表但没有智能体清单」。修法：`_init_plugin_system` 在 PluginManager 扫描后同步调用 `reload_agents()`（实测冷启动 243ms，热跑 10ms），idle 队列里那条保留（幂等热跑，兜住初始化后的插件变更）；hooks 组件整类停用的插件照旧跳过，与 `_load_agents` 同口径。测试：`tests/core/test_plugin_hooks_registered_before_session.py` 4 例（一次 reload 后 hooks 与 agents 同时就绪 / hooks 组件停用跳过 / `_init_plugin_system` 同步段确实调用 reload_agents / reload 抛异常不中断启动的延迟链）。
- **表格紧贴正文时渲染成普通文本** (`app/widgets/card_render_core.py`): 模型常把表格紧接在段落下一行、不给空行，而 Python-Markdown 的 tables 扩展只在独立块上生效（GFM 同样不允许表格打断段落），整张表退化成一行行带 `|` 的文本加 `<br>`，表现为「表格渲染不出来」。新增 `_normalize_table_blocks`，在 `_sanitize_incomplete_markdown` 入口补表格前后空行——该函数是全量 / 差量段 / 尾部行内 / worker / viewer / block 六条渲染管线的共同入口，一处补齐全线生效；识别依赖 `_looks_like_table_separator`（分隔行字符集与列数判定，与 tables 扩展口径一致）。同时补上表格后紧跟正文的空行，避免正文被 tables 扩展当成缺列的数据行吞进表体。围栏内原样不动，输入已规范时零改动（幂等）。
- **交接（update_handoff）新建的会话不生成标题** (`plugins/system-handoff/tools/update_handoff.py` · `app/main_widget.py` · `app/plugins/capabilities/providers/{ui_core,tool_core}.py`): 交接三连里的继续指令经 `session.send` 入队时默认带 `_hook_event="SessionSend"`，而宿主 `_publish_title_request` 的「首条真实用户消息」白名单只放 `TeamMail`，交接轮的 `len(user_messages)==0` 直接 return → `title.request` 永不发布，新会话停在占位名「对话 MM-DD HH:MM」；用户之后发的第一句真实消息反被当成首问，若 ≤10 字更会直接 commit 成标题（实测标题变成「顺便把测试也补上」这种跟原任务无关的句子）。修法双轨：① `session.new` 能力新增 `title` 参数，交接侧 `_handoff_title` 传源会话标题（占位形态「新对话」/「对话 MM-DD HH:MM」回退交接文档「任务目标」首行），宿主 `_handle_action_new` 走 `_apply_new_session_title` 直接落标题，不依赖模型；② 宿主白名单加入 `SessionSend`，并把「继续完成「…」会话的交接任务」固定句式剥成「」里的主题再判长短，兜住定时器触发等其它经 `session.send` 驱动的系统轮次。

- **历史会话反序列化原生崩溃（orjson 兼容快赢）** (`app/core/infra/perf_jsonl.py` · `app/utils/config.py`): 读取旧会话时新版 orjson 反序列化直接触发原生崩溃；升级 orjson 3.13.0 并新增 `DRIFOX_SERDE_STDLIB` 兜底开关，一行环境变量即可退回标准库序列化路径，崩溃即时止血。
- **壁纸内存观测读数恒 0** (`app/core/infra/rss_sampler.py`): GDI/USER 句柄读取零 ctypes 声明，伪句柄按 32 位传 64 位 API 恒失败，失败 0 被当合法读数落盘；补齐签名并增加失败判定（失败退化为不采样，不再写 0 污染判据），真实 GUI 进程读数恢复数百级。
- **Responses API 插件化（Phase 3）**: `/v1/responses` 从 worker 原生通道迁入 `system-transports/transports/openai_responses.py`（id=`openai_responses`）：请求组装（input/instructions/tools/reasoning.summary/max_output_tokens）、SDK 流事件归一（reasoning/content/tool_call 三段/usage/finish）、错误映射全在插件内；worker 与子智能体统一按 `protocol_dispatch.resolve_transport_target` 解析 transport id，删除 `_build_responses_kwargs` / `_process_responses_stream` 与子智能体非流式 responses 实现（主程序净减约 400 行）。adapter `protocol` 字段补 `responses` 声明；SDK 新增 `messages_to_responses_input` / `tools_to_responses` 两个稳定符号。子智能体改走同一 transport + StreamEvent 聚合，不再有独立 responses 分支。

### ⚡ 性能优化 (Performance)

- **壁纸链路内存治理（4K 稳态约 -127MiB）** (`app/core/infra/scene_pixmap_cache.py` · `app/widgets/scene_layer.py`): baked 副本按像素面积预算封顶（4K 从 4 份降为 1 份，约 -95MiB）；全部窗口关闭后引用归零立即清空缓存（不再等 30s 宽限）；blur 前的 premult 副本改为过程副本不入缓存。三项合计 4K 稳态约 -127MiB，1080p 行为零变化。

### 🧪 测试与诊断 (Tests & Diagnostics)

- **持续运行性能观测体系（七类埋点，全部 env 门控默认关零开销）** (`app/core/infra/telemetry/` · `app/core/infra/rss_sampler.py` · `app/tools/mcp_tools.py`): 心跳分位数、全线程周期 dump、GC gen2 统计、GDI 句柄、renderer 假死探测、三级告警联动、WebView 命中率。配套机判脚本 `scripts/smoke_verdict.py`（六判据 PASS/FAIL/INVALID，退出码可接 CI）与一键冒烟起跑/归档脚本，跑完即可出机判表。
- **长时压测场景补齐至六个 + runner 三档** (`tests/perf/long_run/`): 新增主题切换（D，活事件循环泵）、MCP 探活（E，本地 stub + 失败重试监控）、窗口级会话开关（F，纯 HTTP 驱动运行中实例 + 假 LLM 流式 stub）三场景；runner 支持 smoke/std/converge 三档与采样间隔覆盖；采样扩 GDI/QTimer/gap 三列；修复场景 C 指向已迁移的热重载入口。

### ✨ 新功能 (New Features) (重新发布 #2 追加)

- **多滚动区域快速滚轮** (`app/utils/scroll_tuning.py` · `app/main_widget.py` · `app/widgets/tab_panel.py` · `app/widgets/cards/` 等): 新增滚动调优模块：滚轮事件禁用平滑滚动动画、单步直接更新数值并按持续滚动加速，`install_fast_wheel` 一行接入 `SystemCardFrame`；`main_widget` / `tab_panel` / `chat_area_module` / `markdown_block_viewer`、@卡 / 权限批准 / 提问浮窗 / 分享卡 / 子智能体紧凑卡、LLM 设置 / 模型选择 / 插件设置页等十余个滚动区域全部接入。配套滚动性能与 paint 事件成本基准（`benchmarks/`）。
- **瞬态 provider 表单资源管理** (`app/widgets/cards/global_card_controller.py` · `app/widgets/cards/settings/provider_edit_card.py` · `app/widgets/webview_pool.py`): provider 表单等瞬态卡片补生命周期资源管理；新增 `benchmarks/bench_card_lifecycle.py` / `bench_provider_lifecycle.py` 生命周期基准与 `tests/widgets/test_provider_form_lifecycle.py` / `test_webview_pool_idle_gc.py` 回归。
- **anthropic_messages transport 按模型分代处理请求参数** (`plugins/system-transports/transports/anthropic_messages.py` · `app/widgets/card_render_core.py`): 按模型版本分代构建请求参数（新代模型弃用采样类参数，透传非默认值会被 400 拒绝），build_request 分代整组不透传；新增 `tests/plugins/test_anthropic_messages_transport.py` 与 `tests/widgets/test_chart_fence_scan_cost.py`；插件 plugin.json 描述与版本同步更新。
- **同步合并期间抑制保存防数据丢失** (`app/core/sync/` · `app/utils/config.py` · `app/utils/secret_store.py` · `plugins/system-transports/transports/openai_chat.py`): 同步合并期间抑制本地保存，防止合并写入与运行时保存交错丢数据；`openai_chat` 请求参数形状治理配套，新增参数形状 / 保存守卫 / 密钥库等配套测试。
- **CardContainer overlay 状态管理** (`app/widgets/cards/card_container.py`): 补 overlay 状态守卫，避免卡片切换链路上不必要的状态翻转。

### 🐛 问题修复 (Bug Fixes) (重新发布 #2 追加)

- **底部容器卡片切换 fallback 行为** (`app/plugins/registries/ui_plugin_registry.py`): 修正 UI 卡片切换的 fallback 行为判定。

### ♻️ 代码重构 (Refactoring) (重新发布 #2 追加)

- **插件化残留清理：M4 团队分组旧实现与长期记忆死链摘除** (`app/main_widget.py` · `plugins/history-manager/ui/history_card.py` · `app/core/conversation/memory_manager.py` · `app/core/store/`): 删除 `_build_team_groups` / `set_team_groups`（M4 混排后无业务调用方，仅旧测试引用）及 history_card 渲染路径三处老格式兼容分支与 `_team_groups` 死属性；`_history_card` / `_history_popup_card` 两个无写入者的空 setter 摘除（property 只读代理保留）。长期记忆链路整体下线：`MemoryManagerCore` 摘除条目记忆 API 与 `format_memories_for_prompt`（记忆/经验已由 assistant_hub 插件接管），`session_store` 删 `save_memory` / memories 表建表与 canvas_id 迁移，`app/core/store/memory_repository.py` 整文件删除；项目工作目录 API（get/set_working_directory，宿主与 worktree-manager 插件在用）不受影响。测试：`tests/widgets/test_team_restore.py` 删 8 个死用例，11 个引用已迁移旧路径（`app/widgets/cards/settings/history_card`）的用例改按文件路径加载 history-manager 插件模块；`test_core_smoke` / `test_perf_guard_io` 断言同步收窄。

### ⚡ 性能优化 (Performance) (重新发布 #2 追加)

- **关闭等待回答标签后停止空闲动画** (`app/widgets/tab_panel.py`): `remove_tab()` 补齐 `_question_count` 递减，避免已关闭标签留下等待回答计数，使 66ms 状态动画定时器持续空转。新增 3 条回归，覆盖单标签关闭、保留另一流式标签、混合状态批量关闭；相关 47 条测试通过。新增历史批次滚动/长帧与隐藏设置卡内存测量，结果及测量边界见 `docs/perf/2026-11-16-idle-animation-and-memory.md`。

### 🔧 其他 (Chores & Build) (重新发布 #2 追加)

- `marketplace.json` 由 CI 从插件 manifest 自动再生。

### 🐛 问题修复 (Bug Fixes) (重新发布 #3 追加)

- **改自定义模型上下文长度后不生效，要新建标签页才刷新** (`app/core/engines/ui/engine.py` · `app/core/modelmeta/model_capabilities.py` · `app/main_widget.py`): 五处独立缺陷叠加，任何一处都足以让用户改完设置看不到变化。① `UIEngine.get_context_usage_snapshot` 的快照缓存键只含消息版本/模型名/权威值/系统提示，漏了 `budget_tokens` 与 token 校正比——二者来自 `llm_config`，与消息版本毫不相干，于是未发新消息时永远命中旧快照，圆环预算停在旧值，只有新建标签页（新引擎 → 空缓存）才恢复；现在两项并入缓存键。② `resolve_context_limit` 完全不读「声明_上下文长度」，而 UI 能力胶囊走 `resolve_model_capabilities`（含声明层），两套口径不一致导致能力弹窗里填的上下文长度只改标签不改实际预算；补 L0 声明层（非法值跳过回落，`saved_providers` 的显式值让位给声明）。③ `_refresh_context_usage_indicator` 的节流分支直接 return 且无反向补偿，配置变更恰好落在上一轮 0.5s 窗口内就被静默丢弃；新增 `force` 参数供配置类变更绕过节流。④ `LLM.ModelOverrides` 全项目无 `valueChanged` 监听，任意标签页改模型级参数/能力声明，其他标签页的圆环与参数卡都不刷新；注册 `_on_model_overrides_changed`，圆环 force 重画、参数卡与模型选择卡在下一拍重建（延后一拍，避开 `configApplied` 发射栈内清空同批控件）。⑤ 快照缓存的写入值与返回值是同一对象，消费方（`ring.set_usage` / tooltip）原地改写 `breakdown` 会反向污染缓存，之后每个命中者都拿到脏值；抽 `_snapshot_copy` 统一隔离。另 `_on_providers_config_changed` 补 force 刷新，覆盖连接级「最大Token」与服务商默认变化。回归 `tests/core/test_context_limit_live_refresh.py` 新增 14 例，逐条锁死上述路径，含缓存来回改、缓存污染隔离、声明层优先级与非法值回落、force 越过节流、信号已接线。

## [v0.7.2] - 2026-11-14 (重新发布 #8)

自 v0.7.1 以来的变更 | 提交数：150 · 文件变更：582 · +28735/-9824 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)

- **能力池补齐 9 条** (`app/plugins/capabilities/catalog.py`, 79→88): `model.complete`（一次性补全，`prompt` 支持纯文本或 content blocks 多模态）/ `net.http`（宿主统一超时·证书·10MB 响应上限）/ `task.background`（线程池 + 取消/进度，回调回主线程）/ `plugin.config.read·write`（读本插件配置）/ `secret.read·write`（系统密钥库）/ `tool.register·unregister`（运行时注册工具）/ `plugin.deps`（依赖状态查询）。`net.http`、`tool.register` 定为 high（数据外发 / 让 LLM 能调插件代码）。
- **`password` 类型配置字段透明走系统密钥库** (`app/plugins/managers/plugin_config_store.py`): `get` / `effective_values` / `set_values` 三条路径分流，密钥不再落 `config.json`；老明文首次读取时懒迁移进密钥库并清掉 JSON 那份；密钥库不可用（无 keyring 的 Linux）回退明文，避免凭据丢失。插件与设置卡零代码改动——8 个 gateway 插件的 app_secret/token 与 magpie、meeting-notes、system-web 的 API Key 自动加密。
- **提问卡超时代答跟随当前模型可用** (`plugins/system-question/ui/timeout.py`): 改走 `model.complete`，请求头由宿主统一组装，修复走 OpenCode 网关的模型必然 400 `MissingSessionID`、超时后只会「直接跳过」的问题；该插件配置读取同时改走 `plugin.config.read`。
- **欢迎页更新日志改走 `net.http`** (`plugins/welcome_changelog/ui/_fetcher.py`): 不再自建 httpx client，证书链与超时由宿主统一。
- **system-web 搜索 Key 读取改走 `plugin.config.read`** (`plugins/system-web/tools/web_tools.py`)。
- **@ 卡目录浏览三向联动** (`app/widgets/cards/floating/file_mention_card.py` · `app/widgets/bottom_input_area.py`): Tab 进/退目录时输入框 @ 后文本同步为浏览层路径（如 `@src/sub/`），尾缀 `/` 的 query 语义＝浏览该层（大小写不敏感解析），继续输入即切全局搜索，退格逐层返回；新增 `browseChanged` 信号驱动 `set_at_query` 回填
- **「工具与思考」头部计数拆三项** (`app/widgets/card_viewers.py` · `app/widgets/render_helpers.py` · `app/widgets/markdown_block_viewer.py`): 头部单一「N 项」改为「N 次思考 · N 次操作 · N 次失败操作」，0 值段隐藏。失败判据为工具块根节点 `data-tool-success="false"`——渲染期 `success is False` 才打标（运行中 / 未知不标，避免失败数虚高），覆盖折叠 / 展开 / 懒注入 / 无折叠 / inline 五个渲染分支，流式块原地转完成态时同步属性；池化复用重置一并清空计数文本。WebEngine 与 Qt 两条渲染器同口径。骨架版本 v79。
- **标题生成抽成系统插件，模型选择迁入插件设置** (`plugins/system-title-generator/` · `app/main_widget.py` · `app/plugins/capabilities/providers/title_core.py`): 新增 `system-title-generator` 系统插件（`_NON_DISABLEABLE`），订阅宿主 `title.request` 事件后调 `model.complete` 生成会话标题，失败回退首条真实用户问题前 15 字；提交经唯一新能力 `session.title.commit`（HIGH），原 `_on_topic_summary_generated` 全部守卫（改名跳过 / 临时会话 / 50 字校验 / 首存团队元数据与项目 fallback）沉入 provider，窗口私有状态不出宿主。模型由插件设置 `title_model`（`type: model` 下拉，空值跟随当前会话模型）驱动；旧全局 `LLM/TitleGenDefaultModel` 启动时一次性迁入插件配置并清空。宿主三处触发收敛为 `_publish_title_request()`（守卫 + 首问判据），删除 `app/core/workers/topic_summary.py`、`/title-gen` 命令与 `_topic_summary_ready` 信号链；插件缺席或长输入生成失败时标题退回 `session.name`，短输入仍由宿主直提。已知取舍：`model.complete` 无取消参数，切会话后晚归结果靠提交前 `session_id` 复查丢弃，不中断在途 HTTP。
- **@ 路径空格确认折叠** (`app/widgets/bottom_input_area.py` · `app/widgets/cards/floating/file_mention_card.py` · `app/main_widget.py` · `app/widgets/modules/input_card_module.py`): 手敲 `@相对路径` + 空格时按卡片根目录解析，真实存在则整段折叠成文件胶囊并登记附件（与 `/cmd` 空格折叠对称），不存在保持字面文本、只关卡片——不做模糊匹配，避免把「@请你分析」这类正文误折叠成附件。新增 `fileMentionConfirmed` 信号：正文替换由输入框完成，上层只登记附件，避免重复插入吞掉空格；折叠期间 `_collapsing_mention` 守卫阻住 textChanged 重入
- **@ 卡键盘补全** (`app/widgets/bottom_input_area.py` · `app/widgets/cards/floating/file_mention_card.py`): 四项此前只能鼠标的操作改为键盘可达——Esc 两层退出（浏览态深层先回上一层并经 `browseChanged` 回写 `@父路径/`，根层或搜索态才关卡片）、PageUp/PageDown 按卡片可视行数跨页、Home/End 跳首/尾可选条目（跳过分组标题）、Ctrl+↑↓ 跳「助手/文件/会话」分组首项。Home/End 在卡片可见期间归卡片，Ctrl 修饰仍归输入框；跨页/首尾跳转前经 `_ensure_rendered` 补懒加载渲染，避免选中落在未渲染区
- **文件胶囊 Backspace 解封回卡片态** (`app/widgets/bottom_input_area.py`): 光标紧贴文件胶囊按 Backspace/Delete 第一次只解封为 `@相对路径`（工作区外用绝对路径），不再整枚删除；解封触发的 textChanged 重开文件卡片并让附件反向同步移除 chip，回到「已选未确认」状态，再按才逐字删除。@ 前不是单词边界（中文紧邻）时自动补一个空格，否则 @ 检测不成立导致卡片不弹
- **IM 网关设置页：服务总开关 + 平台在线列表** (`plugins/system-im/ui/settings_card.py` · `plugins/system-im/ui/__init__.py`): 设置 → 插件页新增「即时通讯网关」卡，顶部总开关启停整个 IM 服务（状态持久化到插件配置，下次启动按此自动连接），下方按 `GatewayPlatformRegistry` 自动列出全部平台插件，每行显示在线/连接中/已关闭/未就绪/错误与错误原因，并提供单独启停与一键重连；状态 2s 轮询（卡片隐藏即停）。新增一个 gateway-* 插件即自动多一行，设置卡无需改动。宿主设置页补两处内嵌缺陷：插件自带卡若是 `SystemCardFrame` 派生（构造时默认 `setVisible(False)`，平时靠 CardManager 管显隐），详情页必须显式 `show()`，否则配置页整页空白；此类卡同时定为内容自然高度

### 🐛 问题修复 (Bug Fixes)

- **插件运行时注册的工具在卸载后残留**: `ToolRegistry.unregister_by_source()` 按来源批量注销，`PluginToolLoader.unload_plugin_tools()` 在卸载/热重载时兜底清理——运行时注册的工具不在 manifest 工具清单里，不兜底会留下指向已卸载插件代码的悬空工具。
- **@ 卡文件列表缺内容与空目录困局** (`app/widgets/cards/floating/file_mention_card.py`): 文件不再套用 gitignore 文件级规则（`*.json` 等曾把 config/config.json、pyright.json 全滤掉，config/_tools 进去是空），目录级规则（build/、dist）保留递归剪枝；空目录/无结果改为显示「此目录为空/无匹配结果」提示行而非隐藏整卡——此前困在空目录连面包屑返回都点不到
- **@ 卡滚动极卡与闪现** (`app/widgets/cards/floating/file_mention_card.py`): 滚动↔hover 反馈循环（逐行 enterEvent→ensureWidgetVisible 再滚动）加 150ms 抑制窗 + hover 不再拖动视口；删除 widget 补 `hide()` 防 deleteLater 前重叠绘制闪现；懒加载渲染量在 FS 增量重入时不再被重置回初始值（曾致整卡重建+跳顶）
- **会话搜索限定当前项目** (`app/widgets/cards/floating/file_mention_card.py` · `app/main_widget.py`): `show_card(project=)` 接主窗口 `_current_project`，存储层走 SQL project 过滤，回落路径内存过滤，项目切换作废 TTL 缓存；会话名高亮搜索词（此前 session 分支提前 return 跳过高亮）；搜索池 30→2000 条覆盖历史全量（此前只能搜到最近 30 条），浏览模式仍展示最近 30 条，池 TTL 5s→30s 摊薄 2000 行拉取的 ~50ms 尖峰（实测），内存净增约 1MB
- **标题生成插件装了但标题不刷新（占位标题被当成「已有标题」拦掉）** (`app/main_widget.py` · `app/core/conversation/chat_session.py` · `tests/plugins/test_title_request_fallback.py`): `ChatSession.__init__` 把 `topic_summary` 初始化成 `name` 占位（`"对话 11-12 22:30"`），而 `_publish_title_request` 的守卫写作「`topic_summary` 为真即已有标题」，于是每个新会话都在第一道守卫 return，`title.request` 从不发布，`system-title-generator` 订阅了也永远收不到事件。修复：`chat_session` 新增 `DEFAULT_TITLE_PREFIX` 与 `is_default_title()`（空串或 `"对话 "` 前缀即视为未生成），`__init__` / `set_topic_summary` / 宿主守卫三处共用同一口径；宿主改为 `not is_default_title(topic_summary)` 才跳过。对照实测：修复前真实新会话 published=[]，修复后正常发布 `title.request`；端到端（真实 UIEventBus + 真实控制器 + fake `model.complete`）落到 `session.title.commit("排查登录500")`。
- **子智能体执行失败被伪装成成功** (`app/core/workers/subagent_worker.py` · `plugins/system-subagent/manager.py` · `plugins/system-subagent/ui/session_card.py`): 三处叠加导致「❌ 失败」全面显示成「✅ 成功」。① `_execute_agent_loop` 的异常被就地转成 `result="执行出错: xxx"`，`_execution_error` 保持为空 → 完成链判 `success=True`、DB 落 finished、外部注入 ✅；异常改为一律上抛走 `error_occurred` 出口。② stall 路径先删 `running_tasks` 再进完成链，executor 缺席使 `success` 恒真；失败判定改为 executor → `_finished_tasks` 归档的 error 双源，注入正文改带错误原因（原来是「(无输出)」）。③ 会话卡结果区只看 result 是否为空，存在 error 也渲染绿色「✅ 执行结果」；改为 error/失败终态/历史「执行出错:」正文三判据统一走 ❌。**读超时不再直接判死**：流式重试此前只包住建流，SSE 读超时发生在迭代期，重试从未触发；现建流+消费一体纳入重试并显式 close 旧流，client 读超时 120s 对齐主对话 600s（connect 60s；真死锁仍由 stall 的 1800s 在途硬上限兜底）。
- **子智能体结果被同批最慢任务扣住** (`plugins/system-subagent/manager.py`): 完成链此前只在流式中逐条注入，空闲态整批攒到末尾一次性交付——并行任务里一个 stall 就能把已完成结果压最长 300s。改为任务完成即注入（空闲时 hook 自动降级为 send 开新轮），交付延迟不再由最慢任务决定；批次汇总相应只补失败任务的错误正文，成功正文不重复灌上下文。
- **模型不通时子智能体永久停在「正在运行中」** (`app/core/workers/error_handler/retry_helper.py` · `app/core/workers/subagent_worker.py` · `plugins/system-subagent/ui/`): `create_api_call_with_retry` 的退避 `base * 2**attempt` 无上限，15 次累计 81915s（约 22.7 小时），重试期又只写日志不报 UI，面板只剩计时器在动，观感等同卡死。退避单次封顶 30s，子智能体重试收敛到 5 次（不可达模型约 48s 即失败）；新增 `on_retry` 回调把「第 N/5 次重试，Ns 后继续」经 `progress_updated` 投影到面板行状态位，任务完成即清空。
- **移除 UI 插件 ui 目录的 sys.path 注入** (`app/plugins/registries/ui_plugin_registry.py`): `load_plugin` 曾把每个 UI 插件的 `ui/` 目录 `sys.path.insert(0, ...)` 且卸载不回收，24 个带 `ui/__init__.py` 的插件共存时 `import ui` 的解析随加载顺序漂移——晚加载插件顶掉先加载插件的包名，引发 `No module named 'ui.speakup_ui'` 类跨插件污染（speak-up 演练/真发按钮实爆）。删除该注入：相对导入走 `ui_plugin_{name}` 包的 `__package__` 解析，本就不依赖 sys.path；全生态运行时代码仅 speak-up 一家依赖此行为（已改走自有顶层包 `speakup_core.runtime`）。配套在 ui-plugin-creator 架构文档固化跨模块导入规则（ui/ 内相对导入、共享单例放自有顶层包或 `ui_plugin_{safe}` 显式导入、禁裸 `from ui.`）。实测 38 个 UI 插件全量加载零 ModuleNotFoundError。
- **偶发空白消息卡永久不恢复** (`app/widgets/card_viewers.py`): 渲染链里有多条「静默丢渲染」分支（JS 未就绪时 deferred、线程池结果 seq 过期、`updateContent` 抛错、页面已死导致 `runJavaScript` 静默丢弃），任何一条命中后都没人负责发现「内容没落地」——已有 content-sentinel 首行就以 `_streaming` 为门，历史加载卡与流式结束后的终渲染完全在盲区，只能靠重新加载会话/重新发起对话恢复。新增 `[render-watchdog]`：每次派发渲染后 5s 做一次极小的 JS 探针（两个容器的子节点数 + 文本长度；`scrollHeight` 不可用——空文档也有 40~50px 骨架高度），发现「有内容但两个容器都空」就分三级自愈：① 复位全部已渲染基线后强制全量重渲 ② 重载骨架（治页面活着但 JS 半死）③ 三次无效才请求重建 viewer；探针 2.5s 无回音直接判定页面已死走二级。欢迎卡 / 纯图片块 / 产物本身为 0 字节的插件自定义块不参与判空，池化复用与不可见期间不计数，避免误自愈
- **`/model` 等命令的交互卡片消失** (`plugins/system-im/service.py`): 飞书 CardKit 流式上线后命令响应和 AI 回复共用同一条流式通道，`finish_stream` 只写 markdown 元素，适配器 `send()` 里的命令卡片检测（`_detect_command_card` → 带按钮的模型/会话/Agent 卡片）被整条绕过，`/model` 退化成纯文本卡片。命令类输入（`/` 开头）现在不进流式通道，回落到 `adapter.send` 的命令卡片分支；AI 回复仍走流式
- **IM 网关引擎永远不就绪** (`plugins/system-im/service.py`): `ui/__init__.py` 只注册 `GatewayService`，`system_im_engine` 从未进 `sys.modules`，而后台预热线程里是裸 `import system_im_engine`（日志「后台组件预热失败: No module named 'system_im_engine'」），引擎因此永不创建、消息路径恒报不可用。service 现自带按文件路径加载 engine 的兜底（幂等写 `sys.modules`，仍在后台线程预热），主线程 `_ensure_engine` 同走它，与 `load_root_module("service")` 之间不再有隐式加载顺序依赖
- **平台启动失败不再显示成「连接中」** (`plugins/system-im/core/manager.py`): `_start_platform_async` / `start_all_async` 的异常分支只写日志不写 `adapter._last_error`，`start()` 返回 False 时同样无原因，而设置卡的状态映射是「enabled + 未连接 + 无错误 = 连接中」，失败会永久停在黄色。现在异常写入 `类型: 消息`、无原因时兜底「启动失败（详见网关日志）」、成功时清空残留错误（错误优先级高于在线，不清会导致连上仍显示红字）
- **工具卡标题三色收敛为主题 token** (`app/utils/design_tokens.py` · `app/widgets/render_helpers.py` · `app/widgets/card_render_core.py` · `app/widgets/markdown_block_viewer.py`): 工具折叠头标题色此前写死三处（工具 `#FFA500` / MCP `#00BCD4` / 子智能体 `#9C27B0`），现下沉为 `Colors.TOOL_TITLE` / `TOOL_TITLE_MCP` / `TOOL_TITLE_SUBAGENT`，主题 YAML 用同名小写键（`tool_title` 等）即可覆盖。WebEngine 完成态、流式态与纯 Qt 路径全部改读 token
- **工具折叠头描述优先** (`app/widgets/render_helpers.py` · `app/widgets/markdown_block_viewer.py`): 模型填了 `description` 时，折叠头用它当标题替换工具名，右侧继续显示文件路径（说明与路径挤一行会把两者都压扁，分居两侧各占其位）；无说明维持「工具名 + 参数预览」，diff 统计 `+N/-N` 始终保留。标题不截断（左侧描述优先占位，宁可右侧路径被挤掉），并带全文 tooltip；右侧路径改单行省略并对超长绝对路径做首尾缩短（保留文件名），修掉路径换行撑破 header 行高、工具卡互相叠字的问题。WebEngine 与纯 Qt（MarkdownBlockViewer）两条渲染路径同步
- **编辑类工具 description 改为必填** (`plugins/system-core/tools/file_tools.py` · `plugins/system-core/tools/_tool_desc.py`): write / edit / multi_edit 的 `description` 此前是可选参数且未进 `required`，模型会成批省略（实测 deepseek 系 edit 18 次全空），折叠头退回原始文件路径，看不出这一步在做什么。现固定 `required=True` 并把 `description` 补进三个工具的 `required` 数组（共享模块缺失时自动跳过，不产生悬空 required）

### ♻️ 代码重构 (Refactoring)

- **`build_openai_client` / `chat_completion_text` 移出 SDK 稳定名单** (`app/plugins/sdk.py`): 二者只构造裸 client，服务商动态请求头（OpenCode 会话头、CodeBuddy OAuth、BCE Basic）由 worker 侧 `resolve_extra_headers` 注入，插件自建 client 必然漏头。插件要一次补全改走 `model.complete`。
- **`system-tools` 更名 `system-interact`** (`plugins/system-interact/` · `app/plugins/managers/plugin_manager.py` · `marketplace.json`): 拆分后该插件只剩技能加载/MCP 管理/旧版账户服务 上传等交互类工具，插件名与展示名「内置交互工具」对齐。`_NON_DISABLEABLE` 与组件锚点 `_SPLIT_COMPONENT_TO_PLUGIN["tools"]` 同步改写；旧 `system-tools:tools:<tool>` 禁用键迁移表补录留守工具（skill/manage_skill/upload_file/mcp_manage/mcp_list_servers），避免更名后已禁用工具回魂；`_SPLIT_CONFIG_HEIR` 保持历史名 `system-tools`（system-web 旧配置承继链锚点，与现插件名无关）。
- **多模态服务商迁出为可安装插件** (`plugins/system-providers/providers/volcengine.py`, `plugins/system-providers/providers/minimax_video.py` 删除): 豆包语音合成 / 火山方舟图像 / 豆包录音识别 / 海螺视频四个非 chat 能力服务商定义移入插件市场仓库 `drifox-plugins2` 的 `multimodal-providers` 插件（声明 `min_host_version 0.7.1`，依赖 `ProviderDef.capability_type`），主程序不再内置多模态样例。`system-providers` 回到 14 家 chat 服务商，`tests/core/test_provider_registry.py::test_system_providers_loaded_from_plugins` 的 14 家断言重新成立（此前随样例定义落地失效）。
- **平台契约去配置结构：`Platform` 枚举与 `PlatformConfig` 全部移除** (`app/gateway/base.py` · `app/plugins/contracts/gateway_platform.py` · `plugins/system-im/`): 平台 id 一律 `str`（`MessageEvent.platform` / `BasePlatformAdapter.platform_id`），`Platform("pt-awesome")` 不再 ValueError，`str(Platform.WECOM)` 得 `"Platform.WECOM"` 的坑一并消失；`PlatformConfig` 及其 WECOM/DINGTALK 字段分支删除（零调用死代码）。`GatewayPlatformDef` 只剩行为回调：`adapter_factory()` 无参、`is_enabled()`、`set_enabled(bool)`、`validate()`，平台配置完全由插件 `config_schema` + `plugin.config.read/write` 能力自管。`GatewayConfigHelper`（`system_im_core/config.py`）随之删除，manager/service 的启用判定、校验、装载全部改走 def 回调；`BasePlatformAdapter.__init__` 去参，适配器在构造里自己读配置。8 个 gateway-* 社区插件同步改造（manifest 补 `plugin.config.read/write`）
- **IM 网关抽成 `system-im` 系统插件** (`plugins/system-im/` · `app/gateway/__init__.py`): `app/gateway/{manager,session_manager,message_handler,media,text_split,interaction,config}.py`、`app/core/engines/gateway/engine.py`、`app/core/services/gateway_service.py` 整体迁入插件（core/ + engine.py + service.py，按 `module_prefixes` 声明的 `system_im_core` / `system_im_engine` / `system_im_service` 模块名加载）。宿主只留契约层：`app/gateway/base.py`、`group_history.py`、`GatewayPlatformRegistry` 与新增的 `app/core/services/gateway_access.py`（按 `WindowServiceRegistry` 全局槽 `im_gateway` 取服务，插件缺席即网关不可用）。平台适配器仍留在各自 gateway-* 插件，新增 IM 平台不改主程序、不改 system-im。能力池新增 `platform.control`（启停服务/单平台、切换启用、重连、取状态）供插件调用；日志路由 `gateway.log` 增加 `system_im_` 前置与 `gateway_access` 访问器前缀
- **`app/gateway` 收敛为纯契约层** (`app/core/{auth,net,local_service}/` · `app/gateway/__init__.py`): 旧版账户服务 OAuth、旧版账户服务 上传/EdgeOne 部署、本地 LLM API 三块与 IM 无关的功能移出 gateway 目录，分别落到 `app/core/auth`、`app/core/net`、`app/core/local_service`；`app/gateway` 只剩 `base.py`（平台契约 + 新增 `get_gateway_data_dir()`，插件不再 import `app.utils`）与 `group_history.py`，包出口不再给 local_service 当懒加载门面。顺带修 `BasePlatformAdapter.handle_message` 的 `finally` 内 `return`（SyntaxWarning，且会吞掉 finally 后续逻辑）
- **system-im 落库改走能力池** (`plugins/system-im/{engine,service}.py`): 引擎不再注入宿主 `SessionStore`，改调 `session.persist` 能力（headless 会话专用面），注入 store 仅留作测试桩回退；会话映射目录改取契约层 `get_gateway_data_dir()`（路径不变，存量数据零迁移）。README 增「宿主依赖边界」表，列清合规契约面 / 能力面 / 待还欠债（engine 的 ConversationCore 为大头）

### ⚡ 性能优化 (Performance)

- **强回收活跃窗口阈值 1000→800** (`app/core/infra/memory_governor.py`): `_WEB_MEM_THRESHOLD_MB_ACTIVE` 下调后，活跃窗口下 WebEngine 子进程 RSS 合计 ≥800MB 即触发离屏 renderer 强回收（比旧阈值更早介入）；回收护栏不变（距可视区 ≥12 批、LRU 保留最近 14、每轮 ≤12、60s 冷却）。
- **主题预览缓存读侧缩放** (`app/widgets/cards/settings/theme_style_card.py`): `_IMAGE_CACHE` 不再缓存全分辨率 QImage（1920×1080 ≈8.3MB/张），写缓存前缩到 tile 尺寸×dpr（320×120 逻辑上限，KeepAspectRatioByExpanding + SmoothTransformation）；深浅两模式 41 个主题源实测缓存 211.6MB → 9.05MB（-95.7%）。缺图主题仍写 None 防重复探盘，`_ThemeTile` 绘制二次缩放与交互不变。
- **subagent serialize 出口回收补齐** (`app/core/workers/subagent_worker.py`): `_serialize_for_api` 补 `revoke_after=True`（与 chat_worker 出口回收同构：产物+入参双扫、失败仅 warning 不阻断），子代理继承含图历史时 revive 物化的 data URI 在返回前还原为 image_ref，不再驻留到主 worker 下轮扫描兜底。
- **粘贴图片立即落盘为 image_ref** (`app/main_widget.py`): 图片附件编码复用 persist 单块路径（sha1 去重 + 原子写），content 直接产出 `image_ref` 引用块，data URI 内存驻留从「粘贴起到首次发送」缩为「仅发送瞬间物化副本」；persist 失败降级保留旧 data URI 行为，>20MB 降采样与 8-20MB 强压分支保留。
- **image_ref 块渲染分支** (`app/widgets/message_card.py`): 增量 markdown 构建识别 `image_ref` 落盘引用块，按 persist 文件路径拼 `file:///` 绝对 URL 渲染与点击预览（对齐既有 file:// 解析与加载口径），缺 file 字段回退 `[图片]` 占位。
- **子代理会话卡 WebView 懒创建 + 互斥隐藏硬释放** (`plugins/system-subagent/ui/session_card.py`): QWebEngineView 改为首次 load 懒创建（无任务时不再实例化）；卡片被其他系统卡互斥隐藏时 deleteLater 硬释放（隐藏期不再常驻 QtWebEngineProcess，单卡约 20-50MB）；再次显示按当前会话全量重灌恢复，运行中任务轮询续接。

### 📚 文档 (Docs)

- `docs/plugins/capabilities.md` 与 `plugin-creator` 技能能力表（`references/manifest.md`）对齐 88 条能力，补「能替代直连的三条优先用」指引与 `password` 字段自动加密说明。

### ✨ 新功能 (New Features) (重新发布 #3 追加)

- **托盘菜单按原生菜单明暗取色** (`app/widgets/modules/tray_menu.py` · `app/tray_manager.py`): macOS 的 `QSystemTrayIcon` 菜单被 Qt 桥接成原生 NSMenu（`QCocoaSystemTrayIcon::statusItemClicked` → `popUpStatusItemMenu:`），背景与文字由系统按 NSApp 外观绘制、与 App 主题无关，而菜单图标是我们的位图、按 App 主题取色，于是「App 深色 + 系统菜单浅色」时白图标贴浅底不可见。新增 `_native_menu_icon_theme()` 经 `NSApplication.effectiveAppearance()` 探测原生菜单明暗并在弹出时重设图标，非 macOS 平台返回 `None` 走原逻辑；菜单项创建收敛为 `_make_action`，`tray_manager` 内重复构造逻辑随之删除。
- **子代理结果逐条注入，取消批次汇总** (`plugins/system-subagent/manager.py`): 删除批次汇总通知与 `_MAX_BATCH_RESULT_CHARS` 4096 截断，任务完成即单独注入结果，错误场景同样逐条注入（此前走汇总路径会在出错时丢结果）；`_is_engine_streaming` 随汇总链一并移除，流式判定统一由注入器负责。
- **排队发送保留 hook 来源与用户卡** (`app/main_widget.py` · `app/plugins/capabilities/providers/ui_core.py`): `_schedule_busy_send` 补传 `hook_event`，空闲降级为普通发送时不再把 hook 消息误标成真实用户发言（用户气泡 + 参与标题/历史指纹）；`user_card` 提前写入发送上下文并贯通编码与续发路径，配合新增 `tests/widgets/test_deferred_send_busy_guard.py` 锁住「繁忙期发出但无人消费」的孤儿消息。

### 🐛 问题修复 (Bug Fixes) (重新发布 #3 追加)

- **HTML 卡首帧白底** (`app/widgets/card_viewers.py`): 池化复用、tab 切回、隐藏期尺寸变化后再映射时，Chromium 合成面可能以默认白底重建，表现为 HTML 区整块白底、文字色正常、滚动或切 tab 后消失（合成面首帧白 + 无人标脏）；另外 renderer 崩溃 / 表面重建后若在 `setHtml` 之后才重申透明，新导航仍以白底初始化且后续内容全走 JS 注入（无导航）→ 白底固化到 viewer 重建。修复：导航**前**前置一次透明重申，`showEvent` 与 `loadFinished` 各补一次幂等重申加整卡标脏，覆盖池化补载 / 看门狗重载骨架 / 崩溃自愈三条路径。

### ✨ 新功能 (New Features) (重新发布 #4 追加)

- **文件树卡片支持 markdown 预览：渲染态 + 三态循环** (`plugins/file-tree/ui/preview.py` · `plugins/file-tree/ui/cards.py`): `detect_kind` 新增 `markdown` 类型（`.md` / `.markdown`），用 `QTextBrowser` + `QTextDocument.setMarkdown` 渲染，`baseUrl` 指向文件所在目录以解析相对路径图片。`QTextMarkdownImporter` 不生成 `<pre>` / `<blockquote>`，代码块只有 Courier 字体、引用只有缩进，深色主题下与正文糊成一片，故逐块补底色：先在未挂载的文档上渲染并改块格式，最后一次 `setDocument` 挂载——直接改写已挂载文档每块都触发一次重排，30KB / 424 块文档实测 3.7ms → 243ms。右上角按钮变三态循环「渲染 → 源码高亮 → 源码纯文本」，源码懒加载（渲染态不预跑语法分析）；渲染延后一拍并用 token 防快速切文件时旧任务覆盖新内容，主题 / 字体真变了才重渲染（打开预览时 `set_colors` 也会进来，无判据会白渲染 240ms）。
- **文件树树模式顶栏 + 目录「打开方式」** (`plugins/file-tree/ui/cards.py` · `plugins/file-tree/ui/openwith.py`): 树模式新增 38px 顶栏（根路径 + 刷新 + 分裂按钮），与预览页顶栏同口径，切到预览页时经 `currentChanged` 统一让位，所有切页入口都覆盖。分裂按钮左半用系统默认程序打开项目根，右半拉候选列表。`openwith.py` 补目录候选：Windows 枚举 `HKEY_CLASSES_ROOT` 下的 shell 动词（`MUIVerb` / 键默认值为 `@dll,-id` 资源引用的取不到本地化名，一律跳过），macOS 扫 `/Applications` 等目录的 `Info.plist`，只认声明 `public.folder` / `public.directory` 的 bundle（IDE、终端），以 `open -a <bundle>` 启动；系统文件管理器叫法随平台（资源管理器 / 访达 / 文件管理器）。
- **预览页右键菜单与默认程序图标** (`plugins/file-tree/ui/preview.py` · `plugins/file-tree/ui/openwith.py` · `plugins/file-tree/ui/cards.py`): 接管 `QPlainTextEdit` 自带右键菜单（原生英文黑菜单与卡片两张皮），统一为复制 / 全选 / 自动换行 / 语法高亮 / 打开方式；打开方式按钮显示系统默认程序图标，注册表解析与取 exe 图标延迟到下一拍（不堵首帧），已取到图标的按钮不被主题刷新回通用图标。新增 `_SplitButton`：整块 hover 底色由控件自己画，子按钮只负责点击与图标，避免 hover 时碎成两块；系统方角阴影会在透明圆角外画黑灰边，`drawPrimitive` 一并关掉。
- **工具卡路径匹配支持相对化路径** (`app/widgets/render_helpers.py`): 插件 preview 用 `to_rel_path` 把绝对路径相对化后显示（`D:/work/DriFox/app/main.py` → `app/main.py`），Windows 下分隔符还混用，精确子串匹配必然失配，完成框里的路径退化成纯文本、点击无反应。改为回退策略：取原始路径尾部若干段（含末段目录名），分隔符归一化后在文本里找最长命中，命中片段可点但仍指向完整原路径；目录型工具（grep / list / glob）相对化后只剩 `app` 这类单段同样可点。不猜、不编造路径。
- **工作台首次打开落默认声明页** (`app/widgets/workbench_panel.py` · `app/widgets/tab_manager_window.py` · `plugins/file-tree/ui/__init__.py` · `plugins/worktree-manager/ui/__init__.py`): `WorkbenchPanel` 新增 `apply_default_landing()`，按插件 `default_landing` 元数据里的 tab_id 定位，`user=False` 不写记忆不发射信号。宿主在窗口没有 `_workbench_tab_memory`（首次打开）时调用，置于 `reconcile` 之后——插件分批注册会让 `currentIndex` 漂移，落点跑到产物页。默认落点由 worktree-manager 改为 file-tree。

### 🐛 问题修复 (Bug Fixes) (重新发布 #4 追加)

- **qfluentwidgets `RoundMenu` 信号泄漏导致退出期偶发崩溃** (`app/core/infra/qfluentwidgets_compat.py` 新增 · `main.py` · `plugins/file-tree/ui/cards.py`): 上游 `removeAction` 只做 `action.setProperty('item', None)`，不断开 `action.changed → _onActionChanged`；此后该 action 任何属性变化（setText / setIcon / setEnabled / setVisible）都会进槽，拿到 None 直接 `AttributeError: 'NoneType' object has no attribute 'setIcon'`（实测触发于退出清理期，Qt C++ 层的析构清理同样触发，业务侧拦不住）。接管 `_onActionChanged`：item 为 None 时断开本次连接并直接返回，其余逻辑逐行对齐上游。`SystemTrayMenu` / `CheckableMenu` / `EditMenu` 等子类均未覆写该方法（已核对源码），patch 基类一处覆盖全部菜单；action 再被 add 回菜单时 `addAction` 会重新连接。由 `main.py` 在 import 段调用（早于任何菜单实例化），幂等。
- **文件树图标退化成白色占位符** (`plugins/file-tree/ui/tree_widget.py` · `tests/widgets/test_file_tree_icon_async.py`): scanner 产出的路径是「项目根（正斜杠）+ 文件名（反斜杠）」拼接（`D:/work/DriFox\uv.lock`），`SHGetFileInfoW` 的真实路径查询不认混合斜杠，2ms 就返回空 HICON，整行退化成白占位。真实查询前 `os.path.normpath`，失败再按扩展名兜底。同一轮修掉两处伴生问题：图标缓存满时淘汰一半而非全清（全清会让整树图标周期性集体变白并重新排队）；`dataChanged` 改发有效索引区间（真实视图挂在 `QSortFilterProxyModel` 上，无效索引对会被 proxy 直接丢弃，曾出现「图标查到了、进了缓存，全树仍停在白占位，只有选中 / hover 的行露出真图标」）。

### 🎨 样式改进 (Style) (重新发布 #4 追加)

- **工具卡路径链接去掉常驻虚下划线** (`app/widgets/card_viewers.py` · `app/widgets/card_render_core.py`, 骨架 v81): 密集工具卡里点线是视觉噪音，改默认无装饰；hover 变主题强调色 `--accent` + 实线下划线，cursor 仍为 pointer。骨架版本 +1 使旧缓存失效。
- **路径链接去掉 title 悬浮提示** (`app/widgets/render_helpers.py` · `tests/widgets/test_tool_block_open_path.py`): hover 弹浏览器原生 tooltip 会盖住正文（长绝对路径换行后尤甚），完整路径已在 `data-open-path`，点击即交给宿主打开。
- **新增「余额」图标映射** (`app/utils/icon_name_map.py` · `app/utils/icon_name_map_light.py` · `icons/icons.qrc` · `icons/light/icons_light.qrc`)。

### 🧪 测试与诊断 (Tests & Diagnostics) (重新发布 #4 追加)

- **工具路径交互回归** (`tests/widgets/test_tool_block_open_path.py`): 相对化路径命中、混合分隔符、去掉 title 属性三类断言。
- **工作台默认落点用例** (`tests/widgets/test_workbench_panel.py`): 覆盖 `apply_default_landing`。
- **诊断脚本与池 / 看门狗用例** (`tests/debug/_probe_open_path_click.py`, `repro_subagent_overlap3.py`, `repro_subagent_overlap5.py`, `tests/widgets/test_idle_reclaim.py`, `tests/widgets/test_info_badge_font.py`, `tests/widgets/test_file_tree_preview_extras.py`, `tests/widgets/test_render_watchdog.py`, `tests/widgets/test_webview_pool.py`)。

### 🔧 其他 (Chores & Build) (重新发布 #4 追加)

- **插件市场索引自动重生成** (`marketplace.json`): GitHub Actions 按 plugin.json 重新生成（`[skip ci]`）。

### ✨ 新功能 (New Features) (重新发布 #5 追加)

- **文件树右键菜单精简，打开类动作置顶** (`plugins/file-tree/ui/cards.py`): 文件/目录的系统打开动作（「用默认程序打开」「在访达/资源管理器中打开」「打开所在文件夹」）提到菜单最上方，不再埋在底部；移除「打开方式…」与「预览」两个二级入口（双击分流与预览页自身的「打开方式」按钮仍在）；「新建文件」「新建文件夹」「刷新」收敛为仅目录节点与空白处（等价根目录）出现，文件右键不再显示无意义的目录操作。
- **mac 文件「打开方式」能标出系统默认程序** (`plugins/file-tree/ui/openwith.py` · `plugins/file-tree/ui/preview.py`): 默认程序两级反查——静态读 `~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist` 的 `LSHandlers`（零依赖，按 `LSHandlerContentTag` 扩展名或 `LSHandlerContentType` UTI 匹配，bundle id 经应用扫描缓存反查路径），未命中再走 `LSCopyDefaultApplicationURLForURL`（pyobjc，按真实探针文件取 UTI）。默认项置顶并按 bundle 路径去重；预览页在无默认标记时不再拿候选首项冒充默认（此前会把任意程序当成默认显示图标）。应用扫描目录补齐 `/System/Applications` 与 `/System/Applications/Utilities`，系统自带应用（文本编辑、预览等）此前完全不在候选里。

### 🎨 样式改进 (Style) (重新发布 #5 追加)

- **mac 右键菜单四角白角** (`plugins/file-tree/ui/cards.py`): `WA_TranslucentBackground` 只把窗口标记为非 opaque，`NSWindow.backgroundColor` 照旧填默认窗底色（浅色外观≈白灰），从 QSS 圆角外的四角露出。`WA_NoSystemBackground` 与 `grab()` / `isOpaque` 都查不出（四角 alpha=0，白角在合成层）。修法：菜单 `installEventFilter`，`QEvent.Show` 时经 `objc_msgSend` 把 `NSWindow.backgroundColor` 设为 `NSColor.clearColor`（实测四角白色像素占比 2% → 0%）。时机是关键：不能提前用 `winId()` 强创原生窗口，那会绕开 Qt 的 popup 管理路径，菜单关闭后 grab 不释放导致整个界面僵死。

### 📚 文档 (Docs) (重新发布 #5 追加)

- **AGENTS.md 增加封面图 frontmatter** (`AGENTS.md`): 补 `cover` 元数据（image / actualRatio 16:9 / 2000×1125）。

### 🐛 问题修复 (Bug Fixes) (重新发布 #6 追加)

- **打包版「打开方式」菜单图标全部消失** (`plugins/file-tree/ui/openwith.py`): 打包目录里 `QtWinExtras.pyd` / `Qt5WinExtras.dll` 双缺席——插件源文件不被 PyInstaller 分析，主代码零静态引用，hook 不收集该模块；`_icon_from_exe` 的 `except Exception` 把 ImportError 静默吞成空 QIcon。HICON→像素改纯 ctypes（GetIconInfo + GetDIBits，与 `tree_widget.py` 同源实现），不再依赖 Qt 废弃绑定（Qt6 已移除），仅走系统 shell32/gdi32/user32，打包版无需重配即可恢复图标。

### 🐛 问题修复 (Bug Fixes) (重新发布 #7 追加)
- **钥匙串写入 -25244 回退明文落盘** (`app/utils/secret_store.py`): macOS Keychain 报 errSecInvalidOwnerEdit——条目由其他签名身份创建（adhoc 重打包后 hash 变化、或开发环境 Python 先写入），`SecItemUpdate` 无所有权被拒，fail-open 降级成明文 config.json。`SecretStore.set` 捕获 -25244/-25293 删除旧条目重建（首次触发系统授权框，「始终允许」后所有权转移；拒绝则照旧明文回退）。
### ♻️ 代码重构 (Refactoring) (重新发布 #7 追加)
- **插件密码硬切明文存储** (`app/plugins/managers/plugin_config_store.py`): 用户决策放弃插件字段走系统钥匙串——`config_schema` 声明 `type: password` 的字段一律明文落 `config.json`；钥匙串时代旧值首次读取时经 `_migrate_secret_back` 迁回 JSON 并删除密钥库条目，凭据不丢，`set_values` 顺手清理钥匙串残留。服务商 API Key 不受影响（`secret_mode` 三态照旧）。

### 🐛 问题修复 (Bug Fixes) (重新发布 #8 追加)

- **正常对话跑到 1 小时被强制中断（worker 总寿命默认 3600s）** (`app/core/workers/chat_worker.py`, `tests/core/test_chat_worker_lifetime.py`): 单次 worker 总寿命上限原默认 3600s，到点后 `run()` 主循环顶部判定超限、走正常完成路径结束本轮，长重构/连续编码任务被硬切断。改为默认 **0（关闭）**：墙钟不该截断正常对话，防挂死改由 `MAX_CONTINUATIONS`（默认 8）独立承担，它只拦 Stop hook / hook 队列反复 `continue` 这条异常路径，正常对话到不了触发点。需要硬上限时仍可用 `DRIFOX_WORKER_MAX_LIFETIME_S=<秒>` 打开。同时把 `_worker_lifetime_reason()` 非法值回退目标从硬编码 `3600.0` 改为新常量 `DEFAULT_WORKER_LIFETIME_S`，否则默认关闭时用户填一个非法值会反向打开一小时截断。
- **服务商编辑卡闪现幽灵空窗** (`app/widgets/cards/settings/provider_edit_card.py`, `tests/widgets/test_provider_edit_card_no_ghost_window.py`): 能力类型行容器构造时无父对象，作为顶层窗口在屏幕上闪一下再被布局接管。改为带父构造 `QWidget(self)`，并把 `setVisible` 挪到 `addWidget` 之后（先入布局再显隐）。新增回归测试覆盖编辑已有 / 自定义添加 / 预置添加三条路径，断言无顶层幽灵 Show 事件。

### 📚 文档 (Docs) (重新发布 #8 追加)

- **贡献指南同步架构重构** (`CONTRIBUTING.md`): 技术栈更新为 Python 3.14+、依赖管理改 uv（`pyproject.toml`）；目录树反映 `core/conversation`、`core/context`、`hooks`、`plugins` 新结构；上下文说明由「LLM 压缩」改为「分层上下文管理，无损」。

## [v0.7.1] - 2026-11-11

自 v0.7.0 以来的变更 | 提交数：28 · 文件变更：44 · +3827/-315 | 贡献者：dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)

- **非活动标签卡片延迟销毁开关化（内存方案 C，默认关闭）** (`app/main_widget.py`, `app/widgets/webview_pool.py`): 非活动标签页的卡片不再随切换立即销毁，改由保留窗口延迟回收，为后续默认启用留灰度通道；默认关闭，避免影响切换手感。
- **MCP 图片内容透传到视觉模型** (`app/tools/mcp_tools.py`, `app/tools/result.py`, `app/core/workers/chat_worker.py`, `app/core/services/local_mcp_gateway.py`, `app/widgets/cards/settings/plugin_config_card.py`, `tests/core/test_mcp_image_content.py` 新增): MCP server 按规范返回的 `ImageContent` 此前四处被丢——客户端 `_call_tool` 只收 `TextContent`（`ImageContent` 无 `.text` 被静默跳过）、`ToolResult.image_data` 只容单张、视觉注入只认 `ToolRegistry` 白名单而 MCP schema 从不进 registry、内嵌 gateway 把 handler 结果硬编码成 text 块。修复：`_split_tool_content` 按 `type` 字符串分派收图片（兼容 SDK 小版本与 dict 块）；`image_data` 放宽为单 dict 或列表并新增 `as_image_list` 归一化；视觉注入改为按载荷判定，协议 A 本地路径提取仍留白名单防误伤；gateway 支持 handler 返回规范 content 块，旧 `{"text"}` handler 零改动。新增 8MB 多图总量预算，超限压缩后丢末尾并在提示文本写明省略数。末端 `_extract_content_for_api` 已支持 `image_url`，无需改动。附 53 个相关测试全过。
- **MCP 授权探活：关掉的服务也能看见授权失效** (`app/tools/mcp_tools.py`, `app/core/mcp_oauth/provider.py`, `app/core/mcp_oauth/token_store.py`, `app/widgets/cards/settings/mcp_setting_card.py`, `tests/core/test_mcp_probe.py` 新增): 新增第五态 `MCPState.AUTH_EXPIRED`（红点「授权失效」，区别于启动失败）。设置卡展开可见时触发一次探活，覆盖 `type` 为 http/sse 的**全部**服务（含 `enabled=false`，此前它们在连接表里没有条目、状态恒为「已关闭」，而 figma / notion / tencent-docs 这类 OAuth 服务的 token 过期或被撤销完全无从感知）。判定两级：本地读 `expires_at`（token 存储里早就有，UI 从未用过），已过期且无 `refresh_token` 直接判死、零网络；其余发一次 `initialize`，OAuth 型走 SDK 的 `async_auth_flow` 让 token 自动续期，一旦需要交互授权即判失效、不弹浏览器。结果按服务名缓存在内存（TTL 10 分钟，并发 3、单服务 8 秒超时），`get_status()` 统一合并后设置卡与 `mcp_manage` 两处同时受益；`connected`/`connecting` 仍以连接事实为准，`stdio` 类型不探（等于重新拉起 npx/uvx 子进程）。
- **服务商支持能力类型** (`app/core/modelmeta/provider_profile.py`, `app/core/modelmeta/provider_save_plan.py`, `app/plugins/registries/provider_registry.py`, `app/widgets/cards/settings/provider_edit_card.py`, `provider_setting_card.py`, `provider_picker_card.py`, `app/plugins/capabilities/providers/`, `plugins/system-providers/providers/volcengine.py` 新增, `minimax_video.py` 新增): 服务商支持能力类型（chat/图像/视频/语音等，服务商墙动态分组；插件经能力池按类型取配置；豆包/海螺样例定义落地）。

### ⚡ 性能优化 (Performance)

- **壁纸场景层 pixmap 跨窗口共享** (`app/core/infra/scene_pixmap_cache.py`, `app/widgets/scene_layer.py`): 同场景只保留一份解码结果、各窗口按引用复用，10 窗口实测省约 930MB。
- **renderer 终止异步收敛** (`app/main_widget.py`): 同步等待终止改为异步收敛，消除主线程最长 6s 阻塞。
- **离屏 renderer 全生命周期回收** (`app/core/infra/memory_governor.py`, `app/core/infra/rss_sampler.py`, `app/main_widget.py`): 空闲 10 分钟主动退场、关窗延后回收、新增主进程/renderer RSS 动态闸门，避免后台进程长期驻留。
- **全关标签页清空 WebView 复用池** (`app/widgets/tab_manager_window.py`): 此前 ≤4 个 renderer 会常驻（实测 260-870MB），关空后即释放。
- **subagent 任务日志/归档/注入全链路截断** (`app/core/workers/subagent_worker.py`, `plugins/system-subagent/manager.py`): 200 任务场景 793MB 常驻消除（T13 实测）。
- **池容量参数化** (`app/widgets/webview_pool.py`): 空闲池上限可用 `DRIFOX_POOL_MAX_IDLE` 调整。

### 🐛 问题修复 (Bug Fixes)

- **三处无界缓存残留** (`app/widgets/_bounded_caches.py`, `app/widgets/card_viewers.py`, `app/widgets/markdown_block_viewer.py`, `app/widgets/inline_artifact_panel.py`): Qt 渲染通道同名缓存、工具渲染缓存、`_tool_card_map` 均补条目上限与 LRU 淘汰，长时间会话不再单调增长。`_tool_card_map` 提升到 `__init__`，修掉未流式窗口切会话时的 AttributeError。
- **场景 pixmap 缓存引用计数释放 + baked 组内 LRU 上限** (`app/core/infra/scene_pixmap_cache.py`): 窗口销毁时正确减引用，baked 组不再无限堆积。
- **快速切换标签崩溃** (`app/main_widget.py`): renderer 异步收尸在多标签高频切换下会崩，改为默认关闭，保留开关供手动验证。
- **subagent 批次汇总永不触发** (`app/core/workers/subagent_worker.py`, `plugins/system-subagent/manager.py`): error/stall 出口绕过完成链，导致该批次结算点永不命中；现在所有出口汇入同一结算点并加幂等标记。
- **团队框「新建任务」外冒普通标签** (`app/main_widget.py`): 成员流式输出时点新建，每个成员都命中流式保护改走 `spawn_tab`，冒出 N 个游离标签；`_create_new_session` 新增 `force_in_place` 参数供团队入口绕过保护，窗口归属与分组不再错位。
- **file_tools 大文件卡顿与 BOM 处理** (`plugins/system-core/tools/file_tools.py`): Python 语法检查改走子进程并对大文件跳过全量 AST，避免 GIL 拖住主线程；BOM 前缀不再破坏 multi-edit 匹配，顺带清理死 import。
- **MCP 连接改用单例** (`app/plugins/capabilities/providers/tool_core.py`): 多实例并发连接导致的重复建连与状态错乱。
- **ui_session 返回完整 session_id** (`tools/ui_test_server/server.py`): `new → switch` 序列此前恒失败。
- **团队框「新建任务」在团队外冒出等量普通标签** (`app/main_widget.py`: `_create_new_session` / `_handle_team_new_task`, `tests/widgets/test_create_new_session_interrupt_save.py`, `tests/widgets/test_team_add_member.py`): 成员窗口正在流式输出时点「新建任务」，每个成员调用的 `_create_new_session` 都命中流式保护、被改写成 `TabManagerWindow.spawn_tab` 开新标签页 → 团队分组外冒出 N 个普通标签（N = 成员数），而新 run_id 只回写到旧窗口，成员表与标签分组错位。修复：`_create_new_session` 新增 `force_in_place` 参数，团队「新建任务」传 `True` 跳过 spawn_tab（就地停流 → 清空 → 新建会话，窗口与团队归属保留）；用户级新建入口默认行为不变。新增回归用例（`force_in_place=True` 不得调用 `spawn_tab`），并同步修正 `test_handle_team_new_task_rotates_run_id` 的窗口注册 —— `window_instances` 早已改为弱引用，测试仍塞强引用，`alive_window_instances()` 把 MagicMock 二次调用后成员收集恒为空。
- **插件市场工具「搜得到装不了」：搜索输出展示名、安装只认标识名** (`plugins/plugin-marketplace/tools/marketplace_tools.py`, `tests/plugins/test_marketplace_tools.py`): 市场条目 `name` 是英文 slug 主键（如 `experts-engineering`），`display_name.zh` 是中文展示名（如「技术工程专家包」）；`marketplace_search` 输出行头只给展示名且提示「原样传」，而 `_find_market_plugin` 与全部本地状态查询只认 slug，AI 按提示传中文名必然报「没有名为 X 的插件」。修复：`_find_market_plugin` slug 精确匹配优先、未命中回退展示名精确匹配（多个同名取下载量最高，与搜索排序口径一致）；新增 `_resolve_local_name` 把输入名解析成已装插件 slug，`uninstall/update/set_enabled/detail` 四处接入；`install` 先解析 meta 规范化成 slug 再查本地状态与去重；`search` 输出行补括号标识名（`演示插件 (demo-a)`），`installed` 关键词过滤与输出行同步支持展示名。新增 7 个回归用例（15 全过），与既有失败基线比对失败数不变。
- **服务商状态灯被单个最便宜模型的偶发故障误判红灯** (`app/core/modelmeta/model_refresh_service.py`, `tests/core/test_model_refresh_service.py`): 健康检查此前只挑「模型列表」内输入价最低的 1 个模型打一次 ping，该模型下线 / 被限流 / 网关路由缺失就让整家服务商显示红灯，实际换个模型就能通。改为按输入价升序取前 3 个候选（`PROBE_MODEL_LIMIT`），逐个探测、任一返回 ok 即停且不再消耗剩余候选；`auth_failed`（401/402/403，凭据或余额问题）同样立即停，换模型无意义。REST 与插件 `health_probe` 两条分支都走这套回退；无价格数据 / 无模型列表仍回退「模型名称」，行为不变。测试覆盖前 3 排序、404 回退、首个即通早停、鉴权即停、钩子回退。

### 🧪 测试与诊断 (Tests & Diagnostics)

- **内存基线采样与 RPC 驱动脚本** (`scripts/mem_baseline.py`, `scripts/mem_drive_rpc.py` 新增): 支持修复前后同口径对比，采样 CSV 落 `.perf_out/`。
- **虚拟滚动容器无泄漏断言** (`tests/widgets/test_virtual_scroll_recycle_rebuild_loop.py`): 回收重建循环后容器无残留。
- **团队新建任务 force_in_place 回归用例** (`tests/widgets/test_create_new_session_interrupt_save.py`): 断言 `force_in_place=True` 不调用 `spawn_tab`；同时修掉测试里 MagicMock 强引用导致的成员收集恒空。
- **修复两个存量失败测试** (`tests/widgets/test_identity_header.py`, `tests/widgets/test_message_card_image_attachments.py`)。

### 🔧 其他 (Chores & Build)

- **`.perf_out` 加入 `.gitignore`** (`.gitignore`): 内存实测产物只留本地。
- **marketplace.json 自动再生** (`marketplace.json`): plugin.json 变更后自动重生成 `[skip ci]`。

## [v0.7.0] - 2026-11-09 (重新发布 #7)

自 v0.7.0-beta 以来的变更 | 提交数：71 · 文件变更：230 · +11800/-1636 | 贡献者：dingma, drifox-bot, martin98-afk

### ✨ 新功能 (New Features)
- **宿主进程内 MCP gateway** (`app/core/services/local_mcp_gateway.py`, `app/plugins/capabilities/providers/mcp_core.py`, `app/tools/mcp_tools.py`): 插件可声明 `mcp.register` 能力，经 `caps_for` 取注册函数把工具 handler 登记进宿主进程内的 `ThreadingHTTPServer`（端口 `:0`）；`.mcp.json` 用 `type: http` + `url: ${LOCAL_MCP}/<name>`，连接前由 `_resolve_plugin_paths` 替换成 gateway 实际地址，复用 `streamablehttp_client` 纯 JSON 分支。MCP server 不再需要外部 python 子进程，打包版不依赖系统解释器安装 `mcp`/`httpx`；现有 stdio/sse/http 连接路径与设置页零改动。附 gateway 握手、能力注册、占位符解析 9 个单测，并用真实 SDK 客户端验证 `initialize → list_tools → call_tool` 三步。
- **壁纸场景截图脚本** (`ec1c4b8c`): wallpaper-to-theme 技能新增 `capture_scene.py`，对壁纸渲染场景做高保真截图采样。
- **coding_plan 徽标主题同步** (`04c0fa4b`): coding_plan_ring 徽标随主题切换刷新重绘，附回归测试。

### 🐛 问题修复 (Bug Fixes)
- **顶栏文字/图标撞上壁纸暗部不可读（标题栏无底色，前景色只看主题明暗）** (`app/widgets/custom_title_bar.py`, `app/utils/design_tokens.py`, `tests/widgets/test_custom_title_bar.py`): 标题栏透明、直接叠在窗口壁纸上，前景色只跟 light/dark 主题走；浅色主题（`text_primary: #2b262a`）撞上壁纸顶部的深色天空时，文字与背景亮度差不足 10%（对比度约 1.1:1，AA 正文线 4.5:1），同栏系统按钮图标还走独立资源链路、与文字不同源。修复：`CustomTitleBar.paintEvent` 在子控件之下铺一层纵向渐变雾化底（浅色白雾 / 深色黑雾，顶 1.15× / 中 1.0× / 底 0.5× 基准 alpha，中段叠纯黑壁纸仍有 5.2:1），`_minimal` 插件独立弹窗（无壁纸）跳过；新增 `Colors.TITLEBAR_SCRIM` 供主题 yaml 覆盖，非 CSS 字面量的坏值回退明暗默认，不会把顶栏刷成灰块。测试覆盖默认明暗、token 覆盖、非法值回退。
- **切换动态背景主题后背景停在旧素材（去重键用未解析的相对路径）** (`app/widgets/tab_manager_window.py`, `tests/widgets/test_tab_manager_bg_dedupe.py` 新增): `_apply_region_animation` 的缓存键直接取 YAML 里的 `animation.src`，而 25+ 个插件动态主题都写 `../../assets/chat.webp`（各自插件 assets 下是不同文件），`canvas: shared` / `fps: 15` / `opacity: 1.0` 也完全相同 → 跨主题切换时键相等且旧图层存在，直接 return，动画层继续播旧素材（配色已换、背景不动）。同一相对路径不同主题的静态背景（如 `sidebar.jpg`）在 `_apply_area_bg` 有同类问题。修复：两处键改为 `_resolve_theme_image` 解析后的绝对路径；静态分支复用解析结果，避免重复文件探测。测试覆盖「同相对路径不同文件必重建」「解析到同文件仍去重」，旧实现下前两例失败。
- **「接口入口」下拉出现两个「Responses API」选项（Phase 3 插件化遗留未清）** (`app/widgets/model_capability_edit_dialog.py`, `tests/widgets/test_model_capability_dialog_protocol.py`): 弹窗选项枚举仍内置固定项 `("Responses API", "responses")`，而 Responses API 已迁入 system-transports 插件（id=`openai_responses`，display_name 同名）也参与枚举 → 下拉出现两个同名项，选中任意一个消费端都映射到同一 transport。修复：删内置固定项，选项唯一来源改为 transport 注册表（自动 / 已注册协议插件）；存量落盘值 `responses` 在弹窗读取时归一为 `transport:openai_responses` 显示与保存，消费端 `resolve_transport_target` 对旧值的映射保留不动（已落盘配置零迁移）。
- **OpenCode OAuth 凭据被服务端提前吊销后永久 401（刷新分支永不触发、401 无自愈）** (`plugins/system-providers/providers/_opencode_oauth.py`, `plugins/system-providers/providers/opencode.py`, `app/core/modelmeta/provider_profile.py`, `app/core/workers/chat_worker.py`, `tests/plugins/test_opencode_zen_oauth.py`, `tests/core/test_auth_error_retry.py` 新增): console device/token 返回 `expires_in=2592000`（30 天，2026-11-08 实测），而 `_fresh()` 只按 `expires_at` 判临期（5 分钟余量）→ 刷新分支实际从不执行；服务端却会提前作废整条会话链（同批实测：access 打 `/models` 返 401 `Invalid credential`，其 refresh 换新返 `invalid_grant`），客户端无从感知，401 又不在重试白名单（仅网络/超时/限流/5xx），只能手动重新登录。修复三处：① access_token 加本地 TTL 上限 `ACCESS_MAX_TTL_SEC=1h`（`cache_put` 写 `issued_at`，旧缓存用文件 mtime 回填），到期必换新，自愈窗口压到 1 小时；② 服务商 `capabilities.auth_error_hook` + 通用解析 `resolve_auth_error_hook()`，OAuth 版注册 `_oauth_auth_retry`（调 `force_refresh`，10 秒内去重防并发重复刷新，整链已废时抛错归因）；③ `chat_worker._make_api_call` 收到 401 时回调钩子，成功则重建认证头重试一次，失败按原错误抛出（填错的 key 不会被反复重试）。
- **改服务商 API Key 后当前对话模型被重置为列表首项（config_id 迁移判据恒 False）** (`app/widgets/cards/global_card_controller.py`, `tests/widgets/test_provider_key_change_keeps_model.py` 新增): `config_id` 取 `sha256(API_URL + "\x00" + API_KEY)[:8]`，编辑 key 必然换 id、旧条目被删除；`_on_provider_edit_saved` 的迁移分支用 `saved_providers.get(new_config_id) is provider_info` 判身份，而 `apply_provider_save` 按 merge 语义新建了 dict，该判定恒 False → 窗口 `_current_provider_name` 与全局 `llm_selected_model` 都停在旧 id，紧随其后的 `_load_model_configs` 判「当前选择已失效」，回退到服务商列表第一项。修复：保存前捕获旧 id，按 `old → new` 映射迁移窗口选择与全局默认模型（不再依赖对象身份）；另在 `_load_model_configs` 加一层漂移治愈——旧 id 失效时用旧快照的 `provider_name`（同名多条再用配置名收窄）唯一匹配新条目，跟随新 id 并保留原模型，覆盖改 KEY、密钥解锁后的配置迁移、云同步重写条目等所有换 id 来源，多匹配仍走回退首项。测试覆盖迁移、无关窗口不受影响、保存后重载保持模型、漂移治愈、同名歧义不猜，以及服务商真被删除时仍回退首项的兜底语义（对照实验：旧实现下迁移、端到端、漂移治愈三例均失败）。
- **标题栏分支标签与当前所在工作树不符（分支缓存键是路径、没有任何失效时机）** (`plugins/worktree-manager/ui/service.py`, `plugins/worktree-manager/tools/worktree_tools.py`, `app/main_widget.py`, `tests/plugins/test_worktree_service.py`, `tests/plugins/test_worktree_tool_switch.py`): `WorktreeService._branch_cache` 以工作目录为键且永不过期，而同一目录内 `git switch/checkout`、工作树删除后同路径重建都不换键 → chip 长期显示切走前的分支。工具侧 `manage_worktree` 的 create/remove/merge 只经 `changed` 刷新工作树页，分支标签不在其触发链内（UI 侧主仓库切分支有 `branch.refresh` 兜底，工具侧无对应能力）。修复：缓存加 5s TTL 并区分「无缓存 None」与「合法空分支 `""`」，新增 `invalidate_branch_cache()`；`_SwitchReceiver` 连接 `changed` → 清缓存并对全部打开窗口重检；`switch` 已在目标工作树时也发一次 `changed`（原直接返回，陈旧标签永远等不到修正时机）；`switch_to_worktree` 幂等短路前先刷标签，路径比较改 normcase/abspath（Windows 大小写差异会误判）；流式结束补一次 `_update_branch`，覆盖模型用 bash 自行切分支的场景。配套：`_apply_branch_to_ui` 记录 `_rendered_workdir`，同目录刷新不再隐藏 chip（否则每轮闪一下），复制窗口连该标记一起继承；`_update_branch` 门面加 `_is_destroyed` 守卫。
- **跨窗口渲染页全局闸门从未生效（`_global_rendered_pages` 裸名 NameError）**: main_widget 中 4 处以裸名引用 `memory_governor._global_rendered_pages`，但该属性从未导入模块命名空间（`main_widget.py:97` 仅有模块导入，98-116 行导入的符号列表不含该变量），运行时 `NameError` 被 try/except 吞掉 → `_MAX_GLOBAL_RENDERED_PAGES=32` 的跨窗口闸门读数恒失效，`[B4-recycle]` / `[render-quota]` 两条观测日志从未打出来过。改为按 memory_governor 所有权以模块属性读。
- **渲染页计数偏低导致配额回收空转**: `_rendered_card_count` 只靠「渲染 +1 / 卸载 -1」增量记账，绕过记账的渲染入口（流式首卡立即渲染、用户气泡 viewer 补建）会让计数偏低，而偏低即判「未超配额」（`if _rendered_card_count <= quota: return` 恒真）→ 既有配额淘汰链一次都没真正执行过。`_recycle_lru_batches` 入口处检测计数脱节（计数为 0 或超过批次总数）时，按 `_batch_cards` 实况重算校准；每 20 次调用校准为既有兜底机制，非本次新增。配额约束本身未变，修的是判据读数。另修三处漏记/漏减：`_unload_batch` 与 `_recycle_out_of_view_batches` 的上/下方段改为 **detach 前按入口态**统计并递减（detach 会把池化成功卡置 `_lazy_rendered=False`，事后统计恒为 0，导致只增不减）；重建路径（`_render_messages_to_cards` 与第 1.5 步原位重建）改为**对账式** `_recount_rendered_cards()` 补记，幂等不重复。
- **强回收把当前窗口当后台砍（`isActiveWindow()` 对子 widget 恒 False）**: 旧 `_is_active_window_for_recycle()` 读 `isActiveWindow()`，而所有窗口都是顶层 TabManagerWindow 的子 widget，该值恒 False → 强回收对所有窗口一律走非活跃激进分支（600MB 阈值 / keep=8 / 无离屏护栏），`_WEB_MEM_THRESHOLD_MB_ACTIVE=1000` / keep=14 / 离屏护栏 12 从未生效，反复 kill 用户正在看的窗口造成 RSS 锯齿（实测 −242 / +280MB 级跳变）。改为委托 `_is_current_tab_active()`，仅当前标签算活跃；外层异常保底返回「活跃」以免误杀。
- **新增 `_is_current_tab_active()` 判据函数**: 供上一条使用，判「标签激活」而非 OS 焦点。旧判据 `isActiveWindow()` 在子 widget 上恒 False，事件与 `isVisible()` 在覆盖层保活页（不 hide）与 300ms 滑动期（两页同时 show）都不可信，故在 Tab 场景下以 `_tab_panel.active_index`（`TabManagerWindow.get_current_window`）为唯一状态源，单窗口 / 非 Tab 模式回退 `isVisible()`。
- **worker 无上限续命导致会话挂死（Stop hook / hook 队列反复 continue）** (`app/core/workers/chat_worker.py`, `tests/core/test_chat_worker_lifetime.py` 新增): Stop hook 持续返回 CONTINUE、或退出前 hook 队列反复注入消息时，`run()` 主循环不断 `continue`：`finished` 不发，T6-A 收尾（`executor.py`）与残留回收（`engine_session`）都不触发，实测单个 worker 最长存活 4511s。修复为在 `run()` 起点记录 `monotonic` 起算点与续轮计数，每轮 API 调用前判定总寿命（默认 3600s）与续轮上限（默认 8 次），超限走与 LoopPolicy 相同的正常完成序列（`finished_with_messages` → `finished_with_content` + `_clear_pending_response_state`），不裸 `return` 跳过收尾；hook 队列续命分支先判守卫再决定是否 `continue`。两个阈值均可用环境变量覆盖：设 `0` 表示不设上限（关闭该限制），正数生效，负数 / 非数字 / `nan` / `inf` 视为非法并回退默认，附 `[WorkerLifetime]` WARNING。两个开关各自独立判定，关闭其一不影响另一守卫。
- **自动渲染通道漏判非文本内容块（图片卡被降级到纯 Qt）** (`app/widgets/card_render_core.py`, `tests/widgets/test_render_channel_auto.py`): `_content_needs_webengine` 旧实现把 content blocks 交给 `content_to_text` 取文本再判定，而该函数对 `image_url` / `input_image` / `image` / `image_ref` 块直接跳过，纯图片与「文本 + 图片」混合消息因此被判为「纯 Qt 可渲染」，自动通道启用时整卡丢图。修复为 list 中出现任一非 `text` 块即返 `True`（图片 / 自定义 / 思考 / 工具结果 / 未来新增类型一律保守走 WebEngine），list 非空但取文本为空时同样返 `True`，空列表与空字符串保持返 `False`。该函数仅在 `DRIFOX_RENDER_CHANNEL_AUTO=1`、`DRIFOX_QT_RENDERER != 1`、非流式三者同时成立时进入，默认配置不经过该路径，属灰度通道下的潜伏缺陷，不是在用功能的既成故障。回归测试覆盖纯图片块、文本 + 图片、`text+reasoning`、`text+tool_result`、未知块类型与空列表分支。
- **滚离底部后被锚定定时器拽回（`_bottom_anchor_timer` 缺 away 守卫）**: `_bottom_anchor_timer` 未做 `_should_follow_bottom()` 守卫，用户上滚后仍逐拍把视口拉回底部；补同款 away 守卫并在离开跟随态时停表（`app/main_widget.py:19651-19657`）。
- **跳转历史后视口被拽回底部（跳转锁空窗 + `_snap_bottom_queued` 未收紧）**: `_should_follow_bottom()` 的跳转锁分支只比较 `_jump_scroll_lock_until`，尾巴（`JUMP_SCROLL_LOCK_TAIL_MS=1200`）过期后不再检查 `_is_jump_in_flight()`；而 `_is_jump_scroll_locked()` 过期后会继续查 in_flight——两个函数对同一时刻给出相反裁决，形成空窗。跳转约 3.1s 后卡片落高触发 `_schedule_bottom_snap` 队列化投递，`_snap_bottom_queued` 复查 `_should_follow_bottom()` 放行，`setValue(_landed_bottom_value())` 连续 6 次递增把视口拽到底部。修法：只在 `_snap_bottom_queued` 单点收紧，判据改为「不跟随 **或** 跳转锁生效」时 return，复用 `_is_jump_scroll_locked()`（自带 in_flight 检查与 10s hard cap）；`_should_follow_bottom()` 公共语义零改动，其余 17 个调用点行为不变。实测：对照实验两树（memint2 与 memory_savior 基线）修复前 t=5000 均被拉到 9094/9334；修复后 t=1000/2000/5000 全程停在 6/6608→6/9334，打点确认 t=554 至 5500ms 无任何 valueChanged。`tests/widgets/test_scroll_hot_path.py` 新增 2 用例（锁生效不 setValue + 锁失效照常贴底），该文件 8 → 10 passed。
- **OpenCode Go 端点 org 头处理** (`e0d9a366`): Go 公开端点与无 workspace 账号不再发送 org 头（空值头会被网关 400 且无 body），`resolve_extra_headers` 支持 callable 返回 `None` 表示省略。
- **云同步后主题被闪回本地旧值** (`42589885`): 云端同步写入的主题相关键被本地 UI 持有的旧状态回写覆盖，主题闪回旧值；同步侧对主题键做来源区分，UI 侧加短路标记防回写，附回归测试。
- **multi_edit 批量编辑非原子** (`ea8d7566`): 多处替换时报成功但整块内容丢失（非首个匹配点静默落空）；改为逐处唯一性校验，任一处失配整体失败不落盘，附回归测试。
- **团队成员窗口权限/角色对齐** (`34ee04b1`): 团队成员窗口按角色推导权限并对齐角色注入；顺带全仓 except 多异常补括号（兼容 Python 3.13 及以下）。
- **UI 删除消息前未落位占位批次** (`10fbbb11`): 虚拟滚动下批量删除消息时未先 materialize 已回收的占位批次，对应数据一起丢失；删除前强制落位防数据丢失，附回归测试。
- **纯动画主题预览回退** (`c2229a1a`): 无 image 的纯动画主题在主题卡预览时无素材可显示，预览回退 animation 首帧并增强 fallback 逻辑，附回归测试。

### 🔧 其他 (Chores & Build)
- **废弃主题清理** (`683742d8`): 移除 amber / forest / jade / midnight / slate 五套废弃主题文件。
- **插件显示名统一** (`1c104d6d` · `c133fbd8`): plugin metadata 统一 display_name 格式，各插件补充中文显示名。
- **CHANGELOG 补条目** (`9de9141b`): 为闸门裸名 / 计数校准 / 活跃判据 / worker 寿命 / 通道判定 / 行为变更补 Unreleased 条目。

### 🔄 其他变更 (Other Changes)
- **worker 超长续跑被主动截断（行为变更）**: 单次 worker 总寿命上限默认 3600s（`DRIFOX_WORKER_MAX_LIFETIME_S`），hook 续命上限默认 8 次（`DRIFOX_WORKER_MAX_CONTINUATIONS`）。超过寿命的 worker 在下一轮 API 调用前结束并走正常完成路径；超过续命上限后不再续跑。两个参数设 `0` 表示不设上限（关闭该限制），正数生效，负数 / 非数字 / `nan` / `inf` 视为非法并回退默认。正常使用路径（单次请求在寿命内、续轮不超限、用户正常响应）行为不变。`question` 与权限等待本次不处理，仍为无上限等待；这是已知的潜伏风险，尚未真实发生，且 worker 寿命守卫只在每轮循环开始前判定，覆盖不到卡在等待中的 worker，本次维持原状。该守卫属挂死防护，与内存占用无直接关系。

### 🔧 其他 (Chores & Build) (重新发布 #2 追加)
- **macOS 打包版主题音乐无声** (`build.py`): `to_remove_macos` 误删 `PyQt5/Qt5/lib/QtMultimedia.framework`（清理项 2026-05 引入，早于主题音乐功能 2026-11-06 上线），打包后 `Contents/Frameworks/QtMultimedia` 变成断链符号链接，mediaservice 插件与 `PyQt5.QtMultimedia` 均 `dlopen` 失败（`Library not loaded: @rpath/QtMultimedia`），异常被 `_apply_theme_music` 的 try/except 吞成一条 warning，用户侧无感。移除该清理项即可恢复。

### ✨ 新功能 (New Features) (重新发布 #3 追加)
- **paint 热点采样器** (`app/utils/paint_profiler.py` 新增, `tests/utils/test_paint_profiler.py` 新增): 主进程空闲仍占 ~85% CPU，native 采样只能看到 `sipQWidget::paintEvent` 一层，看不出是哪个 Python 控件在重绘。用 `QApplication.installEventFilter` 拦截 `QEvent.Paint`，按控件类累计次数并定期打印 Top 榜，报告给出「次/秒」，明显高于刷新率的类即空转重绘元凶。实现要点：不能给 `QWidget.paintEvent` 打 Python 补丁（Qt Paint 事件在 C++ 侧虚函数调度，子类覆写不流经父类 Python 方法，计数恒为 0）；过滤器必须返回 False，否则控件不再重绘。
- **paint 采样器默认开启 + 周期滚动采样** (`app/utils/paint_profiler.py`, `main.py`, `tests/utils/test_paint_profiler.py`): 用户不该为诊断加环境变量，改为默认启用：正常每轮只写一行 DEBUG，频率超 120 次/秒升级 WARNING 并点名热点类；环境变量降级为「关闭/调窗口」。改为周期滚动采样（卡顿常发生在启动很久之后，单次 30 秒窗口会错过）。修一个静默失效坑：`reset()` 原先重新绑定 `_stats`，而 eventFilter 闭包持有旧引用 → 第二轮起统计恒为空，改为 `clear()` 原地清空并补测试锁住。
- **流式 partial reply 落盘机制** (`app/main_widget.py`, `app/utils/history_manager.py`, `app/core/context/builder.py`, `app/core/conversation/message_content.py`, `app/widgets/message_card.py`, `tests/core/test_partial_reply_flush.py` 新增, `tests/utils/test_history_manager.py`): 流式会话每 25s 把半截回复标记 `_partial` 覆盖落盘，中断/崩溃后不再丢失已生成内容；`ContextBudgetAllocator` 排除 partial 消息不发给模型；`HistoryManager` 补 in-flight 保存与失败重试，保证会话数据可靠落盘。
- **partial 尾巴跳过 token 全量估算** (`app/utils/history_manager.py`, `tests/utils/test_history_manager.py`): 每 25s 为半截内容全量遍历消息列表纯属浪费（800 轮会话实测 0.45ms），改为落盘 partial 时沿用上一版 `context_usage` 占位，占用显示不在两次落盘之间来回跳。
- **上下文 tooltip 支持强制刷新** (`app/widgets/context_usage_ring.py`, `app/widgets/context_usage_tooltip.py`): `set_data()` 增加 `force` 参数，隐藏态 `_refresh` 短路时也能强制重建内容。

### 🐛 问题修复 (Bug Fixes) (重新发布 #3 追加)
- **上下文圆环 tooltip 首次 hover 错位（隐藏态短路让定位拿到空尺寸）** (`app/widgets/context_usage_ring.py`): 隐藏态 `_refresh` 短路使定位前的 `adjustSize()` 拿到空内容尺寸，`showEvent` 填充放大后位置已定死 → 气泡盖住鼠标，二次 hover 才落对。修复：`_show_tooltip` 强制刷新后再取尺寸定位；QSS polish 前后字体度量不同，show 后按最终尺寸同帧重校正一次。
- **重试状态栏刷新间隔随动画节拍漂移** (`app/widgets/message_card.py`): 原实现按「固定拍数」（50ms × 4）判定 200ms 刷新，动画节拍从 50ms 改 66ms 后间隔被拉成 264ms。改为按真实经过时间累积（`_retry_status_acc`），与定时器间隔解耦；同时光带动画 20fps → 15fps，相位按真实 dt 累加，运动速度与轨迹不变，重绘次数降 25%，与背景动画同频对齐。
- **流式光带整气泡重绘 / 背景每帧现场缩放 / 长回复 DOM 节点膨胀** (`app/widgets/modules/message_bubble.py`, `app/widgets/scene_layer.py`, `app/widgets/card_render_core.py`, `app/widgets/card_viewers.py`): 三处渲染热点。① 气泡光带无参 `update()` → 长回复（1200x3000）每秒光栅化 20 次，Python paintEvent 占主线程 34%，改为只标脏光带扫过的矩形（前后帧取并集，平均脏区 2498 px²，为整卡的 1/1441）；② 背景 `cover` 每帧现场双线性缩放（p50 3.64ms/帧），改为帧到达时按目标缩放一次并缓存，paintEvent 退化为 1:1 blit（p50 0.64ms），缓存只在几何/适配模式变化时失效；③ 骨架 v76 揭示改为 `lastChild.appendData` 复用同一文本节点，替代每帧 `createTextNode`（长回答下同一 live 容器曾积累上千兄弟节点，Chromium 每次重排线性遍历）。

### ⚡ 性能优化 (Performance) (重新发布 #3 追加)
- **背景动画解码移出主线程** (`app/widgets/anim_background.py`, `tests/widgets/test_anim_background.py`): WebP 单帧解码 1600x900 约 4.8ms，15fps 下占主线程 7.2%（paint 采样确认空转重绘里解码是最大单项），逐帧解码无法避免（446 帧全量预解码要 2.39GB，`QMovie CacheAll` 同理不可行）。改为后台线程预解码到深度 3 的帧队列（200ms 前瞻），主线程 `advance()` 只从队列取现成帧：advance p50 4.83ms → 0.024ms，max 0.097ms，150 帧零兜底；队列空回退同步解码，内存增量恒定 ≤3 帧（+16.5MB）。`prune()`/`clear()` 必须 `stop_prefetch()`，否则线程成孤儿继续解码烧 CPU（测试锁住该契约）。

### 📚 文档 (Docs) (重新发布 #3 追加)
- **`_apply_pending_shrink` 流式早退约束注释** (`app/widgets/message_card.py`): 尝试去掉该早退以修复「折叠工具区下方空白」时验证到：`finish_streaming` 已主动 `_cancel_pending_shrink()` 把挂起项交棒给非流式 `_update_height` 收敛，两条路径同时写 viewer 高度会互相打架（追踪 tick 与结束态缓动并存 → 高度锯齿）。补注释锁定约束，避免下次误删。

### ✨ 新功能 (New Features) (重新发布 #4 追加)
- **paint 采样器打包版默认关闭** (`app/utils/paint_profiler.py`, `main.py`, `tests/utils/test_paint_profiler.py`): 打包产物不随产品发布常驻诊断设施。`enabled()` 未显式设置时按 `sys.frozen` / `_MEIPASS` 判定：源码仓默认开启、打包版默认关闭；`DRIFOX_PAINT_PROFILE=1` 可在打包版强开排障（与看门狗同口径）。测试覆盖打包默认关闭与强开。

### 🐛 问题修复 (Bug Fixes) (重新发布 #4 追加)
- **bash 输出被压成「?」（复合命令整段喂给 git status 解析器）** (`plugins/system-core/tools/_shell_compressor.py`, `tests/plugins/test_shell_compressor.py`): `_compress_git` 用子串匹配，`git branch && git status` 的整段输出（分支名、tag 列表、grep 结果）被喂给 `_compress_git_status`；长格式解析不到 `On branch` 时返回 branch 默认值 `"?"`，而 `_shorter_only` 只看 token 数，`"?"` 必然通过 → 整段输出被替换为 `?` + `[saved N tok, 9X%]`。修复：解析不到有效信息返回 None（上游回退原始输出）；复合命令（`&&` / `||` / `;`）跳过 pattern 压缩，只做通用清理。

### ✨ 新功能 (New Features) (重新发布 #5 追加)
- **上下文 tooltip 定位抽离 + 隐藏期欠账补刷 + 可见期跟随重定位** (`app/widgets/context_usage_ring.py`, `app/widgets/context_usage_tooltip.py`, `c0cb8d26`): 流式 2Hz 刷新会改变气泡高度，向上弹出的气泡不跟随重定位就向下长、盖住圆环与鼠标；show 同帧无条件 `_refresh()` 会重建 legend，尺寸瞬间缩水再逐级长回 → 可见闪烁。新增 `prepare_for_show()`（递归 polish + 逐级激活布局，show 前把尺寸一次算准）、`_refresh_pending` 欠账标记（仅隐藏期被短路的刷新才在 showEvent 补刷）、定位计算抽成 `_calc_tooltip_pos` 供首显与跟随重定位复用，show 后尺寸有变按最终值同帧重校正。

### 🐛 问题修复 (Bug Fixes) (重新发布 #5 追加)
- **tooltip 新建 legend 行不计入布局（addWidget 的 reparent 把行置为隐藏）** (`app/widgets/context_usage_tooltip.py`, `25ea3131`): Qt `setParent` 语义下新建行进布局时为隐藏态，隐藏控件不计入 sizeHint，`adjustSize()` 拿到旧高度（实测 111 vs 真实 190）→ 定位错 + show 后跳变。修复：新建行先 `show()` 再 `ensurePolished()` + 逐级 `layout.activate()`，尺寸一次到位。
- **```svg 围栏前置 `<style>` 被当普通代码块 / ECharts vendor 加载失败永久空框** (`app/widgets/card_render_core.py`, `app/widgets/card_viewers.py`, `build.py`, `tests/widgets/test_chart_vendor_and_svg_fallback.py` 新增, `71d04c86`): svg-guide 规范要求 `<svg>` 前置 `<style>`，而围栏兜底只认「以 `<svg` 开头」→ 整块降级成代码墙。改为剥掉前导 style/注释/空白后须以 `<svg` 开头且含闭合标签才透传（教学片段与流式半截仍走代码块）。ECharts vendor 加载失败原先只打日志：`_echLibLoading` 恒 true、等待队列永不执行，容器永久停在 400px 空框且后续图表全部饿死（macOS 打包版漏打 vendor 实测）；onerror 改为清锁 + 清队列 + `_echLibFailed` 熔断，容器打 `echarts-failed` 显示原因，`build.py` 补打 `echarts.min.js` / `echarts-wordcloud.min.js`。
- **隐藏期尺寸变化后整卡内容被压成竖条** (`app/widgets/card_viewers.py`, `tests/widgets/test_surface_resync.py` 新增, `548a664c`): CodeWebViewer 在 QStackedWidget 隐藏页期间窗口 resize、或 WebViewPool 跨顶层 reparent 后，Chromium render surface 与 widget 尺寸失配，整卡内容被压进左侧约 1/6 宽的竖条，拖动窗口才恢复。Qt 5.15 无公开 API 读 surface 尺寸，修复：重新可见后「宽度不动、高度 -1 再复原」抖一次几何逼 Chromium 重发 view size，两次 resize 跨事件循环防合并；`DRIFOX_SURFACE_RESYNC=0` 可关（对照排查用）。

### ✨ 新功能 (New Features) (重新发布 #6 追加)
- **服务商健康检查与真探测** (`app/core/modelmeta/model_refresh_service.py`, `app/core/workers/chat_worker.py`, `app/widgets/cards/settings/provider_setting_card.py`, `plugins/system-providers/providers/*`): 状态点改三态语义（不通即红，tooltip 显示中文状态/探测方式/时间）；chat_worker 请求结果实时回写健康状态 + `report_result` 实时校准通道（只写状态两键 + 写放大防线）；1h chat 端点真探测（bearer/anthropic/none 认证，`max_completion_tokens` 兜底）与列表探测双计时键解耦（列表 24h / 健康 1h）；OAuth 插件类可声明 `capabilities.health_probe` 在插件内换短效凭据打聊天端点（OpenCode Zen/Go、GitHub Copilot、CodeBuddy 已接入），验出 `/models` 列表探测永远看不到的凭据吊销；探活自动挑 models.dev 输入价最低的模型（免费优先，无价回退当前模型）。
- **能力池报错事件与窗口定向** (`app/core/conversation/backend.py`, `app/core/infra/ui_event_bus.py`, `app/plugins/capabilities/catalog.py`, `app/plugins/capabilities/providers/ui_core.py`): backend 新增 `conversation_error(dict)` 结构化报错信号（window_id/session_id/provider/model/message/error_type/timestamp）并同步广播到 `ui.events` 全局总线；能力池新增 `model.set`（设置窗口服务商/模型，只改窗口实例态不写全局默认）与 `stream.errors`（订阅宿主窗口报错，全局监听走 `ui.events`）；`model.set` / `session.read` / `session.write` / `session.send` 支持 `window_id` 定向到指定窗口，为「报错自动换模型」插件铺路。

### ⚡ 性能优化 (Performance) (重新发布 #6 追加)
- **场景层渲染优化** (`846b2a3ca`): 摘除常驻 QGraphicsEffect（opacity 传导 / blur 离屏烘焙），BackgroundClock 失焦降帧，GL 承载与 raster 回退。

### 🎨 样式改进 (Style) (重新发布 #6 追加)
- **设置卡主题响应** (`f9dee94c2`): 各类设置卡随深浅主题切换即时刷新。

### 📚 文档 (Docs) (重新发布 #6 追加)
- **健康检查文案与 CHANGELOG 同步** (`6005bc01e`, `78af1a0a3`)；**plugin-creator 技能能力目录快照补全**（12 项缺失能力 + `window_id` 定向与 `conversation_error` 全局事件语义，`24c277366`）。

### 🔧 其他 (Chores & Build) (重新发布 #6 追加)
- **回滚无关格式化** (`38a9b869a`): 回滚 ruff format 对既有代码区域的无关格式化（项目约定禁 ruff format）。

### ✨ 新功能 (New Features) (重新发布 #7 追加)
- **MCP 图片内容透传到视觉模型** (`b34d6a44`, `f15d16be`, `007c0305`, `0109a010`, `9ef6c248`): MCP server 按规范返回的 `ImageContent` 此前四处被丢——客户端 `_call_tool` 只收 `TextContent`（`ImageContent` 无 `.text` 被静默跳过）、`ToolResult.image_data` 只容单张、视觉注入只认 `ToolRegistry` 白名单而 MCP schema 从不进 registry、内嵌 gateway 把 handler 结果硬编码成 text 块。修复：`_split_tool_content` 按 `type` 字符串分派收图片（兼容 SDK 小版本与 dict 块）；`image_data` 放宽为单 dict 或列表并新增 `as_image_list` 归一化；视觉注入改为按载荷判定，协议 A 本地路径提取仍留白名单防误伤；gateway 支持 handler 返回规范 content 块，旧 `{"text"}` handler 零改动。新增 8MB 多图总量预算，超限压缩后丢末尾并在提示文本写明省略数。工具动作弹窗同步兼容多图 `image_data`。附 53 个相关测试全过。
- **MCP 授权探活：关掉的服务也能看见授权失效** (`d9fb05ea`): 新增第五态 `MCPState.AUTH_EXPIRED`（红点「授权失效」，区别于启动失败）。设置卡展开可见时触发一次探活，覆盖 `type` 为 http/sse 的**全部**服务（含 `enabled=false`，此前它们在连接表里没有条目、状态恒为「已关闭」，而 figma / notion / tencent-docs 这类 OAuth 服务的 token 过期或被撤销完全无从感知）。判定两级：本地读 `expires_at`（token 存储里早就有，UI 从未用过），已过期且无 `refresh_token` 直接判死、零网络；其余发一次 `initialize`，OAuth 型走 SDK 的 `async_auth_flow` 让 token 自动续期，一旦需要交互授权即判失效、不弹浏览器。结果按服务名缓存在内存（TTL 10 分钟，并发 3、单服务 8 秒超时），`get_status()` 统一合并后设置卡与 `mcp_manage` 两处同时受益；`connected`/`connecting` 仍以连接事实为准，`stdio` 类型不探（等于重新拉起 npx/uvx 子进程）。

### 📚 文档 (Docs) (重新发布 #7 追加)
- **plugin-creator 发布前置清单与双仓副本说明** (`91d569a8`)；**MCP 图片透传能力文档** (`a42b1cf3`)。

### 🔧 其他 (Chores & Build) (重新发布 #7 追加)
- **插件市场 README 自动再生** (`a07b2d01`)。

## [v0.7.0-beta] - 2026-11-08

自 v0.6.15-beta 以来的变更 | 提交数：88 · 文件变更：274 · +23378/-3993 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)
- **动态背景与主题影音系统**: 主题 `backgrounds` schema 新增 `overlay` 动态覆盖层与 `music` 区块；新增 `VideoOverlayLayer` 视频混合组件（multiply 混合、mask blending、亮度提升、window/sidebar/chat_area/scene 区域切换），主窗口挂载消费链路；主题背景音乐播放器（ThemeMusicCard）接线主窗口，支持焦点暂停与音量设置；动态背景动画检测带回归测试；系统插件主题图标与 SVG 素材更新。
- **主题模式与记忆**: 主题模式管理（auto/light/dark 三态）；用户选择主题跨模式记忆；默认主题定义集中化；detail frame 样式随主题切换刷新；fallback 主题色兜底。
- **壁纸转主题（wallpaper-to-theme）**: Wallpaper Engine 壁纸迁移脚本与评估用例；scene_layer 新增前景层（foreground）像素级对齐与回归测试；装饰层 fit_width/fit_height 缩放选项与视口稳定定位；动画编码默认宽度 800 与模糊建议；技能文档同步更新。
- **助手中心记忆治理**: 记忆分区（sections）管理与 tone 配比（分区配额按 tone 比例同侧平分）；记忆条目删除与分区处理；助手与插件系统日志增强。
- **插件依赖冲突治理**: PluginManager 依赖冲突检测与解决（按 dist-info METADATA 判版本，冲突时让出方 load_blocked），诊断报告同步更新。
- **云同步可靠性**: 进程级文件锁防双开并发访问；脏状态上传重试与初始同步失败处理。
- **OpenCode OAuth**: OpenCode Zen/Go 新增 OAuth device-flow 登录，保留 API Key 方式。
- **会话 handoff**: 交接文档机制保证任务结果在新会话可达。
- **QWebEngine 子进程保护**: 清理孤儿进程时跳过活跃子进程，附回归测试。
- **其他**: scanner 子进程 Windows 下隐藏控制台窗口；工具消息移除可选 name 字段防 API 400；LLMSettingsCard 全宽模式与动画支持；思考摘要首行加粗标题上移至折叠框 summary 行；渲染环境平台推荐 profile（render_env）与一致性测试；legacy quota keys 防旧配置发送空值；session.read 能力增强 AI 响应上下文；后台时钟 idle 轮询与场景层几何同步。
- **bash 自杀守卫**: 命令工具新增永久开启的自身进程保护（`app/tools/self_guard.py`），宿主统一闸门 `ToolExecutor.execute()` 拦截所有带 `command` 参数的工具调用（与命令来自哪个插件无关），能力池 `process.start` 的 argv 同样过守卫：目标 PID 等于当前进程、目标名等于自身镜像名（`taskkill /IM`、`killall`、`pkill`、`Stop-Process -Name`、`wmic ... call terminate` 等）、或 POSIX `$PPID` 一律拒绝。不受沙箱开关控制、不弹审批；清理其它进程的命令照旧放行。另加宽泛层：命令同时出现杀进程倾向与自身标识（当前 PID 字面量 / `getpid()`·`getppid()`·`$PPID` / 自身镜像名 / `psutil.Process().kill()`）即拒，覆盖 `python -c "psutil.Process(<pid>).kill()"` 这类动态构造；纯文本提及 kill 且无自身标识的照旧放行。
- **分享记录下载/导入**: 「分享记录」卡新增「导入」按钮：json 会话与项目压缩包（.drifox_project）类记录在有远程链接、本地无文件时，下载落盘后直接经能力池导入当前项目（会话入历史 / 项目恢复，提示由宿主导入流程弹出）；manifest 显式声明 `session.history.write` 与 `project.write` 能力，能力不可用时降级提示。同卡修复：下载成功后列表全量重载导致滚动位置重置到顶部，现改为记录行内就地刷新按钮（下载/导入 → 打开），不再清空滚动区。
- **插件设置页改主从结构**: 「设置 → 插件」原先把所有 config_schema 自动卡平铺成一列，插件多了只能滚动找，不同插件的同名配置块（如「上下文管理阈值」与「上下文压缩阈值」）分不清归属。现改为左侧可搜索插件清单 + 右侧详情（配置 / 权限 / 关于），列表来源从「注册了设置卡的插件」改为 PluginManager 全量清单：没有 config_schema 的插件同样出现在列表里，可查看 manifest 声明的权限与关于信息。搜索覆盖插件名、描述、字段名与能力 id，支持全部 / 待配置 / 已启用 / 已停用筛选，待配置置顶。config_schema 新增 `required` 字段标记：必填项为空时字段名带星号、插件行标「待配置」并置顶。插件自定义设置卡（`register_settings_card` 非自动卡）在详情页配置 tab 渲染，插件独立设置大 tab（`register_settings_tab`）机制保持不变。
- **审批倒计时同款环形徽标**: 抽出公共控件 `CountdownChip`（进度环 + 剩余时间，分档变色，danger 呼吸光晕），提问卡与审批卡共用。审批徽标原「N s 后自动拒绝」文案写死了 deny 语义（配置 allow/AI 审核时显示错误），改为 tooltip 说明按「安全中心 → 审核处理」配置处理。
- **提问超时（插件化）**: `question` 工具从 system-tools 拆出为独立插件 `system-question`（tools + ui）。超时策略全部在插件内实现，宿主只提供 `question.control` 能力（订阅生命周期 / 读快照 / 代答 / 倒计时）。三种模式：不设置超时（默认，行为零变化）/ 超时跳过（未答题标记已跳过）/ 超时 AI 判断（由模型代答，结果带 `[AI 代答]` 标注，失败自动降级跳过）。每题独立计时（翻页重置），提问卡右上角显示倒计时徽标。配置在「设置 → 插件 → 提问工具设置」；超时判断模型为模型下拉（新增 config_schema `model` 字段类型，选项经 `provider.list × model.enumerate` 能力动态填充，空值 = 跟随当前会话模型）。
- **工具插件拆分**: `system-tools` 拆为 `system-core`（文件/终端/待办）、`system-web`（websearch/webfetch + 搜索 API Key 配置）、`system-question`（提问）、`system-team`（团队协作）、`system-diagnostics`（get_diagnostics / lsp），原插件保留技能加载/管理、MCP 管理、旧版账户服务 上传。插件启停、工具级禁用键与搜索 Key 配置均有一次性迁移。
- **模型协议入口手动选择**: 「接口入口」下拉收口到「服务商 → 模型列表 → 齿轮 → 模型能力」弹窗（参数卡不再渲染：渲染是配置驱动的，键不存在整行不出现，而三条注入链都不产出该键 → 死循环；能力弹窗里手选的插件被禁用/卸载时原值单独成项保留，不静默回退自动）。选项为自动 / Responses API / 已注册协议插件动态枚举，手选值按模型落盘（`ModelOverrides` 同条目）并在 worker 分派单点生效；旧键 `使用ResponsesAPI` 显式设置时优先。子智能体链路对齐 `responses` / 自动，手选插件通道警告回退。
- **gpt-6 思考流式**: Responses 请求补 `reasoning.summary="auto"`（官方语义：不显式 opt in 就不返回思考摘要，此前只发 `effort` → 服务端只给 reasoning_tokens，UI 一个 reasoning delta 都收不到）；服务端 400 拒绝该字段时去掉后重试一次。Responses API 自动判定改为按 gpt 主版本号（≥5）通用匹配；恢复 worker `_chat_transport` 测试注入点读取（a6946c9f5 搬迁回归）。
- **Responses API 插件化（Phase 3）**: `/v1/responses` 从 worker 原生通道迁入 `system-transports/transports/openai_responses.py`（id=`openai_responses`）：请求组装（input/instructions/tools/reasoning.summary/max_output_tokens）、SDK 流事件归一（reasoning/content/tool_call 三段/usage/finish）、错误映射全在插件内；worker 与子智能体统一按 `protocol_dispatch.resolve_transport_target` 解析 transport id，删除 `_build_responses_kwargs` / `_process_responses_stream` 与子智能体非流式 responses 实现（主程序净减约 400 行）。adapter `protocol` 字段补 `responses` 声明；SDK 新增 `messages_to_responses_input` / `tools_to_responses` 两个稳定符号。子智能体改走同一 transport + StreamEvent 聚合，不再有独立 responses 分支。

### 🐛 问题修复 (Bug Fixes)
- **关 tab 必现崩溃修复（system-timer 事件桥悬挂连接）**: 关闭任意标签页稳定触发 `TypeError: native Qt signal is not callable`（C 层异常，excepthook 连 traceback 都拿不到）。根因：`TimerScheduler._ensure_subscriptions` 清桥分支只 `bridge.event.disconnect()` + `deleteLater()`，未断开 `_connections` 中 backend 5 个对话流信号到桥的订阅，悬挂连接留到桥析构批次清理时炸出。修复为删桥前按 `handler.__self__ is bridge` 精确断开并同步清 `_connections`（与 `stop()` 逻辑一致）。附带改进：`main.py` 全局异常钩子补 no-tb 兜底——`exc_tb` 缺失时读 `exc_val.__traceback__`，仍无则 dump 主线程当前栈，纯 C 层异常不再只留一行孤立错误文本。回归测试 `tests/plugins/test_system_timer_bridge_cleanup.py`（清桥后 emit 不得穿透调度器），复现链 `tests/debug/repro_close_tab_full_boot.py`。
- **动态背景黑屏与树影不可见**: raster 引擎忽略 Multiply+opacity 组合导致黑屏——透明度烘进帧并白预混合修复；cover 支持垂直对齐 position，竖版素材配 top 对齐树影密集区不可见；跨主题共享路径规范化清除 `../` 段。
- **装饰层视口定位**: 宿主隐藏/布局未完成时按视口定位，并修重复 apply 残留。
- **流式思考显示回归**: 恢复国外模型思考字段归一（流式思考内容不显示）；Responses API 判定按 gpt 主版本号通用化，修 gpt-6-luna 漏判；恢复 worker `_chat_transport` 测试注入点读取。
- **启动与内存性能批次**: MCP/LSP SDK 改按需导入（延迟启动批次）；懒排空期间批量高度提交 + 空 doc 上报黑窗；代码块高亮 memo LRU；视觉图片发送后回收与压缩 LRU；thread_guard 仅启动时打墓碑；幻觉工具分派的 mcp_manager 空指针防护；perf_regression 版本漂移修复。
- **tools schema 稳定**: 插件变更期间保持 tools schema 稳定，防止快照失效。
- **OpenCode Go (OAuth) 对话 400（响应体为空）**: `extra_headers` 里 `x-opencode-org-id` 的取值 callable 在「Go 公开端点」或「账号无 workspace」时返回空串，通用头解析原样写出，网关对空值 org 头直接 400 且不回 body（日志只剩 `Error response body:`，无法归因）。修复：`resolve_extra_headers` 支持 callable 返回 `None` 表示省略该头；opencode 插件对 Go 端点（`/inference/go/`）与无 workspace 账号不再发 org 头（带任意非空 org 打到 Go 端点会 403）。回归测试 `tests/plugins/test_opencode_zen_oauth.py`。
- **transport 重构回归**: 修复重构后 12 个遗留测试失败。
- **agent_trace 日志**: session 就绪与聚合条件日志改进。

### 🔧 其他 (Chores & Build)
- **市场自动再生成** (`4f53bb93` · `7e722e0b`): plugin.json 变更自动再生成 [skip ci]。
- **协议入口键排除** (`fb932f12`): 协议入口配置键加入排除集合。
- **crema 素材迁出** (`8cbca236`): 动态树影素材迁出系统主题（迁至 drifox-plugins2 crema-leaves 插件）。

## [v0.6.15-beta] - 2026-11-06

自 v0.6.14 以来的变更 | 提交数：34 · 文件变更：107 · +5593/-583 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)
- **模型选择与推理强度** (`173cd32b` · `34edae26`): 模型选择逻辑优先使用 config_id；推理强度值归一化处理，撤销功能增强并精确匹配会话。
- **插件市场诊断与 tarball 分发** (`4ba818fe` · `3c9bbd02`): 市场新增插件诊断与详情视图；插件安装器与市场管理器支持 tarball 包。
- **工作树切换工具** (`c9895c55` · `5e2a048f`): worktree 工具支持切换工作树并自动变更目录；死 workdir 自动恢复到主仓库根并增强路径检测。
- **代理配置增强** (`9f8958b2`): 支持系统代理自动检测，相关 UI 组件同步更新。
- **插件 watcher 宽限期** (`cfe277a9`): 插件 watcher 抑制宽限期防止过早复活。
- **配置卡重放** (`d42be028`): 插件变更广播前重放 pending 配置卡。
- **ScrollBar 事件守卫** (`ce35696d`): ScrollBar 事件类型守卫，防止事件混淆导致崩溃。
- **归档后项目卡展开** (`4b32b48e`): 会话归档后项目卡保持展开，支持连续用户操作。
- **数据库测试** (`cc7c91e1` · `67a95151`): 索引创建/删除前缀约束测试；upsert 与 DDL 关键字不误判为表名。

### 🐛 问题修复 (Bug Fixes)
- **撤销错轮截断** (`f2265783`): 撤销目标改按 message_index 定位，杜绝错误轮次截断。
- **sip 已析构 wrapper 硬拒** (`7cf435e2`): ToolRegistry 监听者引用硬拒 sip 已析构对象，窗口关闭时注销。
- **quick-win 批量修复** (`00c28265`): BOM utf-8-sig、watcher deps 忽略、webengine locales 保留、rgba alpha=180，附回归测试。
- **SubAgentTaskStore 零行更新告警** (`044b1161`): update_status 零行命中时告警（任务缺失或并发清除）。
- **subprocess.run 编码** (`5c35ce08`): 显式指定编码，修复 Windows 下 UTF-8 处理错误。
- **扫描签名对齐** (`d50d58c8`): initialize 扫描签名与 rescan 弱签名对齐（mtime 排除），偿还过期测试 spy lambda。
- **stdio 命令跨平台回落** (`086e275d`): 修复 mac/linux 上 command=py 启动失败。
- **市场包名归一** (`019bbbb0`): 依赖检查包名小写归一，调整市场 URL 拉取顺序。
- **worktree switch 带 session_id** (`0f0010b8`): worktree 切换请求确保携带 session_id。
- **测试断言修正** (`5b554769`): test_show_card_keeps_search_query 可见性断言修正。

### ♻️ 代码重构 (Refactoring)
- **调试日志清理** (`5616ad00`): 移除卡管理与 UI 插件注册表的临时调试日志与注释。

### ⚡ 性能优化 (Performance)
- **MCP token 常驻 worker** (`74528864`): 每调用一线程改为持久类级 worker（single-flight 队列、weakref job、sip 硬校验）。
- **webengine 孤儿清理提效** (`d9b5960b`): psutil 全表枚举改 tasklist 子进程，同步修正过期 qwebengine 匹配模式。
- **LSP import 预热** (`984946d2`): 60ms 预热 LSP import 链，N17 import lock 523ms 拆为两个 <500ms 段。
- **插件重载延迟** (`fbfada36`): 合并插件重载延迟至 8s（避开启动忙窗口），12s 兜底与 8.5s watcher 抑制延长。

### 🔄 其他变更 (Other Changes)
- **locales 全量删除** (`38191707`): build.py 翻译回全量删除（-17.4MB）。
- **MCP 门禁口径测试** (`222348ed`): 锁定门禁指纹与卡片 key 同口径（含 stdio 命令回落）。

### 🔧 其他 (Chores & Build)
- **市场自动再生成** (`448354cc` · `15fa3f1f`): plugin.json 变更自动再生成 [skip ci]。
- **工作树 merge 冒烟测试** (`9b9cbe61` · `1eb18ffe`): 临时验证后撤销（净零）。

## [v0.6.14] - 2026-11-03 (重新发布 #3)

自 v0.6.14-beta 以来的变更 | 提交数：19 · 文件变更：81 · +3293/-215 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)
- **插件注册表独立设置页** (`0ec7c82f`): 插件注册表支持独立设置 tab，设置卡可脱离大设置页单独注册呈现。
- **内存仪表动态配色** (`4dc1988e`): memory gauge 按占用比率动态调整颜色，比率处理逻辑增强。
- **v2 推理渲染增强** (`69cc5c21`): 推理区高度约束与容器逻辑增强，流式推理展示更稳定。

### 🐛 问题修复 (Bug Fixes)
- **「撤销到这里」错定位轮次，一次误删上百条消息** (`app/main_widget.py`, `tests/widgets/test_undo_round_index_virtual_scroll.py` 新增): 长会话滚出视口的批次被虚拟滚动回收后 `_batch_cards[idx]` 变成 `None`（只留等高占位），`_find_user_round_index_for_card` 首选的反查路径因此找不到目标卡片，降级去遍历 `chat_layout` 数 user 卡 —— 可布局里只剩视口附近几张卡，被回收的批次只剩占位 QWidget，数出来的 `round_index` 严重偏小。真机事故（会话 `c9b78296`）：撤销 23:17 的一条 user 消息（真实 `round_index=22`）被算成 5，`_truncate_session_from_user_round` 从第 5 轮起截断，**172 条消息（含 40 分钟的团队汇报与会话产出）被静默删除**，撤销条目 60 秒 TTL 到期后彻底不可恢复。修复：①定位改以 `card._message_index`（批次下标，回收不改）反算 `round_index`，失败再反查 `_batch_cards`，两路皆失败返回 `None`，**彻底删除布局遍历降级**；②`_undo_from_message` 以 `_message_index` 反算值为权威，与 `card._round_index` 不一致时告警并采信反算值；③大额撤销（>20 条）弹 `QMessageBox` 二次确认，显示条数、起始轮次与被删首条内容。新增 6 条回归测试锁定三件事：回收后仍能正确定位、`_round_index` 偏小时以 `_message_index` 为准、无法定位时返回 `None`（宁可失败也不错删）。
- **ScrollBar 事件混淆崩溃** (`02a0151b`): 修复 ScrollBar 事件混淆导致的崩溃与折叠态矮内容高度异常。
- **目录单元跨设备合并** (`545ad600`): dir 单元合并以三方内容合并取代跨设备 Lamport t 比较，避免同改误判。
- **工作台自动展开逻辑** (`dc1be7a0`): 自动展开逻辑计入 workbench 宽度并维持折叠状态，不再误展开。

### ✨ 新功能 (重新发布 #2 追加)
- **icon_config 缓存与设置卡重建优化** (`819dfe2d`): PluginInfo icon_config 实例哨兵缓存（重扫重建即失效），LLMSettingsCard 重建错峰逐帧。
- **云同步绑定自动恢复** (`8e3129c7`): ConfigSyncService 绑定后自动 resume，后台取 token 后主线程 enable。
- **TraceCollector 共享 hub** (`e842b7d4`): 共享 hub 模块单例跨 widget 生命周期持久化，deleteLater 不 dispose。
- **搜索高亮主题色** (`4e1b0538`): 主题补 search_highlight 键并更新 UI 组件取色来源。
- **sandbox 路径解析** (`9a703b3a`): sandbox_check_tool 相对路径正确解析，补写边界测试。
- **用户自定义人格** (`c0b5eebd`): persona 管理支持用户自定义人格与加载逻辑增强。
- **插话上下文管理** (`aaac4fb4`): 插话处理管理 pending command 与 skill 上下文。

### ✨ 新功能 (重新发布 #3 追加)
- **主题切换刷新增强** (`8285d5aa` · `99f652bd` · `ae49e32a`): provider icon 随主题重取并对自定义 provider 回退，FileMentionCard 及其条目配色同步，池化 viewer 的 CSS 变量注入完整性补齐。
- **插件热重载与清理保真** (`47973246` · `75e8996f`): 热重载 dedup 锁、精准全量目标保留、组件卸载释放 host 资源与 UI 注册注销；QWebEngineView 安全移除避免热重载崩溃。
- **组件开关空态提示修正** (`696c64fe`): 空态提示按组件实际开关状态显示。

## [v0.6.14-beta] - 2026-11-02

自 v0.6.13 以来的变更 | 提交数：75 · 文件变更：268 · +26007/-10870 | 贡献者：dingma, drifox-bot, mading

### ✨ 新功能 (New Features)
- **插件市场工具组件** (`a0c81665`): 新增安装/卸载/更新/启停等 6 个市场管理工具及对应测试覆盖。
- **子智能体插件化落地** (`d7d8c376` · `7fc55a19` · `1624bace` · `d31ae21b` · `0bbe3dd6`): 子智能体运行区与会话卡迁入 system-subagent 插件；管理与团队工具重构；`subagent.run` 开放 ui 面；/subagents 命令迁入插件；结果注入迁移至 manager 经 session.send 发送。
- **插件贡献注册表与项目技能源** (`4060c70b` · `9e99ac0d` · `f2a8fdb3` · `838a9cc2` · `89a98772` · `a403d324` · `8e4aacc4` · `87d824fe`): 新增 skill_source/command/agent 三类动态贡献注册表，SDK 暴露注册表，插件禁用整组注销；项目技能源 provider（.drifox/skills 扫描 + 助手级开关 + 设置卡 Switch）；内置 project-skill-creator 技能；/skill 与命令候选按会话项目动态求值，auto_enable 条目自动进偏好技能段。
- **命令/智能体贡献回落** (`f4cf8312`): 插件贡献的命令/智能体接入 execute 与 get_agent 回落。
- **消息卡内嵌面板槽位** (`e8d31181`): UIPluginRegistry + MessageCard 支持插件注入内嵌面板。
- **上下文用量快照后台化** (`28cba64a` · `d19ade24`): 上下文用量快照任务后台化与 UI 刷新；MCPListSettingCard 可见性刷新；TraceCollector 消息投影优化。
- **定时任务触发模式** (`a45e3cf5` · `c87d82ba`): session.send 支持 queue/skip/hook 三种模式，timer 能力增强；长任务 deadline 提醒。
- **ui.notify 增强** (`d0625593`): 支持 kind(success/warning/error/info) 与 duration 参数，插件通知统一走能力池前置。
- **团队管理增强** (`86635503` · `204fc4ee`): team 管理能力增强，支持非成员交互；补齐团队管理与能力测试。
- **PluginChanged net-zero 合并** (`16331d28` · `ccbe9cff`): PluginChanged 消息 net-zero 合并并增强 team leave 后 UI 同步；传输键剥离保持持久化干净。
- **工具思考独立卡** (`947d88b6` · `4bfea027` · `657613d2` · `bc439e36`): 工具与思考独立卡片（streamlined 模式）；可见性/高度管理、用户调高与平滑过渡；紧凑模式工具/思考区移至消息内容下方；流式工具区位置调整。
- **workdir 契约迁移** (`3173e004`): key_documents 迁移至 project_workdir，worktree 管理后台处理增强。
- **配置同步远端权威** (`0a5c1ddc` · `f8e64e51`): 初始合并期本地改动不覆盖远端；同步模拟支持故障注入与配置管理。
- **v2 live 渲染增强** (`98fb5dee`): markdown 与内联 HTML 处理增强。
- **动态颜色适配** (`70ee5362` · `758afec9`): 按背景亮度动态调整前景色，提升多组件可读性。
- **主题 epoch 与启动探针** (`9417a8ed` · `2be22a8c`): 插件页主题外观 epoch 管理优化刷新；主题切换探针与最小启动诊断。
- **TTFT 追踪** (`0924f04b`): 工具调用 TTFT 追踪与主题处理诊断增强。
- **字体同步** (`e2443ce1`): 消息卡与 tab 管理器字体处理同步。
- **内联面板历史加载** (`7a1c8489`): 会话重载时内联面板加载历史消息。
- **分支刷新** (`50effee6`): 分支刷新清缓存并更新标签显示。
- **MCP 卡与清理卡增强** (`50d8ab7a`): MCPListSettingCard 与 theme_style_card 功能增强；SystemCleanerCard 动态 UI 元素。
- **孤儿临时页清理** (`283b3cb9`): 保留活跃目录，清理死目录临时页。
- **输入区命令胶囊** (`bd1db3ba`): /命令 折叠淡黄胶囊，Backspace 解封、折叠态 Tab 静默、命令名不限宽。
- **主线程看门狗生产启用** (`34f490c2`): 看门狗按环境设置在生产环境启用。

### 🐛 问题修复 (Bug Fixes)
- **subagent 完成路径与会话卡恢复** (`cb2a5e7f`): 完成路径补发 task_finished，会话卡按会话恢复。
- **插件热重载组件保真** (`7a020d12`): 热重载组件保真与渲染型 fence 统一分发。
- **ASTGuard 拒载修复** (`4b8e16ca`): 项目技能源模块名落入 module_prefixes 声明前缀，修复 ASTGuard 拒载。
- **输入区修复** (`a3ebe79b` · `bfe44bee`): 折叠态 Tab 静默改为仅拦补全重建，恢复 detail 卡片 Tab 选参数；命令胶囊 drawObject 残留 fm 引用崩溃修复。
- **webfetch HTML 处理** (`e2139637`): 正确处理 HTML 内容。
- **测试与导入修复** (`a6852df3` · `ec509196`): ToolResult 断言字段 .ok → .success 修正；cards.py 补 QTimer import。
- **任务过期描述** (`b387b6cd`): session 管理任务过期描述清晰化。

### ♻️ 代码重构 (Refactoring)
- **ToolThinkCard 移除** (`bda37ad4`): 移除 ToolThinkCard 及相关功能，由独立工具卡替代。
- **后台任务命令统一** (`14592064` · `46c31f5d`): 合并后台任务命令为统一 background_task 工具；渲染函数一致性更新。
- **hook.promote 移除** (`1101c398`): 移除 hook.promote 能力及相关代码。
- **ProfileSection 重构** (`a2f5a788`): 重构 ProfileSection 及相关组件，移除 utility model 处理。
- **内存与渲染性能重构** (`b47875df` · `16d3f2db`): 内存管理与渲染流程性能重构；代码结构可读性提升。
- **MainRepoCard/Worktree 优化** (`59a807ad`): ElidedLabel 尺寸策略调整，repo_info 处理与 WorktreeSectionWidget 增强。
- **hooks.json 提示词更新** (`5a8b851e`): 提示词清晰度与一致性更新。
- **系统工具文档与测试重构** (`5933f032` · `058913fa`): 系统工具文档增强；测试移除 key document 引用。

### ⚡ 性能优化 (Performance)
- **热历史路径跳过 db reload** (`04c591d5`): 热路径跳过数据库重载；主线程看门狗能力增强。

### 🔄 其他变更 (Other Changes)
- **system-timer 调度器测试** (`68c60d82`): 新增 system-timer 插件与调度器单元测试。

### 🔧 其他 (Chores & Build)
- **memory tool schema 精简** (`c32d3aff`): 工具描述字段去冗余前缀。
- **marketplace 自动再生** (`3c34fe36` · `75071c1b` · `eea6fd93` · `1ff7918b`): plugin.json 变更自动再生 [skip ci]。
- **版本号升级** (`760ccf22`): v0.6.14-beta 版本号落盘。

## [v0.6.13] - 2026-10-31 (重新发布 #3)

自 v0.6.13-beta 以来的变更 | 提交数：42 · 文件变更：148 · +11616/-2594 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)
- **流式渲染防重复与工具区自动展开守卫** (`201e4b6f` · `f9ea7bf6`): 工具区 auto-expand 增加流式活跃守卫；图表容器 ID 提取与稳定长度计算（`_compute_stream_stable_len`）改进，防止流式模式图表重复渲染，骨架缓存版本同步递增。
- **v2 渲染折叠态滚动保持** (`68f35787` · `bdf11bb4`): 折叠状态滚动位置保持与稳定身份管理，卡片池复用/重建后滚动与折叠态不再漂移。
- **插件热重载不击穿 prompt cache** (`e4936a62` · `3ba45e47` · `571492d9`): 工具 schema 会话级冻结；`PluginChanged` 以工具签名 diff 驱动工具快照失效；MCP 启停不再触发工具快照换代，保持前缀稳定。
- **主线程看门狗与待办优先级指示** (`bb0e635e`): 新增 `MainThreadWatchdog` 监控主线程阻塞并抓栈定位；`InlineTodoPanel` 新增 StatusDot 优先级指示。
- **模型能力声明层落地** (`01fa0f71` · `fead9ab9`): `model_capabilities` 能力声明层上线，主界面模型按钮与思考胶囊接入能力声明；模型列表编辑器支持能力编辑与 UI 改进。
- **多 tab 活动主窗口解析与会话流式保护** (`59f62330`): 多 tab 下 active main widget 解析，会话管理增加流式保护。
- **运行时组件异步注册与 HTTP 预热** (`36cf952f`): runtime 组件异步任务注册 + HTTP 预热，防止启动期 UI 冻结。
- **延迟任务暂停/恢复** (`6333b35e` · `8929a8b3`): 延迟任务调度支持暂停与恢复，优化 UI 插件加载；工具调用 live text 渲染收尾。
- **更新检查器支持 beta 渠道** (`79900d0e`): update checker 与 UI 设置新增 beta 更新通道支持。
- **GC 策略与会话检索优化** (`dd41defd` · `928849a4`): 垃圾回收策略优化、回收间隔可调；会话检索增加项目过滤。
- **主题刷新性能优化** (`4bf01de3` · `ff94e4f5`): 主题刷新引入循环追踪与条件更新，hover tooltip filter 定时器懒创建。
- **SDK 新增 `card_container_surface_color`** (`ec6d8817`): SDK 暴露卡片容器表面色，HistoryPage 接入统一 UI 一致性。
- **handoff 会话管理增强** (`15062162`): 会话接力能力处理与错误报告增强。
- **文件预览测试与错误处理** (`e79c1009`): FilePreviewPage 新增文件成功加载与不支持格式的测试覆盖。
- **工具区与 tab 布局对齐微调** (`799286db` · `eb68345c` · `ae84b2fd`): 按反馈调整 tab 布局边距与对齐；工具区进度条左对齐、去外框、计数 pill 独立。

### ♻️ 代码重构 (Refactoring)
- **流式 dock 行为更新** (`a34d7c91`): 更新流式停靠行为，移除冗余高度约束。
- **CardContainer/SystemCardFrame 背景样式优化** (`d0b05388`): 背景样式绘制优化，降低重绘成本。
- **代码结构可读性重构** (`16d3f2db`): 结构性重构提升可读性与可维护性。

### 🐛 问题修复 (Bug Fixes)
- **流式结束工具区瞬收与卡片底部空白** (`a84bfdbb`): 修复流式结束时工具区瞬间收起与卡片底部空白问题。
- **tab 分隔线随主题刷新** (`78025f3a`): tab-panel 分隔线样式跟随主题变化刷新。

### ✨ 新功能 (New Features) · 重新发布 #2 补充
- **思考块流式实时预览** (`957e0bb3` · `bafafdd2` · `d3d34c3b`): 思考块在流式期间直接显示实时预览文本（节流更新 + 缓冲区管理），移除 spinner 动画，标题与预览统一为同一行展示并去掉分类标签；`message_card` / `card_viewers` 相应收口，缩回去掉约 500 行旧分支。
- **工具流式块并入 v2 渲染体系** (`99ab913c`): 工具调用块改由 v2 块系统渲染，消除 JS 注入拼串，DOM 与正文块同源一致（+629 行，纯新增）。
- **v2 块身份复用与防闪烁** (`870fd9e5` · `f9d182d5` · `a4665604`): 简洁模式下同身份块原地更新而非重建，流式期间不再闪烁、内容不跳变；骨架缓存版本递增，折叠态处理同步增强。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 补充
- **启动期存储查询失败吞成空历史** (`460f9848` · `c4c98b10`): `HistoryManager` 首次查询失败会把空列表固化、后续不再重试，表现为历史页/输入历史永久空白；改为失败不写回缓存并延迟重试，新增 `tests/core/test_session_repository_lightweight_failure.py` 与 `tests/core/test_input_history_query_failure.py`。

### 🧪 测试与诊断 (Tests & Diagnostics) · 重新发布 #2 补充
- **强停后内容丢失与工具补全回归** (`b2581c90`): 新增强停场景回归测试与 6 个诊断探针（`tests/debug/_probe_*`、`_bench_v2_frame_cost.py`）、v2 工具块/实时预览/懒回调恢复等 8 个 widget 级测试，覆盖此前只能靠肉眼复现的渲染问题。

### ✨ 新功能 (New Features) · 重新发布 #3 补充
- **云同步远端墓碑跟随** (`293f98c1`): config sync 处理远端墓碑记录，本地删除跟随远端状态——某设备删掉的配置不再在其他设备同步时复活；密钥存储回填路径同步加固，`test_config_sync` / `test_config_sync_merge` 补墓碑与合并用例。
- **主题与字体变更的跨组件刷新增强** (`523ed40c`): 主题/字体变化时各组件精确刷新，懒构建设置卡的 font/size 写回接 `_delayed_theme_refresh` 兜底，同批 scope 用 `_BATCH_SCOPE_FULL` 不折叠成 theme，避免部分控件停留在旧外观。

## [v0.6.13-beta] - 2026-10-29

自 v0.6.12 以来的变更 | 提交数：31 · 文件变更：148 · +12321/-3414 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)
- **主题风格选择改为网格预览卡** (`app/widgets/cards/settings/theme_style_card.py` 新增 · `llm_settings_card.py`): 系统设置「主题风格」从一列单选框换成展开式网格预览，每格画出该主题的 window 渐变底、按放大后不透明度叠加的主题背景图与 accent 主色条，主题名写在格内；点格子即切换（走 `Settings.set(..., save=True)` 落盘），选中格描 accent 边并打角标勾。列数按可用宽度在 2~4 间自适应，深/浅模式各自过滤主题列表。
- **OS 级沙箱（macOS Seatbelt）**: 安全中心新增「OS 级沙箱（macOS）」开关与档位（挡写入 / 挡写入+禁网）。开启后 agent 命令（bash 工具与后台任务）经 `sandbox-exec` 包装执行，工作区与系统临时目录外写入、可选联网在内核层被拒；与应用层沙箱审批正交（审批决定要不要问，OS 沙箱决定进程实际能碰什么）。非 macOS 平台自动直通。新增回归测试 `tests/core/test_os_sandbox.py`。
- **能力池新增历史 / 项目 / 团队会话面** (`app/plugins/capabilities/catalog.py` · `providers/history_core.py`): 新增 `session.history`（持久化历史只读面：列表 / 归档 / 项目聚合 / 按 session_id 定位 / 团队会话查询）、`session.history.write`（置顶 / 移动项目 / 归档 / 恢复 / 删除 / 导入）、`project.read`（当前项目 / 清单 / 元数据 / 根目录）、`project.write`（切换 / 新建 / 归档 / 导入导出 / 打开文件夹 / 拖拽）、`team.session`（团队会话恢复 / 归档 / 进入成员会话）五条能力，并把此前「catalog 登记了却没有 provider」的 `session.manage` 补成真实实现（`select(session_id)` / `new()`）。写能力内部承担宿主联动（工作目录同步 + 团队广播 + 历史页刷新 + 跨窗口通知），插件不再反射窗口私有方法。
- **新增 `project.workdir` 能力** (`app/plugins/capabilities/catalog.py` · `providers/ui_core.py`): 写库式切换项目工作目录，封装「关键文档登记 + 工作目录持久化 + 根目录标记恢复」三步。与既有 `workdir.write`（只改会话内状态：实例缓存 + tool_executor + 团队广播 + UI 同步，进程重启即失效）互补，worktree 切换两者配合使用。根目录标记恢复规则（旧目录本身是 worktree 时跳过，否则记忆卡片根目录会被指到 worktree 上）从插件侧搬进主程序并加单测锚定。
- **消息卡片成果栏四项增强** (`app/widgets/inline_artifact_panel.py` · `app/widgets/message_card.py` · `app/core/workers/chat_worker.py` · `app/core/conversation/message_content.py` · `app/widgets/ui_helpers.py`): ①折叠态缩略图带（图片成果折叠时直接可见，最多 5 张 + N，点击预览）；②左键按住行可拖拽导出（mime urls，拖到资源管理器/聊天窗口即引用文件；单击预览改到抬起，与拖拽不冲突）；③落库与历史恢复（`artifacts` 进 tool 消息与归一化白名单，重开会话后成果栏从历史重建，条目数/字段封顶防 BLOB 膨胀）；④超过 20 条的溢出提示可点击展开全部。
- **流式渲染 live streaming 通道与性能探针** (`775cebaa` · `dc28ac28` · `394ba8da`): 消息渲染增强流式直播支持（live streaming），新增 v2 渲染块级测试与问题探针（`tests/debug/_probe_*`）。
- **工具块 body 懒加载** (`befa91b0`): 工具调用块可视主体延迟构建，长会话与批量工具调用显著降低初始渲染成本。
- **插话撤回与恢复** (`79fda3c9` · `3037ce2f`): ChatBackend/ChatWorker 实现插话（interject）撤回与恢复机制；用户消息 hook 在插话时触发。
- **工具结果 JSON 整形与规范化 tiers** (`ee899531`): 上下文 tier 链新增 JSON shaping/normalization 层，工具结果统一整形后再入上下文。
- **worker 生命周期硬限制** (`0b57c27e`): 对 worker 存活时长与并发运行任务数设硬上限，防资源泄漏。

### ♻️ 代码重构 (Refactoring)
- **云同步换 LWW + 墓碑，退役三方合并与本地 base** (`app/core/sync/lww.py` · `app/core/sync/meta_recorder.py` 新增 · `app/core/sync/merge.py` 删除 · `app/core/sync/config_sync.py` · `app/utils/config.py`): 每个同步条目带 `{h: 内容指纹, t: Lamport 计数, d: 墓碑}` 元数据，合并逐条目比 `t`，大者胜、胜者为墓碑即删除。判断「这是删除还是漏写」不再依赖 base、也不再按递归深度猜结构（旧 `allow_delete = depth >= 3` 与实际扁平结构差一层，dict 型集合的条目删除永远不传播，删掉的服务商下次同步就复活）。app.config 的条目表存进新增配置项 `System.SyncMeta`，随配置一次 PUT 原子上云；zip 单元（user-custom / ext:*）的条目表作为保留条目 `.__drifox_sync__.json` 打进包内，解压时剔除不落地。Lamport 计数与设备时钟无关。老版本客户端重写 app.config 会抹掉 `SyncMeta`，此时退化为 union 合并（不丢数据，仅删除暂不传播，升级后恢复）。新增 `tests/core/test_sync_lww.py`（25 条）与 `tests/core/test_sync_meta_recorder.py`（11 条）。
- **退役 HistoryCompactor，上下文管理统一走 tier 链** (`app/core/context/budget.py` 新增 · `app/core/context/history_compactor.py` 删除): 不再保留任何自动有损压缩。`HistoryCompactor` 类连同尾保留、启发式/LLM 摘要、旧工具结果剪枝、tool_call 参数截断、历史图片剥离一并删除；`chat_worker` 工具迭代压缩段与 gateway `/compact` 命令同时移除。只读能力抽成纯函数：`resolve_context_budget`（预算口径与旧实现逐字一致，含 o1/o3 输出预留分支）、`compute_usage`（用量统计）、`empty_compaction_state`（空压缩态）。`compaction_state` 持久化列保留以兼容老会话；能力池 `context.compact` 与 `EngineHost.get_compactor` 契约移除，`ConversationCore` / `ConversationExecutor` / `ChatWorker` 不再持有压缩器。
- **其余内置插件全量接入能力池** (`plugins/artifacts-manager` · `welcome_changelog` · `worktree-manager` · `agent_trace` · `shortcut-manager`): 五个插件升 `api_version: 2` 并显式声明能力，删除 7 处自建 `host=None` 池（各自复制同一段样板并自报 `declared={cap_id, "state.kv", "plugin.log"}`，等于插件给自己发权限、manifest 声明恒不生效）。`artifacts-manager` 另把 `ctx["main_widget"].backend` 兜底改为走 `window.current` 快照。新增回归守卫 `tests/plugins/test_capability_plugin_adoption.py`：扫描全部已声明 `api_version>=2` 的插件，守四条线（禁自建池 / 禁直连历史单例 / 声明须覆盖实际用量 / 声明 ID 必须在 catalog）。
- **worktree-manager 工作目录切换能力化** (`plugins/worktree-manager/ui/service.py`): 原先手拼 `backend.memory_manager` 四步（`get_working_directory` → `add_key_document` → `set_working_directory` → 判断旧目录是否 worktree 再 `restore_working_directory_mark`）并直接调 `backend.tool_executor.set_workdir` / `_broadcast_team_workdir`。现改走新能力 `project.workdir`（`switch` / `set_only` / `current`）与既有 `workdir.write`，并删掉两处与能力内部重复的团队广播。根目录标记恢复的判定规则（旧目录本身是 worktree 时不恢复，否则记忆卡片根目录会指到 worktree 上）整体搬进主程序 provider，有单测锚定。service 方法带 `mw` 参数（宿主门面传入的具体窗口），故用 `pool_for(host=mw)` 显式绑定，避免多窗口下写到别的窗口。
- **history-manager 全量接入能力池** (`plugins/history-manager`): manifest 升 `api_version: 2` 并显式声明 9 条能力；插件侧删除 26 处宿主耦合（`_call_window` 反射 17 个私有方法、`getattr(win, "_current_project"/"_current_session_id"/"_window_id")` 读 4 个私有字段、直连 `HistoryManager` 单例 6 处、两处 `_caps()` 自建 `host=None` 池并自报 `declared`）。`_caps` 收敛到 `sdk.caps_for`，host 由宿主解析，声明裁剪真正生效。回归守卫 `tests/plugins/test_capability_window_current_guard.py` 重写为 6 道红线（禁直连管理器 / 禁反射 / 禁读私有字段 / 禁自建池 / `_caps` 必须走 sdk / manifest 声明须覆盖实际用量）。

### 🐛 问题修复 (Bug Fixes)
- **同步后无谓全量重扫插件** (`app/core/sync/config_sync.py`): `_reload_settings_on_main_thread` 无条件排 3s 兜底去消费 watcher pending，且读的是 `ChatBackend._watcher_pending_reload`（`ChatBackend` 根本没这个属性，标记实际挂在 `PluginHostService` 实例上，200ms 那条分支从未生效）。纯 app.config 同步时插件目录没变，启动期遗留的一条陈旧 pending 被当成真变更，白跑一次 `rescan` 把 76 个插件目录重新解析一遍。改为只在「本轮确实解压了 user-custom」的 10 秒时间窗内消费（`_should_reload_plugins`），并修正标记来源到 `PluginHostService` 单例。新增 `tests/core/test_config_sync.py::TestPluginReloadWindow`。
- **插件市场自动更新后侧栏计数不刷新**: `run_auto_update_check` 返回的 `pending` 是更新前快照，`execute=True` 把可更新插件全部装完后仍原样返回，左侧栏 TabPanel 条目停在「插件市场 (N)」，要等下一次 30 分钟 tick 才纠正。现于更新执行后重算待更新数（更新成功者剔除、失败者保留），新增回归测试 `tests/plugins/test_plugin_marketplace_auto_update_pending.py`。
- **标题栏 tab 文案不跟随卡片标题变化**: full 卡 tab 文字在 `add_tab` 时固化，注册表 title 变化（「插件市场 (N)」↔「插件市场」）传不到已打开的 tab。新增 `CustomTitleBar.set_tab_text` 与 `TabManagerWindow._sync_replace_tab_titles`（`_update_shared_launcher` / 窗口重新显示 / 卡片重新可见三处补刷），新增回归测试 `tests/widgets/test_replace_tab_title_sync.py`。
- **成果栏多次推送互相覆盖丢条目** (`app/widgets/message_card.py: update_artifact_list`): 卡片侧整体替换 `_artifact_panel_items`，而同轮多次工具产出与异步任务回填（`ui.artifacts.show(target="call")`）每次只带增量 → 后到的把先到的顶掉（宿主注释写的是「追加」，实现是替换）。改为按 `path` 合并（同路径原位更新、新路径追加保序），空列表不再隐含清空，显式清理走 `clear_artifact_list()`。
- **成果栏非图片条目徽标是空白色块** (`app/widgets/inline_artifact_panel.py: _KindBadge`): 构造期只设了尺寸与颜色，没 `setText`，且主题刷新遍历的是列表根节点（徽标是行的子控件，永远命中不到）。徽标字与样式改到构造期落地，刷新路径改为遍历行内徽标。
- **缩略图解码队列会丢机会**: 折叠或快速切换时 `_decode_next_thumb` 已 pop 的条目因控件不可见直接丢弃，再展开时队列已空 → 该图永驻占位符。改为队首不可见就不取，折叠带与列表各用独立队列。
- **历史折叠随卡片池复用重放；插件 UI 卸载回主线程** (`5fd1df45`): 骨架重建后 `data-collapsed` 回到初始值而折叠标记未失效，历史折叠在卡片池复用/重建后丢失或误放；改为 viewer 生命周期内只应用一次并在绑定后重放。插件市场卸载 UI 统一经 `run_on_main_thread` 回主线程执行（`plugin_host_service` 新增），配套回归测试三件。
- **云同步目录单元元数据迁移** (`528077d0` · `87cb8937`): 目录单元缺元数据时补一次迁移上传，且迁移只推被标记脏的单元（LWW 新链路收尾补丁）。
- **滚动诊断增强** (`dc9f284f`): 滚动行为与状态跟踪补诊断打点，便于后续回归定位。

## [v0.6.12] - 2026-10-27 (重新发布 #8)

自 v0.6.11 以来的变更 | 提交数：49 · 文件变更：135 · +13072/-3113 | 贡献者：dingma, drifox-bot, mading, martin98-afk

### ✨ 新功能 (New Features)

- **工作树工具支持切换与自动切工作目录** (`plugins/worktree-manager/tools/worktree_tools.py`, `plugins/worktree-manager/ui/change_bridge.py`, `plugins/worktree-manager/ui/service.py`): `manage_worktree` 新增 `action=switch`，把当前会话工作目录切到指定工作树或主仓库根（含 create 后自动切过去）；工具面没有 workdir.write / project.workdir 能力（catalog 标 _UI），切换经 change_bridge 新增的 `switchRequested` 信号投递回主线程，由 WorktreeService 走能力池执行（project.workdir 持久化 → workdir.write 同步 → branch/workbench 刷新）。
- **会话接力机制（session handoff）** (`00ec3a68`): 实现会话上下文无缝交接，会话切换/接续时上下文平滑转移。
- **流式期间跳过欢迎消息渲染** (`7bbb5029`): 新增安全防护，流式输出中或会话已有消息时不再渲染欢迎消息，避免闪现与状态错乱。
- **`net.avatar` / `net.download` 能力 + `sync.register` 云同步注册** (`5d41046c`): 能力池新增网络头像与下载能力；新增 sync.register 供插件注册云同步。
- **搜索输入框清空按钮** (`b0f0ad9b`): 各搜索输入框增加一键清空，提升输入体验。
- **系统卡抑制释放与状态层自动刷新** (`26055f3b`): 系统卡抑制策略支持释放，状态层自动刷新。
- **标签页状态环颜色与绘制逻辑** (`b086efc7`): tab 项新增状态环颜色渲染。
- **高 DPI 头像渲染回归测试 + 侧栏折叠动画状态保持** (`9afc16ab`): `_AvatarCircleWidget` 高 DPI 渲染回归测试；侧栏折叠动画完成前保持 UI 状态。

### ⚡ 性能优化 (Performance)

- **TransparentToolButton → LiteIconButton** (`f250264b`): 替换按钮组件降低内存占用，统一按钮样式。
- **多组件内存与缓存策略优化** (`2fb3bb2b`): 多个组件的内存占用与缓存策略优化。
- **移除无用 layout epoch 与滚动同步变量** (`107eea41`): 清理无效状态减少布局开销。
- **异步处理与整体性能优化** (`71d29a1e`): 关键路径改异步处理。
- **插件加载与状态管理增强** (`d293b676`): 插件加载性能与稳定性提升。

### ♻️ 代码重构 (Refactoring)

- **移除废弃函数，优化代码结构** (`6a7c95a6`): 清理 deprecated 代码提升可维护性。
- **头像渲染与胶囊环判定逻辑增强** (`38a5a9c4`): TabItem 头像渲染逻辑与胶囊环决策优化。
- **流光环恒定色相与运动表现** (`f45255da`): streaming 环颜色保持恒定色相，运动表现更自然。
- **TabPanel 图标状态与紧凑模式 tooltip** (`caff096e`): 紧凑模式下图标状态与 tooltip 逻辑更新。

### 🔄 其他变更 (Other Changes)

- **测试** (`074a3409`): mock 用户头像拉取，防止测试期网络调用。

### ✨ 新功能 (New Features)（重新发布 #2 追加）

- **会话交接工具 `update_handoff`** (`a1dbb028`): 会话内可直接撰写交接文档，配合窗口级动作队列编排切会话。
- **动作队列与工具宿主兼容性增强** (`83ad79fd`): `tool_core` provider 宿主兼容性修正，设置卡与全局卡控制器适配，新增 `test_capability_tool_host_compat.py`。
- **交接机制与会话管理增强** (`4d801fa6`): `auto_compact_trigger` 补写触发与 `inject_handoff` 注入细节增强。
- **继续提示附带源会话标题** (`7ca792a7`): 会话接续提示带上来源会话标题。
- **动作队列打断时丢弃待发送** (`270cd41a`): 中断或有新动作入队时丢弃 pending 发送，防重复投递；补自定义输入开关与流式 diff 渲染判据测试。
- **动作队列接入 loguru** (`c7c0aec9`): 统一日志框架，细化队列日志。

### ♻️ 代码重构 (Refactoring)（重新发布 #2 追加）

- **会话交接改为插件实现** (`system-handoff` · `a1dbb028`): 交接全链路（阈值检测、补写触发、文档读写、切会话编排、注入）迁入 `plugins/system-handoff`；主程序新增 `session.interrupt` / `session.new` / `session.send` 能力，走窗口级动作队列，本轮结束按序执行；删除 `app/core/context/handoff.py`、`_on_auto_compact_requested` 与 backend 交接信号链，自动继续改走 ephemeral 通道，不再伪造用户消息。

### 🔧 其他 (Chores & Build)（重新发布 #2 追加）

- **marketplace 自动再生成** (`f43b40fd`): 按 plugin.json 重新生成 [skip ci]。

### ✨ 新功能 (New Features)（重新发布 #3 追加）

- **CodeBuddy 每日成长任务自动化** (`6f75d525`、`e246cd6a`): 签到之外补齐活跃上报、成长任务（accept/行为链/领奖）、连登兑换与抽奖、猫猫旅行、领养（+300）、新手礼包。协议逆向自 workbuddy2api-panel 并用本机真机逐条验证：报活跃走 `billing/v2/report`（事件数组，`userId` 缺则静默丢弃）、领奖必须走 Web 域 `workbuddy.cn/activity/growth/tasks/<code>/claim` 且带 `x-client-platform: web`（CLI 域同名路径恒 400，是领奖长期失败的根因）、桌面端任务靠 `workbuddy-desktop` 指纹事件链点亮、专家类任务必须用市场真实 id + 真实对话的服务端 `requestId`。任务顺序有硬依赖：活跃上报解锁 `first_buddy` → 领养后才允许 accept 其余任务。幂等靠任务进度判定，已达标/已领即跳过；`DRIFOX_CODEBUDDY_TASKS=0` 可整体关闭。守护线程每轮执行，失败分段兜底不影响签到。附协议层请求与编排状态机测试；真实对话切换免费额度模型。
- **全局禁用 SpinBox 滚轮改值** (`6396a3b6`、`39884a54`): 全局禁用 SpinBox 滚轮误改值，main.py 启动时装滚轮守卫。

### 🐛 问题修复 (Bug Fixes)（重新发布 #3 追加）

- **流式思考/人格块闭合瞬间内容泄漏到正文** (`8fd2dab3`): `append_text` 的协议块守卫只判「累积后是否未闭合」，`</think>`/`</plan>` 所在那批被放行；增量注入又只清 `<think>` 标签，该批文本以纯文本进 DOM，下一次全量渲染再折叠成卡片（正文闪现碎片后消失）。`_append_text_incremental` 增加 chunk 级 `_text_has_protocol_tag` 守卫。
- **自动卡恢复折叠动画** (`4b9e1ba4`): 改用 DynamicHeightExpandCardMixin。
- **E1 自动卡说明行对齐控件列 + 去掉展开后底部空白** (`6197614c`)。

### ♻️ 代码重构 (Refactoring)（重新发布 #3 追加）

- **通知设置并入通用设置布局** (`27e66945`)。
- **E1 自动配置卡字段行撑满 + 外链换 HyperlinkButton + 补字段说明** (`b79833aa`)。

### 📚 文档 (Documentation)（重新发布 #3 追加）

- **plugin-creator 补设置卡规范与外部服务连通性测试范式** (`8136a1c6`)。

### 🐛 问题修复 (Bug Fixes)（重新发布 #4 追加）

- **事件驱动窗口已贴底时不再误关** (`1db3fa93`): 防止 event-driven 窗口在已处于底部时触发关闭。

### ✨ 新功能 (New Features)（重新发布 #6 追加）

- **CodeBuddy 专家任务按形态识别 + 对话重试与 SSE 容错** (`411af1e8`): `_is_expert_task` 由依赖 task_code 命名改为按形态判定（jump_url 含 expertId / 文案点到专家名 / 文案含「对话」），新上线同类活动任务无需改码即自动接管；`Expert_lighthouse`、`Expert_team_use_3` 两类明确排除走别处路径。buddy_auth 的 `chat_once` 增加失败重试一次（同轮连发两次取有效结果），并容错 SSE 末尾 requestId 时序差异与 JSON 序列化空格（用 `"id"\s*:\s*"` 正则解析）。新增 `tests/plugins/test_codebuddy_daily_tasks.py`（115 行）。
- **CodeBuddy stale done marker 清理** (`368a2d11`): 任务进度里的过期 done 标记会被自动清理，避免已完成状态被陈旧标记卡住。

### 🐛 问题修复 (Bug Fixes)（重新发布 #7 追加）

- **打包版无限自我复制（窗口疯狂弹出）** (`a542509a`): PyInstaller 打包后 `sys.executable` 是 app 二进制，bootloader 不认 `-c`；multiprocessing 拉起的 `resource_tracker` 子进程被当成「正常启动」重跑整个应用。loguru 每个 `enqueue=True` sink 首次创建 `SimpleQueue/Event/Lock` 即拉起 tracker → 子进程重跑 app → 它又建 sink 又拉 tracker，形成 app → tracker(app) → tracker(app) 无限自激。实测 17 分钟累计 221 个 PID、42 个日志分片。修法：`main.py` 的 `__main__` 块内、`main()` 之前调 `multiprocessing.freeze_support()` —— PyInstaller 的 `pyi_rth_multiprocessing` 已把该函数换成分流实现，命中 `-c "from multiprocessing.resource_tracker import main"` 时只 `exec` 那段代码再 `sys.exit()`，源码运行时为 no-op。
- **日志安装失败静默吞掉导致零日志** (`a542509a`): POSIX semaphore 耗尽（`Errno 28`）时首个 `logger.add(enqueue=True)` 抛错，被 `main.py` 的 `except Exception: pass` 吞掉，11 个 sink 全部没装 —— 应用照常运行但零日志、事后无任何证据。三处修：①`setup_logging` 改为逐 sink 独立安装，单个失败不连带其余；②`enqueue=True` 不可用时自动降级为同步写入（`enqueue=False` 只用线程锁，不受 semaphore 配额影响），实测耗尽环境下 10 个 sink 全部降级成功、日志正常落盘；③`main.py` 的异常分支落 stderr + 写 `logs/logging_setup_failed.log`，不再静默。

### 🐛 问题修复 (Bug Fixes)（重新发布 #8 追加）

- **多设备云同步不再互相覆盖** (`app/core/sync/merge.py` 新增): 同步从「整包后写者胜」改为以 base 版本为基准的三方合并。远端被其他设备改动时先合并再上传，删除「sha 冲突后重新拉取 SHA 覆盖」的自毁逻辑；冲突文件主名保留本机版本，对方版本落 `conflicts/<单元>/<时间戳>-<设备>/`（业务目录之外，插件扫描不到）并归档到远端 `drifox/conflicts/`，两台机器都能找回。下载不再整目录替换并删除本地旧内容，改为文件级合并 + 本地快照留档（`backups/sync/`，保留 5 份）。
- **无变化不再触发上传** (`app/core/sync/fingerprint.py` 新增): 引入内容指纹（目录清单摘要 + git blob sha，与 旧版账户服务 返回的 sha 同算法）与确定性打包（固定 mtime/顺序/压缩参数）。内容未变时零网络请求跳过；provider 不再搭车 app.config 全量重推（改配置开关不再触发 assistant_hub 等 1MB+ 数据上传）。ZIP 打包排除 `__pycache__`/`.DS_Store`/`*.pyc`/`*.log` 等运行时产物。
- **app.config 合并细化到集合元素级**: `LLM.SavedProviders` / `MCP.Servers` / `Tools.Toggles` / `Plugin.EnabledPlugins` 等 dict/list 型配置按元素三方合并，双机各自新增的 provider、MCP 服务、插件条目都保留，不再整块冲突丢一边。API Key 本机权威（本地已有值永不被云端密文覆盖，本地为空时才接收云端）；旧版账户服务 token 继续本机独立。配置项层禁用删除传播：老版本客户端重写 app.config 丢掉新版本 ConfigItem 时，不会再把「缺失」当成用户删除同步到所有设备导致新配置项集体消失。
- **运行期云端变更轮询**: 新增 5 分钟轮询（单轮 2 次目录列表请求），远端有更新且本地无未同步改动时自动合并下载，不再只能靠下次启动整包覆盖收敛。
- **冲突归档补齐下载路径** (`5013c981`): `_flush_conflict_archive()` 补到两个下载入口，本地与云端同时改过时对方版本同样归档到远端 `drifox/conflicts/`，不再只有上传侧能找回。
- **流式跟底被非用户滚动永久锁死** (`cff5e5ed`): 旧判据把 Qt 自发的 `valueChanged`（切回标签页重算上界、分栏/宽度重排、卡片收缩钳制）记成「用户滚离底部」，而 away 标志复位依赖下一次「valueChanged 且贴底」，后台标签页里这事件可能再也不来（症状：切回标签页停在旧位置，须手动滚到底）。改为置位必须有 600ms 内真实输入证据（滚轮 / 拖滑块 / 点页槽 / 键盘翻页），贴底一律复位。卡内（WebEngine）同源问题同批修复：`document.body` 与 `#content-placeholder` / `#tool-content` 的 scroll 监听只在 900ms 内有过 wheel/touch/key 才置位，Chromium 几何变化引起的 scroll 不再误锁跟随。

### 🔧 测试基建 (Testing Infrastructure)（重新发布 #8 追加）

- **同步与滚动的回归测试** (`cff5e5ed`): 新增 `tests/core/test_config_sync_merge.py`（内容指纹、目录三方合并、冲突归档）与 `tests/widgets/test_scroll_away_user_input.py`（只有真实输入能置 away）；`test_config_sync.py`、`test_main_widget_scroll_anchor.py`、`test_stream_finish_bottom_follow.py`、`test_message_card_streaming_dock.py` 同步对齐新判据。

## [v0.6.11] - 2026-10-26 (重新发布 #7)

自 v0.6.10 以来的变更 | 提交数：71 · 文件变更：193 · +18241/-2315 | 贡献者：dingma, mading, martin98-afk

### ✨ 新功能 (New Features)

- **消息卡片成果栏 + `ui.artifacts.show` 能力（工具产出可视闭环）** (`app/tools/result.py` · `app/widgets/inline_artifact_panel.py` 新增 · `app/widgets/message_card.py` · `app/main_widget.py` · `app/plugins/capabilities/catalog.py` · `providers/ui_core.py` · `providers/tool_core.py` · `docs/plugins/capabilities.md`): 工具生成的图片/视频/HTML/文本/文件不再只能以路径文本出现在回答里。①`ToolResult` 新增 `artifacts` 字段（字段驱动，与 `todos` 同构入口，任何工具返回即自动挂栏，零声明）；②新能力 `ui.artifacts.show`（medium，ui/tool 双面）：`show(items, target="latest", call_id="")` 显式推送，`target="call"` 经 `_tool_card_map` 回填发起轮次的原卡（异步任务完成晚于轮次结束的场景）；③`InlineArtifactPanel` 挂 assistant 气泡内任务看板之后：五类条目分控件（image 真缩略图 / video 占位封面+时长 / html-text-file 彩色徽标），单击图片走内置预览，右键菜单（预览/打开文件/打开所在文件夹/复制路径），双击系统程序打开；缩略图经 `QImageReader.setScaledSize` + `QTimer` 分帧解码（折叠态零解码，4K 多图不卡 UI）；单卡上限 20 条防撑爆，同路径去重，坏条目静默丢弃。④语义要点：**成果不迁卡**（任务看板是"当前状态"逐轮迁移；成果属于产生它的那一轮），高度补偿与 viewer 重建补推契约同 `InlineTodoPanel`。测试 `tests/widgets/test_inline_artifact_panel.py` 32 例（归一化/去重/截断/双 surface provider/call_id 定位/无窗口降级）。首个使用方：jimeng 插件（即梦生成，`plugins/jimeng`）。
- **`mcp_manage`：MCP 列表工具升级为管理器，支持模型按需临时开启已关闭的服务器** (`plugins/system-tools/tools/interaction_tools.py` · `app/tools/mcp_tools.py` · `app/core/context/config.py` · `app/core/conversation/agent.py` · `README.md`): 原 `mcp_list_servers` 只列已连接项、返回裸 Python repr，模型既看不到被关闭的服务器也无从开启。①改名 `mcp_manage`（`mcp_list_servers` 降为别名，历史会话与 agent 权限配置沿用）：`action=“list”` 列全部服务器（含已关闭）并渲染成可读文本，明确标注「常驻开启 / 临时开启 / 关闭」与可执行动作；`action=“enable”` 阻塞等连接完成（上限取该服务器 timeout，默认 90s）后返回该服务器全部工具定义（名+描述+参数 schema），模型随即用 `tool_execute` 中转调用；`action=“disable”` 回收临时连接。②临时开启为纯内存态（`MCPClientManager._ephemeral`）：**不写** `config.enabled`，因此 `get_tool_schemas_by_server()` 仍跳过它，常驻工具列表零 token 占用；进程重启即清空，不会自动重连。③豁免四处清洗：`_connect_all` 的 stale 清理与 `disconnect_missing()` 的孤儿判定都跳过 `_ephemeral`（否则临时连接会被当孤儿杀掉），配置层转正（`enabled=true`）时自动移出临时集合，手动断开 / 全局断开时清空标记防幽灵状态。④`disable` 只对临时开启生效，常驻服务器仍须用户在设置里操作；非内置源首次启动被安全门禁拦成 `need_confirm` 时返回可执行提示（去设置→MCP 连接器确认一次），不弹窗打断对话。测试 `tests/core/test_mcp_ephemeral.py` 新增 14 例：不注入常驻列表 / 孤儿清理豁免 / 转正 / 失败撤回标记与防重锁 / 幽灵状态清理。
- **`process.start` 管控闭环：进程台账 + 僵尸进程防治** (`app/plugins/capabilities/process_registry.py` 新增 · `providers/process_core.py` · `managers/plugin_manager.py` · `plugins/plugin-marketplace/ui/installer.py` · `docs/plugins/capabilities.md`): 替代早期「独立于宿主生命周期」语义（僵尸进程根源）。①进程台账 `ProcessRegistry`：每进程入专属 kill-on-close Job，宿主退出/崩溃/被杀由内核自动树杀，插件进程存活期 ≤ 宿主存活期；②插件禁用/卸载回收：`plugin_manager.disable_plugin` 与 installer `uninstall`/`disable`（用户插件 move 前杀，防目录文件占用）挂接 `kill_plugin` 树杀名下进程；③首启确认：每插件会话内首次启动弹窗（插件名+命令，ConfirmDialog 经 ui_bridge 跨线程投递，120s 超时按拒绝），拒绝入会话记忆防骚扰重试，headless/测试跳过；④限额防滥用：单插件 8 / 全局 32，超限拒绝；⑤env 白名单：子进程只继承 PATH/TEMP 等系统必要项 + 插件显式增量（`ENV_WHITELIST`），宿主密钥不再泄漏给插件进程。测试 `tests/plugins/test_capability_process_start.py` 扩展至限额/白名单/树杀/确认/禁用挂接 16 例。
- **`process.start` 能力（插件启动后台进程）** (`app/plugins/capabilities/catalog.py` · `providers/process_core.py` · `providers/ui_core.py` · `providers/tool_core.py`): 新增宿主第 53 项能力，插件可拉起**独立于宿主生命周期**的本地服务进程（不入 ProcessJob、宿主退出不杀、stdout/stderr 丢弃）。安全边界：只收 argv 数组（字符串 TypeError，shell=False 固定，杜绝注入面）；`env` 为增量合并；审计日志记 plugin/pid/参数个数、不打 env（可能含密钥）。ui/tool 双面注册，高危（HIGH）进审核分级。首个使用方：magpie 插件「一键启动 magpie web」。
- **垃圾桶软删除解耦 + 备份目录分类** (`app/core/workers/chat_worker.py` · `app/tools/sandbox.py` · `app/utils/file_operation_recorder.py` · `app/widgets/cards/settings/security_center_card.py` · `plugins/system-cleaner/`): ①垃圾箱行为修复：原备份逻辑挂在审批通过后钩子且被 `sandbox_enabled && delete_protection` 双门绑死——垃圾桶开了但删除保护没开时永不生效（「垃圾箱不工作」根因）。现挂在 `_execute_tool`（只有真正执行的命令才进），保留与否只看「垃圾桶」开关（`delete.trash_enabled`）：开 → 删除目标 move 进 `backups/deletes`（软删除可找回）；关 → 不保留，删除即真删；与沙箱/删除审批开关无关，删除豁免路径不进垃圾箱。②「删除保护」开关更名「删除审批」（职责只管审批，文案与 main_widget 风险来源标签同步）；copy 快照模式随解耦移除（`snapshot_paths_before_delete` 删除）。③备份目录顶层分类：`backups/edits/<session_id>/`（编辑类）+ `backups/deletes/`（删除类），旧 `deleted/`、`trash/` 不再写入；备份容量分治清理同步适配（旧目录排除在编辑类配额外）。④system-cleaner「备份文件」清理项拆为「编辑类备份」（默认勾选）与「删除类备份」（默认不勾选，误删恢复手段建议保留）。⑤插件视觉去 emoji：全部图标改内嵌 SVG 线性风格（QtSvg 渲染，主题色自适应），按钮/状态文案纯文字化，缓存行加 hover 高亮与圆角。
- **能力池三件事：加载期声明校验、差集审计工具、服务商/模型枚举能力** (`app/plugins/capabilities/catalog.py` · `app/plugins/contracts/manifest_schema.py` · `app/plugins/managers/plugin_manager.py` · `tools/capability_report.py` 新增 · `app/plugins/capabilities/providers/model_meta.py` 新增): ①manifest 声明了 CATALOG 不存在的 ID（typo、已删能力）此前只在运行期撞 `CapabilityDenied`，现于**加载期**即产 `[CapabilityManifest] 未知能力 ID` warning，随 `PluginInfo.manifest_warnings` 暴露；②`tools/capability_report.py` 报四类差集（兼容期插件的建议声明清单 / 已声明从未用 / 用到声明外 / 孤儿插件），`--since` 排除兼容期全量放行的历史污染，升 `api_version: 2` 前跑一次校准；③新能力 `provider.list` / `model.enumerate`（ui/tool 双面，共享 `model_meta.py` 纯函数）替代四个插件各自 `json.load(app.config)` 抄 `LLM.SavedProviders` 样板；数据源取窗口内存态 `_valid_configs`（密钥模式下磁盘是密文，且新加服务商可能尚未落盘），取不到返回空列表不抛错。④`tool` 面 `_BOTH` 双面注册补齐至此前的遗漏（`tool.read` / `tool.execute` / `tool.inject` 分权）。测试 `test_capability_report.py` / `test_manifest_schema.py` / `test_capability_provider_list.py` / `test_capability_tool_surface_full.py`。
- **命令系统按来源精准重载（`source` 全链路贯通）** (`app/plugins/contracts/commands.py` · `app/plugins/registries/command_registry.py` · `app/plugins/managers/builtin_commands.py` · `app/main_widget.py`): ①`CommandDefinition` 新增 `source` 字段与按来源精准卸载 API；②注册点透传 source 并补缓存序列化 roundtrip——`_load_commands_from_plugins` 的 cmd dict 无 source 键、`_register_builtin_agents_as_commands` 写死 `''`，导致缓存回灌条目 source 恒空、按源清理对它们完全失效；③`_reload_new_plugin` 从 `reload_all_commands`（全表重建 + 全窗口快捷键重建 ~2500ms）改走 `reload_plugin_commands` 精准重载，新装插件这条高频路径不再卡两秒半；④顺带修 `main_widget` 调 `CommandManager.get_instance().reload_all_commands()` 的既有 `AttributeError`（该方法根本不存在，一直被 `except Exception` 静默吞掉）。回归测试改走生产链路，不再自造 serialized list 绕开序列化。
- **页签徽标槽位 `BADGE` + 团队紧凑头像状态环** (`app/plugins/contracts/ui_slots.py` · `app/widgets/workbench_panel.py` · `app/widgets/custom_title_bar.py` · `app/widgets/tab_panel.py`): ①新区域类型 `badge`（`region_id="badge:<target>"`，约定 `"workbench:tab"` 挂工作台页签），payload 三形态：`str` 文本徽标（空串移除）/ `QWidget` 直接挂载 / `Callable` 无参工厂延迟构造；`metadata["tab_id"]` 指定目标页签，同 tab 多条目按 priority 取最高，`tooltip` 悬停提示；②紧凑态团队成员头像外圈加运行状态环，配色支持 HSL 字符串解析（此前只认 hex/rgb，主题里用 hsl 定义的状态色直接静默失效）。测试 `test_tab_badge.py` / `test_tab_panel_compact_team_avatar.py`。
- **InfoBar 系统级守卫：防死壳 + 强制主线程投递** (`app/utils/info_bar_guard.py` 新增 · `app/plugins/capabilities/providers/ui_core.py` · `main.py`): 插件经能力池弹通知时若主窗口已销毁（死壳），原实现会在失效对象上建 InfoBar，表现为崩溃或通知静默丢失；守卫层接管——检测宿主存活、跨线程调用统一投递主线程再执行，UI 已销毁则只记日志不抛。测试 `test_info_bar_guard.py`。
- **OAuth 授权流可中止 + 状态探测与拒绝分流** (`app/core/mcp_oauth/{manager,provider,callback_server}.py` · `app/gateway/auth/{base,旧版账户服务}.py` · `app/widgets/cards/settings/{旧版账户服务,mcp_setting,provider_edit}_card.py` · `plugins/system-providers/providers/{buddy_auth,copilot_auth,codebuddy,github_copilot}.py`): ①授权等待期可点「中止」（`cancel()` 贯通 manager/provider/callback server），不再必须等超时或关窗口；待授权按钮文案不再被裁切；②授权前先发探测请求判定状态，明确的拒绝态（无权限/未开通）直接分流成可执行提示，不再傻等回调到超时。测试 `test_oauth_cancel.py` / `test_mcp_oauth.py` / `test_mcp_row_oauth.py`。
- **记忆工具：指纹去重、append 增量写入、fail-closed 守卫** (`plugins/assistant_hub/assistant_manager.py` · `plugins/assistant_hub/core/memory/store.py` · `plugins/assistant_hub/tools/memory_tools.py`): ①写入前算内容指纹，同内容重复写被识别（此前 daily 日志会反复追加同一条）；②`scope=project/global` 新增 append 模式：末尾追加一条、不整篇重写，多会话并发写不再互相覆盖；③`write_memory_guarded` fail-closed——stat 失败或内容读不到一律拒写返 `unreadable`，不再「读不到就当空文件写」（那会把整篇已有内容清空）；④daily 日志移除 `date` 参数：路径恒取系统当日，模型传 date 写别处本就无效，参数留着只会误导。测试 `test_memory_store.py` / `test_memory_tools.py`。
- **删除命令边界防护：禁止删除工作目录及其祖先** (`app/tools/sandbox.py`): 解析删除命令参数时按 shell 边界切分，识别目标路径后判是否等于/包含当前工作目录，命中即拒绝——此前 `rm -rf .` 或删除父目录会把工作目录连同项目一起扔进回收站。测试覆盖边界切分与祖先判定。

### 🐛 问题修复 (Bug Fixes)

- **临时开启的 MCP 工具对 tool_search 不可见 + 开启即灌全量 schema** (`app/tools/mcp_tools.py` · `plugins/assistant_hub/tools/tool_search_tools.py` · `plugins/system-tools/tools/interaction_tools.py`): 两条断链让「临时开启」形同虚设：①`get_tool_schemas()` 只含常驻开启的服务器，临时开启的工具在 tool_search 里永远搜不到——上下文压缩后 schema 丢失，模型既不知道工具名也查不回参数，那台服务器等于白开。现 `get_tool_schemas(include_ephemeral=True)` 把 `_ephemeral` 里的也纳入，tool_search 搜索面与 mode=list 名录切换到该口径；常驻注入与 token 估算仍用默认口径，「临时开启不占常驻列表」的省 token 保证不变（回归 3 例）。②`enable` 成功后把全部工具的完整 Parameters JSON 灌进上下文（一台 15 工具的服务器数万字符），改成名录式（工具名 + 一句话描述一行一个），参数详情由模型用 `tool_search(tool_names=[...])` 按需查询。③补锁定：已连接的服务器重复 `enable` 必须复用现有连接（不断开重连），常驻已连接的提示直接调用（回归 `test_repeated_enable_reuses_live_connection`）。
- **`mcp_manage` 对未连接的 MCP 服务器完全盲目** (`app/tools/mcp_tools.py` · `tests/core/test_mcp_connection_state.py`): `get_status()` 只遍历内存连接表 `_connections`，而 `enabled=false` 的服务器在 `_connect_all` 里被直接跳过、永不建连，于是它们在整个状态面上都不存在——用户配了 11 个 HTTP MCP，`mcp_manage(action="list")` 却回「没有任何 MCP 服务器配置」，模型因此无法临时开启任何关闭态服务器。现 `get_status()` 在连接表条目之外按 `PluginManager.get_mcp_servers()` 补齐配置侧占位条目（`state=disabled`、`connected=false`、零工具），表达「配置全集 + 运行时状态」；连接表已有条目的运行时状态优先，不被配置覆盖。设置卡的状态指示灯顺带受益（此前对从未建连的服务器只剩单行兜底分支）。回归 `test_config_only_servers_are_reported`。
- **能力面改声明式 + 补 `TeamManager.get_member_agent_name`** (`app/plugins/capabilities/facets.py` · `app/core/team/team_manager.py` · `providers/tool_core.py` · `providers/ui_core.py` · `plugins/system-tools/tools/subagent_tools.py`): `f06fb272` 往 `team.read` 加了 `member_agent_name` 契约但从未实现该方法，而 provider 用一次性构造的 `{别名: 宿主方法}` 字典——单个 typo 让整个能力在取用瞬间抛 `AttributeError`：system-hooks 两个 SessionStart 注入 hook 自 10-19 起静默空转（异常被 `except` 吞掉），`team_list_members` 直接报 `Execution error`。更深一层是同批迁移把 `subagent_tools` 的 TeamManager 对象换成能力池，却没注意 provider 返回 dict（`'dict' object has no attribute 'get_members'`）。现改为 ①`facets.py` 用 `FacetSpec(target, methods)` 声明白名单，两个 surface 共用一份清单，`ReadOnlyFacade` 保证名单外（尤其写操作）访问抛 `AttributeError`；②补 `get_member_agent_name`（口径同 `get_member_run_id`：先读 `team_members` 快照，回退活跃 members）；③派单独立为 `team.send`（medium，`send_task` 单方法），与只读面分权，system-tools manifest 补声明；④`tests/plugins/test_capability_provider_contract.py` 遍历 `FACETS` 断言白名单方法在目标类真实存在、门面不泄漏写操作，typo 在 CI 就炸。团队相关用例由基线 26 failed 收敛到 11（余下 5 项为 `TestHistorySessionRestoreRegistersTeamMember` 与 `TestDeriveCapability` 的既有失败，与本次无关）。
- **插件卸载/重载五处资源泄漏与顺序错位** (`app/plugins/managers/plugin_manager.py` · `app/plugins/managers/*loader*.py` · `app/widgets/card_manager.py`): ①`unload_plugin` 只注销 registry 条目、不摘 `sys.modules`，旧模块对象（含模块级单例）滞留，重装命中旧缓存；现按 `_plugin_tool_<plugin>_<stem>` / `_plugin_provider_<plugin>_<stem>` 命名一并 purge，`reload_plugin` 路径同样补上（顺序在 `_loaded.pop` 之后、重注册之前，只清旧模块）；②`unload_plugin` 只清 `UIPluginRegistry._card_widget_instances`，`CardManager._window_data` 里该 card_id 的 cards/containers/system_cards/压制关系全部残留，重装同名插件打「已注册，将被覆盖」warning 且旧容器映射干扰新卡判定；③`unregister_card` 前移至 `_remove_widget_from_container` 之前（后者已 pop containers，导致 `visible_cards` 复位分支恒不执行），并在 `CardManager.unregister_card` 内补 dock 列表自清；④`_pending_card_restore` 残留条目：卸载前可见的浮动卡会被记入供热重载恢复，但删除路径没有消费方，重装同名插件时会错误恢复一个已删的卡片视图；⑤`ui-slots` 文档补 `unload_ui` 约定：注册表只管条目，插件自建的 QTimer/线程/长连接必须自己释放。
- **ProviderWatcher 删 `providers/*.py` 后服务商永久残留** (`app/core/.../provider_watcher.py`): `_align_needed` 只对比「磁盘插件名集合 vs `registry.provider_sources()`」，删单个 py 不改插件名集合 → 判无差异 → 跳过全扫。三条规定：①`_scanned_once` 为 False 恒返回 True，封死「启动链 warmup_providers 直接注册 + watcher 无记忆」失配窗口；②改按 `(root_kind, plugin_name, py.name)` 三元组集做 py 文件级对比（不用 item 级：`ProviderDef.name` 与文件名无关，一个 py 可注册多个服务商）；③文件级无差异后再核对启用态。快照以磁盘真实状态为准（部分注册失败时注册表 != 磁盘），判定内只调 `provider_sources()`，严禁 `names()`/`all()`（触发 ensure_loaded → warmup → load_providers 竞态）。
- **loader 跨根覆盖恢复丢失 + 账本分裂竞态** (`plugin_tool_loader` / `provider_loader` / `_persistent_loader`): ①`_root_of_plugin` 用 set 遍历取根，同插件多根时可能取到低 rank 根，恢复时定位错目录；改取最高 rank 根；②`_persistent_loader` 无锁时两线程可各自构造 loader 实例，后写者覆盖前写者的模块级全局引用 → 前一实例的 `_sources`/`_occupied_by_source` 账本与 registry 脱钩，跨根覆盖判定与精准卸载失真。锁只包 check-then-act 段，不含调用方拿到 loader 后的 `scan_roots`（嵌套会引入与 `_watchers_lock` 的锁序问题）。
- **退出清理链与补扫静默链路留痕** (`app/main_widget.py` · `app/core/conversation/*loader*.py` · `app/plugins/managers/plugin_manager.py`): ①cleanup 四个 teardown（`LspManager.shutdown` / `PlatformManager.shutdown` / `stop_llm_api_service` / `ConfigSyncService.disable`）失败原先记 debug，与 `GatewayService.stop` 内部 warning 口径不一致，退出期问题难留痕；统一升 warning，并显式关闭 LSP/gateway loop、LLM API 与 旧版账户服务 同步；②warmup 收窄到单组件补扫后，storages/serializers 失败路径原先是裸 `pass`，补扫失败会退化成 noop 引擎/默认 serializer 且无任何痕迹，改记 debug 带失败原因；③`_discovery_signature` 在 `_plugins_dir_signature` 已合并 manifest 元数据后又相加一次，manifest 元数据出现两份、多一轮全插件 manifest stat（28+ 文件），改为直接返回。

### ♻️ 代码重构 (Refactoring)

- **_plugins_dir_signature 合并 manifest 元数据，rescan 可感知 manifest 内容变更** (`app/plugins/managers/plugin_manager.py`): NTFS 父目录 mtime 陷阱下，改插件 manifest 内容（version/api_version/config_schema）不刷新插件根目录 mtime → 签名判「无变化」→ rescan 短路返回空 diff → agents/commands 等组件变更被上层吞掉。把 manifest 元数据收集抽成 `_manifest_meta()` 消除两份重复遍历并并入签名。
- **`ui.control` 能力摘除留档** (`app/plugins/capabilities/{catalog,providers/ui_bridge}.py` · `docs/plugins/capabilities.md` · `tests/plugins/test_ui_control_capability.py`): fire-and-forget 离线通过，真实环境（工具并行子 QThread）动作提交后主线程未执行且无日志，根因未定位。catalog 移除 spec 与两处一行注册，provider 代码与测试留档；重启用需 catalog 加回 spec + 两处注册。教训写进文档：跨线程投递桥必须先在真实宿主线程模型下验证，写动作严禁同步等主线程结果（与 worker 持锁互等，UI 冻结）。
- **worktree 分组高度计算与缓存失效修正** (`app/widgets/workbench_panel.py` 等): 分组高度变化后 sizeHint 缓存陈旧，计算改为先激活子项布局再逐 widget 求和；顺带统一若干文件的结构与可读性整理。

### ⚡ 性能优化 (Performance)

- **插件 warmup 复用模块级持久 loader + once 守卫** (`app/plugins/managers/plugin_manager.py` 等): `warmup_runtime_components` 有 4 个调用点（plugin_host 延迟队列 + backend/引擎侧），原先每次 `_make_X_loader()` 造临时实例，与持久 loader 形成双份扫描状态且互相看不见对方注册的条目；改复用模块级持久实例，并加 once 守卫防重复全量 warmup，冷启动防御收窄到单组件。`budget_resolvers` / `storages` / `serializers` 同构处理。
- **自动设置卡注册从扫描期剥离到 UI 就绪后回放** (`app/plugins/managers/plugin_manager.py` · `app/plugins/registries/ui_plugin_registry.py`): `_register_config_schema` 原在扫描循环内直接 import UI 相关模块，冷启动被 UI 构建拖住；改为扫描期只记待办、UI 就绪后统一回放注册。

### 📚 文档 (Documentation)

- **plugin-creator 三份 references 补齐** (`plugins/system-skills/skills/plugin-creator/references/`): ①`components/tools.md` 补成果栏免声明用法（`ToolResult.artifacts` 字段驱动，只有异步任务回填发起轮次原卡时才需声明 `ui.artifacts.show`）；②`manifest.md` 补能力目录全集（含 `provider.list`/`model.enumerate`/`ui.artifacts.show`/`process.start`，并标注 `tool.inject`/`team.send` 的 surface 分权），以及加载期未知 ID 校验与 `capability_report.py` 差集审计流程；③`testing.md` 把 `capability_report.py` 纳入契约级验证，`ui-slots` 补 `unload_ui` 外部资源释放约定。

### 🔧 其他 (Chores & Build)

- **清理滚动侦察打点、中文名归一、版本号提前** (多处): 移除 `main_widget` 滚动行为调试日志（sc6f 侦察遗留）；`mcp_manage` 中文名改「管理MCP」（原「MCP管理」在工具栏按组排序时落到末位）；`current_version` 提前至 `v0.6.11`。

### ✨ 新功能 (New Features)（重新发布 #2 追加）

- **安全中心功能增强** (`b5768e0b`): 状态条显示沙箱与文件/命令/删除/网络各层生效状态；快照统计后台线程化（大目录 rglob 不再冻死设置面板构建）；开关 tooltip 与分组布局重理；新增盘根删除拒绝与黑名单优先于豁免的回归测试。

### 🐛 问题修复 (Bug Fixes)（重新发布 #2 追加）

- **capabilities 能力池五连修** (`f5456518` · `0ba2c69a` · `79ed1650` · `8005075e`): ①`process.start` 首启确认框堆崩溃（_Dispatcher 单例由插件后台线程首建破坏 Qt 同步状态致模态循环 ACCESS_VIOLATION；注册期主线程预热 + _confirm_dialog 兕底幂等）；②ui 注册期预热改引 `ui_bridge.preheat`（原 process_core 无该属性，AttributeError 未被接住致 UI 能力整面瘫痪）；③`input.write` Tab 模式降级解析真实输入框 + 写入后强制回对话视图；④回对话入口改 TabManagerWindow 双候选解析，市场卡弃用 `_card_caps` 改走 `sdk.caps_for` 并声明 `input.write`。
- **流式协议段渲染两连修** (`20016fb1` · `936b899f`): 未闭合 tool 协议段不再渲染占位框/容错卡（空 id 无清理路径致运行框与破碎卡常驻底部，改静默丢弃）；恢复接收中占位运行指示并按指纹去重，防同名同参工具完成后重复累积。
- **浮动卡 show_card 显隐契约兜底 + tab 死锁自愈** (`601010a8`): 容器统一藏卡后漏实现 `show_card()` 的卡永远 isHidden 致容器折叠；三路径补 `isHidden` 兑底补显，tab 回调死锁态清假状态重 show。
- **插件市场保留浏览状态** (`5f00b6f2`): 仅首次打开进精选 tab，列表刷新重建后恢复滚动位置不跳顶。

### ♻️ 代码重构 (Refactoring)（重新发布 #2 追加）

- **移除状态条配额常亮文案** (`b8632225`): 删 `_status_quota` QLabel/QSS/填充逻辑与对应测试，配额说明保留在各开关 tooltip。

### 🐛 问题修复 (Bug Fixes)（重新发布 #3 追加）

- **MCP 列表名称/分组标题与输入框胶囊图标不随主题切换** (`app/widgets/cards/settings/mcp_setting_card.py` · `app/widgets/bottom_input_area.py` · `tests/widgets/test_theme_refresh_mcp_and_mention_icon.py` 新增): 三处「构造期求值后永不更新」的配色缺陷。①`MCPServerRow` 名称 QLabel 只设了 `font-weight: 600`，没设 color —— 它是纯 QLabel 而非 qfw 的 `FluentLabelBase` 子类，拿不到 `FluentLabelBase { color }` 主题 QSS，只能吃 palette 默认黑字，深色主题下服务器名几乎隐形；现构造期与 `refresh_style` 均显式写 `Colors.TEXT_PRIMARY`。②分组标题（「本地进程 · stdio」等）内联 QSS 由 `isDarkTheme()` 分支生成，`MCPListSettingCard.refresh_style` 只刷了行内描述，从没重设标题，切主题后仍留浅色 `#F0F0F0` 白横条压深底；现缓存 `_group_headers` 并在主题刷新时重设，`_refresh` 重建列表时同步清空引用。③`FileMentionObject._icon_cache` 缓存的是 `FluentIcon.icon()` 返回值，该调用当刻就按主题解析成具体 SVG（`X_black.svg` / `X_white.svg`），缓存后主题切换恒返旧色。改用 `qicon()`（包 `FluentIconEngine`，每次绘制按当前主题重取路径）。对照实测：`icon()` 在深浅两态像素 RGB 和恒为 0（黑，深底隐形），`qicon()` 为 0 → 765（黑→白）。新增回归 7 例。

- **删除判定拆两级：垃圾桶误搬与审批漏判** (`93542700` · `app/tools/sandbox.py` · `app/core/workers/chat_worker.py` · `tests/tools/test_delete_command_position.py` 新增): 安全中心此前两份判定共用同一份 `is_delete_command`，参数位出现的 `rm`/`del` 被当成删除命令，随后把其后所有存在的路径 `move` 进垃圾箱。实测误搬：`git rm -r --cached app`（只脱离索引，整个 `app` 被搬）、`git commit -m "fix: rm cache"`（提交信息里的词，`app` 被搬）、`grep -rn "rm" src/ tests/`（搜索词，`tests/` 被搬）、`ls rm build` / `pip install del build`（参数，`build` 被搬）。收窄判定后又发现审批层跟着漏判（26 条真删除命令中 15 条不再触发审批）。现按消费方误判代价拆成两级：①`is_delete_command`（审批层，宽松）覆盖命令位动词、`.NET IO Delete`、`find -delete`、解释器删除（`python -c shutil.rmtree` / `node -e fs.rmSync`）、`eval`/`iex` 载荷、`for ... do`、`git clean -fdx`、`shred`/`srm`/`truncate -s 0`、`Path().unlink()`；②`is_trash_delete_command`（垃圾桶层，严格）只认命令位动词且目标可静态解析，变量/占位目标不搬、glob 展开成实际路径后搬。连带修复：`delete_protection` 门控改查命令位 span，不再把 `command_safety` 独立判定的 confirm 一并降级（`git clean -fdx` / `git push --force` 在开关关闭时曾被静默放行）；新增 `_explode_separators` 修 `rm a.txt&&rm b.txt` 连接符紧贴路径导致两个目标全部丢失；新增垃圾桶自包含保护（含垃圾桶目录的目录拒绝搬入，`shutil` 会走 copytree+rmtree 退化路径）。验证：审批层 52 条真删除形态漏判 0，垃圾桶层 32 条只读命令误搬 0、7 条真删除漏搬 0；新增回归 153 例。

### ✨ 新功能 (New Features)（重新发布 #4 追加）

- **文件预览功能（图片 + 文本文件）** (`3ece4a8e`): 新增预览页，支持图片与文本文件两类。按扩展名与内容双重判定文件类型；大文件优雅降级（文本/图片预览设上限）；图片预览支持缩放与平移；文本文件提供带行号与语法高亮的代码视图。附单元测试回归覆盖。
- **文件树编辑能力与快捷键管理增强** (`c82fe938`): ①`FileTreeModel` 启用 `ItemIsEditable`，支持 F2 与右键菜单重命名；`RenameDelegate` 编辑器背景不透明化，防文字重叠。②快捷键冲突检测改大小写不敏感，新增冲突命令名收集函数。③UI 命令合并逻辑：`components.commands` 与 `components.ui` 双声明时防重复注册命令。④新增快捷键冲突与 UI 命令合并回归测试，及悬浮层探测工具（交互后无幽灵窗口）。
- **MCP 列表与输入框图标主题适配** (`18964ad8`): MCP 列表与输入框图标的主题切换处理更新，深浅色一致性。

### 🐛 问题修复 (Bug Fixes)（重新发布 #4 追加）

- **agents 细项/组件级停用集全链路生效** (`892463b9`): ①`AgentManager` 加载链消费 D9/D10 禁用集：`_load_agents_from_dir` 注册点细项过滤（md/yaml）、`_load_agents_from_plugins` 与 `reload_plugin_agents` 组件级检查，重启后仍生效。②细项开关改精准增删：`set_agent_item_enabled`（file_cache 零 parse 登记）+ `set_agent_command_enabled` 单条命令增删 + `CommandManager.unregister_typed`，替代每次开关全量 reload+命令重建。③命令侧补细项过滤：实时解析与缓存命中两条路径均按 `_is_item_enabled` 复核，停用智能体的 /命令不再注册/复活。④设置卡细项开启时组件级停用则连带开启组件，消除「开了没反应」。⑤token 统计与 prompt 注入同源（`_plugin_agents` 过滤后），按启用数计算。回归：`tests/core/test_agent_item_toggle.py`（14 例）。
- **FileMentionObject 图标主题一致性** (`30096b2e`): 文件提及对象图标处理更新，保证主题切换下显示一致。

### 🐛 问题修复 (Bug Fixes)（重新发布 #5 追加）

- **mcp-oauth：授权假成功与 handler 泄漏导致的 state mismatch 连环失败** (`7fc652f4`): 根因链：callback_handler 在 token 交换前置 done 掩盖交换失败（Apify invalid_client 仍报授权成功）；`_run_authorization` patch 的 redirect/callback handler 从不恢复，泄漏给连接流程的 SDK OAuth；CallbackServer event/result 残留旧回调，泄漏 handler 的 wait() 秒回过期 state，State parameter mismatch 必现。修复：done 只在 drive() 流程真正收尾时置位；handler patch 前保存、finally 恢复；close() 清 result/event。另：`token_endpoint_auth_method` 可经 `.mcp.json` auth 段声明（Apify DCR 不回显该字段致 token 交换缺 secret 报 invalid_client，声明 none 绕开）。测试 `tests/core/test_mcp_oauth.py` 扩展覆盖。

### ♻️ 代码重构 (Refactoring)（重新发布 #6 追加）

- **assistant_hub 记忆体系重构：全局记忆分区 + 写入纪律分层** (`afc57e95` · `plugins/assistant_hub/core/memory/store.py` · `core/memory/prompts.py` · `tools/memory_tools.py` · `ui/sections.py` · `ui/assistant_card.py` · `assistant_manager.py` · `app/main_widget.py` · `tests/plugins/assistant_hub/test_memory_sections.py` 新增 274 例): ①全局记忆支持自定义分区：`memory_sections.json` 持久化（空 schema = 自由格式），`store` 侧补齐 `load_sections`/`save_sections`/`default_sections`/`ensure_default_sections`/`sections_prompt_text`/`section_skeleton`/`parse_section_blocks`/`validate_global_sections`/`insert_into_section`/`rename_section_title` 一组原语；`memory_write(scope=global)` 按分区校验（append 必带 section、replace 校验 `##` 标题齐全、dry_run 只校验不落盘），全删条目留 `##` 头视为合法、不锁死门禁；分区改名同步标题，删分区留孤儿条目下次重分配。②全局记忆写入纪律写进系统提示：明确「该进四类 / 不该进三类 + 边界判据（工具坑 vs 业务规则）」，换项目不成立的内容一律下沉项目记忆，纠正此前项目架构与业务规则误写进全局记忆的错层。③记忆分区 UI：分区名+用途可编辑、未定义分区时提示「用默认分区」播种；经验区去掉孤立的 `reflectRequested` 与反思按钮，整理统一走对话提示词。④`app/main_widget.py` 话题总结加短输入守卫：首条用户输入 ≤10 字直接用原文当标题，不再起 LLM 任务（>10 字才总结），提取逻辑与 `TopicSummaryTask._fallback_user_question` 对齐（多模态取 text 段、跳过未打标任务邮件）。⑤plugin.json 补 `input.read` / `input.write` 能力声明。
### ✨ 新功能 (New Features)（重新发布 #7 追加）

- **更新器按构建变体选包 + 官方插件库分支随变体切换** (`6fd48f18` · `app/update_checker.py` · `app/utils/config.py` · `plugins/plugin-marketplace/ui/marketplace_manager.py` · `tests/utils/test_update_checker_pick_asset.py` 新增 · `tests/plugins/test_marketplace_default_sources_sync.py`): ①`UpdateChecker._pick_asset(assets, system)` 按 `build_variant` 过滤 Release 资产：PyQt5 版取无后缀包、PySide6 版取 `-pyside6` 后缀包，变体无命中时退回本平台第一个包（旧 Release 只有无后缀包，不让更新链断掉）。此前「取第一个 exe」依赖 assets 顺序，而 republish 重传会打乱顺序 —— 曾致 PyQt5 版装成 PySide6 包，跨绑定覆盖安装后 `_internal` 内 Qt5/Qt6 动态库混杂，启动即崩。②`app/utils/config.py` 增 `build_variant` 类属性（CI 构建期由 release.yml `sed` 注入，非用户配置，默认 `pyqt5`）。③官方插件库默认源改为按变体动态选分支：`pyqt5 → main`、`pyside6 → pyside6`，经能力池 `config.read` 读取（取不到按 pyqt5 兜底，与 `_pick_asset` 同口径）；`_default_sources()` 改为每次调用求值而非 import 期定死（能力池未就绪时会误选 main），builtin 源启动时自动同步存量 URL。④新能力 `storage.data_dir`（tool/ui 双面）：插件持久化数据根目录，只给根不给插件专属目录（provider 全局共享、`_call` 不传插件名，per-plugin 隔离无现成机制），插件自拼 `plugin_data/<name>/`。测试：`test_update_checker_pick_asset.py` 新增 69 行覆盖变体命中/兜底/跨平台，`test_marketplace_default_sources_sync.py` 增 62 行覆盖动态分支与存量同步。

### 🐛 问题修复 (Bug Fixes)（重新发布 #7 追加）

- **虚拟滚动卸载批次被当作空位认领，导致卡片与其对应问题错配** (`59761ab8` · `app/main_widget.py` · `tests/widgets/test_new_card_index_skips_unloaded_batch.py` 新增 5 例): `_batch_cards[idx] is None` 有两种语义 —— 「从未渲染」与「B9 已卸载（数据留在 `_message_batch`，UI 拆成等高占位）」。`_fix_new_card_message_index` 只把「非空且含存活卡」判为已占用，于是卸载批次被当成可认领的空位，新消息的卡片挂到**历史批次下标**上，连锁三处错：①`_refresh_all_cards_round_index` 按 `batch_idx` 回写 `_round_index` → 删除 / 撤回 / 分支 / 卡片差异全部打到历史轮次；②重建侧（第 1.5 步 / `_restore_placeholders_in_viewport` / `_restore_batch_ui`）的 `_batch_cards[idx] is not None` 守卫永久跳过该批 → 占位永不摘除，历史回答位置一片空白；③`_viewport_batch_range` 同一 idx 映射到占位与新卡两个布局项，跳转落点错位。修法三层：**①** 占用判据补 `idx in _batch_placeholders`，认领搜索的 `continue` 改 `break`（只在尾部连续未占用段内找，不跨过占用位抢更早的历史空位）；**②** `_render_message_to_card` 的 cache-hit 分支自愈 —— 批次已有卡却还挂占位时摘掉残留占位，卡片 `_message_index` 与本批不符时跳过重插（防把别的轮次内容挪到这条问题下）；**③** `_truncate_session_from_user_round` 裁剪 `_batch_cards` 后摘除 `idx >= new_len` 的越界占位与 K 表项（避免 `_viewport_batch_range` 制造幽灵批次映射）。
- **流式打字机掉帧自适应 + 内容哨兵阈值放宽，解开「主线程忙 → rAF 饿 → dom 停滞 → 哨兵补渲」自我强化循环** (`6fd48f18` · `app/widgets/card_render_core.py` · `app/widgets/card_viewers.py`): ①`_twStep` 原把帧间隔 `dt` 硬 clamp 到 200ms，主线程繁忙（每轮 42 个 MCP schema 拼装 + hook + 工具执行 + 哨兵全量补渲）导致帧间隔拉到 300ms+ 时，每帧揭示量仍按 200ms 算 —— 指数追赶速度低于积压增长速度。改为按实际经过时间补偿：帧间隔 ≤ `NORMAL_FRAME_MS`（33ms）时 `dt` 取原 clamp 值（打字机动效不变），超出部分说明欠账，按真实时长计入每帧一次补足；`CATCHUP_MS` 内仍会排空，观感是「追平」而非瞬时全显，2000 字符 `_twFlush` 上限保留作最终保险。②内容哨兵 L2 阈值沿革：原 2s / 300 字符在掉帧场景下退化成「积压探测器」而非「内容丢失探测器」（真机实证每分钟稳定误触 4~5 次，补渲本身加重主线程负担），放宽至 **dom 停滞 ≥4s 且期间 md 增长 ≥1500**；新增连续无效检测 `_sentinel_ineffective`（补渲后 dom 未恢复即 +1，恢复归零，累计 ≥2 升级 warning 防掩盖真内容丢失）。

### 🔧 其他 (Chores & Build)（重新发布 #7 追加）

- **release.yml 临时收成单变体：本版只发 PyQt5** (`.github/workflows/release.yml`): 更新器已改为按 `build_variant` 选包，PySide6 包需在 `pyside6` 分支同步同一套更新逻辑后才能安全发布，故 `v0.6.11` 重新发布**只出 PyQt5 包**。`check` / `build-windows` / `build-macos` / `build-linux` 四处 matrix 均收成单变体；`release` job 的 `release-assets/pyside6` 目录与 `files` 列表保留（缺文件不报错），v0.6.12 恢复双变体只需把四处 matrix 的第二项加回来。Release body 的变体说明改为按产物目录是否非空动态生成，避免正文承诺「同时提供两套构建」而实际只有一个包。

## [v0.6.10] - 2026-10-20 (重新发布 #8)

自 v0.6.9 以来的变更（累计） | 提交数：81 · 文件变更：227 · +14002/-2471 | 贡献者：dingma, drifox-bot, mading

### ✨ 新功能 (New Features)

- **插件能力池与能力声明契约体系** (`app/plugins/capabilities/` · `app/plugins/sdk.py`, `ce98827d`~`052db2db` 等): 全新插件能力治理层。①能力目录 43 条定义（等级/旧键映射/通配展开），契约类型（池上下文/池视图）；②裁剪视图惰性求值 + 拒绝指引 + 首次触达审计；③能力注册表：登记校验、双 surface（tool/ui）、按 manifest 声明裁剪、订阅可释放；④工具面接入能力池，旧 services 改由池投影；⑤`stream.subscribe` 能力（列表+映射双形态订阅）；⑥UI 上下文注入（window/notify/host.raw，卸载释放订阅）；⑦补 `window.current`/`window.workbench`/`ui.events`/`command.*`/`plugin.*`/`ui.dialog`/`ui.card.show`/`session.read`/`session.list`/`team.read` 能力；⑧回调类入口（输入按钮/侧栏）按插件声明裁剪能力；⑨插件 import 边界守卫（默认告警，`--strict` 供 CI），manifest 按 type 分级——system 插件只禁 `app.main_widget`；⑩能力解析与上下文管理增强、窗口快照逻辑优化、hooks 支持（`73d98f01`）。
- **sdk 稳定性分级契约** (`app/plugins/sdk.py` · `tests/plugins/test_sdk_stability_contract.py`): 收录符号分 `stable` / `provisional` 两级，`sdk_stability(name)` 可查。stable 面承诺不改签名语义，破坏前必须在 CHANGELOG 记破坏性变更；provisional 不承诺、插件别写进长期逻辑。配套测试断言每个收录符号真能 import 到（防 `_SYMBOLS` 路径写错，而那要到插件运行时才炸）+ 常用契约在 stable 面。回应「sdk 仍不自包含、主程序重构会致插件失效」的担忧：sdk 是显式契约面，直连 `app.core.xxx` 才是真不自包含。
- **`config.read` 能力（按 key 读非敏感配置）** (`app/plugins/capabilities/catalog.py` · `providers/ui_core.py`): marketplace 三处（pip 源 / 禁用插件集 / git host 白名单）原先直连 `Settings.get_instance()`，那是能力建模缺口不是执行力问题。新能力按 key 读，密钥类字段（key/token/secret/password/credential）一律拒绝并 warning——刻意不返回整个 Settings 对象，否则等于把 `model.config` 才该给的明文密钥一起交出去。
- **安全中心「审核处理」组合配置** (`3c215234`, `ef85a63b`, `48c65c1c`, `6cbad1ea`): 新增审批方式（人工审批 / AI审批）、超时时间（0=不超时）、超时处理（拒绝 / 允许 / AI审核）与 AI 审核模型选择，收纳于单个折叠配置组。AI审批为静默决策：不弹审批卡，后台单轮调用审核模型判定放行/拒绝并 InfoBar 通知；AI 失败（模型未配置/调用异常/解析失败，decision 白名单外一律视为失败）回落人工审批弹卡。人工审批超时未决按配置自动拒绝/允许/转 AI 审核，转 AI 期间人工仍可抢先生效；所有自动决策回调校验待决 id 防回放。
- **AI 审核补任务上下文** (`223410f4`): 审核模型输入加入用户目标与本轮轨迹，判定标准改为目标一致性。
- **审批卡倒计时徽标与失败高亮** (`f53ffe28`): 审批卡加倒计时徽标与 AI 审核失败高亮行，顺带修样式 token 缺失致卡片不弹。

### 🐛 问题修复 (Bug Fixes)

- **宿主 api_version 门槛漏提致 9 个插件被静默拒载** (`app/plugins/version_gate.py` · `tests/core/test_api_version_contract.py`): `c76cb0cd` 给 6 个插件声明 `api_version=2`（capabilities 契约）时，漏改宿主的 `HOST_PLUGIN_API_VERSION`（仍是 1）→ VersionGate 判「高于宿主」全部拒载，**该插件任何组件都不加载**（工具/UI/hooks 全无），日志仅一行 warning 极易漏看。实测症状：`system-tools` 内置工具只剩 2 个、`assistant_hub` 等 UI 插件整体消失。修复：`HOST_PLUGIN_API_VERSION` 1 → 2。新增两道回归守卫：①`test_api_version_two_passes` 锁死宿主必须支持 2；②`test_shipped_plugins_declare_supported_api_version` 扫仓库内全部 manifest，声明值高于宿主的直接测试失败（防止再次整体拒载）。
- **批量迁移 import 时漏改使用处** (`plugins/system-model-adapters/model_adapters/_detectors.py` · `tools/check_sdk_imports.py`): 把 `detect_provider_family` 的 import 从 `app.core.modelmeta.provider_profile` 改成 sdk 后，模块内三处使用点仍解析不到该符号（PEP 562 `__getattr__` 运行时才抛，编译期抓不到）→ `test_adapter_families.py` 6 用例 NameError。修复：`from app.plugins.sdk import detect_provider_family` 显式导入并补 `__all__`。新增 `tools/check_sdk_imports.py`：静态解析改动文件里 `from app.plugins.sdk import X`，核对 X 在 `_SYMBOLS` 中，批量改 import 时立刻抓到这类错。
- **AI 审批链路四连修**（`ca7f6274`~`0c71f8ff`）: ① 审核模型不吐 JSON 时短输出文本语义回退（deny 直判；allow 需过否定词防护，防「不能放行」误放行）② reasoning 模型思考耗尽 max_tokens 致 content 截空 → 上限 2000 + 空响应单列日志 ③ 审核调用加界（60s 显式超时 + 收紧重试），修端点挂起拖死审批链 ④ mode=ai 分支补登记待决 id，修审核结果被防回放守卫静默丢弃致审批永久卡死（真凶）。
- **删除保护漏拦 .NET API 删除** (`4e483677`): `[System.IO.Directory]::Delete` 等不含命令词的调用形态绕过词表识别，整条命令被判 allow。补 .NET IO Delete 特征正则 + 保护开启时兜底升档 confirm + `$var='path'` 目标提取（审批展示与快照可定位目标）。
- **强回收器对过期可见窗口崩溃** (`3621ee97`): 回收器增强对过期可见窗口的健壮性，防止窗口已销毁后仍按旧快照取值触发 IndexError。
- **审计日志刷屏** (`0d09792c`): host 无关能力池加缓存 + 审计去重提升到注册表层，消除重复审计记录刷屏。
- **历史会话切换失效** (`458c2d59`): history-manager 的 `_active_window` 误用 `window.current` 改回 `window.active`，修历史会话切不了项目。
- **审核处理卡重复挂载** (`1a6ed3fc`): 安全中心审核处理卡重复挂载致页面出现两份，只保留开关区后一份。

### ♻️ 代码重构 (Refactoring)

- **插件越界 import 47 → 15，剩余均为 system 插件本质依赖**（批量）: 按「无宿主运行时依赖 + 常量/枚举/dataclass/纯函数/可继承基类 + 有插件在用」三条判定，把 `render_helpers` 的 escape/global_font/diff 摘要、`design_tokens` 的字号函数、`theme_style` 的 replay、`project_meta` 的 initials、`command_safety` 四函数、`context.config` 的阈值与 skip_tools、`context.tool_prune` 两函数、`modelmeta` 的 family/context_limit、`session_preview` 的消息预览、`utils.utils` 的 skill 查询、`git_worktree` 的 `WorktreeInfo`、`custom_title_bar` 的 `CustomTabButton`、`hover_style_guard` 的 `style_if_changed`、`conversation.agent` 的 `create_agent_manager` 全部收编 sdk 并改调用点（约 30 处）。`team.read` 能力面扩 `member_run_id`/`template_for_run`/`member_agent_name`，system-hooks 两个 hook 与 subagent_tools 改走能力池。剩余 15 处为运行时单例/内部实现（plugin_host_service / memory_manager / task_state / bg_manager / session_store / theme_manager / gateway.manager 等），属 system 插件实现主程序功能的本质依赖，强行套能力反制造无意义条目。守卫的 system 宽松口径保留，但清单已从 47 缩到 15。
- **无 ctx 取能力统一入口 `caps_for`** (`app/plugins/capabilities/resolve.py` · `app/plugins/sdk.py`): 后台线程 / 工具 impl 原先各自复制「ensure_registered + 从 `__file__` 推断插件名 + `build_pool(host=None)`」六份样板，且 `host=None` 使 `window.current` / `session.read` / `input.read` 这类吃 host 的能力在后台恒返回空。新增 `caps_for(cap_id)` / `pool_for()` / `declared_for()` 并经 sdk 暴露；host 改由宿主解析（卡片 ctx 建立时登记「插件 → 窗口」绑定，`unregister_window` 清理；无绑定退活跃窗口），surface 按调用方目录推断（`tools/` → tool）。授权仍走同一条 `resolve_declared`，无绕过声明的后门。同步改掉 6 处样板（assistant_hub 的 assistant_manager / ui/sections / ui/assistant_card / tools/schema_filter、agent_trace 的 ui/trace_card、system-cleaner 的 ui/scanner），顺带删掉两处同名函数重复定义。回归测试 `tests/plugins/test_capability_resolve.py` 9 用例（声明裁剪、host 绑定、活跃窗口回落、surface 推断、未授权返 None）；插件套件与基线一致无回归。
- **44 个插件文件 94 处 import 迁到 `app.plugins.sdk`** (`1929e88b`): 插件对宿主内部的直连 import 批量迁移至 sdk 契约面；另将 6 处 `ToolRegistry` 直连改走 `tool.read` / `tool.inject` 能力（`6b2284d0`）。
- **UI services 改由能力池投影** (`0b6c81ce`): UI services 实现迁入 providers，调用方一律经能力池取用。
- **工具注册表访问门面抽到 sdk** (`fea74738` · `81596b70`): 去掉 6 份重复实现；`make_summarize_from_preview` 纯函数收进 sdk。
- **marketplace 脱离 TabManagerWindow** (`d1532f45`): 补 `window.host` / `input.read` / `input.write` 能力，解除对主窗口类的直接依赖。
- **插件 type 标记修正** (`c3043b40` · `c88c0ce9`): 5 个 system 插件误标 user 后回退，2 处 backend 改走 session 能力。
- **初始窗口默认宽度 960 → 1100** (`app/widgets/tab_manager_window.py`): `_restore_geometry` 的固定默认几何改为 1100x800（高度不变、仍屏幕居中），消息区与输入区多出 140px 可用宽度；最小窗口尺寸 600x450 不变，用户仍可自行缩放。几何记忆本就移除，重启后仍恢复该默认值。
- **`alpha_tint` 统一重命名 `_alpha_tint`** (`11d5e3fc`): 私有命名统一。
- **安全中心页全面分组收纳** (`817153c8`): 首屏从 10+ 平铺块收敛至 6 块；名单编辑区高度变化冒泡重算分组卡展开高度（先激活子项布局再逐 widget 求和，修 sizeHint 陈旧缓存致加行后内容截断）。
- **删除保护拆分与垃圾桶软删除** (`e5189698`): 删除保护（审批）开关外提至页面顶层（重要开关不进折叠组）；新增「垃圾桶」独立开关（`delete.trash_enabled`），开启后删除命令审批放行时目标 **move** 进 `backups/trash`（软删除可找回），关闭维持 copy 快照；自动备份从删除组拆出独立成组；「删除与备份」更名「删除安全」。
- **移除冗余调试日志** (`33ba8e4d`): 清理调试期遗留日志，优化能力池窗口快照错误处理。

### ⚡ 性能优化 (Performance)

- **sdk 改 PEP 562 延迟导入** (`1f39d915`): `import sdk` 从 +420 模块降到 +36 且不触碰 Qt，插件启动 import 成本大幅下降。
- **窗口级能力池缓存** (`cdc1b9fb`): 每窗口缓存能力池一次，context 建池从 3 次降为 1 次。

### 📚 文档 (Documentation)

- **记忆系统文档分层纪律与上限** (`1e750605`): 补充分层写入纪律与容量限制说明。
- **manifest 参考补 capabilities/api_version 字段与裁剪规则** (`3630c167`)；能力池文档入库（`ab59a96d`）；插件清单与测试文档更新，新增能力声明与越界 import 自检说明（`f3120c04`）；`window.current` 与 `window.active` 选择指引含踩坑说明（`acb80150`）；安全中心审核处理配置与页面文档同步（`24a7ac4e`）。

### 🔧 其他 (Chores & Build)

- 版本号升级至 v0.6.10（`2ebc2685`）；marketplace 清单自动重生成（`8c3b6687`）。

### ✨ 新功能 (New Features)（重新发布 #2 追加）

- **PyInstaller 打包漏收 app.plugins 懒加载子模块** (`b84cdb28`): sdk.py 把 `sdk_tool_registry` 等子模块以字符串引用做懒加载映射，PyInstaller 静态分析不到，onefile 产物缺模块 → agent_trace UI / assistant_hub 工具注册 / system-context tier 加载报 `No module named 'app.plugins.sdk_tool_registry'`。打包脚本补 `collect_submodules("app.plugins")` 全量收集。
- **MCP 服务器行名称宽度自适应** (`0b2d75b0`): 设置页 MCPServerRow 名称标签由 `StrongBodyLabel` + `setFixedWidth(100)` 换为 `_ElidedLabel`：短名自然伸展、长名 260px 封顶省略号 + tooltip 显示全名，修「dingtalk-aipower 被硬截成 dingtalk-a」。
- **subagent 委托消息自包含纪律** (`d41b82cd`): `subagent_para` 工具描述注入委托纪律（源自 WorkBuddy A2A 协议）：子智能体默认看不到主对话，description 必须写全背景/目标/约束/期望产出四要素，大段参考资料放 context 字段，含糊指代（「刚才的」「上面那个」）换成具体名称/路径/结论。

### ✨ 新功能 (New Features)（重新发布 #3 追加）

- **system-cleaner 图标 SVG 化与缓存项 tooltip** (`76387264`): 缓存清理项图标改内嵌 SVG 线性风格（QtSvg 渲染、主题色自适应），缓存行加 hover 高亮与 tooltip 引导；缓存项定义重构为带默认勾选态与提示文案的数据结构，扫描器同步适配；清理器删除项移入垃圾箱目录（配合垃圾桶软删除），豁免路径处理增强并有测试覆盖。

### 🐛 问题修复 (Bug Fixes)（重新发布 #3 追加）

- **侧栏折叠态切页横跳** (`bf24e421`): 折叠态是全局单份却被多个编排方互相改写——切页把 per-tab 宽度记忆强制展开（B 折叠后切回有记忆的 A 被静默拉开，relayout 压窄再触发折叠动画，来回切反复横跳）；restore 把含卡片槽的总宽灌给无卡页（A 开卡片 ↔ B 折叠来回切状态翻转）；启动补射用启动快照覆盖 0.7s 内的新折叠。收敛为全局折叠态语义：切页/补射不得改折叠态，per-tab 只记宽度且折叠态下不应用，restore 卡片守卫双向。回归 6 用例入 `tests/widgets/test_sidebar_tab_switch_width.py`。
- **`_ElidedLabel` 省略棘轮** (`cb976428`): 标签被省略后 `sizeHint()` 缩水到省略文本宽 → 布局按最小宽度兜底 → 永久省略不可自愈。重写 `sizeHint` 返回完整文本宽（封顶 max），布局优先给足、不够才省略、放宽后自恢复。

### ✨ 新功能 (New Features)（重新发布 #4 追加）

- **能力 facet 声明式重构 + `team.send` 分权** (`9ec0aa11`): 宿主能力 provider 从一次性 `{别名: 方法}` 字典改为声明式 `capabilities/facets.py`——`FacetSpec(target, methods)` 白名单 + `ReadOnlyFacade` 统一代理，tool/ui 两 surface 共用一份清单，杜绝单点 typo 让整个能力面炸 `AttributeError`；契约测试 `tests/plugins/test_capability_provider_contract.py` 遍历清单断言方法在目标类真实存在、门面不泄漏写操作，typo 在 CI 即炸。团队派单写操作独立为 `team.send` 能力（medium），与 `team.read` 只读面分权，system-tools manifest 同步补声明。
- **插件宿主兼容性检查** (`fac29453`): `deps_loader` 增加宿主版本兼容判定，marketplace 插件卡片展示版本要求、不满足时明确标示，不兼容插件不再静默安装后运行时才炸。

### 🐛 问题修复 (Bug Fixes)（重新发布 #4 追加）

- **输入框滚动条假滚轮/无滚动条两难** (`9ec0aa11`): QTextEdit QSS 上下 padding 让原生竖条 range 恒为 2，Fluent delegate 的 `maximum()>0` 判据永远为真 → 空输入框常驻假滚轮（此前用永久 setForceHidden 治标，代价是内容超高后完全没有可见滚动条）。改为按真实滚动余量（`maximum - pageStep ≥ 12`）收放竖条，构造期滞留误 show 态立即校正一次。
- **模型选择器卡成本显示** (`4921f5cb`): 成本金额限定小数位并对齐，长串小数不再撑破布局；顺带移除 `format_tool_changes` 旧实现残留文件，补回归测试。

### ✨ 新功能 (New Features)（重新发布 #5 追加）

- **subagent.run 能力开放给 system-tools** (`66092d01`, `plugins/system-tools/.drifox-plugin/plugin.json`): manifest 补声明 `subagent.run`，插件无需改代码即可派发子智能体任务。
- **流式增量采样与 token 累计** (`9ab7754a`, `app/core/conversation/executor.py` · `app/core/workers/subagent_worker.py` · `app/main_widget.py` · `app/plugins/registries/ui_plugin_registry.py` · `app/widgets/markdown_block_viewer.py` · `app/widgets/message_card.py` · `plugins/agent_trace/ui/__init__.py`): ①回合结束复位流式文本游标，支撑增量采样；②新增 `live_text_delta`，只回传距上次采样的新增文本，token 估算不再重复扫全量累计文本；③新增 token 累计机制跟踪流式期间总产出，新回合自动归零；④`agent_trace` 统计卡与性能测试改用增量口径，基线/唯一段场景对比更准。
- **流式增强与 subagent 聚合改进** (`4a870150`, `app/core/modelmeta/provider_profile.py` · `app/core/workers/chat_worker.py` · `app/core/workers/subagent_worker.py` · `app/widgets/markdown_block_viewer.py` · `app/widgets/message_card.py`): provider profile 扩展、chat/subagent worker 流式路径改造、markdown 块查看器增量渲染支持。

### 🔄 测试与回归 (Tests & Regression)（重新发布 #5 追加）

- 新增 `tests/core/test_subagent_stream_aggregation.py`（235 行）覆盖 subagent 流式聚合；`tests/widgets/test_markdown_incremental_html_equivalence.py` 扩充等价性用例；`tests/perf/test_stream_stage_bench.py` 补齐基线/唯一段场景对比。
- 新增 macOS 顶置窗口与 WorkbenchPanel 回归用例（`13f76c45`），同时移除 3 个已过时的测试文件（`3ed90616`）。

### ✨ 新功能 (New Features)（重新发布 #6 追加）

- **配置指纹准确跟踪字号键** (`2bd6d6df`, `app/widgets/markdown_block_viewer.py` · `tests/widgets/test_markdown_incremental_html_equivalence.py`): 配置指纹计算纳入字号相关键，字号变更能被指纹正确识别（此前改字号不产生新指纹，增量渲染缓存按旧指纹继续命中，字号改动不生效）。

### ✨ 新功能 (New Features)（重新发布 #7 追加）

- **插件市场自动更新** (`23bb1465`, `plugins/plugin-marketplace/`): E1 config_schema 声明「自动更新插件」开关（默认关），应用运行期后台定时检查并自动安装更新（失败保留旧版），打开市场即时补查一次；`run_auto_update_check` 纯逻辑可脱离 UI 调用（侧栏待更新计数场景 `execute=False` 仅比对不动文件）；更新检查强制拉取最新市场数据（绕开 1h 本地缓存，修「推送新版本后半小时仍报无待更新」）。

### ⚡ 性能优化 (Performance)（重新发布 #7 追加）

- **市场卡打开卡顿治理** (`089d8a29`, `f3e835d9`, `plugins/plugin-marketplace/ui/cards.py` · `installer.py` · `marketplace_manager.py`): ①重复打开零渲染：内容未变化（缓存命中重复到达）只存引用不 reconcile，历版每开自动补 15 行×2 轮、滚动撞上补行即卡 1-3s；②`auto_fill=False` 收口数据到达路径：reconcile 只补首批 `_RENDER_BATCH=15` 规模内缺失，超出等「加载更多」，首批同步渲染行数减半打散掉帧；③setFont 仅在字体真变化时应用（`QWidget.setFont` 全树 fontChange 传播是打开卡顿主源之一）；④安装映射 30s TTL 缓存 + merge 差异字段诊断日志；⑤预热线程后台化试验实测收益仅 100-250ms 且引入加载态假死风险，回退主线程同步渲染。

### 🐛 问题修复 (Bug Fixes)（重新发布 #7 追加）

- **watcher 基线期收口日志误报** (`f3e835d9`, `app/core/services/plugin_host_service.py`): `finish_watcher_baseline` 收口只收缩截止时间戳不置零，残留的过期正数让每个新窗口初始化都误打「基线期收口」日志——看起来像每次新建 tab 都在重启热更新/重载插件，实际无任何行为。现仅在基线期未过期时收口，过期残留直接清零。

### ⚡ 性能优化 (Performance)（重新发布 #8 追加）

- **长会话窗口 resize 适配提速** (`f39133a8`, `app/main_widget.py`): 长列表松手后内容适配秒级的根治。①恢复链只恢复视口±400px 内卡片，离屏卡保持占位态（不再逐批 show+reflow 争抢 Chromium renderer），滚动接近时由 `_restore_card_now` 即时恢复（滚动条件同步去掉 `_restore_queue` 非空前置——收口后离屏占位卡的唯一恢复通道）；②宽度同步队列按视口内段优先重排，越过边界即流水线启动恢复链，视口内容就位不再等全量分帧同步跑完（省数百 ms）；③收口兑底扫描 `_release_leftover_preview_placeholders` 同步只复位视口内占位卡（范围不同步收窄则离屏优化被整体架空）。宽度同步仍全量分帧（防最小宽锁死容器的死锁修复保持不动）。

## [v0.6.9] - 2026-10-17 (重新发布 #5)

自 v0.6.8 以来的变更（累计） | 提交数：67 · 文件变更：105 · +10485/-720 | 贡献者：dingma, mading, martin98-afk

### 🐛 问题修复 (Bug Fixes)

- **进程级 CA 兜底，修打包环境 TLS 校验全线失败** (`0b4d717b`): 打包环境系统证书链加载失败导致所有 HTTPS 请求校验不通过（插件市场、模型 API 全挂），启动早期落进程级 CA 兜底，信任链恢复。

- **顶栏 tab reduce-motion 落终值崩溃** (`8c836bcd`): reduce-motion 分支经 QVariantAnimation.setValue 落终值，在动画对象生命周期边缘触发崩溃，改走 setCurrentTime 直达终值。

- **关窗释放 TOCTOU 写空窗口三重防护** (`e9b31ad8`, `0e562341`, `fd6d19f5`, `d777f1ad`): 关窗 async flush 期间 pending 会话被并发释放、归档导入 pending 缺口，均可能把会话写空。三道防线：flush 返回值判定跳过、closeEvent 接 extra_skip 双保护层、release_messages_except 支持额外跳过集。

- **强回收渲染进程链路修复** (`ce9bb11d`, `f5642719`, `0fff70de`): MessageCard._renderer_pid 登记断链致强回收拿不到 PID，恢复登记；_kill_renderer 平台感知，mac/Linux terminate→kill 真正生效；finish_streaming 清零 _stream_text_acc 消除流式残留。

- **进程级缓存无界驻留清理** (`0d59eff8`, `b3ad4987`, `8a785ad0`, `0afbb421`, `e0daccaa`, `71212288`, `152d6adf`): BackgroundTask 完成后回收条目；token 估算缓存键改 hash 不再持消息全文；_snap_cache LRU 有界化（上限 64）；释放非活跃会话同步清 _send_prep_cache；SubAgent queried_tasks 按 session 生命周期清理；归档元数据缓存随文件删除对账清理；hook 函数缓存键加 mtime，编辑后旧函数不驻留。

- **SQLite 与渲染进程内存水位下调** (`6e4650fc`, `47d8d7a5`, `5741fa1e`, `69c9f9d8`): SQLite 页缓存 64MB→15.6MB（大库省约 29MB 真驻留）、mmap 64MB→16MB（省约 45MB RSS）；temp_store 显式 FILE 防大结果集排序占内存；Chromium 进程上限 6→12 与卡片配额对齐，kill 粒度成立。

- **插件更新后 native 依赖二次初始化崩溃** (`b0d5b605`): marketplace purge 豁免 .pyd/.so 扩展模块，更新后插件不再因扩展被误删而崩。

- **插件依赖 wheel 平台串台致插件静默失效** (`plugins/plugin-marketplace/ui/deps_installer.py` · `tests/plugins/test_deps_installer_wheel_tags.py`): `_platform_wheel_tags()` 无条件把 `win_{arch}` 放进候选集且只声明 `macosx_11_0_{arch}`，两个缺陷叠加：①非 Windows 平台上 win tag 仍参与排序（Intel Mac 上 `win_amd64` 排第 2 位、压过 macosx/manylinux），会把 Windows 原生模块（`.pyd`）装进 `deps/<platform>/`，darwin 上 import 直接 `OSError: Cannot load native module`；②PyPI 上 macosx wheel 主流形态是 `macosx_10_9_universal2`（pycryptodome / charset-normalizer 均如此），前缀匹配永远不中 → 依赖装不上、`deps/darwin/` 始终为空。实测故障链：gateway-feishu 的 pycryptodome 装成 win_amd64 → `lark_oapi/core/utils/decryptor.py` 顶层 `from Crypto.Cipher import AES` 炸 → 整个 `gateways/feishu.py` 模块加载失败 → feishu 从未进 `GatewayPlatformRegistry`，表现为「配置 enabled=true 但日志只有『无启用平台』、设置卡开关无效」。修复：候选集按 `sys.platform` 严格分发（win32→`win_*`、darwin→`macosx_*`、其余→`manylinux*`/`linux_*`），通用层补 `cp{ver}-abi3` 与 `macosx_10_9_universal2`。新增回归测试 23 用例覆盖 win32/linux/darwin × x86_64/arm64 六组合（断言候选集不含他平台 OS tag、universal2/abi3 恒在、真实 PyPI wheel 文件名匹配结果）；已反向验证旧代码下 16 用例失败。`tools/generate_marketplace.py --check` 一致性通过

### ✨ 新功能 (New Features)

- **标准 logging 接管进 loguru** (`dcbbc4e4`): 此前用 logging.getLogger() 的第三方库与插件日志一条不落盘，现统一接管进 loguru，排障信息完整可见。

- **会话消息权威释放入口** (`440e3b45`, `88882e4c`, `e6612bb2`, `3cfdd57e`): HistoryManager.release_messages_except 成为消息释放唯一权威入口；SessionManager evict 回调接入权威释放；closeEvent/会话释放统一委托，语义收窄至非本窗口会话，杜绝多处各自释放的竞争。

- **FileTreeModel 异步图标加载** (`47d8962f`): 文件树图标异步加载 + 超时回落，大目录展开不再卡 UI。

### 📚 文档 (Documentation)

- 审查收口注释修正（`a961821e`, `8edec5c2`）: render/hooks/workers 与 store/render 的审查意见落注释——两个 32 混写、缓存键三元组、prune 挂载点、mmap 分工口径、多窗口取舍、TMPDIR 依赖。

### 🎨 样式改进 (Style)

- B4 测试文件 ruff format 空行规范（`989f10f1`）。

### 🔧 测试基建 (Testing Infrastructure)

- 消息所有权与释放回归族（`73f1e007`, `ad08c0e4`, `715d4267`, `e35e6386`, `c943c560`, `3bcea826`）: messages 所有权收敛端到端 4 用例、evict hook 4 用例（默认 None/回调传参/异常隔离/端到端）、release_messages_except 权威释放入口 9 用例、B4 批 I（PID 转发/kill 判定/流式残留/TOCTOU 跳过）、Chromium 进程上限断言同步、归档导入 pending 缺口双向回归 + reasoning_content 回填断言（#21）。

### ✨ 新功能 (New Features) · 重新发布 #2 追加

- **记忆蒸馏门禁与日志分页** (`523afba1`, plugins/assistant_hub/core/memory/store.py · tools/memory_tools.py · core/memory/prompts.py): 新的一天首次写日志前强制先蒸馏全部未蒸馏旧日志（`undistilled_before` 出清单 → `build_distill_gate` 生成分步指令 → 拒绝写入并返回指令）；蒸馏后给日志打标（`YYYY-MM-DD.md` → `YYYY-MM-DD.distilled.md`），已打标日志保留可查、蒸馏与门禁均忽略；`memory_read(scope=daily)` 单日全文按条目分页（每页 20 条，`page` 翻页），索引 `limit` 可调（默认 7，上限 90）；日志条目由程序自动加 loguru 风格前缀「时刻 | 等级 |」（等级 INFO/WARNING/ERROR，非法回落 INFO），content 不再自带时间戳

- **记忆字符上限可配与超限拦截** (`07fb8ea6`, plugins/assistant_hub/assistant_manager.py · ui/sections.py · ui/assistant_card.py · tools/memory_tools.py): 全局/项目记忆各设字符上限（默认 4000/3000，助手配置可改）；超限读取截断并附「合并去重、删过时条目、压缩表述」整理指令，超限写入直接拒绝并给整理步骤；记忆卡片新增「字符上限」行 + `MemoryLimitDialog` 弹窗编辑（100–1000000 范围校验，非法回落默认）

- **提示词 XML 标签包裹与记忆说明书极简化** (`523afba1` `07fb8ea6`, plugins/system-hooks/hooks/hooks.json · inject_skills_content.py · inject_subagent_info.py · plugins/assistant_hub/hooks/inject_assistant.py · project_notes.py · core/memory/prompts.py): 四个内置 hook 契约（`<coding_contract>` / `<primary_constraints>` / `<subagent_constraints>` / `<hook_message_rules>`）与技能列表（`<enabled_skills>`）、子智能体列表（`<available_subagents>`）、助手身份（`<assistant_identity>`）、项目笔记（`<project_notes>`）统一 XML 标签包裹；记忆系统说明书由长篇说明收缩为「指针 + 路径」，使用规则归入工具 schema description

- **日志条目 summary 字段** (`07fb8ea6`): daily 日志前缀扩展为「时刻 | 等级 | 摘要 | 细节」，`memory_write` 新增 `summary` 参数（一句话，便于浏览），缺省退化为原三段式

### 🔧 测试基建 (Testing Infrastructure) · 重新发布 #2 追加

- 蒸馏与分页回归（`523afba1` `07fb8ea6`, tests/plugins/assistant_hub/）: test_memory_store 补蒸馏打标与门禁清单用例、test_memory_tools 补分页读取/打标/门禁拦截/summary 前缀/超限拒绝对应用例、test_prompts 补说明书收缩与门禁指令断言、test_manager_ext 与 test_llm_client 同步适配

### ✨ 新功能 (New Features) · 重新发布 #3 追加

- **记忆快照/健康/迁移体系** (`f4c8ea42`, `5579de2c`, `d1953557`, `b15470da`, plugins/assistant_hub/): 记忆快照存储层（快照/轮换/预览/恢复）；工作目录漂移检测与记忆迁移；manager 门面统一入口，清除记忆前强制快照；memory_write 覆盖全局/项目记忆前自动快照。

- **助手中心记忆健康行与恢复弹窗** (`a5865676`, `b1488e07`, `4b82111d`, plugins/assistant_hub/): 记忆区健康状态行与漂移迁移提示；快照恢复弹窗（浏览/预览/恢复）接入助手中心。

- **记忆系统文档与日志查询** (`53df8e29`): 记忆系统使用文档；memory_read 日志查询支持按日期范围、等级与正则过滤。

- **侧边栏插件右键固定到常驻区** (`a1492e2b`, `f1e8ab70`, `8e752208`, `43f82a50`, app/widgets/tab_panel.py · tests/widgets/test_tab_panel.py): 插件行右键「固定到常驻区/取消固定」；固定态存 app_state `pinned_plugins`，固定项置常驻区顶部并以分隔线区隔未固定项；右键菜单图标随固定状态切换；归属优先序：用户固定 > 注册 `group` > 插件归属。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #3 追加

- **插件市场更新内置插件后侧边栏条目掉进自定义区** (`fd817d1b`, app/widgets/tab_panel.py · tests/widgets/test_tab_panel.py): 内置插件更新采用影子副本（新版装用户根 `~/.drifox/plugins/<name>` 覆盖内置版），覆盖后 `is_system=False` 使侧边栏归属翻转。归属判定补消费 `overridden_by == "system"`，更新后的内置插件条目保持常驻区显示。

- **快照恢复弹窗对齐 OverlayBase 视觉体系** (`6100ed99`, plugins/assistant_hub/): 遮罩卡片/主题控件/统一按钮。

### 📚 文档 (Documentation) · 重新发布 #3 追加

- 同步侧边栏插件固定功能与归属修复（`388925ef`）。

### 🔧 测试基建 (Testing Infrastructure) · 重新发布 #3 追加

- TabPanel UI 插件测试过期写法修复（菜单方法名/metadata/__init__ 签名）（`8a5df261`）。

### ✨ 新功能 (New Features) · 重新发布 #4 追加

- **titlebar tab 页级滑动动画与 SlideTabAnimator 抽取** (`e432bc67`, `71ca6330`, app/widgets/slide_tab_animator.py · app/widgets/workbench_panel.py · tests/widgets/test_slide_tab_animator.py): 新增 QStackedWidget + QLayout 通用两段式滑动（旧页画面滑出画外 → 画外换页+重活回调 → 新页滑入归位）；动画期间 stack 摘离布局手动摆位、收尾按原次序放回；打断安全（finish_now 仍完成换页，隐藏/关页/重建 tab 前收敛防几何残留）；titlebar tab 长条模型方向 + 卡间两段式滑出；右侧工作台页签套用同款方向滑动，点击按位置差算方向、程序化切换直落位，refresh_data 移到段间回调与新页首帧一起画外完成。回归 4 用例。

- **流式高度跟踪节流与自动渲染通道选择** (`e4985cf9`, app/widgets/card_render_core.py · app/widgets/message_card.py): 流式高度跟踪参数优化，节流条件下收敛时间保持一致；按内容类型自动选择渲染通道，优化内存占用的同时保持渲染质量。

- **布局高度收敛与回收行为测试族** (`2f22cf81`, tests/widgets/ · tests/debug/ · tests/perf/): MessageCard 布局高度渲染后收敛校验（修滚动/跳转高度偏差）；批回收前置「懒渲染完成 + 高度收敛」双条件；渲染通道自动选择；流式高度跟踪节流收敛；用户卡 pin 状态不锁高可自然调高；虚拟滚动回收重建高度守恒。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #4 追加

- **切页动画第一帧被杀** (`f5e311e2`, app/main_widget.py · tests/widgets/test_content_stack_slide.py): _ContentStack.resizeEvent 动画在途只同步两页几何到新 rect，不再快进收尾（根因：切页后 _sync_chat_wrapper_width 同一 tick 改 wrapper margins 触发本栈 resize，等于第一帧就把动画杀掉）；卡间切换点击瞬间同步 _replace_active 与胶囊高亮，内容仍在画外切换，胶囊不再等 300ms 滑出结束才跳位。回归 test_resize_during_slide_keeps_animating。

### ✨ 新功能 (New Features) · 重新发布 #5 追加

- **titlebar 页签胶囊滑动动画平滑与逻辑页签跟踪** (`a7e5e374`, app/widgets/slide_tab_animator.py · app/widgets/workbench_panel.py · tests/widgets/test_workbench_panel.py): SlideTabAnimator 两段式滑动过渡更平滑；WorkbenchPanel 改为跟踪逻辑页签索引，动画与页签增删交错时胶囊与内容对应关系不漂移。

### 🐛 问题修复 (Bug Fixes) · 重新发布 #5 追加

- **渲染进程崩溃自愈后 HTML 区白底固化** (`9b00afb5`, app/widgets/card_viewers.py · tests/widgets/test_render_crash_queue.py): 崩溃重置 Chromium 合成面透明后，透明属性重申落在 setHtml 之后要等下一次导航才生效，而自愈恢复全走 JS 注入无导航，白底盖住气泡米色持续到 viewer 重建；`_try_restore_context` 开头先重申透明再加载骨架，导航前属性就位。回归 test_try_restore_reasserts_transparency_before_skeleton_load。

### 🔧 测试基建 (Testing Infrastructure) · 重新发布 #5 追加

- 页签胶囊滑动回归用例显式落定布局（`58d2b2bc`, tests/widgets/): 确保用例能稳定捕获目标钉回 bug。

## [v0.6.8] - 2026-10-16

自 v0.6.7 以来的变更 | 提交数：3 · 文件变更：13 · +988/-45 | 贡献者：dingma

### 🐛 问题修复 (Bug Fixes)

- **简洁模式流式折叠栏抖动三层修复** (`73f23c3d`, app/main_widget.py · app/widgets/card_viewers.py · app/widgets/message_card.py · tests/widgets/test_main_widget_scroll_anchor.py · tests/debug/dock_jitter_probe.py): ①跟随态贴底由 heightChanged 回调内同步贴 `_landed_bottom_value()` 改为 `QMetaObject.invokeMethod(QueuedConnection)` 排队执行（posted event 与 LayoutRequest 同队列 FIFO：布局落地→贴底→paint，用户看不到中间帧），消除「上一拍底」滞后造成的视口内容突跳-弹回循环（卡片高度增长期抖动；探针 dev 0→261→0、16 次翻转）；②内容哨兵补渲强制走全量渲染（置 `_needs_full_render` + 复位差量基线 `_stable_md_len`/`_last_rendered_markdown`）——流式中补渲原本进差量快路径被「无新内容」拦截，真机实证 18 次补渲全部无效、DOM 卡死 ~100 字符达 3 分钟（渲染管线停摆→间歇恢复→积压涌入即折叠框大幅跳动主因）；③哨兵不可见短路：V1 门控下隐藏期间渲染本就挂起，补渲只会空转（旧日志 564 次空转），改置 deferred 由 showEvent 恢复时补渲。附带渲染管线分支计数打点（render-diag，5s 汇总 all.log）与 dock-blank 虚高诊断（带 2s 冷却）。测试：test_main_widget_scroll_anchor.py harness 补绑 `_schedule_bottom_snap`/`_snap_bottom_queued` + 断言前 processEvents；复现探针 tests/debug/dock_jitter_probe.py

- **HistoryManager 缓存键交错致陈旧列表返回** (`cfe63847`, app/utils/history_manager.py · app/main_widget.py · plugins/history-manager/ui/history_card.py · plugins/history-manager/ui/history_page.py · tests/utils/test_history_manager.py): `_cache_dirty` 是全局脏标志，但轻量列表缓存按 cache_key 分桶（`project` / `("merge_team", project)`）。原实现只置全局标志、由先被读到的桶在重建后复位，其余分桶长期停留在旧快照——历史页（merge_team=True）与欢迎卡片/工作区树（merge_team 缺省）交错读取时，「历史卡片看不到刚结束的会话」。改为置脏即整表作废（`_mark_cache_dirty` 清空 `_cached_lightweight`），单桶重建不复位全局标志，同时兼容外部直接置 `_cache_dirty = True` 的调用方。附带本进程写库后刷新 SQLite 变更签名：WAL 提交会推进 -wal mtime，不刷新会让下一次 `get_history_list` 的 `_reload_if_db_changed` 把自己的写入误判为「其他进程修改」，每轮对话结束后首次刷新都白跑一次全量重载（实测 1915 条约 19ms，且持 `_history_load_lock`）

### ✨ 新功能 (New Features)

- **子代理继承历史序列化与探针工具** (`382fa697`, app/core/workers/subagent_worker.py · tests/core/test_subagent_serialize_internal_format.py · tests/debug/dock_jitter_probe.py · tests/debug/_bisect_webengine_boot.py): ①SubAgentExecutor 发送前补 image_ref 读侧恢复（`revive_vision_image_refs`，persist 的逆操作；缺失文件降级 text 占位块不抛错，与 chat_worker 对称）——继承的主智能体历史含用户图片时，不恢复会以内部格式漏进 API content 数组（`type=image_ref` 非法，触发 400）；②chat/completions 分支同样强制过序列化单入口 `_serialize_for_api`——inherit_history 继承的历史是内部格式（assistant.content 可含 tool_result block、image_ref），裸发会被严格校验的 provider 拒绝（实测 GLM 400 code=1214 "messages[N].content[M].type类型错误"）；新增 `tests/debug/dock_jitter_probe.py`（折叠栏抖动复现探针）与 `tests/debug/_bisect_webengine_boot.py`（WebEngine 崩溃点二分定位），测试 `tests/core/test_subagent_serialize_internal_format.py`

## [v0.6.7] - 2026-10-14 (重新发布 #4)

自上一版本以来的变更（累计） | 提交数：65 · 文件变更：330 · +18646/-10331 | 贡献者：dingma, drifox-bot, mading

### ✨ 新功能 (New Features)

- **工作台挤压折叠（squeeze）与宽度记忆** (`app/widgets/tab_manager_window.py` 等): 拖拽落定触发双向 squeeze 判定；工作台压穿硬 min 自动折叠（与左栏双向对称）；挤压折叠的工作台按折叠前宽度恢复；切页 restore 兼容 saved 宽度从无到有；TabManagerWindow 增加 per-tab 卡片宽度记忆与快照处理；新增 baseline 宽度恢复（切页）与拖拽落定/压穿自动折叠回归测试 (`8c43ee51` `21550657` `3b66dfc0` `c48c70aa` `b9e6b398` `d716bf4d` `1b0d2438` `b7181cc4` `a5e1594a` `336cd2f4`)
- **后台任务共享线程池** (`85951e77`): 实现共享 QThreadPool 处理后台任务，改善关窗性能（关页不再 waitForDone 阻塞）
- **assistant hub 内存管理与 UI 重构** (`9aa38fe6` `fbabf382`): 重构 memory 管理与 UI 组件；新增工具计数标签刷新与卡片槽宽补偿逻辑
- **沙箱命令显式 workdir 支持** (`32672da8`): 增强 sandbox 命令处理，安全校验支持显式工作目录
- **模型能力按 provider 拉取与 per-model 能力** (`4962395c` `268083f0` `5c4befe0`): 集成 provider 支持增强模型能力检索；编辑器接入 provider；实现 per-model 能力并隐藏声明键
- **history 输入处理与格式污染回归测试** (`91d35c29`)
- **展开队列超时跳过卡死目录** (`057f7eb4`)
- **BalanceDisplay 用主题 SVG 图标替换 emoji** (`2bd33ddc`)

### 🐛 问题修复 (Bug Fixes)

- **card_viewers 滚轮事件处理优化** (`6aa9b52b`)
- **render 提升 changelog 段落 max-height 可见性** (`0c6deb02`)
- **assistant_hub 经验压缩分批+失败冷却** (`70e5a1f9`): 修 113 条单批超 240s 恶性超时
- **assistant_hub 记忆分层铁律 + 压缩水位 120+增量判据** (`0506c834`): 防抄 AGENTS.md；分类名限 12 字
- **assistant_hub memory 日志 date 参数防路径穿越** + 日志索引过滤杂项文件 (`e0d1fece`)
- **assistant_hub 项目记忆跟随当前激活标签页窗口取 workdir** (`e95a89df`): 修多窗口串味
- **assistant_hub daily 日志去日期标题改纯条目流** (`e5b27a9b`)
- **models.dev 空解析结果覆盖缓存致模型费用信息消失** (`a4ed6ce7`)
- **plugin loaders module_prefixes 统一透传** (`b93fb750`)
- **file-tree 打开文件树整窗卡死，QThread 用法全面纠正 (v0.2.1)** (`1314de72`)

### ♻️ 代码重构 (Refactoring)

- **移除 OpenCode Zen 免费模型集成及关联逻辑** (`dee505ec`)
- **render MAX_HEIGHT 调整改善渲染性能与滚动** (`f112416a`)
- **测试重构 + 新增用例** (`8ea1fe2d` `2c465cc3`)

### 🔧 其他 (Chores & Build)

- marketplace 由 plugin.json 自动重新生成（[skip ci]，`1d8b49b2` `6c35fc75` `e03a892a`）
- diagnostic-report agent 创建前基线 (`43e0a33a`)

### ✨ 新功能 (New Features) · 重新发布 #2 追加

- **MCP OAuth 授权体系与 token 存储** (`1344166d` `2d6cddf9` `7167deca` `d778e66f` `e6dbeb47`): 新增 `app/core/mcp_oauth/` 包（token_store / callback_server / provider / manager），实现 OAuth 2.1 授权码流程：Protected Resource Metadata 发现（RFC 9728）、Authorization Server Metadata 发现（RFC 8414）、PKCE(S256)、动态客户端注册（RFC 7591）、本地 HTTP 回调（127.0.0.1 随机端口 /callback）与 token 自动刷新。`.mcp.json` 通过 `auth: {type: "oauth", client_name, scope}` 声明，`auth` 加入 `_MCP_PERSIST_FIELDS` 保证 UI 编辑不丢；token 复用 PluginConfigStore 落 `plugin_data/<plugin>/config.json`（键名 `_mcp_oauth_<server>`）。MCPServerRow 增加「授权/解绑」双态按钮，解绑前弹确认。附带 SDK 兼容性补丁：basic 认证模式下从 body 移除 client_id（RFC 6749 §2.3.1，否则 Notion 返回 400）。文档 `docs/plugins/mcp-oauth.md`；测试 `tests/core/test_mcp_oauth.py`（36 例）+ `tests/widgets/test_mcp_row_oauth.py`
- **MCP 调用队列与 lifespan 任务执行** (`dd5840f3`): MCPClientManager 改为按 server 分组工具 schema 供 token 估算；会话操作经调用队列串行执行，lifespan 任务独立运行，避免并发握手竞态。测试 `tests/core/test_mcp_call_task_affinity.py`
- **MCP 插件 credential 字段** (`e6dbeb47`): 插件配置新增 `credential` 字段，用户在设置界面直接填 API key；经 PluginConfigStore 存取并在建连前注入 MCPClientManager；MCPServerRow 提供从指定 URL 取 key 的按钮
- **StatusDot 组件** (`05ec681a`): 新增 `app/widgets/status_dot.py`，替换 MCP/LSP/question 卡片里的字符状态点
- **diff stats 批量处理** (`22141d20`): 历史加载时批量处理差异统计，减少渲染往返；测试 `tests/widgets/test_history_load_speedup.py`
- **聊天宽度配置项** (`879dd1ff`): LLM 设置卡新增 chat width 配置，TabManagerWindow 按配置调整布局

### 🐛 问题修复 (Bug Fixes) · 重新发布 #2 追加

- **隐藏控件前解除焦点，修多余滚动** (`8f81f804` `0a98d67d`): 控件隐藏前先清除焦点，避免焦点控件被移除时 Qt 触发意外 scroll 行为；新增回归测试 `tests/widgets/test_delete_focus_scroll_guard.py`
- **高度载荷解析补第六字段，修几何信号断链** (`f6fe3726`): card_viewers 高度 payload 增加第六字段（内层可滚标志），并修正 `bodyGeometryReported` 必须无条件 emit——此前新增字段时误把它替换成 `bodyInnerScrollableChanged.emit`，只发后者导致 `_body_geom_valid` 恒 False、武装态卡片内滚到边界后内外双死锁；同步扩充 ui-plugin-creator references/pitfalls.md 自检清单（窄窗口 / 明暗双态 / 悬停 tooltip / 数据加载判 key）
- **card_viewers 滚轮事件在可内滚容器中的委派** (`7167deca` `2d6cddf9`): 内层可滚容器按 armed 状态与 overflow 条件决定是否吞掉滚轮事件

### ⚡ 性能优化 (Performance) · 重新发布 #2 追加

- **移除简洁模式工具/思考折叠内的预览文字打字机** (`a04d0b4c`): 删除 `_PREVIEW_TYPEWRITER_JS`（`window._pt/_ptType/_ptPlay`）、全部 `[data-dfx-preview]` 标记与 6 处渲染路径调用，工具块预览行与思考块预览文字改为渲染落地即全显。消除渲染落地后 240ms 内逐帧 rAF 文本写入与每轮全量渲染的 `querySelectorAll('[data-dfx-preview]')` 遍历；`_SKELETON_CACHE_VERSION` 46 → 47；删除对应测试 `tests/widgets/test_preview_typewriter.py` 与复现脚本 `tests/debug/preview_typewriter_repro.py`

### ♻️ 代码重构 (Refactoring) · 重新发布 #2 追加

- **移除 PixelPet（像素宠物）全链路** (`f50bf42e` `9ac3b28e` `f87e0d0c` `a18da0cc` `e6dbeb47`): 删除 `app/widgets/pixel_pet.py`、MainWidget 与 TabManagerWindow 的全部调用点、worktree-manager UI 集成、主题管理器与图标映射相关逻辑、`icons/pet.png` 与雪碧图生成脚本，并清理剩余测试引用

### 🔧 其他 (Chores & Build) · 重新发布 #2 追加

- marketplace 由 plugin.json 自动重新生成（[skip ci]，`3a9262f6` `c7f246f8`）

### 🐛 问题修复 (Bug Fixes) · 重新发布 #3 追加

- **滚轮事件链路线程安全与几何校准** (`14201f4b` `a6b6ece1` `6f69b039` `3eef164f`): UIEventBus 及关联组件加线程安全检查，阻止访问违例；UIPluginRegistry 在主线程初始化 UIEventBus 中继；CodeWebViewer 改为事件驱动的几何校准，修正 armed 态卡片内滚边界判定；新增 `tests/debug/probe_wheel_*.py` 系列真实宿主/合成事件探针与 `tests/widgets/test_welcome_card_pending_delete.py`（防待删除控件在 UI 更新中崩溃）

### ✨ 新功能 (New Features) · 重新发布 #4 追加

- **TLS 信任系统证书链** (`8a07b24a`): 修复企业网络/代理对 HTTPS 做 TLS 拦截（插入自签 CA）时 CodeBuddy 登录、模型列表拉取、用量查询、更新检查全链路报 `CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain`。新增 `app/utils/tls_trust.py` 用 truststore（pip 官方同款）把验证委托给系统信任库（macOS 钥匙串 / Windows 证书存储 / Linux 系统 CA），进程级缓存；`http_client` / `update_proxy` 接入；system-providers 插件 8 个 provider（buddy_auth / copilot_auth / codebuddy / dashscope / github_copilot / minimax / opencode / volcengine / zhipu）内联 helper 保持零主程序依赖；buddy_auth / copilot_auth 把 SSL 类报错翻译成带指引的中文。依赖新增 `truststore>=0.9.0`；测试 `tests/utils/test_tls_trust.py`（6 例）+ `tests/utils/test_update_proxy.py`

## [v0.6.6] - 2026-10-13 (重新发布 #4)

自上一版本以来的变更（累计） | 提交数：44 · 文件变更：109 · +10440/-1447 | 贡献者：dingma, martin98-afk, mading

### 🐛 问题修复 (Bug Fixes)

- **file-tree 树状态稳定性 + 展开目录多了卡死** (`plugins/file-tree/ui/tree_widget.py`, `plugins/file-tree/ui/cards.py`, `plugins/file-tree/.drifox-plugin/plugin.json`, `marketplace.json`, `tests/widgets/test_file_tree_state_stability.py` 新增): 两类用户痛点。**① 树状态被刷没**：同根重扫改走 `refresh_root` 增量（原无条件 `set_project` → `beginResetModel` 丢弃全部展开/选中/滚动态）；路径比较归一（`normcase`+`normpath`），修 `scan_dir == project_root` 裸字符串比较导致带尾斜杠/大小写差异时根扫描被误判为子目录扫描而静默不刷新；换项目整树 reset 时按项目根缓存视图状态，A→B→A 来回切还原展开与选中；展开恢复串行推进，不依赖 `expand()` 内部触发 `fetchMore`（视图不可见/首帧布局时 Qt 会推迟该调用）。**② 展开目录多了卡死，真凶是扫描互杀**：旧实现每来扫描请求即 `_cleanup_worker()` 杀掉在跑的扫描，`QThread.quit()` 打断不了工作线程中的 `os.scandir`，`wait(3000)` 真阻塞主线程；被杀目录的 loading 标记被清后回到「已展开且 canFetchMore」状态，Qt 下一轮布局再次请求它，与扫描请求互相踩踏成自激循环（实测 6 目录触发 223 次扫描、主线程累计阻塞 25s）。改为串行队列（至多一个扫描在跑，入队即占位 loading 覆盖「排队→扫描→落地」全程）+ 请求幂等去重 + 根扫描 urgent 插队与世代作废（在途结果作废）+ 扫描失败目录熔断（`canFetchMore` 返 False，点刷新解除）。实测对照：修复前 223 次扫描 / 主线程阻塞 25162ms / 加载 0-6，修复后 7 次扫描 / 阻塞 0ms / 加载 6-6；30 目录 × 50ms 场景扫描 31 次（理想值）、零阻塞、30/30 全加载。新增 16 条回归测试（路径归一 / 同根保展开与 loaded 孙级 / 换项目切回还原 / 队列不互杀 / 幂等去重 / loading 覆盖排队窗口 / 根插队 / 世代作废 / 失败熔断），与既有 `test_file_tree_root_watch.py` 合计 28 条全通过。插件版本 file-tree 0.1.0 → 0.2.0。`d4ddba3c`

- **瞬切打开面板背景丢失** (`app/widgets/tab_manager_window.py`): 瞬切打开（`animate=False`）时立即补刷主题置脏 frame，避免空 styleSheet 显示；`_refresh_theme_dirty_frames` 移除 `_theme_needs_refresh` 门控，改为可见者串不一致即刷、不可见者置脏；预览态下 workbench frame 跳过补刷（由专用内联 QSS 管理）。`65ceecd3`

- **file-tree 展开状态持久化，插件热重载不再丢层级** (`plugins/file-tree/ui/cards.py`): 上一条只覆盖「实例存活期间的刷新」。插件热重载（watchfiles 监控仓库 `plugins/` 目录，任一文件变更——agent 改代码 / git 操作 / 版本号提交触碰 plugin.json——都会触发「manifest changed, reloaded all components」→ 工作台页销毁重建）仍会把展开态归零，因为展开态与 `_view_state_cache` 都是卡片实例属性，重建即归零。改为视图状态落盘 `<仓库根>/.drifox/plugins/file-tree/view_state.json`（安装态回退 `~/.drifox`，均在 gitignore 内）：`_live_expanded` 由 expand/collapse 即时增删 + 防抖 2s 落盘，销毁前（`destroyed`）同步 flush（热重载先杀旧实例，防抖 timer 等不到）；写前读盘合并，防该文件被多窗口 file-tree 卡片共享时整文件覆盖冲掉其他窗口刚写入的其他项目条目；换根时清空实时展开集；读盘失败静默（缓存无关紧要）；上限与内存缓存一致（32 项）。端到端验证：实例1 展开 6 目录（含三层深路径）→ 落盘 → 销毁 → 实例2 读盘重建，6/6 展开态完整还原；窗口 A(项目X) 与窗口 B(项目Y) 先后落盘条目并存，新实例读盘双双还原。`a6993144`

### 🔧 其他 (Chores & Build)

- 版本号升级至 v0.6.6（pyproject.toml / config.py / installer.iss / README）(`2de628e7`)

### 🐛 问题修复 (Bug Fixes) (重新发布 #2 追加)

- **排队消息卡片多条时高度坍缩裁切** (`ed9f6c77`): `QueueMessageCard` 增加 `hasHeightForWidth`/`heightForWidth`，按行数直算高度绕开 Qt 布局缓存残值；新增 `heightChanged` 信号在 `set_entries` 末尾 emit，容器重算不再依赖易被动画守卫丢弃的 Resize 事件；补高度跟随回归测试（稳态追加 / Resize 链路中断 / 展开动画窗口内追加三种坍缩场景）。

- **macOS 打包缺麦克风权限声明致录音全程静音** (`9eb96ac8`): `build.py` 新增 `_MAC_INFO_PLIST` 与 `inject_macos_info_plist`，后置写入 `NSMicrophoneUsageDescription` 并 adhoc 重签 .app，修复缺少 TCC 声明导致录音全程静音、无授权弹窗的问题；调整后置处理顺序（先精简体积再注入 plist，避免签名失效）。

- **会话上下文用量估算精度** (`4d8ed7b2`): `from_api` 改三态并新增自适应校准因子；`last_api_prompt_from_usage` 改为 `Optional[bool]` 三态语义（True/False/None=未知按可用），避免老记录被误判为本地估算而丢弃权威 API `prompt_tokens`；`ChatSession` 新增 `token_calibration` / `token_calibration_model` 字段并持久化，`api_usage_dict()` 统一导出保证所有保存链透传权威用量字段不被清零；引入 `resolve_calibration` / `blend_calibration`：本地 token 估算按 API usage 反推的校准因子修正，按模型隔离，换模型即失效；用量快照 breakdown 分量与增量 delta 同步缩放，保证与总量口径一致。

- **压缩清空失效与占位重建滚动抖动** (`6bdd7127`): 压缩清空守卫改用 wall-clock 时间切断点（`_post_compact_cutoff_ms`），修复 epoch 被 `_do_trigger_callback` +1 后旧 worker 延迟快照被误放行、清空被复活的问题；释放态会话不再被误判为空而跳过清空，清空结果通过 `save_cleared_session` 立即落库，避免重载后旧消息"复活"；内存治理释放消息时标记 `_messages_released`，与保存链空消息守卫同口径；批次占位记录卡片固定开销 `content_overhead`，重建时还原增量口径，修复锚定补偿导致视口跳动；`get_project_color` 改从 `app.utils.project_meta` 导入。

### 🐛 问题修复 (Bug Fixes) (重新发布 #3 追加)

- **history-manager 内容被浮层滚动条遮挡** (`a73d0156`): `history_page` 与 `project_selector_card` 内容布局右边距调整为 14px，防止内容被 qfluentwidgets ScrollArea 的浮层滚动条（占右缘 13px）遮挡。

### 🆕 重新发布 #4 增量（自 v0.6.6 重新发布 #3 起 · 35 commits · 58 files · +6253/-901）

#### ✨ 新功能 (New Features)

- **左侧卡片嵌入侧边栏，与对话区解耦** (`app/widgets/tab_manager_window.py`, `app/widgets/tab_panel.py`, `docs/plugins/ui-slots.md`, `tests/widgets/test_left_card_sidebar_embed.py` 新增): `container="left"` 的全局浮动卡（历史会话 / 快捷指令等）宿主从对话区 `dockSplitter` 左停靠区迁到 `#tabFrame` 内部新建 `sidebarSplitter`，嵌在侧边栏圆角框内、TabPanel 右侧，视觉上从侧边栏长出。交互语义：卡片打开时 TabPanel 收起让位（46px 图标条）、卡片区展开（默认 300px，按插件 per-card 记忆）、`#tabFrame` 整体加宽、对话区让位；关闭反向恢复。拖主 splitter 增量只加卡片宽度、TabPanel 保持不动；拖内部分隔条两者互借宽度、frame 总宽不变。实现：`_DockSideWrapper` 新增 `expandedChanged` 信号与伙伴窗格联动（`set_partner_pane`），`_sync` 重入改置脏补跑；宿主编排显式锁死内部分配 `[tab宽, 卡片宽]`，避免 QSplitter 按比例重排把 TabPanel 摊窄（实测 46→19）。修三处：① 卡片期拖内部分隔条致侧边栏坍缩（实测 frame 被压到 60px）——根因 TabPanel 宽度自治在共享 splitter 下仍 emit `sidebarToggled`，新增 `_left_card_present` 占位期抑制开关；② 分隔条未贯穿样式（`margin: 10px 2px` → `margin: 0`）；③ 主把手拖拽门控失效——`splitterMoved` 上报的是右邻窗格索引（左把手 = 1），硬编码 `index != 0` 使拖拽会话从未开启。新增 15 条回归测试。`9c1bb1e1`

- **工作区树 v2：扁平化 + 两行式会话行 + 会话置顶** (`app/widgets/tab_panel.py`, `app/widgets/workspace_tree.py`, `app/widgets/tab_manager_window.py`, `tests/widgets/test_tab_panel_tree_v2.py`, `tests/debug/probe_tree_header_geometry.py` 新增, `tests/debug/probe_tree_render.py` 新增): 去掉工作树中间层，项目直挂会话，工作树名降级为会话行副行信息位；会话行改两行式（44px：标题 / 预览·工作树名·相对时间），已打开行与历史行同构；置顶跨分组（已打开+历史排项目下最前，按 `last_time` 降序），图钉 hover 才显、置顶后常显金色；「工作区」标题行右侧 + 新建项目（复用选文件夹流程）；项目行撤掉「分支」快捷入口（管理工作树入口随工作树层一起退役）。数据链复用 `history_manager.set_session_pinned`（内存+pinned 列）。新增 v2 结构回归 6 条（扁平/副行/置顶排序/标题行/图钉写链）。`e3892681` `5cebf686`

- **已打开对话页行树行化，与树内其它行同一视觉体系** (`app/widgets/tab_panel.py`, `app/widgets/workspace_tree.py`, `tests/widgets/test_tab_panel_tree_row.py`): `TabItem` 新增 `set_tree_row` 单入口（28px 行高 / 无项目图标 / 标题 12px / 内容起点 48px 与历史会话行对齐 / 关闭钮 hover 才显）；树行选中改淡靛蓝（深 22% / 浅 17%，无左指示条），hover 纯色复用 `workspace_tree` 的 HOVER_DARK/LIGHT 单一数据源；删除树行化后失去调用点的 `set_open_marker` / `set_close_persistent` / `set_indent` 与蓝点控件；流式/报错/提问的 shimmer 与状态左指示条原样保留，列表模式与紧凑态零变化。5 条回归测试。`57fefeb4`

- **项目色主题感知对比度** (`app/utils/project_meta.py`, `app/widgets/square_avatar.py`, `plugins/history-manager/ui/history_page.py`, `plugins/history-manager/ui/project_selector_card.py`, `plugins/plugin-marketplace/ui/_squircle_avatar.py`, `app/main_widget.py`, `app/widgets/tab_panel.py`, `app/widgets/workspace_tree.py`, `tests/utils/test_project_meta_contrast.py` 新增): `get_project_color` 按当前主题动态调整亮度，使项目色在明暗两套主题下均满足 WCAG 对比度；引入颜色缓存避免重复计算；新增 `contrast_text_color` 依背景亮度定字色；`_SquareAvatar` / `_TabProjectIcon` / `_ProjectBadge` 等统一接入。`8ddbbdee`

- **未闭合渲染围栏占位提示** (`app/widgets/card_viewers.py`, `app/widgets/message_card.py`): WebEngine 骨架 JS 新增 `window._dfxStreamNote{show,hide}`（`typeof` 只注册一次），`#content-placeholder` 末尾挂 `dfx-stream-note` 占位行；`_dfxAppendStreamText` 首行与 `updateContent` / `updateContentAppend` / `updateTailHtml` 三入口首行 hide（正文一有真实内容即撤，任何差量/全量兜底清除）；骨架 CSS 加斜体弱化 + 纯 CSS 呼吸动画（禁 JS 定时器），reduced-motion 列表同步停用；`message_card.append_text` 在 tag 翻转块后加 fence 翻转块：首现 show「正在生成图表/代码块…」、闭合 hide，占位只进 DOM 不进 `_content_data`。`7376e065`

- **Qt 渲染器调度对齐 WebEngine 四级策略** (`app/widgets/card_render_core.py`, `app/widgets/markdown_block_viewer.py`): `append_chunk` 不再每 chunk 同步全量 reconcile，改按 chunk 间隔自适应档位（<200ms→150 / >500ms→500 / 其余 300）合并派发；`_schedule_render` 四级（立即 / 流式硬边界同步 / 流式软边界 100ms 合并窗 / 无边界自适应；非流式 40ms）；`_perform_update` 统一消费 lazy cb 并刷新 `_last_render_ts`；`_do_incremental_render` 与 `_perform_update` 双向 stop 防一次 chunk 双全量；`finish_streaming` 收尾停派发拍；四级间隔常量模块级导出于 `card_render_core`（与 `CodeWebViewer` 类常量同值互指）。`0319b49f`

- **共享界面滚动内容层加不透明底色，走 Qt blit 快路径** (`app/utils/design_tokens.py`, `app/widgets/cards/settings/model_selector_card.py`, `app/widgets/cards/settings/system_card_frame.py`, `app/widgets/cards/settings/llm_settings_card.py`, `app/widgets/cards/floating/command_card.py`, `app/widgets/tab_panel.py`, plugins 侧 `history-manager` / `plugin-marketplace` / `share-history` / `shortcut-manager` / `system-cleaner` / `artifacts-manager` 六处卡片页, `tests/perf/test_marketplace_scroll_blit.py` 新增): 新增 `_apply_content_surface` / `_apply_content_surface_color`，滚动区内容层设实色背景（此前半透明合成使 Qt 无法走 blit 优化，滚动逐帧重绘），在 `setWidget` 后统一调用保证视觉一致。`f848de70`

- **用户气泡目标宽全链统一口径** (`app/widgets/message_card.py`, `app/main_widget.py`, `tests/widgets/test_user_bubble_width_consistency.py` 新增, `tests/debug/diag_hover_jitter.py` 新增, `tests/debug/probe_hover_geometry.py` 新增): 抽出 `user_bubble_target_width()` 唯一口径。此前拖拽路径用 0.25、而滚动同步 / 批量同步 / 新增卡片三处残留 0.06（94%），两者分裂 → 松手落定瞬间气泡跳宽 → `PlainTextViewer` 重折行 → 高度变 → 二次收敛（用户报告的「松手后收敛慢 / 跳变」）。口径统一后落定与拖拽同宽，无二次重排。`ba8ad6e4`

- **单行省略控件控制字符归一化** (`app/widgets/elided_label.py`, `plugins/shortcut-manager/ui/__init__.py`, `tests/widgets/test_elided_label.py`): `_ElidedLabel` 按单行渲染（行高由外部列表行钉死），而原文（会话预览、命令描述）常带 `\n` / `\t`；直接交给 QLabel 会真换行渲染，但 `QFontMetrics.elidedText` 把控制字符当**零宽**处理（实测 `"a\nb"` 比 `"a b"` 窄 7px），测量与渲染不一致 → 省略结果仍含控制字符 → 被行高截断。新增 `_to_single_line()` 渲染/测量统一走归一化（长度不变保证高亮下标对齐原文），`_full_text` 保留原文（tooltip 与 setText 回读语义不变）。`531209fd`

- **share-history 卡片图标换 FluentIcons** (`plugins/share-history/ui/cards.py`, `tests/plugins/test_share_history_cards_smoke.py` 新增): emoji 图标换 FluentIcons 并更新按钮类型，补 216 行冒烟测试。`bcfddb32`

#### 🐛 问题修复 (Bug Fixes)

- **消息卡片悬浮滚动失效（滚轮事件黑洞）** (`app/widgets/card_viewers.py`, `tests/widgets/test_wheel_delegate_intercept.py` 新增, `tests/debug/probe_webview_wheel_sendinput.py` / `tests/debug/verify_wheel_fix_real.py` 新增): 滚轮事件的真实第一接收者是 WebEngine 内部 delegate（`RenderWidgetHostViewQtDelegateWidget`，即 focusProxy），body 有滚动空间（面积上限截断的长回复、高度收敛窗口期的瞬时溢出）时 Chromium 直接消费 wheel，`CodeWebViewer.wheelEvent()` override 永远收不到，「外层优先」两级转发规则失效（实测超限卡 8/8 全吞）；卡内滚到边界后 Blink 不向 Qt 宿主 scroll-chaining → 事件黑洞，悬浮卡片滚轮彻底无效（「经常失效」= 仅 body 无溢出、事件上抛的卡片能滚）。修法：focusProxy 就绪后幂等挂 self 为其 eventFilter（init 尾部 / `heightReported` / `showEvent` 三补装点，renderer 崩溃重建后由回报自然重装；delegate 构造期挂 parent 不发 ChildAdded，不能用 ChildAdded 安装），抢在 Chromium 之前按同一两级规则裁决：外层有余量 → 转发外层并吃掉；外层到边界 → 放行给卡内滚安全网。判定逻辑抽 `_route_wheel_to_chat_area` 唯一实现（与 `wheelEvent` 上抛路径共用，两路语义一致不双重滚动）。SendInput 实测：修复前超限卡 0/8 滚动，修复后 5/5；普通卡回归 5/5；新增 5 条回归测试（幂等挂装 / 拦截转发 / 边界放行 / 非目标放行 / 静态接线守卫）。

- **消息卡内容被截断丢失（未闭合协议块里的孤围栏）** (`app/widgets/card_render_core.py`): `_extract_fenced_code` 开栏时若处于未闭合协议块（`<think>` / `<tool>` / 注册 tag）内部，那是协议块内容里的字面 fence（典型：模型思考里贴代码忘写闭合）；提取出的哨兵落在协议块内部，被后续 `_inject_think_cards` / `_inject_tool_blocks` 的协议块替换一并吞掉，`_restore_fenced_code` 找不回哨兵 → **从 fence 到文末的全部内容永久丢失**（历史会话重开同样丢失，即用户报告的「偶尔内容显示不全」根因）。修法：开栏时按前缀 `_has_unclosed_think_or_tool()` 判定，命中则放行不提取，fence 原文留在协议块内由 think/tool 卡自身处理。`de762aaf`

- **真机弹窗路径 P0：`rangeChanged` 接线早于对话区创建** (`app/main_widget.py`, `app/widgets/modules/chat_area_module.py`): `__init__` 早期装配区的 `rangeChanged.connect` 早于 `_setup_ui` 对话区创建（兜底装配 / `chat_area_module.build` 两分支），真机弹窗路径必 AttributeError。抽 `_wire_scroll_range_changed()`，两分支收尾各自接线（互斥不重入）；`__init__` 仅保留 `_ensure_ab_active` / `_ensure_ab_active_until` 纯状态字段。`57ea992a`

- **流式结束期盲滚底改事件驱动** (`app/main_widget.py`): `_ensure_at_bottom` 链活跃期 `rangeChanged` 即时贴底（`_ensure_ab_active` 窗口 + 2.4s 保险丝），盲重试 8 改 2；删 `_on_stream_finished` 500/1000ms 两处盲滚底（`_scroll_to_bottom_if_following`），由 `rangeChanged` 事件接管；sticky 1500ms 与 100ms 锚定保留；rangeChanged 在程序预抬 `setMaximum` 时也触发，靠 follow 守卫 + landed `setValue` 幂等兜底；回滚开关 `DRIFOX_EVENT_SCROLL=0`（默认开，关闭时重试链保持原 8 次）。`767bdb19`
  - 后续修复：`_ensure_at_bottom` 默认参数改 None 后函数体缺 None 分派，无参重入（anchor 过期接力 `singleShot`）流入 `retries > 0` 抛 TypeError 致重试链静默中断；改为按开关分派（事件驱动 2 拍 / 回退 8 次）。`8aca88cd`

- **贴底判定锚到已落地底值，消除预抬窗口误判** (`app/main_widget.py`, `tests/widgets/test_main_widget_scroll_anchor.py`): `_is_view_at_bottom` 改锚 `_landed_bottom_value`（已落地底），并从 `_sync_scroll_maximum` 调用中移出（`sizeHint` 退出每帧判定路径）。行为变化：away 判定从预抬「未来底」变「视觉底」，预抬窗口内不再误停 `_scroll_bottom_timer` / 清 `_pending_scroll_to_bottom`；析构窗口 RuntimeError 保守判贴底。同步测试基建：`_make_window` 补 landed 语义 mock。`a88072ea`

- **底部锚定消除滚动白边** (`app/main_widget.py`, `app/widgets/card_viewers.py`): 引入 `_landed_bottom_value()` 精确判定布局更新后内容底部位置（替代预抬的 maximum），滚动位置与实际内容高对齐，防滚动期间视觉白边；移除 `contrast_text_color`，头像字色统一恒白保证两套主题可读；补探针用例确认无白边。`cab2c300`

- **流式高度 tick 16ms→33ms，防抖指回 16ms** (`app/widgets/card_render_core.py`, `app/widgets/message_card.py`, `tests/widgets/test_streaming_smoothness_wiring.py`): `STREAM_HEIGHT_TICK_MS` 16→33（对齐 30fps 预算），新增 `STREAM_HEIGHT_DEBOUNCE_MS=16`（防抖 `setInterval` 改用 DEBOUNCE 常量保持 16ms 单帧）；`TRACK_FACTOR` 0.45→0.70、提速 cap 0.7→0.85（收敛时间不变）；同步测试守卫 `test_tick_matches_frame_budget` 至新节拍口径。`4ddcaf4d`

- **typewriter 揭示链积压绝对上限** (`app/widgets/card_render_core.py`): `_twPush` 尾部加 `buf > 2000` 绝对上限，触发即 `_twFlush()` 瞬时全显并 return（flush 已 cancel rAF 清 buf，不得再走 rAF 分支重启动画链）。正常流永不命中（buf 稳态 <600），纯异常态保险（揭示链被闸门 / rAF 饥饿卡死）。`70f0e1de`

- **空白流式的二级哨兵（DOM 停滞触发）** (`app/widgets/card_viewers.py`): 一级哨兵盲区（md<800、dom 200~800 缓慢增长、开头即白屏）新增二级触发：dom 停滞 ≥2s 且期间 md 增长 ≥300 且无未闭合 think/tag/fence → 清基准 + 强制补渲；排除集用 `_has_unclosed_think_or_tool`（含注册 tag）+ `_has_unclosed_chart_fence` 双判；触发即清 `_sentinel_stall_ts` 防补渲无效时每拍重入，与一级共用 3s 冷却。`cf0d1533`

- **Qt 自适应渲染定时器饿死守卫** (`app/widgets/markdown_block_viewer.py`, `tests/widgets/test_markdown_block_viewer_adaptive.py`): 无边界分支无条件 `_render_timer.start()` 对激活中单发定时器重置倒计时，快速流式（chunk 间隔 < 档位）下每 chunk 重启 → 无边界内容（纯代码流 / 无句号英文段）格式化饿死至完成。对齐 WebEngine 版 `isActive()` 守卫（`card_viewers.py:5893-5895` 同构）。行为级用例：8ms 无边界流喂入中途断言 `_perform_update` 已触发（饿死版 FAILED、修复版 PASSED）。`3126f3a1`

- **无窗口时历史 / 记忆管理器单例回落** (`app/widgets/tab_panel.py`, `app/widgets/card_viewers.py`, `tests/widgets/test_tab_panel_tree_v2.py`): HistoryManager / MemoryManagerCore 均为全局单例（跨窗口共享），所有窗口关完后 `_windows` 为空，若仍从窗口链取用，树会退化成「默认项目 / 0 个会话」空壳（实测复现）。读路径回落 `HistoryManager.get_instance()` / `MemoryManagerCore.get_instance()`，置顶写路径同款回落（无窗口时仍要能切置顶）。`c3f4c071`

- **折叠态 TabItem 图标水平居中** (`app/widgets/tab_panel.py`, `tests/widgets/test_tab_panel_compact.py`): `_body` 以 `stretch=1` 占位，只藏子控件会把 icon 推到最左（46px 窄条下 icon 中心 18 vs 面板中线 23，与顶栏图标列错位 5px）；连 `_body` 一起藏。`36211e96`

- **树形面板右边距与滚动条避让、引导线绘制顺序** (`app/widgets/workspace_tree.py`, `app/widgets/tab_panel.py`): `tree_row` 右边距改用 `_SCROLLBAR_RESERVE`，避免时间文字被浮层滚动条压住；自定义插件卡片非对称收紧右边距，与主 tab 列表滚动条位置对齐；会话行引导竖线改为 hover 背景后绘制，防被背景覆盖。`f8c11b8d`

- **卡片占位期分隔条形态三连修** (`app/widgets/tab_manager_window.py`, `app/widgets/cards/card_container.py`, `app/main_widget.py`, `app/widgets/message_card.py`, `tests/widgets/test_left_card_sidebar_embed.py`, `tests/debug/repro_default_width_sequence.py` 新增, `tests/debug/repro_left_card_collapse_btn.py` 新增, `tests/debug/repro_three_pane_overflow.py` 新增): ① 占位期内拖分隔条无法退出折叠形态——TabPanel 占位期/拖拽期改形态自治（按滞回阈值切紧凑/展开 UI 但仍不 emit，防宿主把 frame 压塌），卡片关闭时尊重用户拖出的展开宽度落位，占位期与拖拽会话禁用挤压判定与自动展开恢复，折叠落定按 `tab_keep` 实际宽度决定不硬写 True；② 拖内部分隔条时面板形态不正确；③ 占位期宽度逻辑调整，保用户气泡与面板在折叠态正确显示。新增回归 `test_inner_drag_can_exit_collapsed_form`。`767fa357` `3fa73acc` `d8c01660`

- **share-history / shortcut-manager 容器位调整** (`plugins/share-history/ui/__init__.py`, `plugins/shortcut-manager/ui/__init__.py`): share-history `right`→`left`（迁入新侧边栏卡片区），shortcut-manager `left`→`full`。`ba0f3d60`

#### ⚡ 性能优化 (Performance)

- **tail 行内渲染加增量阈值节流** (`app/widgets/card_viewers.py`): 软边界下约每 30 字全量 tail convert 的 O(n²) 降为线性——增量阈值 512 字符 + 时间旁路 1.5s（慢速流式每 1.5s 至少格式化一次）。阈值 return 路径**不写** `_tail_html_hash`（防 hash 比对把内容变化误判为未变而永久跳渲）；状态写入仅 hash 命中处与渲染完成处；`_cleanup_render_cache` 清零两个状态字段；切段边界不动，尾部格式化延迟由 finish 全量渲染兜底。`936bfbd0`

- **卡片离屏时跳过流式动画** (`app/widgets/message_card.py`): `_update_anim` 在 `isVisible` 门控后追加视口门控——卡片矩形与 chat 视口矩形（经窗口坐标换算）无交集则跳过 `update()`。与隐藏分支同款相位语义：`_anim_clock.restart`，滚回视口后从原相位继续。`4274abfc`

#### ♻️ 代码重构 (Refactoring)

- **删除孤儿 `_scroll_to_bottom_if_following`** (`app/main_widget.py`, `tests/widgets/test_main_widget_scroll_anchor.py`): `767bdb19` 删除两处 `singleShot` 调用点后该函数无任何存活调用，整函数与对应用例一并移除。`1654af02`

- **shortcut-manager 移除卡片头部命令计数标签** (`plugins/shortcut-manager/ui/cards.py`): 移除 `_count_lb` 及其布局占位。`187a1a15`

#### 📚 文档 (Docs)

- **滚动注释与落地锚点 / 33ms 节拍对齐** (`app/main_widget.py`, `app/widgets/card_render_core.py`, `app/widgets/message_card.py`, `tests/widgets/test_streaming_smoothness_wiring.py`): 九项注释/docstring 与实际行为对齐（landed 换锚说明、自激回路标注 [历史] 并补现存触发源、30ms→0.12s 复用窗口、tick/Factor/Boost 演化理由、DEBOUNCE 独立常量化、`FINISH_TRACK_FACTOR` 0.28→0.12）。`3bbc0ce8`

#### 🧪 测试 (Tests)

- **流式渲染真机基准双通道** (`tests/perf/test_stream_render_bench.py` 新增, `tests/perf/test_stream_render_bench_web.py` 新增): Qt 灰度通道（`MarkdownBlockViewer`）与生产默认 `CodeWebViewer` 通道互补对照基准。环境守卫：offscreen / 无图形会话模块级 skip（WebEngine 原生层 0xC0000409 必崩，防误跑）；头注注明须真机桌面会话、运行前关闭 DriFox 实例；`js_ready` 等待放宽 30s（WebEngine 首次骨架注入 ~2-5s）；断言策略同款（链路可用 + 数据完整，不断言性能数值）。`beaf1014` `9f34c3aa`

### ⚠️ 行为变化 (Breaking Changes) (重新发布 #5 追加)

- **移除 OpenCode 免费模型自动链路（免费模型已不可用）** (`app/utils/config.py`, `app/main_widget.py`, `app/core/modelmeta/models_dev_sync.py`): OpenCode 已无法使用免费模型，整链路拆除。**①** 删启动时自动注入「opencode免费模型」服务商配置的逻辑（连同 `DefaultOpencodeInjected` 配置项与历史默认模型升级链）；**②** 删启动 3 秒后的免费模型列表异步刷新（inflight 守卫 / `_opencode_models_ready` 信号 / 延迟任务注册一并移除）；**③** 删 models.dev 同步时叠加 `-free` 免费模型与能力的整段（缓存内容版本 +1，旧缓存下次启动自动重拉清洗）。**存量用户自动清理**：新增一次性迁移 `_migrate_remove_opencode_free_provider`（注册进 `_MIGRATIONS` 启动链），按 `name=="opencode免费模型"` 精确删除自动注入的条目、清零指向它的 `SelectedModel`、清理密码模式孤儿密文；用户改名或自建的 OpenCode 配置不受影响。**保留**：OpenCode Zen / Go 服务商定义（自备 API key 仍可在「添加服务商」中使用）与网关会话头 `x-opencode-session`。测试：新增 `tests/utils/test_remove_opencode_free_provider.py`（8 用例：删除/用户配置保留/选中模型清零/孤儿密文/幂等/注册表挂载），`tests/core/test_models_dev_sync.py` 删免费模型缓存与去重用例。

- **assistant_hub 记忆体系重做：照抄 WorkBuddy 双层结构，删除开放汉娜式后台压缩管线** (`plugins/assistant_hub/core/memory/store.py` 新增, `plugins/assistant_hub/tools/memory_tools.py` 新增, `plugins/assistant_hub/assistant_manager.py`, `plugins/assistant_hub/hooks/inject_assistant.py`, `plugins/assistant_hub/ui/sections.py`, `plugins/assistant_hub/ui/assistant_card.py`, `plugins/assistant_hub/ui/overlays.py`): 旧体系（compile 四段传送带 + dream 五步整理 + ticker 日批调度，openhanako 移植）产出碎片化压缩条目、延迟到日切才更新，用户评价「没什么大用」。重做为 WorkBuddy 提示词驱动的双层记忆：**全局** `<app_data>/assistant_hub/<助手>/MEMORY.md`（跨项目，4000 字符软限）+ **项目** `{项目根}/.drifox/memory/<助手>/`（`MEMORY.md` 项目笔记 3000 字符软限 + `YYYY-MM-DD.md` 每日日志 append-only），多助手目录级隔离。**注入**走 BuildSystemPrompt（单一通道）：记忆说明书（写入时机/格式/维护规则）+ `<global_memory>` + `<project_memory>` + 近期日志索引；超限截断并附 ACTION 指令逼模型先整理；>30 天日志附蒸馏 ACTION。**写入**由模型自主完成：新增 `memory_read`/`memory_write` 工具（scope=global/project/daily；绕过沙箱越界审批，进程级 per-path 锁 + 原子替换防半写），说明书常驻「完成实质工作必须写」指令。**删除**：compile/dream/ticker 三模块（1240 行）、Dream UI 区（每日自动开关/立即整理/版本恢复）、SessionStart 记忆会话消息注入（记忆不再进会话历史）、memory_write 后的 prompt 缓存失效（避免前缀抖动，新记忆靠新会话重建 + 工具随时回读）。**保留**：记忆总开关（关=不注入+写暂停，读仍可用）、人工提示 pinned（SessionStart 注入）、经验体系（recall/record 工具 + 手动反思）。热重载窗口修复：tools 组件重载按 module_prefixes 摘除 `assistant_hub_manager` 后，工具经 hooks 文件桥接重建共享实例（工具文件受 AST 安全网限制不能直写 sys.modules）。测试：新增 `test_memory_store.py`（10 用例）、`test_memory_tools.py`（9 用例），重写 `test_hooks.py`（12 用例）/`test_prompts.py`/`test_core_hot_reload.py`，删除 `test_compile.py`/`test_dream.py`/`test_ticker.py`/`test_session_store.py`，assistant_hub 全目录 150 用例通过。插件版本 0.3.0 → 0.4.0。

### 🐛 问题修复 (Bug Fixes) (重新发布 #5 追加)

- **输入框右下角工具计数不随字体/主题切换刷新** (`app/main_widget.py`, `tests/widgets/test_tool_count_font_refresh.py` 新增): `_apply_runtime_ui_settings` 的 5b 字体补刷块漏掉 `_tool_count_label`，其 QSS 内嵌构建时的 `font-family` 与计数颜色，切换全局字体后旧 QSS 压制 `setFont`（QSS 优先级更高），右下角安全/危险计数停留旧字体，主题切换时计数颜色同理停旧值。5b 补刷块追加 `_refresh_tool_toggle_btn()`（幂等重设 QSS，颜色+字体双敏感，两条路径一次覆盖）；新增 2 条回归测试（补刷链覆盖检查 + 字族重建行为验证）。

- **关闭刚对话完的对话页卡 1 秒+（标题生成任务阻塞关页）** (`app/main_widget.py`, `tests/widgets/test_close_tab_shared_pool.py` 新增): 用户报告「刚对话完就关页会卡好久」实测定位（探针分段计时）：关页同步段 1073ms，其中 `closeEvent` 的 `_gen_thread_pool.waitForDone(1000)` 占 1000.2ms（94%）。根因两层：**①** 标题生成任务（LLM HTTP 往返常 3-10s）跑在窗口私有 `QThreadPool` 上，closeEvent 主动同步等满 1 秒；**②** 池随窗口回收时 QThreadPool 析构（微测试实测）再次同步等待任务跑完，按任务剩余时长阻塞（实测 3.8s 级）。「刚对话完」= 首条消息刚触发标题生成、HTTP 未返回，关页必撞上。修法：任务改跑应用级共享池 `_get_gen_thread_pool()`（懒建单例，`maxThreadCount=2` 与原口径一致；`_gen_thread_pool` 属性名保留——插件仓 chinese-chess / git-panel / prompt-enhancer 有 `getattr(main_widget, "_gen_thread_pool")` 兼容读取），closeEvent 移除 `waitForDone`；晚归回调补 `_is_destroyed` 守卫（`_thread_safe_callback` + `_on_topic_summary_generated` 双点，防已销毁 QObject emit 抛 RuntimeError）。实测对照：关闭同步段 1073ms → 89ms，池析构等待移出关页路径；新增 7 条回归测试（AST 守卫 closeEvent 无 waitForDone / 共享池单例与线程数 / 窗口不自建池 / 晚归回调守卫），修复前 7/7 失败、修复后 7/7 通过。

## [v0.6.5] - 2026-10-11 (重新发布 #4)

自上一版本以来的变更（累计） | 提交数：74 · 文件变更：241 · +23987/-5173 | 贡献者：dingma, drifox-bot, mading

### ⚠️ 行为变化 (Breaking Changes)

- **「最大Token」不再直接作为 API 输出上限发出** (`app/constants.py`, `app/core/modelmeta/model_capabilities.py`, `app/core/workers/chat_worker.py`, `app/core/workers/subagent_worker.py`, `plugins/system-transports/transports/openai_chat.py`): 该配置项语义收敛为**上下文窗口**（此前一键双语义：既当窗口又直接当 `max_tokens` 发出）。新增独立配置项「最大输出」承担输出上限语义，发送链只读它。

  **存量用户影响**：此前「最大Token」= 4096 之类的值会被直接当输出上限发送；现在该键不再进入请求，输出上限改由「最大输出」（用户填）→ 模型真实上限（models.dev per-model）→ 服务商 family 级 默认值 的链路决定。**若你此前依赖「最大Token」控制输出长度，请在模型配置卡「上下文」组填写「最大输出」**。未填「最大输出」时不发送 `max_tokens`，由服务端按模型默认处理（等价于放开原有限制）。

- **per-model 输出上限接通，模型输出能力不再被 family 级截断** (`app/core/modelmeta/model_capabilities.py`, `app/core/workers/chat_worker.py`, `app/core/workers/subagent_worker.py`): 此前 61 个模型的真实输出上限被 family 级默认值（8192 / 65536）覆盖，最高折损 74%（如 space-bunny 524288、MiniMax-M3 512000、grok-4.7 500000 被压到 65536）。现在读取 models.dev 的 per-model `max_output_tokens`：发送值 = `min(用户「最大输出」, 模型真实上限)`；用户未填则用模型真实上限。全局兜底常量更名为 `ABSOLUTE_FALLBACK_CEILING`（65536），仅在插件与 family 两级都缺失时生效。

- **SiliconFlow 能力族判定修正** (`app/core/modelmeta/provider_profile.py`): family 探测新增「插件声明优先」层。SiliconFlow 的默认模型为 `deepseek-ai/DeepSeek-R1` 且模型池含大量 `deepseek-ai/*`，此前被原 if 链的模型名前缀规则误判为 `deepseek` 族，套用了 DeepSeek 的能力参数（上下文窗口 / 输出上限 / 思考控制方式均不符）。现按其插件声明的 `siliconflow` 族取参。

### ✨ 新功能 (New Features)

- **左下角系统菜单重做 + 帮助与反馈** (`app/widgets/cards/settings/旧账户卡`, `app/widgets/cards/global_card_controller.py`, `plugins/system-skills/skills/issue-reporter/` 新增): 侧栏 旧版账户服务 账号行悬浮菜单按 WorkBuddy 风格重做：圆角卡片 + 柔和投影、图标菜单行（hover 圆角高亮 + 右箭头）；移除「简洁输出」「桌宠」两个快捷开关（设置卡内仍可配），保留深色模式 / 窗口置顶；「打开全部设置」更名「设置」，新增「外观」「插件设置」直跳（打开设置卡并切到对应导航页，插件页懒构建自动触发）与「帮助与反馈」（新建会话并预填 issue 提交引导 prompt 到输入框，用户确认后发送），尾部新增「检查更新」（右侧显示当前版本号，点击走 UpdateChecker 手动检查，与托盘同款）。`GlobalCardController.open_settings` 新增 `initial_tab` 参数。新增系统技能 `issue-reporter`：collect_env.py 自动收集版本/系统/最近错误日志（密钥掩码），create_issue.py 走 GitHub API 提交（读 GITHUB_TOKEN），无 token 自动降级浏览器预填页。

- **流式卡片动画优化** (`635d248c`, `669d40e0`): 高度追踪自适应、结束态缓动阈值 16px、打字机 flush 后终渲染、S1 兑底重开 FINISH 窗口（含历史卡守卫）、贴底短路、差量收尾接线（默认关，env 开启）；另含直报防抖降低延迟、tick 自适应提速、auto-scroll IPC 降频。

- **主题切换插件卡批量刷新** (`239ea4db`): 主题切换时插件卡片改为批量刷新，防止双渲染闪烁。

- **任务看板内嵌 assistant 卡片** (`45463d9b`): 任务看板从工作台迁移至最新 assistant 卡片内嵌展示。

- **项目选择卡片性能优化** (`c2dd9dfe`): project_selector_card 引入行缓存复用机制，减少重建开销，提升面板刷新效率；新增当前项目指示标签。

- **设置卡功能增强与 旧版账户服务 账号管理** (`d5819944`): 增强设置卡功能，改进 旧版账户服务 账号管理体验。

- **深色模式/窗口置顶开关简化** (`61f1d8a1`): 深色模式与窗口置顶开关隐藏标签，提升 UI 清晰度。

- **新增「取消置顶」「新建会话」图标资源** (`af8293e9`)。

- **tooltip 行为优化** (`af03d5cd`, `a5dc053e`): 修复子控件 hover 时 tooltip 闪烁；TabPanel 新建会话与更多按钮移除 tooltip。

- **服务商模型管理 UI 重做** (`8d370e7f`, `d7377224`, `d499be97`): ProviderEditCard 与 ModelListEditorWidget 模型管理重构——`_RowSwitch` 开关组件（消除文本间距）、预设服务商支持、构造稳定性加固与错误处理完善；配置卡限宽保持 UI 一致性。

- **服务商托管键与配置过滤** (`429353cf`): 新增 `PROVIDER_MANAGED_KEYS`，模型配置不再渲染/保存服务商托管键；provider picker 卡接入全局卡控制器并适配主题刷新。

- **SystemCardFrame 面包屑导航** (`dcc26e7b`): 多级视图面包屑指示（祖先可点、当前不可点），样式随主题刷新；同提交含 todo 面板高度记账修复（sizeHint/height 拍差虚高）、服务商 tab 标题统一、opencode 图标深浅双版重绘。

- **GitHub Copilot 认证接入** (`7cf6834f`): Copilot 认证与令牌管理实现，新增 SVG 图标，沉淀已知坑文档。

- **助手消息卡操作按钮常显** (`0efec811`): 助手卡复制/分支/插件按钮不再 hover 浮现、始终可见（user 卡维持 hover 显隐）；页脚行高由 bar 托底，显隐切换不再引起卡片高度跳动。

- **消息卡高度动画增强** (`cb81e711`): MessageCard 高度动画处理增强，新增待收缩取消的回归测试。

- **服务商卡尺寸与 OpenCode 分组** (`aaf9168c`): 服务商卡尺寸自适应内容，OpenCode 服务商分组分类增强。

- **内置市场源版本同步** (`34363fbf`): 内置插件市场源与当前版本默认值同步。

- **服务商配置体验优化**（P0 批次）: 服务商列表新增搜索框（150ms 防抖，按显示名 / 服务商名 / 模型名过滤）与四组分组渲染（OAuth / Coding Plan / 本地 / API，判据全部来自插件声明）；编辑保存不再丢弃非白名单字段（未知键保留），用户清空的字段不再被旧值合并复活。

- **认证方式 / URL 预设 / 能力族统一走插件声明** (`app/utils/provider_ui_meta.py` 新增): 新增取值基座（`get_auth_type` / `get_preset_urls` / `get_family`），消除 UI 层三条硬编码链与 providers 插件声明的双源漂移。修复百度千帆（`auth_type="bce"`）此前无法通过 UI 正确配置的问题；火山方舟 URL 预设对齐插件声明的 `api/coding/v3`。

- **models.dev 数据按 provider 分区索引** (`app/core/modelmeta/models_dev_sync.py`, `app/core/modelmeta/model_capabilities.py`): 新增 provider 维度的嵌套能力索引（不合并），同名模型跨服务商不再串味（此前 kimi-k2.5 在 moonshotai / opencode-go 之间会走「取更支持者」的合并，导致 A 家模型被 B 家元数据抬升）。带 provider 时走精确查，未命中降级原扁平索引；老缓存（无分区键）自动降级不报错。

- **配置迁移基建** (`app/utils/config.py`): 新增 `_MIGRATIONS` 注册表与 `_run_migrations`，迁移项串行执行、单项异常隔离（不中断启动，仅记日志）。

### 🐛 问题修复 (Bug Fixes)

- **排队消息卡切主题不跟随** (`app/main_widget.py`, `app/widgets/modules/input_card_module.py`, `tests/widgets/test_theme_refresh_covers_queue_card.py` 新增): `QueueMessageCard`（input_card_module 装配的「排队消息」卡）有 `refresh_style`，但从未被主题刷新链触达 —— 5a 颜色块与 5b 字体块（`_refresh_floating_cards_font_style`）两张手工维护的宿主浮动卡清单都漏了它，卡片样式永久停在构造时的主题值（`CARD_BG` / `CARD_BG_DIM` / 图标静态 pixmap 全在构造时写死进 QSS）。表现为浅色切深色后已打开的排队卡仍是白底白页眉。两处清单补入 `_queue_message_card`（用 `getattr(..., None)`，与 `_command_card` 等同口径，兼容懒创建），并新增回归测试用源码文本断言锁住两处清单覆盖 + 5b 路径恰好刷 1 次。

- **仅流式服务商端点兼容** (`app/utils/http_client.py`, `app/core/context/history_compactor.py`, `app/core/workers/topic_summary.py`): CodeBuddy 等端点仅支持流式请求，非流式直接 400（code 11101 `Non-stream chat request is currently not supported`）。`http_client` 新增 `chat_completion_text()`：以 `stream=True` 发起、在调用方线程内聚合为完整文本返回，异常照常透传 openai 异常族供重试判定识别。会话压缩摘要与标题摘要两条非流式链路切换到该封装；插件侧 prompt-enhancer 同步切换（见 drifox-plugins2 仓库）。子智能体 worker（带 tools 聚合）暂不切换。

- **折叠框内滚轮置顶回归修复** (`ab5c125c`): card_viewers 恢复 v37 误删的工具区滚动保护链（display 空窗 scrollTop 快照写回、_scrollToolContentToBottom/滚动意图监听三件套），_twFlush 纯揭示化；_SKELETON_CACHE_VERSION 39。

- **时间线 Token 模式刻度修复** (`9384df01`): timeline_panel 修复 Token 模式滚动后刻度起点显示为 0 的问题。

### ♻️ 代码重构 (Refactoring)

- **内存管理与 UI 组件重构** (`a74ce881`)。

- **热键注册日志与 pypinyin 内存优化** (`8f2a5c53`): 优化热键注册日志输出，改进 pypinyin 延迟导入的内存管理。

### ⚡ 性能优化 (Performance)

- **主题刷新链路重构** (`d691472b`): 主题刷新链路重构与性能优化：隐藏弹窗门控 + showEvent 按需补刷，消息卡样式短路，全局缓存统一清理，控件级 QSS 绑定改造。

### 🔧 测试基建 (Testing Infrastructure)

- **全量测试卡死与耗时失控修复** (`pyproject.toml`, `tests/perf/long_run/test_long_run_scenarios.py`, `AGENTS.md`):
  1. **默认收集排除 `tests/perf`**（`addopts` 增 `--ignore=tests/perf`）。该目录含 `test_new_tab_baseline.py`（25 轮真实窗口基准）与 `long_run/`（`DEMO_DURATION_SEC=30.0`，4 用例净等 ≈180s），进默认轮次使全量测试凭空多耗数分钟；显式 `pytest tests/perf` 仍正常收集运行。
  2. **接入 `pytest-timeout`**（dev 依赖 + `timeout = 300` + `timeout_method = "thread"`）。此前无任何超时兜底，单进程串行跑 5500+ 用例时任何死锁（`waitSignal` 等不到信号 / `QEventLoop` 不退出 / `join()` 不返回）都会永久挂起；现超 300s 即 fail 并打 Python 栈。`thread` 法为 Windows 可用方案。
  3. 修正 `test_long_run_scenarios.py` docstring：原称「默认 10s」与 `runner.py:39` 实际 `DEMO_DURATION_SEC = 30.0` 不符。
  4. `AGENTS.md` / 技能 `testing-build.md` 同步收集范围（`tests/ui` + `tests/perf` 双排除）、超时策略，并补充「禁止 `uv sync --group dev`」——该命令会卸载其它依赖组的包（aiohttp/lxml/numpy 等），须用 `--all-groups`。

- **provider 域回归测试批量补齐** (`75475475`, `90ff02a8`, `381a5f0b`): provider UI 元数据取值基座（`get_auth_type` / `get_preset_urls` / `get_family`）、认证方式保存回读、未知键保留与清空字段不复活、列表分组渲染、搜索防抖、picker 卡渲染与信号、双开关 payload 写入、能力徽章 tooltip、模型禁用语义与 payload 五键恒在等回归测试。

### 🔧 其他 (Chores & Build)

- 版本号升级至 v0.6.5（pyproject.toml / config.py / installer.iss / README）(`b1168b74`)
- 许可证由 MIT 切换为 GPL-3.0-or-later (`bc66eff9`, `09b7ff93`)
- marketplace 自动再生成自 plugin.json (`db8df443`)
### 🐛 问题修复 (Bug Fixes) (重新发布 #2 追加)
- **历史面板项目选择列表行对齐修复** (`a36ec0ce`): `_ensure_item_signals` 末尾的 `addStretch(1)` 被逐行调用，N 个项目 = N 个弹簧夹在行间平分剩余空间，展开面板后项目行被均匀撒开（首行悬中、末行沉底）。弹簧改为列表重建完成后追加一次，并加静态回归守卫。

### 🆕 重新发布 #3 增量（自 v0.6.5 重新发布 #2 起 · 35 commits · 66 files · +7210/-795）

#### ⚡ 性能优化 (Performance)

- **启动链路提速** (`0169bd7f`, `697bffcf`, `3fd02097`, `09f12bc6`): `chat_worker` 的 `openai` 顶层 import 延迟化，消除启动期 1.9s 同步阻塞；httpx / httpcore 延迟化再减 0.3s；models.dev 数据迁移前移出关键路径；预热阶段剔除插件工具全量注册并延后至 idle。实测窗口开启 1164.6ms（-50.3%），设置页 2127.8ms（-28.3%），总计 8210.9ms（-15.6%）。

- **流式渲染三层节拍对齐** (`3df0274c`, `0a49f22c`, `afcec469`, `b1f57c8c`, `b59b0b70`, `d0073823`): 高度回环三层节拍统一对齐 40ms 消除互质漂移；差量渲染接入 roots 作用域查询，消除每拍 O(n²) 全量比较；高度直报改走防抖通道并作废 viewer 复用在途异步渲染；打字机闸门改为 FIFO 队列（此前单槽闸门在高节拍下丢内容），简洁模式不再成块蹦字；工具调用到达时冲刷残留思考批次，消除思考内容延迟刷新。骨架 bump v42→43，流式追加文本 IPC 由骨架接管，每拍省约 4KB。

- **贴底抖动消除** (`43fe811a`): 流式期间贴底跟随改为差分判定 + 折叠态优先查询，滚底容差 ±1px 直接跳过，`reorganizeContent` 走 header diff 化重排。

- **内存治理** (`1aa78021`): 渲染页配额按 dpr 收缩，强回收判据由单路改双路。

- **主题刷新与插件发现** (`6bef51ea`, `8db21f82`, `01a2dccd`+`9f5d00f4`, `07c92898`, `5b832fdb`): tab_manager 主题串拆分并只刷顶层三容器可见区、隐藏容器按需补刷；插件发现结果持久化缓存命中即跳过全扫（合并公共函数 `a430bc41`）；gateway 会话列表改轻量加载、按需回源全量。

#### 🐛 问题修复 (Bug Fixes)

- **高 DPI 白底消息卡根治** (`f873aadf`): 4K 屏 3840×2160 + 225% 缩放下，viewer 逻辑高度 ×2.25 超过 GPU 单纹理 8192 物理 px 上限（临界约 3640 逻辑 px），表面创建失败后回退白底 page 并固化。`card_viewers._clamp_height` 按 `8192 / dpr` 统一钳高，`message_card._update_height` 入口单点钳全链一致，`heightChanged` 发钳后值；卡片骨架 body `max-height` 由 10000px 改为 `100vh`，超长内容落卡内内滚兜底。同时 `ensure_transparent_composition()` 在池化 viewer 跨顶层 reparent（卡 → `WA_DontShowOnScreen` 宿主 → 新卡）后重申透明合成，修掉 Windows Chromium 合成上下文丢失的次因。取证脚本留档 `tests/debug/white_card_color_repro.py`。

- **窗口本体底色回归** (`afdc3d6b`): 底色随主题刷新的回归，根因是 `6bef51ea` 删掉了 `#tabManagerWindow{background:CONTENT_BG}`，已回加动态 f-string（`test_tab_manager_theme_scope` 8 passed）。

- **主题链防御加固** (`37035d1f`, `0c058260`, `75bb55bd`, `d7fc1cae`, `615103cc`): 主题串拆分防御构造期未创建的容器帧；全局卡刷新循环防御已销毁对象；`ThemeRefreshCoordinator` 保证随主题变更更新；分组标题在重建后可见。

- **打字机内容丢失** (`411c9241`): 单槽闸门改 FIFO 队列，消除高节拍下流式文字丢内容。

- **插件工具加载可自愈** (`124b99ff`): 加载失败不再永久卡死，下次请求自动重试。

- **打包缺失依赖** (`012d4190`): 补 `pypinyin` 隐藏导入，修复历史拼音排序在打包版失效。

- **插话撤回** (`7530199b`): 修掉取消窗口期出现双气泡、撤销后不回填输入框的问题。

- **配置与同步并发** (`961d380f`): 修并发写盘竞态与上传失败丢变更。

- **归档会话复活** (`cb4e6677`): gateway 归档会话补真实删除，此前删除后会复活。

#### ✨ 新功能 (New Features)

- **服务商管理动态刷新** (`4ae2b978`): provider 管理支持动态刷新与重建。

#### ♻️ 代码重构 (Refactoring)

- **插件发现合并公共函数** (`a430bc41`): 发现与合并逻辑抽公共入口，供缓存路径复用。

#### 🧪 测试 (Tests)

- **streaming 契约测试迁移符号路径** (`152dbdf9`): 跟随 card_render_core / card_viewers 拆分后的模块路径更新。

#### 🔧 其他 (Chores & Build)

- 清理临时脚本 probe 入库 (`63045d0f`)。

### 🆕 重新发布 #4 增量（自 v0.6.5 重新发布 #3 起 · 2 commits · 6 files · +628/-14）
#### ✨ 新功能 (New Features)
- **body 滚动上限与 widget 高度上限同步** (`1d450038`, `app/widgets/card_render_core.py`, `app/widgets/card_viewers.py`, `app/widgets/message_card.py`): 内存治理（`1aa78021`）把 `QWebEngineView` 表面高度按物理面积（dpr 2.25 + 1200 逻辑宽 → ~1975px）收缩后，骨架里 body 的静态 `max-height`（7111px @dpr2.25）远大于 widget 上限。`html{overflow:hidden}` 下 body 是唯一滚动容器，于是出现死区：内容高 > widget 上限但 ≤ body max-height → body 自身不溢出（`clientHeight == scrollHeight`）→ 被裁掉的尾部不可滚达。修法：Python 每次算出上限后经 `_dfxSetBodyMaxH` 下发 CSS 变量 `--dfx-body-max-h`（值变化才写，随后按流式态与用户滚动位置决定是否贴底并重报几何）；`message_card` 高度追踪入口先按同一上限钳 `target_height`，避免「h > cap 恒成立」导致 tick 永不收敛。骨架 `_SKELETON_CACHE_VERSION` 45→46（CSS + JS 双资产变更）。
#### 🐛 问题修复 (Bug Fixes)
- **代码块图标前缀不跟随主题** (`1d473df4`, `app/widgets/card_render_core.py`, `app/widgets/card_viewers.py`): 浅色主题下 `get_tool_qrc_prefix()` 返回 `qrc:/icons_light`，但 `card_viewers` 顶部 `from ... import _ICON_PREFIX_CACHE` 是**按值**导入，拿到的是导入期快照；`_update_icon_prefix()` 用 `global` 重新绑定模块级变量后，旧引用永不更新。结果走线程池异步渲染路径的卡片，代码块工具栏始终带深色主题的 `qrc:/icons/导入.svg`、`复制.svg` —— 浅底上不可见。新增 `current_icon_prefix()` 作为唯一读取入口，快照侧先调 `_update_icon_prefix()` 再取当前值。
#### 🧪 测试 (Tests)
- **两项回归测试 + 骨架契约校验脚本** (`tests/widgets/test_body_height_cap_sync.py`, `tests/widgets/test_code_block_icon_theme.py`, `tools/check_skeleton_js.py`): 覆盖 body 上限同步（钳高、JS 下发时序、贴底条件）与图标前缀主题跟随；`check_skeleton_js.py` 用于校验骨架 JS 与缓存版本的一致性。

## [v0.6.4] - 2026-09-28 (重新发布 #2)

自上一版本以来的变更（累计） | 提交数：26 · 文件变更：94 · +17797/-13924 | 贡献者：dingma, drifox-bot, mading

### ✨ 新功能 (New Features)

- **服务商模型列表编辑功能完善** (`app/widgets/cards/settings/provider_edit_card.py`, `app/widgets/model_list_edit_dialog.py`, `app/widgets/searchable_editable_combobox.py`, `app/widgets/common_dialogs.py`, `tests/widgets/test_model_list_editor.py` 新增): 修复四项数据一致性缺陷——① `SearchableEditableComboBox.addItems` 用 `set()` 合并导致模型顺序随机化（编辑器里拖拽排好的顺序写回后被打乱），且基类 `addItem` 不查重，重复文本会产生重复菜单项，现改为逐条保序去重；② 「获取模型列表」此前**直接清空覆盖**手工编辑的列表且无任何提示，现改为现有列表非空时弹「合并 / 替换」选择框（合并 = 现有在前、新模型去重追加），首次获取（列表为空）行为不变；③ 内嵌编辑器展开时点获取，编辑器内容不同步，收起后旧数据会把获取结果写回吞掉（双真相源漂移），现获取/切换服务商后同步刷新可见编辑器；④ 删除当前默认模型后**静默切换**为列表第一项，现改为 InfoBar 提示「默认模型已失效」后再切换；⑤ 清空列表保存时旧逻辑**静默恢复旧数据**（用户无法清空重配），现弹「清空并保存 / 返回修改」确认框。编辑器新增：顶部输入框（搜索过滤 + 回车快速添加，支持多行与逗号分隔批量粘贴）、Ctrl+V 批量导入（重复项跳过并提示数量）、重复项自动标红（修复初始列表项缺 `ItemIsEditable` 导致双击编辑失效）。获取结果中被关键词规则过滤的非对话模型不再丢弃：编辑器内新增「已过滤 N 个非对话模型（点击加回）」区域，防短关键词（`wan`/`search`/`vl`）误杀合法模型。通用弹框组件新增 `ChoiceDialog`（MaskDialogBase 范式，2~3 选项 + 取消），QListWidget 新增主题化自定义 item editor delegate。测试新增 26 例。

- **标题栏/侧栏声明式入口绑定** (`f5de446f`, `415239b2`): 插件浮动卡可声明 `card_id` 绑定标题栏/侧栏常驻入口，由 `primary_entry` 声明式派生并支持精确注销，替代手工登记。

- **消息卡片渲染增强** (`04cbd37d`, `c72f956c`): plan 卡多个空值键合并为单行展示；欢迎会话消息卡改为增量 DOM 更新，降低全量重建开销。

- **tool_prune 错误保护** (`3e05c4d4`): system-context 工具结果截断对报错结果按倍数放宽阈值，避免错误信息被截断后丢失归因线索。

- **tooltip 自守卫** (`4c7fd98f`): tooltip 增加防残留自守卫机制，修复提示框悬挂不消失的问题。

- **插件安装下载策略优化** (`e7473d1b`, `ec590f02`): plugin-marketplace 插件安装优先 git sparse clone（更快、历史更省），无 git 环境自动回退 GitHub 归档下载模块作为备选方案。

- **聊天区滚动体验优化** (`b1bbc3e7`, `66afe32e`): 增强聊天区平滑滚动体验，后收敛配置面：移除平滑滚动配置项与相关探针测试，保留增强后的默认手感。

### 🐛 问题修复 (Bug Fixes)

- **聊天视图后台 tab 不再自动激活** (`2178a089`): 修复 tab_manager 中后台 tab 被意外自动激活的问题。

- **插件内核一组修复** (`48a3cec5`): 热更新双连防护、采样参数注入、MCP 确认流绑定指纹、配置原子写、插件市场守卫、不可禁用名单完善。

- **协议插件编程错误快速失败** (`dd96ac7a`): 协议插件代码异常（AttributeError/NameError/TypeError 等）不再进入无意义重试，立即终止并输出专属归因文案，明确故障不在网络或服务商。

### 🔄 其他变更 (Others)

- **测试基建修复** (`cc450cc0`): fixture 恢复、测试数据目录隔离（`DRIFOX_DATA_DIR` 指向仓库内 `.drifox-test`，测试不再写穿用户 `app.config`）、存量失败用例修复。

### 🔧 其他 (Chores & Build)

- 版本号升级至 v0.6.4（pyproject.toml / config.py / installer.iss / README）(`6fcf069c`)
- marketplace 自 plugin.json 自动再生成 (`4c70a477`)
- 移除上下文六层链遗留注释，改为指向 registry 实际注册 (`c3bfe0be`)

### ➕ 重新发布 #2 新增（v0.6.4 之后 6 commits · 17 files · +561/-180）

#### ✨ 新功能 (New Features)

- **流式高度追踪** (`991b9da9`, `app/widgets/card_render_core.py`, `app/widgets/message_card.py`): 在卡片渲染核心引入流式内容高度追踪机制，消息卡随流式输出平滑过渡高度，内容变化期间视觉更连贯，避免出现"跳变"式高度切换。

- **流式坞高度动画优化** (`9eb8cba9`, `app/main_widget.py`, `app/widgets/card_render_core.py`, `app/widgets/card_viewers.py`, `app/widgets/message_card.py`, `tests/widgets/test_scroll_hot_path.py`): 流式坞行为增强 —— 同步折叠状态 + 改进高度追踪，配合新的动画过渡让流式输出期间高度变化更平滑，性能与手感双提升。

- **流式坞同步折叠与高度追踪** (`ffe92de5`, `app/widgets/card_render_core.py`, `app/widgets/card_viewers.py`, `app/widgets/message_card.py`, `tests/widgets/test_message_card_streaming_dock.py`, `tests/widgets/test_message_card_user_actions.py`): 流式坞行为进一步收敛，折叠展开与高度追踪完全同步；新增 `test_message_card_user_actions.py` 40 例覆盖用户/助手卡片 hover 前后页脚高度恒等回归。测试新增 55 例。

- **worktree 检测与会话自动保存性能优化** (`cf16d177`, `app/main_widget.py`, `app/utils/git_worktree.py`, `app/utils/history_manager.py`): 优化 worktree 检测与会话自动保存路径，扫描/序列化关键路径耗时下降，减少高频调用时的开销。

- **当前分支与 worktree 列表缓存** (`e2b252fd`, `app/utils/git_worktree.py`, `plugins/worktree-manager/tools/worktree_tools.py`): 在 worktree-manager 工具层引入当前分支与 worktree 列表缓存，避免重复 git 调用开销，工作树检测从 O(扫描) 收敛到 O(缓存命中)。

#### 🐛 问题修复 (Bug Fixes)

- **软件界面截图更新** (`23331c0e`, `images/软件界面.png`): 更新 README 引用的软件界面截图至最新版本（603 KB → 84 KB，体积下降 86%）。

## [v0.6.3] - 2026-09-24 (重新发布 #4)

自上一版本以来的变更（累计） | 提交数：46 · 文件变更：185 · +17201/-2356 | 贡献者：dingma, drifox-bot, mading

### ⚠️ 行为变更 (Breaking Changes)

- **`delete_protection` 现在真正控制删除审批（默认关闭，语义与名称首次一致）** (`app/tools/sandbox.py`, `tests/tools/test_delete_protection_gate.py` 新增): 该开关此前**只控制执行前快照，完全不控制审批** —— 删除类命令（`rm`/`del`/`Remove-Item` 等）的审批来自命令安全名单（`CONFIRM_COMMANDS`），与开关无关，因此关掉开关后删除**照样弹审批**，用户以为开关坏了。现改为名副其实：**开关关闭（默认）时删除类命令不再弹审批，开启时才弹**。⚠️ 请知悉：**默认配置下删除操作不再被拦截**；如需保留删除审批，请在 设置 → 安全中心 打开「删除保护」。开关只影响删除维度：权限篡改类命令（`cacls`/`icacls`/`takeown`）仍拒绝执行，网络外传检测、路径黑名单均不受影响。注意 `git rm` 属删除类（其 token 序列含 `rm`），同样受本开关管辖。

- **`git` 破坏性子命令由「静默放行」改为「需审批」** (`app/tools/command_safety.py`, `tests/tools/test_git_subcommand_guard.py` 新增): `git rm -rf .`、`git clean -fdx`、`git reset --hard`、`git branch -D`、`git push --force` 等命令此前不触发任何审批（`classify_command` 只看首 token，而 `git` 不在确认名单），AI 可在无提示下丢弃未提交改动或强推覆盖远端。现按子命令 + 选项组合判定破坏性并纳入审批。常规读取类命令（`status`/`log`/`diff`/`show`/`add`/`commit`）不受影响。

- **备份「上限 0」语义修正为「不限」（不再清空全部）** (`app/utils/file_operation_recorder.py`): 旧实现 `limit_mb <= 0` 会**清空全部备份**，但用户按字面理解「设为 0 = 不限制」时备份被全删。现统一为 `0 = 不限，不做任何清理`（与 Docker `--memory=0` 等主流语义一致）。

- **沙箱与删除保护默认值改为关闭** (`app/tools/sandbox.py`, `tests/core/test_chat_worker_sandbox.py`, `tests/widgets/test_security_center_card.py`): L1 沙箱机制仍处完善期，`sandbox_enabled` / `delete_protection` 默认值改为 `False`。已有配置文件中的显式值不受影响（`_deep_merge` 磁盘值优先），相关测试改为显式开启、不再依赖默认值。`c1bc476e`

### 🔐 安全 (Security)

- **权限审批卡重写为专属卡片** (`app/widgets/cards/floating/permission_approval_widget.py` 新增, `app/core/workers/chat_worker.py`, `app/core/engines/ui/engine.py`, `app/core/conversation/backend.py`, `app/main_widget.py`, `app/widgets/modules/system_cards_module.py`, `tests/widgets/test_permission_approval_widget.py` 新增, `tests/widgets/test_permission_decided_host.py` 新增, `tests/core/test_permission_decided_signal.py` 新增): 工具权限审批此前完全复用「提问卡片」，用户看到的是「下一步/提交」按钮、单选列表和自定义输入框，与实际语义（允许/拒绝一个危险操作）不符且信息展示不足。现新建专属审批卡：底部左区「预览」「记住」（RoundMenu 下拉，含本轮/会话两档），右区「拒绝」「允许」（允许恒在最右作主操作），卡片直接展示工具名、命令原文、影响范围（路径列表 + 是否写）与来源标签（「⚠ 安全中心拦截」/「🔒 工具权限策略」）；字号收敛为三档随窗口缩放，移除页码与数字键提示。**回传链路全面结构化**：此前靠「问题「…」的回答：\n【允许】」文本标签反解析（用户自定义输入含该字样即误判，且标签改字会导致静默 deny），现改为 `answered(decision, remember, reason)` 三参结构化信号，经 worker → engine → backend 三层传递，杜绝静默失效。**安全默认强化**：默认焦点落在「拒绝」、危险档位「允许」按钮延迟解锁（鼠标与键盘路径同受约束）、空提交/异常路径一律判拒绝。**三层防静默丢弃**：宿主自持 `tool_call_id`、门面返回 bool 明确成败、worker 在 id 不匹配时记 warning。同时修复三项缺陷：审批异常时输入区不恢复（永久隐藏）、子智能体权限请求无提示（静默卡住）、僵尸卡态（取消流后卡片残留遮挡新请求，提问卡同样受影响）。测试新增 92 例。

- **沙箱判定补强（含命令类工具的路径边界）** (`app/tools/sandbox.py`, `tests/tools/test_sandbox_command_path.py` 新增, `tests/tools/test_sandbox_path_arrays.py` 新增, `tests/tools/test_sandbox_path_relative_whitelist.py` 新增, `tests/tools/test_sandbox_explicit_workdir.py` 新增): **命令类工具此前完全跳过路径判定** —— `sandbox_check_tool` 的 command 分支只判命令名与网络，从不调 `check_path`，导致配置的 `path.blacklist` 对 `bash` 工具零作用（AI 用 `type D:/secrets/key.pem` 可静默读取敏感目录）。现补入**黑名单定向检查**：遍历命令 token（含引号内子命令二次拆分），对非 flag 项按 `read` 模式过 `check_path`（read 模式天然只查黑名单，规避 `rm`/`type`/`git` 等命令的读写模式静态推断难题），任一命中即转审批；黑名单为空（默认）时整块短路，零性能开销。同时修复：数组字段路径漏判（`files`/`paths`，任一子项命中即整体拦）、白名单相对条目按进程 cwd 而非 workdir 解析导致失效（含 `%USERPROFILE%\docs` 类环境变量条目先展开再判绝对）、黑名单前缀匹配过宽（`D:/secrets` 误命中 `D:/secrets2`）、删除豁免相对条目在绝对路径入参时失效、裸域名不触发域名黑名单（`curl evil.com/x` 现可识别）、`sandbox_check_tool` 新增显式 `workdir` 参数（多窗口/主子并发时消除全局 workdir 串味）。测试新增 36 例。

- **`git` 破坏性子命令纳入审批 + 命令前缀名单改为词边界匹配** (`app/tools/command_safety.py`, `app/tools/sandbox.py`, `tests/tools/test_git_subcommand_guard.py` 新增): ① `classify_command` 只看首 token，`git` 不在确认名单 → **所有 git 命令一律判 safe**，`git rm -rf .` / `git clean -fdx` / `git reset --hard` / `git push --force` 均不触发审批。现新增 `_git_subcommand_verdict()` 按**子命令 + 选项组合**判定（`git rm`/`filter-branch`/`update-ref` 命中即审批；`git clean` 需 `-f`、`git push` 需 `-f`/`--force`、`git branch` 需 `-D` 才判，避免误伤 `git clean -n` 与 `git branch --list`），并正确处理 `git -C <path>` / `-c k=v` 等全局选项前置形态。② 用户命令名单（放行/强制审批）此前是纯 `startswith` 前缀匹配 → 白名单填 `git` 会连带放行 `git rm -rf .`、`git push --force`；现改为**词边界对齐**（命令等于前缀，或前缀后紧跟空白），且**白名单命中后仍检查危险命令判定层**（填 `git` 可省常规子命令审批，但 `git rm -rf .` 仍会确认）。测试新增 47 例。

- **子智能体与 gateway 补齐沙箱判定（两条执行层旁路）** (`app/core/workers/subagent_worker.py`, `app/gateway/local_service/session_handler.py`, `tests/core/test_subagent_worker_sandbox.py` 新增, `tests/gateway/test_gateway_sandbox_permission.py` 新增): 审计发现两条**完全绕过沙箱**的执行路径。① **子智能体**：`_execute_tools` 只有工具开关一层门，无沙箱判定 → 子智能体可执行 `rm D:/重要文件`、外传命令而不触发审批。现前置接入 `sandbox_check_tool`（**显式传 `workdir`** 消除全局串味），`confirm`/`deny` 一律按拒绝处理（子智能体跨线程无 UI 交互能力，不弹窗），回填文案引导模型改走主对话。② **gateway**：`session_handler` 收到权限事件**无条件自动放行**（无人值守场景的刻意设计），但新增的 `gateway_auto_approve` 配置键此前**无任何消费点**（改了没效果）。现接入：默认 `True` 保持现状；设为 `False` 时遵循沙箱判定（`allow` 仍放行，`confirm`/`deny` 拒绝并回事件给平台）；读配置失败保持放行（fail-open），沙箱判定失败取保守拒绝方向。测试新增 19 例。

- **LSP 安全门禁修复 — LSP 功能首次真正可用** (`app/core/lsp/lsp_client.py`, `app/core/lsp/lsp_config.py`, `app/core/lsp/lsp_manager.py`, `app/core/services/plugin_host_service.py`, `app/plugins/managers/plugin_manager.py`, `app/widgets/cards/settings/lsp_setting_card.py`, `tests/core/test_lsp_gate_source.py` 新增): LSP 启动门禁的 `source` 参数决定「内置/非内置」判定，但 LSP 侧 4 处调用**全部未传** → `is_builtin_source(None)` 恒 False → 所有 LSP server（含系统插件提供的）一律判「非内置源首次启动」→ 需用户确认，**而 LSP 设置卡没有确认入口** → **任何 LSP 语言服务器都无法启动**，`lsp` / `get_diagnostics` 工具静默返回「启动被安全门禁拦截」。现补全 source 透传全链路（`LspServerConfig.source_path` 字段 + `.lsp.json` 实际路径 + 启动时传门禁），覆盖热重载（`add_plugin_servers`）与 CLI fallback（此前连 `plugin_name` 都传空串，属双重失效）路径；LSP 设置卡新增「放行」确认入口（对齐 MCP 卡范式）。测试新增 11 例。

- **hook 相对导入范围限制（链接逃逸防护）** (`app/core/hooks/hook_manager.py`, `tests/core/test_hook_relative_scope.py` 新增): Python 型 hook 的相对导入（`.module:func`）此前**无任何范围校验**，实测可通过 junction（`mklink /J`，无需管理员）或硬链接指向 hooks.json 同目录之外，导入任意模块。现加双重校验：① `resolve()` 后必须仍在 hooks.json 所在目录的子树内（拦 junction / 符号链接）；② 拒绝任何链接文件本身（`is_symlink()` 或 `st_nlink > 1`，拦硬链接 —— `resolve()` 无法识别硬链接，实测仅靠①会漏判）。**不套用标准路径白名单**（插件模块不可能位于 `app.hooks`/`app.utils`，套用会废掉全部插件 hook）；不改执行语义（hook 保持静默执行）。顺带修正 `tests/core/test_a2_hook_security.py` 的历史注释 —— 原注释称「相对路径保留旁路」，易被读成"存在已知未修的绕过漏洞"，实测 `..` 各种变体早已被 `replace(".", "/")` 意外封死。测试新增 17 例（含 junction / 硬链接真机验证）。

- **备份容量清理接入 + 快照分治** (`app/utils/file_operation_recorder.py`, `main.py`, `app/widgets/cards/settings/security_center_card.py`, `tests/utils/test_backup_limit_wiring.py` 新增): `enforce_backup_limit` 此前**零生产调用**（函数存在、有测试、无人调用），备份目录随使用无限增长；设置页「上限 3000 MB」仅是文案。现接入两处：启动期后台线程派发（万级文件实测 11.7s，不阻塞启动链）+ 设置页「立即清理」按钮。**分治配额**：FileRecorder 编辑备份（高频产物）与删除保护快照（误删后唯一恢复手段）此前共用同一 FIFO 配额，日常编辑量大的用户会把快照挤干净 —— 现拆为两个独立配额，快照 = 总配额 1/4（下限 100 MB），互不挤占。

- **进程资源配额可配置** (`app/tools/bg_manager.py`, `app/tools/pty_session.py`, `app/widgets/cards/settings/security_center_card.py`, `tests/core/test_pty_session_quota.py` 新增): `job_limits`（内存 / 进程数 / CPU 时间上限）此前只能手改 `sandbox_config.json`，且 `pty_session` 是唯一漏网处（裸构造 Job，三项限额全为 0）。现安全中心新增三项 SpinBox（含 0=不限语义与范围钳制），`pty_session` 改用 `create_quota_job()` 读配置（延迟 import 避免拖入重依赖）。配额每次创建 Job 时读取，**改动无需重启**。

- **沙箱配置层 SandboxConfig** (`app/tools/sandbox.py`, `tests/tools/test_sandbox_config.py` 新增): 配置读写改为点路径接口 + 与磁盘深合并 + 原子保存（临时文件替换），免去调用方自行拼装嵌套字典。`496fca3b`

- **沙箱路径边界 check_path** (`app/tools/sandbox.py`, `tests/tools/test_sandbox_path.py` 新增): 写入路径默认收紧、读取放宽（写窄读宽），白名单与黑名单同时生效且黑名单优先。`a7cb615c`

- **命令递归解壳 classify_command_deep** (`app/tools/sandbox.py`, `app/tools/command_safety.py`, `tests/tools/test_sandbox_command.py` 新增): 此前只判表层命令名，`cmd /c "..."`、`powershell -Command`、`python -c` 等载荷可绕过；现递归解壳到最内层真实命令再判定。`c15a798f`

- **沙箱网络外传检测 check_network** (`app/tools/sandbox.py`, `tests/tools/test_sandbox_network.py` 新增): 按 URL、域名黑名单、上传形态三类特征识别外传行为。`f278445e`

- **chat_worker 接入沙箱检查** (`app/core/workers/chat_worker.py`, `app/tools/sandbox.py`, `tests/core/test_chat_worker_sandbox.py` 新增): 工具调用前置判定；用户点「确认」时绕过审批缓存强制走审批（此前缓存命中可静默放行）。`3b7ff9f2`

- **删除保护：放行后执行前快照** (`app/core/workers/chat_worker.py`, `app/tools/sandbox.py`, `tests/tools/test_sandbox_delete_guard.py` 新增): 删除类命令经审批放行后，执行前快照命令中提及的路径，误删可从备份恢复。`ccc115eb`

### ✨ 新功能 (New Features)

- **安全中心补齐此前只能手改 JSON 的多项配置与文案澄清** (`app/widgets/cards/settings/security_center_card.py`, `tests/widgets/test_security_center_card.py`): 新增进程资源配额（三项 SpinBox，含单位与 0=不限说明）、备份容量上限编辑 +「立即清理」按钮（值为 0 时禁用并提示）、删除快照占用统计（条数 + 空间）与清空入口（二次确认）、网络外传检测开关。同步澄清多处文案（消除"UI 承诺与行为不符"）：白名单改为「写入白名单（读操作不受此限制）」、黑名单注明「读写均拦截」与「文件名需完全相等（`.env` 不拦 `.env.local`）」、放行前缀说明改为「按词边界匹配；填 `git` 可省常规子命令审批，但 `git rm -rf .` 等破坏性操作仍会确认」、删除豁免补「也不做快照」、进程配额补「仅约束 Bash 与后台命令」、快照补「独立配额 = 备份上限 1/4」、备份上限补「自动清理在启动时执行，改动后需重启；可点按钮立即清理」、系统级工具列表补全（`diskpart`/`bcdedit`）；新增 MCP 工具与 `upload_file`/`webfetch` 的保护边界说明。修复 `_open_path_in_explorer` 缺 mac/linux 分支（此前在非 Windows 平台点「打开目录」完全静默无反应），并消除 `_open_backup_dir` 的重复实现。测试新增 39 例。

- **工作台任务列表视觉优化** (`app/widgets/workbench_panel.py`, `tests/widgets/test_workbench_panel.py`): 任务条目全部改单行省略（复用共享 `_ElidedLabel`，悬浮显示全文），长任务不再换行撑高、把进行中条目挤出首屏；进行中条目加左侧琥珀竖条 + 淡琥珀底强调，扫视焦点明确；头部统计升级为「百分比 · done/total」、进度条 3→4px，完成度一眼可读；pending 圆点弃用按优先级红/黄/绿着色（易误读为出错状态），恒为中性灰；行 tooltip 合一为单气泡（优先级 + 任务全文，避免优先级/内容两个气泡先后弹出）。交互增强：header 整行左键可折叠/展开（不再必须点按钮）；进行中条目置顶为常驻条（支持多条），置顶是额外快照、下方列表保持完整原序且一律普通行样式；置顶容器以淡琥珀底卡 + 左琥珀竖条 + 600 字重与列表视觉区分，避免同任务重复出现的观感；折叠态仍可见执行中任务，折叠高度计算计入常驻条；折叠态推送新任务不再强制展开。任务区测试新增 7 用例（单行省略 / 进行中强调 / 中性圆点 / 折叠可见 / 高度计算 / 整行点击 / 防累积）。

- **斜杠命令卡片置顶 (pin)**(`app/widgets/cards/floating/command_card.py`, `tests/widgets/test_command_card_pin.py` 新增): 命令/技能/智能体条目可置顶，置顶项恒排列表最前并独立成「置顶区」（与下方区域间自动出分隔线），其余排序不变。交互与历史会话卡置顶同范式：悬停条目右侧浮现置顶按钮（`get_icon("置顶")`），已置顶常显、tooltip「置顶/取消置顶」；点击按钮只切换置顶不触发命令执行（QPushButton 子控件自行消费鼠标事件），切换后保持当前搜索条件立即重排。状态持久化到 `app_state.json` 新键 `command_pins`（元素为 `type:name` 复合键，同名跨类型互不影响），不进设置界面、不参与配置同步；置顶集合随每次 `load_items` 从 AppState 进程内缓存读取，多窗口即时一致。

- **权限审批卡作用域三档：当前工具 / 当前轮次 / 当前会话** (`app/widgets/cards/floating/permission_approval_widget.py`, `app/core/engines/ui/engine.py`, `tests/widgets/test_permission_approval_widget.py`): 「记住」由固定两档改为作用域选择器（`CheckableMenu`），选中即显示当前作用域、执行统一走「允许」；**每次审批复位为最小范围（当前工具）**，上次选的会话级豁免不会被下一次请求（可能是另一个工具）继承。danger 档位禁用会话级豁免并在菜单内说明原因。同时移除冗余的 workdir 行，快捷键提示收敛为三项。`f595ebc8`

- **权限风险分级只认不可逆高危** (`app/main_widget.py`, `app/widgets/cards/floating/permission_approval_widget.py`, `tests/widgets/test_permission_approval_widget.py`): 此前把工具注册表 `danger="dangerous"` 直接映射为 danger 档，但该字段语义是「有副作用」（bash / write / edit / read 等 10 个常规工具全是它），导致常规审批一律走 500ms 防误触闸门、且会话级豁免在这些工具上永久不可用。现只认删除类命令这一真正不可逆条件；「有副作用」由来源文案与影响范围表达，不再靠风险档位重复；删除来源单列 `delete` 并计入 warn 档。`992c62ad`

- **命令卡置顶按钮区分已置顶态** (`app/widgets/cards/floating/command_card.py`, `plugins/history-manager/ui/history_card.py`, `app/utils/icon_name_map.py`, `icons/取消置顶.svg` 新增（深浅双色 + qrc + 图标映射）, `tests/widgets/test_command_card_pin.py`): 已置顶改用「pin + 右下划线」图标，与取消置顶面板一致；按钮位置移到快捷键标签左侧（不再遮挡）。命令卡与历史会话卡的构造路径和原地更新路径同步切换。`0650a728`, `44c9ee95`

- **安全中心列表编辑器动态高度与中文 tooltip** (`app/widgets/cards/settings/security_center_card.py`, `app/utils/diff_viewer.py`, `tests/utils/test_tool_payload_preview_styles.py` 新增): `_ListEditorCard` 新增 `on_change` 回调驱动高度自适应；各配置项补齐中文 tooltip；`diff_viewer` 工具参数预览 CSS 类名统一为语义化命名（`.field-row` / `.field-key` / `.field-badge` / `.field-preview` / `.field-empty`）并加样式回归测试。`872790dc`, `30ceef55`, `c482973b`

---

### 🆕 重新发布 #2 增量（自 v0.6.3 首发起）

基于上次发布 `v0.6.3` 的增量变更 | 提交数：5 · 文件变更：17 · +1296/-52 | 贡献者：mading

#### ✨ 新功能 (New Features)

- **assistant_hub 三缺陷修复（工具档位 session_id + 身份链路贯穿 + 头像快照）** (`app/core/conversation/agent.py`, `app/core/engines/gateway/engine.py`, `app/core/engines/ui/engine.py`, `plugins/assistant_hub/assistant_manager.py`, `tests/plugins/assistant_hub/test_identity_cache_invalidation.py` 新增): 三处同源根因——临时助手身份未贯穿消息发送链路。①工具档位补 `session_id`：临时助手 `drifox_paste/截图_0922_141225.png` 等自定义工具未生效是因为 `assistant_tools` 注册链路断链，注入工具时缺 `session_id` 致工具档位判定失败；②历史切换/撤回重发丢临时助手身份：身份透传仅覆盖首发场景，切历史会话/撤销重发路径未带上临时助手 id，导致回滚后身份回退到全局默认；③头像不刷新：身份快照写入点不全，`refresh_identity` 缺失按需触发。`45c230eb`

- **MessageCard 新增 refresh_identity 按需更新身份** (`app/main_widget.py`, `app/widgets/message_card.py`, `tests/widgets/test_message_card_refresh_identity.py` 新增): 头像与身份名称偶发「刷新前旧身份/刷新后新身份」漂移，原因是临时助手 id 写入后未触发卡片重投影。现新增 `refresh_identity()` 公开方法，宿主在身份变更时主动调用一次，按需重读助手档案并刷新 IdentityHeader；测试覆盖「未持有临时助手 id」「切换 id 前/后」「已销毁卡片」三类边界。`88ddd403`

- **MessageBubble 提取用户/助手消息气泡（对比度保证）** (`app/widgets/message_card.py`, `app/widgets/modules/chat_area_module.py`, `app/widgets/modules/message_bubble.py` 新增): 把 MessageCard 中用户/助手两条渲染支路抽到独立 `MessageBubble` 模块，气泡与卡片结构解耦；新增 `contrast_assured` 主题自适应色板（深浅主题下文字/背景对比度 ≥4.5），解决部分主题下气泡文字几乎不可见的问题。`f8486d1f`

- **TabHoverSyncHost 收敛标签按钮 hover 状态防残留** (`app/widgets/custom_title_bar.py`, `app/widgets/message_card.py`, `tests/widgets/test_welcome_card_tab_bar.py` 新增, `tests/debug/verify_welcome_tab_hover_fix.py` 新增): 自定义标题栏与欢迎卡 tab 按钮 hover 状态偶发残留（鼠标移开后按钮仍保持高亮），根因是多 hover 源各自持信号连接、`enter/leave` 事件错位时无人复位。新增 `TabHoverSyncHost` 作为单一真源统一 enter/leave 节拍，强制同一时刻只有一个按钮持 hover 态。`abd5df42`

#### 🧪 测试 (Tests)

- **命令卡 hover 跳格与高度公式回归** (`app/widgets/cards/floating/command_card.py`, `tests/widgets/test_command_card_divider.py` 新增, `tests/widgets/test_command_card_hover_edge_slot.py` 新增, `tests/debug/verify_edge_slot_fix.py` 新增): 命令卡片 `_apply_list_height` 高度公式 `visible*36 + divider_count*1` 把视口外分隔线计入预算，导致底部 1~3px 半行 item 漏出，鼠标扫过触发 enterEvent→hover 选中→`_scroll_to_item` 滚 35px 跳格。现新增 `_natural_height_for(visible)` 按「第 N 个 item 槽结束 y」精确计算；虚拟布局未就绪时退回旧公式兜底。回归测试 9 例覆盖：9 项 2 区/16 项 4 区/带分隔线/视口底裁切场景。`015e82d2`

### 🆕 重新发布 #3 增量（自 v0.6.3 重新发布 #2 起）

基于上次发布 `v0.6.3 (重新发布 #2)` 的增量变更 | 提交数：22 · 文件变更：94 · +6081/-1193 | 贡献者：dingma, drifox-bot, mading

#### ✨ 新功能 (New Features)

- **system-transports 插件：openai_chat transport 上线 + transports/stream_sinks 组件注册** (`plugins/system-transports/`, `plugins/system-transports/transports/openai_chat.py` 新增, `app/plugins/kernel.py`, `app/plugins/registries/*`): chat/completions 流量从 chat_worker 内置路径重构为 transport+sink 插件架构。① 新增 `StreamEvent` 与 `StreamEventSink` 契约（`plugins/system-transports/sinks/_contract.py` 等）；② 注册表新增 `transports` / `stream_sinks` 两种 component 类型；③ 内置 `openai_chat` transport 把 SDK chunk → `StreamEvent` 转换封装在插件内，chat_worker 改为消费事件的薄编排层。同时为 gemini-oauth 新增 `system-transports/gemini_codeassist` 配套 transport，承接 CodeAssist 协议的 `codeassist_get_operation` LRO 轮询与多行 SSE 解析。`a4cc314c` `09b29bea` `798aa294`

- **chat/completions 路由迁移到 transport+sink 插件** (`app/core/workers/chat_worker.py`, `app/core/conversation/backend.py`, `plugins/system-transports/`, `tests/core/test_chat_worker_*.py` 新增): 旧版 `chat_worker._process_response` 577 行编排 + `_build_api_request_kwargs` 160 行构造逻辑下放到 transport + sink；worker 收敛为三层分派（adapter transport → responses 原生 → registry 默认 transport）+ 重试/自愈/取消/连接池/`max_tokens` 钳制注入。o1/o3 流式硬编码改为 transport 声明式 `supports_streaming_for`，流式契约异常下沉到 sink 契约层。`a6946c9f` `5d688919`

- **transport 缓存跨热重载修复（连接池混用致流式中断）** (`plugins/system-transports/transports/openai_chat.py`, `app/plugins/kernel.py`): transport 在跨热重载时缓存的 OpenAI client 与新注册 transport 实例错配，导致连接池中旧 client 流被复用、新 SDK 路径下解析失败。现改为按 transport id 重载时强制重建 client + `cap_max_tokens` 在 `create_stream` 入参钳制，防止共享实例下 max_tokens 漂移到下一个请求。`5d688919` `038eb5ac`

- **per-request 注入 + create_stream max_tokens 钳制** (`plugins/system-transports/transports/openai_chat.py`, `app/core/workers/chat_worker.py`): OpenAI SDK 共享 client 时多个请求共用 headers/timeout 等参数会互相覆盖。现改为每次请求构造独立 `client._prepare_options` 副本并随请求释放；`cap_max_tokens` 在 `create_stream` 入参处统一钳制，与请求级 `extra_body` 合并而非覆盖。`038eb5ac`

- **OpenAIChatTransport usage 事件携带 `prompt_tokens_details`（缓存命中可观测）** (`plugins/system-transports/transports/openai_chat.py`, `app/core/workers/chat_worker.py`, `tests/plugins/system_transports/test_openai_chat_transport_usage.py` 新增): usage 事件补齐 `prompt_tokens_details.cached_tokens`，sink 与 SubAgentCompact 统计面板可直接读出缓存命中量；新增 cache 字段后按钮行为（SubAgentCompact 折叠状态）回归测试覆盖。`c9323255`

- **transport 契约收敛：流式声明 + 签名漂移 + sink 配对** (`plugins/system-transports/`, `tests/plugins/system_transports/`): transport `supports_streaming=False`（o1/o3）经实测未兑现 — SDK 显式传 `stream=False` 时返回 `ChatCompletion` 单对象（pydantic BaseModel 可 `iter()` 产 `("id", value)` 键值元组），旧 `to_events` 仅解析 chunk 流 → sink 访问 `ev.type` 触发 `AttributeError`。修复：transport `to_events` 入口判断非流式 response 归一为 `[content_delta 全文, usage, finish]` 三事件，sink 零改动；并补 `sink_id` 配对校验（transport 声明的 sink_id 未注册时提前告警，commit `805aa737`）。`805aa737`

- **Google OAuth2 PKCE 客户端（Gemini Code Assist 接入 Phase A）** (`plugins/gemini-oauth/google_auth.py` 新增, `plugins/gemini-oauth/codeassist.py` 新增, `tests/plugins/test_gemini_oauth_codeassist.py` 新增, `tests/plugins/test_gemini_oauth_login_flow.py` 新增): OAuth2 PKCE 全链路 — `google_auth.py` 处理登录与 token 刷新，`codeassist.py` serializer 做内部消息 ↔ Code Assist 格式双向映射；含 Code Assist 协议 SSE 适配、`codeassist_get_operation` LRO 轮询、transport 请求构造（generation config 映射 + 请求体组装）、多行 SSE data 块解析修复。`6560bc0c` `41fec6cb`

- **Code Assist 项目处理 + 用户自定义 GCP 项目** (`plugins/gemini-oauth/`, `app/widgets/cards/settings/provider_edit_card.py`): `bd4fee98` 新增 Google OAuth2 client 项目列表功能 + onboarding 流程强化；`8b9edfa9` 允许用户自定义 GCP 项目 + 新增 SVG 图标；`41fec6cb` 同步重构 `ProviderEditCard` 简化 API key 处理 + 按钮可见性逻辑。`8b9edfa9` `bd4fee98` `41fec6cb`

- **OpenCode Zen provider 默认模型升级 + 旧配置迁移** (`app/core/providers/*`, `tests/core/test_opencode_zen_default_model_migration.py` 新增, `tests/core/test_provider_config_consistency.py` 新增): 升级 OpenCode Zen 默认模型；新增迁移逻辑保证用户已选模型不受全局默认值变更影响；含 provider 配置一致性测试。`c7cbd9a5`

- **团队胶囊色稳定化（md5 哈希）** (`app/widgets/cards/team/team_capsule.py`, `app/widgets/cards/team/team_header.py`, `tests/widgets/test_team_capsule_color.py` 新增, `tests/widgets/test_team_header_context_menu.py` 新增): 团队胶囊颜色此前依赖随机种子或会话序，重启后会变化。现改为对 `team_id + member_id` 取 md5 前 6 位映射到色板，颜色跨会话稳定；团队 header 右键菜单功能补回归测试。`a374d76b`

- **记忆汇编预算管理 + topic 处理** (`app/core/memory/compiler.py`, `tests/core/test_memory_compiler_budget.py` 新增): 记忆编译器新增预算管理（单次编译输出 token 上限）与 topic 维度处理；超预算按重要度截断而非简单抛错。`f4b40f3a`

- **批次槽位 gap 高度守恒 + 多卡批次回收回归** (`app/widgets/cards/floating/batch_card.py`, `tests/widgets/test_batch_slot_gap_height.py` 新增, `tests/widgets/test_multi_card_batch_recycling.py` 新增): 批次卡多卡布局时 gap 区域会被虚拟化误判，导致上滚加载后高度跳变。现为每个槽位守恒 `gap_top + item + gap_bottom`，虚拟化回收时按槽位而非整体高度；新增 9 例回归测试。`efcf2bb8`

- **CodeWebViewer 复制行为修复 + 选中状态** (`app/widgets/cards/code_web_viewer.py`, `tests/widgets/test_code_web_viewer_copy.py` 新增): 复制按钮偶发复制空文本，根因是 `QTextEdit.copy()` 在无选区时静默返回；现显式检测选区长度并提示用户。`f37fcab7`

#### 🐛 问题修复 (Bug Fixes)

- **CardManager.get_all_windows 恢复（修复 browser 插件拦截打开 AttributeError）** (`app/widgets/card_manager.py`, `tests/widgets/test_card_manager_get_all_windows.py` 新增): 此前某次重构把 `get_all_windows` 删除，导致 browser 插件拦截打开路径调用此方法抛 `AttributeError`；现恢复方法并加边界测试（空窗口列表、单一窗口、多窗口三类）。`65fb101f`

- **懒加载畸变修复：T42 占位守恒钉死卡片高度后解除缺失** (`app/widgets/cards/floating/batch_card.py`, `app/widgets/cards/loading_card.py`, `app/widgets/cards/viewer_height_reporter.py`, `tests/widgets/test_*.py` 新增): T42 懒加载占位卡钉死高度后解除时机错误，viewer 高度上报只改 viewer 导致差值被压给页脚拉伸成竖条；pin/unpin 双出口解除（pin 解除路径与 unpin 解除路径分别校验）+ 回归测试覆盖三处出口。`3d14b60a`

- **transport 契约缺陷闭环（sink 配对 + 流式声明兑现）** (`plugins/system-transports/`): 见上文"transport 契约收敛"段。`805aa737`

#### ♻️ 代码重构 (Refactoring)

- **流式契约异常下沉到 stream_sink 契约层** (`plugins/system-transports/sinks/_contract.py`, `plugins/system-transports/transports/openai_chat.py`): 此前 transport 内抛 SDK 异常（`openai.APIError` 等）需在 worker 侧逐个 try/except；现下沉为 sink 契约层的 `StreamSinkError`，transport 转为产出 `error` 事件，worker 只关心事件流。`5d688919`

- **chat/completions 路由迁移到 transport+sink 插件** (`app/core/workers/chat_worker.py`, `app/core/conversation/backend.py`): 见上文"路由迁移"段。`a6946c9f`

#### 🎨 样式改进 (Style)

- **ruff format 落地（transport per-request injection 改动）** (`plugins/system-transports/transports/openai_chat.py`, `app/core/workers/chat_worker.py`): 应用项目级 ruff format，per-request 注入代码段行宽/import 顺序/类型注解对齐到仓库统一风格。`dec22b81`

#### 🔧 其他 (Chores & Build)

- **marketplace 插件清单自动再生（×2）** (`marketplace/plugins/index.json`, `marketplace/plugins/manifest.json`): `[skip ci]` 标记，bot 按 `plugins/*/.drifox-plugin/plugin.json` 自动聚合产物；本次因新增 system-transports + gemini-oauth 改动触发生成。`4087252d` `6589c71f`

### 🆕 重新发布 #4 增量（自 v0.6.3 重新发布 #3 起）

基于上次发布 `v0.6.3 (重新发布 #3)` 的增量变更 | 提交数：1 · 文件变更：1 · +3/-0 | 贡献者：mading

#### 🐛 问题修复 (Bug Fixes)

- **打包补收 app.plugins.sdk 隐藏导入（修复传输器未注册报错）** (`build.py`): 插件源文件由 PyInstaller 运行时动态加载，其依赖不被静态分析收集；`app/plugins/sdk.py` 仅被插件 import、主代码零静态引用，漏打导致打包版 `system-transports` / `system-stream-sinks` 加载失败，发起对话报「未注册 chat/completions 传输器」。现加入 `_hidden_imports`。`346a438d`

---

## [v0.6.2] - 2026-09-17 (重新发布 #3)

自上一版本以来的变更 | 累计提交数：83 · 累计文件变更：421 · 累计 +18186/-5846 | 累计贡献者：dingma, drifox-bot, mading

### ✨ 新功能 (New Features)

- **消息身份系统** (`app/widgets/modules/identity_header.py`, `app/core/message_identity.py`, `app/core/message_content.py`, `tests/core/test_message_identity.py`, `tests/widgets/test_identity_header.py` 新增): 消息卡头部新增 `IdentityHeader` 显示身份头像 + 名称，支持源消息（`source_message`）引用关系；时间戳走 `FontConfig.RESOLVE` 渲染，加密模式同明文模式字体；用户头像 `Path` 对象直接传入，撤销恢复预取 `_extract_undo_input_meta` 同步落 `_raw_input_text` / `_input_attachments`，免 `card._message_index` 过期查空。`ea6973b0`, `e8e14400`, `f8ceaf41`, `b2ee6076`

- **消息卡渲染优化与头像高质量降采样** (`app/widgets/message_card.py`, `app/utils/ui_helpers.py`, `app/widgets/modules/identity_header.py`): 移除彩虹渐变插值与冗余颜色分配降 paint cost；头像先放大再用 Pillow `LANCZOS` 高质量降采样至目标尺寸，体积上调增强细节保留；图片附件预览上移到底部按钮行之上；MessageCard 会话分支功能落地。`03a6428e`, `914b778e`, `cc1cab26`, `0845651d`, `a3e87538`, `29688baa`

- **消息卡页脚统计与吞吐/速度指标** (`app/widgets/message_card.py`, `app/plugins/registries/ui_plugin_registry.py`, `plugins/agent_trace/ui/__init__.py`, `app/widgets/cards/settings/secret_mode_card.py`, `tests/widgets/test_message_card_live_gen_s.py`, `tests/widgets/test_message_card_meta_deleted.py`, `tests/widgets/test_secret_mode_card_theme_refresh.py`, `tests/plugins/test_agent_trace_footer_tps.py` 新增): 新增 `FooterStatInfo` / `FooterActionInfo` 数据契约，UIPluginRegistry 注册表透出页脚统计与动作；`MessageCard` 页脚动态显示吞吐/速度/总用时三档胶囊，`live_gen_s` 仅累加 0~2s 内的相邻 chunk 间隔（旧墙钟会把 10s 工具等待吞掉算入分母）；流式期吞吐走墙钟而非累加值；`SecretModeSettingCard` 主题切换广播 `refresh_style`；`agent_trace` 插件落地会话内/全会话两档平均吞吐；首问回答右侧推荐按钮按下不再走同步阻塞。`08d7c368`, `6ba7ff0e`, `22b098cd`, `42e30ec9`

- **sender 销毁竞态下的延迟 emit 反 AV 防护** (`app/widgets/message_card.py`, `tests/widgets/test_js_action_deferred.py` 新增): JS 动作触发时若 sender 已销毁仍直接 `emit` 会撞 `QtCore.pyd+0x14765A` `call qword ptr [rdx]`（崩族⑤根因）。新增延迟 emit 队列收集待投递信号，sender 存活校验后批量派发；新增 6 用例覆盖 sender 在 push 前/中/后析构三种时序。`2499baff`

- **崩溃通知启动期开关** (`app/core/crash_handler.py`, `app/widgets/cards/settings/llm_settings_card.py`, `tests/core/test_crash_handler.py`): 新增「崩溃通知」设置项（默认开启），下次启动时 InfoBar 弹窗可勾选「后续不再显示」落配置，下次启动不再打扰。`6c4fabf1`

- **底部工具栏布局收紧** (`app/widgets/modules/bottom_toolbar_module.py`): 工具权限按钮 `contentsMargins (6,0,6,0)→(3,0,3,0)`、工具栏胶囊 `(6,2,6,2)→(3,1,3,1)`、间距 `4→2`，为推荐问题按钮与右侧胶囊让出横向空间。`366bdcd7`

- **欢迎卡热更新改进 + 旧 git worktree 记录自清** (`app/main_widget.py`, `app/core/chat_session.py`, `tests/widgets/test_welcome_card_tab_bar.py`, `tests/core/test_stale_worktree_prune.py` 新增, `tests/plugins/test_input_button_hot_reload.py` 新增): 欢迎卡热刷新时正确重建 tab；worker / engine 工具间透传 `_raw_input_text` / `_input_attachments`，mention/路径组装以空格分隔，normalize 白名单补 `[`；输入按钮热重载回归；历史 git worktree 记录按 mtime 过期自清，避免堆积。`1ba51275`, `934204e9`

### 🔧 其他 (Chores & Build)

- **软件界面截图更新** (`images/软件界面.png`): 替换为最新界面截图。`550b5c41`

- **版本号升级到 v0.6.2** (`pyproject.toml`, `app/utils/config.py`, `dist/installer.iss`, `README.md`): `0.6.1` → `0.6.2`。

### ✨ 新功能 (New Features) — 重新发布增量

- **agent_trace 三态宽度模式 + 交互增强** (`app/widgets/message_card.py`, `plugins/agent_trace/README.md`, `plugins/agent_trace/ui/detail_panel.py`, `plugins/agent_trace/ui/timeline_panel.py`, `plugins/agent_trace/ui/trace_card.py`, `plugins/agent_trace/ui/trace_collector.py`, `plugins/agent_trace/ui/trace_models.py`, `plugins/agent_trace/ui/turn_list_widget.py`, `uv.lock`): 时间线新增 Token 宽度模式（条带宽度 ∝ token 占比），与 Duration 互斥。`01441e84`

- **消息级分支落地 + agent_trace 占位增强** (`app/core/message_content.py`, `app/main_widget.py`, `plugins/agent_trace/ui/trace_card.py`, `plugins/agent_trace/ui/trace_collector.py`, `plugins/agent_trace/ui/turn_list_widget.py`): 消息级分支实现，agent_trace 增强占位处理。`fd2449c5`

- **右键菜单分支能力增强** (`plugins/agent_trace/README.md`): 右键菜单分支能力完善。`69765f10`

---

### ✨ 新功能 (New Features) — 重新发布增量 #3

#### 上下文管理 tier cascade 化

- **上下文 tier cascade 骨架 — 契约 + ContextView + prune 迁移 + 预算解析器** (`app/plugins/contracts/context_policy.py`, `app/plugins/registries/context_policy_registry.py`, `app/core/context/view.py`, `app/core/context/pipeline.py`, `app/core/context/budget.py`, `app/core/context/prune.py`, `plugins/system-context/` 新增): 把硬编码在内核的上下文管理逻辑抽成插件槽位，遵循 Claude Code / Anthropic context editing 的分层降级范式。新增 `ContextView` 投影对象与 `ContextPipeline` 编排器，三个 stage（`ingest` 允许落盘副作用 / `send` / `ui` 禁止副作用）共用同一条降级链；8 个内置 tier 按 order 10-80 由轻到重执行（图片剥离 / 重复结果去重 / 工具结果截断 / 长结果落盘 / 参数截断 / 旧输出摘要化 / 尾保留 / LLM 摘要），每层自带 trigger 声明。编排三条规则：达标即停（used <= target 立刻 break）、分层熔断（连续 2 次无收益跳过该层）、异常隔离（tier 抛错记录并跳过，不阻断发送）。插件可注册/覆盖/插入任意层，同 order 后注册者生效；阈值统一由 `system-context` 插件 config_schema 承载（环境变量→存储→默认三级链）。既有 `prune_tool_result` / `ToolResultPersister` / `HistoryCompactor` 对外 API 零变化。
- **新增 ContextView 投影对象与 TierStat** (`app/core/context/view.py`): `ContextView` 暴露 `used_tokens` / `target_tokens` / `budget` / `tool_count` / `image_count` / `persisted_count` / `summarized_count` 等运行时指标；`TierStat` 记录每层命中次数、累计缩减 token、失败次数；为 `pipeline.run` 编排与 UI 状态卡供数据来源。
- **ContextPipeline 编排器 + ContextPolicyRegistry + 内置 tier 10/20/30** (`app/core/context/pipeline.py`, `app/plugins/registries/context_policy_registry.py`): `ContextPipeline.run(messages, ctx)` 按 target 迭代所有启用的 tier，达标即停；`ContextPolicyRegistry` 单例管理 tier 注册 / 启停 / 顺序；tier 10 图片剥离、tier 20 重复结果去重、tier 30 工具结果截断先行落地。
- **内置 tier 40/50/60（落盘 / 参数截断 / 旧输出摘要化）+ chat_worker 走 ingest 入口** (`app/core/context/pipeline.py`, `app/core/workers/chat_worker.py`): tier 40 长结果落盘复用既有 `ToolResultPersister`（session 维度），tier 50 工具入参超长截断，tier 60 旧输出按 character/token 比摘要化；`chat_worker` 在调用前先走 `pipeline.ingest_tool_results(messages)` 触发落盘侧效，`send` / `ui` stage 走只读 `project_for_send` / `project_for_ui`。
- **system-context 系统插件承载 8 tier + 预算解析器，loader/热重载/探测谓词接线** (`plugins/system-context/context_tiers/*.py`, `plugins/system-context/budget_resolvers/*.py`, `plugins/system-context/plugin.json`, `plugins/system-context/config_schema.json`): 系统插件注册全部内置 tier 与一个内置预算解析器；`runtime_component_loader` 接入 `context_tiers` / `budget_resolvers` 两类组件细项开关。
- **system-context 加特性开关（截断/落盘可关），细项开关支持 context_tiers/budget_resolvers，清走已迁出的配置项** (`plugins/system-context/plugin.json`, `plugins/system-context/config_schema.json`): `enable_tool_prune` / `enable_tool_offload` 由细项开关替代；插件主配置可独立关闭截断或落盘整链路；清理从主程序 config 迁出的旧 key。
- **大模型设置新增「上下文」页（tier 逐项开关 + 描述），细项枚举读 tier 的 label/order** (`app/widgets/cards/settings/context_settings_card.py` 新增, `plugins/system-context/`): 新建 `ContextSettingsCard` 加载 `system-context` 插件 `config_schema`，渲染 tier 列表开关（label + 描述 + 启用勾选），顺序动态来自注册表；启用链路经 `_is_item_enabled` 过滤，未启用 tier 不注册。
- **新增「上下文」图标（暗/亮双版本）+ 上下文页图标引用** (`app/resources/icons/context.svg`, `app/resources/icons/context_light.svg` 新增, `app/widgets/cards/settings/llm_settings_card.py`): 双版本图标匹配深浅主题，浅色版单独绘制避免深底深图标。
- **编译「上下文」图标进资源 + tools/compile_qrc.py 补 pyrcc5 缺失（用 PyQt5.pyrcc_main）** (`tools/compile_qrc.py`, `app/resources/resources.qrc`): 改用 PyQt5 自带 `pyrcc_main` 而非 `pyrcc5` 可执行，避免 PyQt5-5.15 起 wheel 不再带 `pyrcc5` 报错。
- **上下文管理插件补全描述，组件细项展示 label/说明** (`plugins/system-context/plugin.json`, `app/widgets/cards/settings/plugin_components_card.py`): `description` 改为「见用户插件 context-compaction」并补全 8 tier 描述；`PluginComponentsCard` 透出 tier 的 `label` / `description` 到设置页。
- **update system-context plugin description and version; refactor tool pruning and offloading logic** (`plugins/system-context/`): 系统插件描述与版本更新，工具裁剪/落盘内聚。

#### 会话分享 HTML 走 EdgeOne 匿名部署实现在线渲染

- **会话分享 HTML 走 EdgeOne 匿名部署实现在线渲染** (`app/gateway/utils/edgeone_deployer.py` 新增, `app/widgets/cards/floating/share_card.py`, `tests/gateway/test_edgeone_deployer.py` 新增, `tests/widgets/test_share_card_html_deploy.py` 新增): 分享卡片选择 HTML 格式时，「生成链接」按钮改为「🌐 发布网页」，走 EdgeOne Makers 匿名部署得到可在线渲染的站点链接（HTML 被浏览器正常解析，不再像 旧版账户服务 raw 那样显示源码或被内容机审拦截）。零配置：申请临时凭证 → COS 签名上传 → 创建部署 → 轮询结果，全流程在后台 QThread 执行，UI 不冻结。链接 30 分钟内有效（EdgeOne 匿名部署的产品设计），InfoBar 明确提示；部署失败时本地 HTML 仍保留在 `~/.drifox/share/sessions/`。JSON / Markdown 格式继续走原 旧版账户服务 链路，行为不变。

#### 虚拟滚动增强

- **enhance batch management logic for virtual scrolling; refine restoration and protection mechanisms** (`app/widgets/cards/chat_view/`, `tests/widgets/test_virtual_scrolling_*.py`): 虚拟滚动批次管理逻辑增强，restoration 与保护机制精细化，路径/高度回落场景下关闭虚拟滚动以避免视觉漂移。
- **resolve virtual scrolling滚动滚滾 issues causing height collapse and scroll drift** (`app/widgets/cards/chat_view/`, `tests/widgets/test_virtual_scrolling_*.py`): 修虚拟滚动在切快速滚动时的高度坍缩与滚动漂移。
- **视口回收跳过未渲染批次，消除占位高度失真引发的滚动跳动** (`app/widgets/cards/chat_view/`, `tests/widgets/test_virtual_scrolling_*.py`): 视口回收时跳过未渲染批次，避免占位高度失真引发的滚动跳动。
- **滚动停顿后视口内占位批次同步重建，不再叠加 500ms 防抖等待** (`app/widgets/cards/chat_view/`, `tests/widgets/test_virtual_scrolling_*.py`): 滚动停顿后视口内占位批次同步重建，删除叠加的 500ms 防抖等待以缩短恢复延迟。

#### agent_trace 统计页记录模型名，字符统计含思考内容

- **agent_trace 统计页记录模型名，字符统计含思考内容** (`plugins/agent_trace/ui/detail_panel.py`, `plugins/agent_trace/ui/trace_collector.py`, `plugins/agent_trace/ui/trace_models.py`, `tests/plugins/test_agent_trace_model_name.py` 新增): detail 面板记录每轮所用模型名到会话内；字符统计含 `<think>...</think>` 思考块，与实际渲染一致。

#### 插件弹窗与扩展点

- **footer_action role 分流 + register_window 插件独立弹窗（左侧栏入口与右键弹出）** (`app/plugins/contracts/`, `app/plugins/registries/ui_plugin_registry.py`, `app/widgets/cards/`, `tests/plugins/test_register_window.py` 新增): `register_window` 扩展点上线，插件可注册独立弹窗：壳复用 `FramelessWindow` + `CustomTitleBar`，自动入左侧自定义插件栏点击开/关切换、右键菜单「弹出」重开；`footer_action` 扩展点 `role` 参数 `"assistant"|"user"|"both"`，`user` / `both` 渲染在用户气泡底部操作行且位于内置按钮左侧。
- **register_window 支持 group 覆盖左侧栏分组（system 常驻 / custom 自定义）** (`app/plugins/contracts/`, `app/plugins/registries/ui_plugin_registry.py`, `app/widgets/cards/`): `group` 参数 `"system"|"custom"` 覆盖左侧栏分组（常驻区/自定义折叠区，默认跟随插件归属）。
- **新增 ui-slots-demo 示例插件（独立弹窗 + 消息卡片按钮/信息注入四类扩展点演示）** (`plugins/ui-slots-demo/` 新增): 示例插件展示独立弹窗与四类扩展点接入，演示 `register_window` / `register_footer_action` / `register_message_factory` / `register_input_button` 的标准调用方式。
- **修复: 插件卡弹出独立窗口补激活路径（完整 context provider + show_card + 主题级联）** (`app/plugins/registries/ui_plugin_registry.py`, `app/widgets/cards/plugin_window_card.py`, `tests/plugins/test_plugin_window_activation.py` 新增): `show_card` 调用补完整 context provider；主题级联广播同步透传到独立弹窗；幂等检查避免重复弹出。

### 🐛 问题修复 (Bug Fixes) — 重新发布增量 #3

#### 崩族收敛

- **修复退出期运行中 QThread 被级联 delete 的 qFatal 闪退（族①）** (`app/core/thread_guard.py`, `app/core/executor.py`, `app/main_widget.py`, `tests/core/test_thread_guard_finalize.py` 新增): T1 主战场崩族①根因——`thread_guard.py` anchor 退出期级联析构 × `executor.py` finalize 超时放生；anchor 退出阶段级联 `deleteLater` 所有运行中 QThread 会撞 `QThread: Destroyed while thread is still running` qFatal。修复：`thread_guard.finalize()` 改为先发 quit 事件 → 等待 `finished` → 超时再 `wait(timeout)` → 仍未结束则标记放弃但不 delete 存活线程；`executor` finalize 给 `wait_for_idle(timeout_ms)` 加递增退避并尊重外部放弃。流式中关窗不再 qFatal。

#### 上下文 tier 链路修复

- **tool_prune(order 20) 必须排在 tool_dedupe(order 30) 之前** (`app/core/context/pipeline.py`, `plugins/system-context/context_tiers/`): 去重后达标 break 会跳过截断致超长结果全文进上下文。调整 order：截断 20 → 去重 30 → 落盘 40 → 参数截断 50 → 摘要化 80；调整后跑通 `test_pipeline_dedupe_after_prune.py`。
- **tool_offload 按 session 隔离落盘、插件阈值直达 persister，order 提至 15 先于截断** (`plugins/system-context/context_tiers/tool_offload.py`, `app/core/context/persister.py`, `plugins/system-context/plugin.json`): 落盘维度由全局改为 per-session，避免多会话同时写入串扰；插件 config_schema 阈值直达 `persister` 不再主程序映射；order 从 40 提至 15 在截断前抢先落盘。

#### 分享 HTML

- **分享 HTML 样式主题化并修复侧栏导航乱飞** (`app/widgets/cards/floating/share_card.py`, `tests/widgets/test_share_card_html_deploy.py`): 分享导出的 HTML 此前只从主题取 9 个色值，其余颜色（标题、加粗、表头、行内代码、代码块底色、工具块、侧栏高亮）全部硬编码为深色主题假设，导致浅色主题下出现白底白字、标题与表头不可见。现全部改为引用主题 token（`user_card_*` / `assistant_card_*` / `syntax_*` / `card_bg_dim` / `divider_color` 等），深浅主题各自正确。同时对齐 in-app 观感：用户卡用 `user_card_bg` 蓝底、助手卡用 `assistant_card_bg` 暖底（此前两者同色仅靠左边框区分）；代码块接入 `codehilite` + pygments，亮色走 `friendly`、深色走 `dracula`，与 in-app 同一对风格。 滚动时左侧导航高亮来回跳的根因是 `IntersectionObserver` 回调只拿到状态发生变化的 `entries`，取「最靠上的可见项」实为残缺集合的结果。改为按 DOM 顺序全量比较 `getBoundingClientRect()`（基准线取视口上方 15%），并用 rAF 节流；同时新增侧栏自动跟随——高亮项滚出侧栏可视区时同步滚动 `sidebar.scrollTop`。实测 10 个滚动位置高亮序列单调递增（0→2→5→7→17→21），零回退。
- **分享 HTML 窄屏下侧栏消失、正文被压窄** (`app/widgets/cards/floating/share_card.py`, `tests/widgets/test_share_card_html_deploy.py`): CSS 视口宽度 ≤760px 时（窄窗口或浏览器放大），原断点把 `.sidebar` 置为 `position: static`，滚动越过之后左侧导航永久消失、正文撑满全宽，用户感知为「滚动到一半消息突然占满屏幕、左边列表没了」；同时 `.layout` 转 column 后仍是 `align-items: flex-start`，正文被压到侧栏宽度（实测仅 230px）。现窄屏改为导航贴顶常驻的横向滚动条（`sticky` + `overflow-x`，隐藏摘要行），`.layout` 改 `align-items: stretch` 且 `.main` 宽 100%；JS 侧栏跟随同步支持 `scrollLeft`。实测 600 / 740 / 1280 三种宽度下侧栏全程可见（0/11 不可见），窄屏正文恢复满宽（529/669），宽屏布局不变。

#### 虚拟滚动

- **ensure minimum batch size of 1 for virtual buffer to prevent unloading of protected batches** (`app/widgets/cards/chat_view/`): 受保护批次最小保留 1，禁止清空。
- **resolve virtual scrolling滚动滚滾 issues causing height collapse and scroll drift** (`app/widgets/cards/chat_view/`): 同「虚拟滚动增强」节。

#### 插件扩展点

- **builtin_commands 兼容垫片，修复市场插件 UI 加载失败** (`app/plugins/registries/builtin_commands.py`, `plugins/system-context/`, `tests/plugins/test_builtin_commands_shim.py` 新增): 重构后 `builtin_commands` 路径变更，市场插件直接 `import` 失败；新增兼容垫片，旧 `from app.core.builtin_commands import X` 自动重定向到新位置。
- **代码框按钮信号转发改直连，修复卡片回收后点击闪退** (`app/widgets/message_card.py`, `tests/widgets/test_code_block_button_signal.py` 新增): 代码块按钮 `clicked` 信号原经 `viewer.click_signal → card.forward` 中转，卡片被 `DeferredTaskQueue` 回收后中转对象失效；改为代码块直接 `connect` 到 `card.slot`，绕过中转链。
- **插件弹窗内容页不再覆盖标题栏 + 左侧栏菜单项改「弹出」并加图标** (`app/widgets/cards/plugin_window_card.py`, `app/widgets/sidebar.py`): 内容页 `setContentsMargins` 修正，不压标题栏；左侧栏菜单项动作改为「弹出」语义、icon 复用插件主图标。
- **插件卡弹出独立窗口补激活路径（完整 context provider + show_card + 主题级联）** (`app/plugins/registries/ui_plugin_registry.py`, `app/widgets/cards/plugin_window_card.py`, `tests/plugins/test_plugin_window_activation.py` 新增): 同「插件弹窗与扩展点」节。
- **codebuddy 守护线程退出期网络竞态（预热 + 退出信标 + 测试禁用开关）** (`app/core/codebuddy.py`, `tests/core/test_codebuddy_shutdown.py` 新增): 退出期网络回调可能落到已销毁对象；加预热减少冷启动冲撞 + 退出信标使回调早返回 + 测试用 `DRIFOX_DISABLE_CODEBUDDY=1` 关闭。

### ♻️ 代码重构 (Refactoring) — 重新发布增量 #3

#### app/core 子包化（10 项）

- **对话管线五件归入 app/core/conversation 子包** (`app/core/conversation/` 新增, `app/core/chat_session.py`, `app/core/engine.py`, `app/core/workers/`): `chat_session` / `engine` / `worker` 三件为主体的对话管线代码集中归 `conversation/`，公开路径保持向后兼容 re-export。
- **宿主服务归入 services 子包** (`app/core/services/` 新增): 散落的宿主服务聚合为 `services`。
- **构建命令钩子域归组 hooks/commands 子包** (`app/core/hooks/`, `app/core/commands/` 新增): hook 管理与命令注册按域划分子包，hook_manager / hook_spec 注册按操作类划分。
- **工具执行域六文件归入 app/core/tools 子包** (`app/core/tools/` 新增): 工具执行上下文 / 调度 / 运行器归 `tools`。
- **context 域散文件归入 app/core/context 子包** (`app/core/context/` 新增): 上下文管理一切散文件集中归 `context/`。
- **13 个横切小件归入 app/core/infra 子包** (`app/core/infra/` 新增): 13 个不到子包体量的小件集中归 `infra`，包括路径工具、异常类、单例基类等。
- **模型元数据与配置同步归入 modelmeta/sync 子包** (`app/core/modelmeta/`, `app/core/sync/` 新增): 模型元数据拉取与同步逻辑独立子包。
- **team_manager 归入 app/core/team 子包** (`app/core/team/` 新增): 团队管理独立子包。

#### 上下文 tier 内聚

- **prune_tool_result 迁至 app/core/context/（re-export 保兼容）** (`app/core/context/prune.py` 新增, `app/core/context_builder.py`, `app/core/message_content.py`): `prune_tool_result` 私有辅助迁至 `app/core/context/tool_prune.py`，`context_builder` / `message_content` 保留 re-export，序列化器插件继续可调用。
- **BuiltInBudgetResolver 移入 system-context 插件，pipeline 预算兜底改常数级** (`plugins/system-context/budget_resolvers/builtin.py` 新增, `app/core/context/budget.py`): 内置预算解析器随 tier 一起移入 `system-context` 插件；pipeline 兜底改为常数级查找，O(1) 完成。
- **系统插件只留前缀安全层，破坏前缀的压缩层移入用户插件 context-compaction** (`plugins/system-*`, `~/.drifox/plugins/context-compaction/` 新增): 原 system-* 压缩层前缀不要求用户用 system-前缀误用率过高，移至用户插件 `context-compaction`；系统插件只保留安全层。
- **build_messages / UI 估算改走统一投影（删手工重复截断，保留 prep 缓存语义）** (`app/core/chat_session.py`, `app/core/engine.py`, `app/widgets/message_card.py`): 删调用点手工重复截断，全部走 `ContextPipeline.project_for_send` / `project_for_ui` 统一投影；`prep` 缓存语义保留供上游复用。

#### 免裁剪名单

- **免裁剪名单改由工具 metadata 声明（no_prune / no_offload），补 6 个工具 flag** (`app/core/context/tool_prune.py`, `app/tools/`, `tests/core/test_no_prune_metadata.py` 新增): `metadata["no_prune"]`（不截断）/ `metadata["no_offload"]`（不落盘）替代主程序硬编码 `PRUNE_SKIP_TOOLS` / `SKIP_TOOLS` 两份不一致白名单；为 `question` / `skill` / `mcp_list_servers` / `todowrite` / `todoread` / `manage_skill` 等 6 个工具补 flag。

#### agent_trace throughput 重构

- **simplify footer throughput calculation and improve session handling** (`plugins/agent_trace/ui/trace_collector.py`, `plugins/agent_trace/ui/trace_models.py`): 删除 `_ROUND_STATS` / `_record_round` / `_session_key` / `_round_bucket` / `_aggregate_records` 五个重复口径；统一走 collector per-call `rec.tokens / (elapsed_ms - ttft_ms)`，消除历史回填把整轮 `elapsed` 与末次 `token_usage.output` 当同源相除的 1 tok/s 假象。
- **implement throttling for reprojecting in footer throughput calculations** (`plugins/agent_trace/ui/trace_collector.py`, `plugins/agent_trace/ui/timeline_panel.py`, `tests/plugins/test_agent_trace_reproject_throttle.py` 新增): 切会话驱动的 collector 重投影加 5s 节流 `_REPROJECT_GUARD`，避免高频重投影拖慢 UI。

#### 其他重构

- **remove ui-slots-demo plugin and associated files** (`plugins/ui-slots-demo/` 删除, `tests/plugins/test_ui_slots_demo.py` 删除): 示例插件本身作为示范更佳，留在主仓示例；具体插件代码并入 `plugin-creator` / `ui-plugin-creator` 技能文档。
- **remove suppress_memory_card parameter from _on_new_project_created method** (`app/main_widget.py`, `app/core/chat_session.py`): 清除未使用参数签名。

### 🧪 测试 (Tests) — 重新发布增量 #3

- **修正 AST 读源码测试的搬迁后路径（conversation/backend、message_content）** (`tests/utils/test_ast_read_source.py`): 子包化后 `app.core.chat_session` 等已迁至 `app.core.conversation.chat_session`，修正 import 与源码读取路径。
- **ContextPipeline cascade 行为 13 例（达标即停/熔断/异常隔离/stage 过滤）+ 修注入 registry 未生效** (`tests/core/test_context_pipeline.py` 新增, `app/plugins/registries/context_policy_registry.py`): 13 例覆盖三 stage 行为、达标即停 / 熔断 / 异常隔离 / tier 顺序调整后行为；修测试 fixture 中 `ContextPolicyRegistry` 单例未 reset 致 tier 重复注入。

### 📚 文档 (Documentation) — 重新发布增量 #3

- **同步上下文 tier cascade 扩展点说明与 changelog** (`docs/plugins/context_policy.md` 新增, `CHANGELOG.md`): 上下文扩展点文档化（契约 / 注册表 / tier 生命周期 / 触发条件）。
- **示例 README 说明 plugin.json 自建（仓库 json 白名单约束）** (`plugins/ui-slots-demo/README.md`): 主仓 `.drifox-plugin/` 白名单约束下用户自建 plugin.json 的 2 种姿势。
- **ui-plugin-creator 技能补独立弹窗/消息卡片槽位（新扩展点+实战踩坑+示例）** (`skills/ui-plugin-creator/SKILL.md`, `skills/ui-plugin-creator/references/`): 补 `register_window` / `register_footer_action` / `register_message_factory` / `register_input_button` 四类扩展点的实战踩坑与示例代码。

### 🔧 其他 (Chores & Build) — 重新发布增量 #3

- 4 次 `auto-regenerate from plugin.json [skip ci]`（市场插件索引与 `marketplace.json` 同步）

---

> 累计统计 v0.6.2 (重新发布 #3)：自上一版本以来累计 **81 个 commit** · 触及 **416 个文件** · **+17471/-5834 行** · 贡献者 **dingma, drifox-bot, mading**。

---

### 🐛 问题修复 (Bug Fixes) — 重新发布增量 #4

- **widget 隐藏 detach 护栏 + 历史跳积分批增量加载 + 目标批次原位重建** (`app/main_widget.py`, `app/widgets/message_card.py`, `tests/widgets/test_history_jump_chunked_load.py` 新增): 三处护栏联动修复「跳到顶部 / 切会话 / 点历史问题」三类场景的可见性副反应：
  - **必须先 hide() 再 setParent(None)** (`app/main_widget.py`, `app/widgets/message_card.py`): `CodeWebViewer` 持有原生 HWND，可见状态下脱离父窗口树会让 Chromium 弹出独立顶层窗口（白窗一闪）；message_card 复用 viewer 时与 detach 成对显式 `show()`，否则卡片区域一片空白。与 main_widget 其它 detach 点（`_clear_chat_area` / `ui_helpers`）同一护栏。
  - **分批增量加载** (`app/main_widget.py`): 跳转加载历史时一次 `prepend` 整段历史（长会话数百批）会把每张卡的 markdown 转换与 `insertWidget(0)` 布局搬移挤进一帧，主线程长阻塞肉眼可见卡死。改按 `_incremental_visible_batch_count`（默认 8）分批，100ms 后由 `singleShot` 续拍，直到覆盖目标位置。
  - **`_restore_batch_ui` 原位重建** (`app/main_widget.py`): 跳转定位时若目标批次已被虚拟滚动卸载（`_batch_cards[idx]=None`、只剩等高占位），查卡片表与遍历布局都落空 → 跳转静默失败。新增方法按占位 `anchor_layout_index` 原位 `render_message_to_card` 单批重建，高度由 `_apply_placeholder_height` 守恒，定位后视口不漂。
  - **新增测试** (`tests/widgets/test_history_jump_chunked_load.py` 新增 206 行): 覆盖 detach 隐藏护栏 / 分批增量续拍 / `_restore_batch_ui` 原位重建三条路径。

### 🔧 其他 (Chores & Build) — 重新发布增量 #4

- 无新文件；本次仅追加问题修复。

---

### ✨ 新功能 (New Features) — 重新发布增量 #5

- **DRIFOX_DATA_DIR 环境变量隔离应用数据目录（UI 测试脚手架前置）** (`app/main.py`, `app/utils/paths.py` 或类似, `tests/`): 新增环境变量用于 e2e 测试隔离应用数据目录，避免污染真实用户配置。`0a28894b`
- **UI 测试驱动库 tools/ui_driver（主线程投递 + ARM 总闸 + 查询/动作/观测，S3a）** (`tools/ui_driver/` 新增): 内部 UI 测试驱动上线，三层守护（主线程 caller 亲和、ARM 总闸、危险动作拒绝）保障自动化操作安全不毁环境。`1027f43f`
- **tokens.py 迁移 confirm_token 协议与危险关键词黑名单（M2，源自 f20c56b7）** (`app/tools/tokens.py`, `tools/ui_driver/`): 把 ui_click 两步协议的 token 确认与黑名单收敛到 tokens 层，主驱动与具体动作工具复用同一份机制；f20c56b7 后被 ui-driver 插件 Revert 时，这层底层能力仍在。`399b8e88`
- **tools/ui_test_server JSON-RPC 测试服务 + main.py DRIFOX_UI_TEST_SERVER 接线（M2）** (`tools/ui_test_server.py` 新增, `app/main.py`): 提供本地 JSON-RPC 服务暴露 UI 操作接口给 e2e 测试；main.py 按环境变量启停服务，避免打包版误启。`71b61c7c`
- **agent_trace 增强 messages_updated 信号与尾部处理** (`plugins/agent_trace/`): `messages_updated` 信号贯穿会话/回合维度；尾部空 message 不再污染 trace 序列。`7ca0c6ca`
- **vision base64 图片落盘替换 + 发送时按需重读（方案 1，T1d 底稿）** (`app/core/`, `app/widgets/`): 截图不再走 base64 通道而是落盘图片，发送时按需重读，节省内联体积；image_ref 类型纳入规范化白名单后链路保持完整。`011bd651`
- **ui_test_server 二批工具 ui_session（load/switch/new，token 两步协议）** (`tools/ui_test_server.py`): 二批会话操作工具上线，对话列表/切换/新建覆盖主流程；token 协议与 ui_click 同源。`821a143e`
- **TokenStore.peek 非消耗式 token 预览** (`app/core/token_store.py`, `tests/`): 新增 `peek()` 接口预览当前 token 数但不消耗配额，便于 UI/调试观测。`5dbc3bfa`

### 🐛 问题修复 (Bug Fixes) — 重新发布增量 #5

#### session-repository / history-manager 数据完整性

- **session-repository extras 读取失败与空结果区分（load 返回 None 契约 + merge_extras_into 共享 helper）** (`app/core/storage/session_repository.py`, `tests/`): 读失败返回 `None` 与空 extras 区分，避免空结果被当作读失败触发误清空；合并逻辑抽公共 helper。`c7e18bb6`
- **session-repository backfill 读失败不得清空已落库 extras（T2f-r）** (`app/core/storage/session_repository.py`): 修复 read 失败的 backfill 链路会把已落库 extras 当未变更拉走数据本身清空的缺陷。`723d9f96`
- **session-repository save 链轻量剥离消息自愈回填（修复 c，backfill 前置 + 探测器降 DEBUG）** (`app/core/storage/session_repository.py`): save 链剥离消息触发自愈回填时前置 backfill，避免空字段覆盖已落库；探测器日志降 DEBUG 频次。`707d1adb`
- **history-manager 会话懒回填改全量物化（blob+extras 合并，修复 a）** (`app/core/storage/history_manager.py`): 懒回填遇 blob 缺失时改为全量物化（含 extras 合并），杜绝半完整快照。`b8943f14`

#### UI 测试驱动 / tokens

- **ui_driver 修复 done 广播串台/超时未生效/内存口径与打包隔离细节（S3a-r）** (`tools/ui_driver/`): done 事件不再串台（每连接独立订阅）；超时时长实际生效；内存口径与打包后 cwd 隔离；与下游 ui_test_server 协议一致。`7968bf4c`
- **ui_click 支持 cls 定位与 token 放宽校验，e2e 参数对齐（M2-r）** (`tools/ui_driver/`, `tests/ui/`): cls 参数上线做选择器定位；token 校验在 e2e 场景支持简化模式，参数命名与下游服务对齐。`867dfa62`
- **补注册 ui_memory 工具（schema/handler 漏项，M2 遗留缺陷）** (`app/tools/ui_memory.py`, `tools/ui_driver/`): 之前 schema 注册漏 `ui_memory`，驱动调用直接报错；补全注册入口。`826ad7c3`
- **ui_session 免 token 简化 + ui_state 附会话列表（M2-r）** (`tools/ui_driver/`, `tools/ui_test_server.py`): 会话相关工具在测试环境下免 token（防死锁）；`ui_state` 调用附会话列表便于测试观测。`12ff114e`

#### 多媒体 / 消息卡稳定性

- **image_ref 纳入 multimodal 白名单，修复方案 1 落盘图片被规范化链路抹除** (`app/core/storage/`、`app/core/message_content.py`): 修复落盘图片在 normalize / `_has_image_content` / `_clean_multimodal_blocks` / `content_to_text` 四处被抹平的链路，save-load-resave 端到端保图。`669f1838`
- **缩略图点击闭包改持 (source, data_uri) 源引用，点击时现解码（方案 2）** (`app/widgets/message_card.py`): 闭包不再持已解码 bytes，改持 (source, data_uri) 元组，点击时按需解码，规避长生命周期闭包持大图。`1474ff6e`
- **MessageCard.cleanup 优先 detach_viewer 回池（方案 4，churn 一行修）+ sip-deleted hasattr 防御** (`app/widgets/message_card.py`): cleanup 时优先把 viewer detach 回池，减少 churn；sip-deleted 防御走 hasattr 避免崩。`7edef3ed`
- **PlainTextViewer._safe_update_height 对 text_edit 为 None 时跳过 isdeleted 检查（隔离环境测试暴露）** (`app/widgets/cards/chat_view/` 或 `app/widgets/message_card.py`): 隔离环境运行测试时 `text_edit` 为 None，跳过 isdeleted 检查避免异常路径上抛。`0b8a7e72`

#### 信号总线 / e2e 基础设施

- **bus 主线程 caller 亲和性显式初始化（修 HTTP 线程 invoke 全超时）** (`app/core/bus.py`): HTTP 工作线程 invoke 时主线程 caller 未显式初始化，全部超时；显式绑亲和。`03c3ce36`
- **e2e 补 os 导入与断言细节** (`tests/ui/`): 补 `os` 模块 import 缺漏；断言条件精确化。`8cf36f7b`

### 🔄 其他变更 — 重新发布增量 #5

- **Revert "fix: ui_click 两步 confirm_token 协议 + 危险关键词黑名单 + 打包守卫收窄（S3c-r）"** (`f20c56b7`): UI 驱动首批接入时的协议补丁，被 ui-driver 插件化时一并撤回，统一走 tokens.py 集中实现。`853e2a09`
- **Revert "feat: ui-driver 插件（AI 闭环 UI 工具层，三重安全闸，S3c）"** (`4ed08cbf`): UI 驱动从插件回退为内部库，三重安全闸仍保留在 tools/ui_driver/。`8665fb1d`

### 🧪 测试 (Tests) — 重新发布增量 #5

- **tests/ui 脚手架 + 首批 4 用例（A 档全链，S3b）** (`tests/ui/` 新增): 脚手架覆盖驱动加载、会话列表、问题发送、用户输入模拟 4 条主路径。`cca4defd`
- **MCP 测试服务 e2e 验收 + README（M2）** (`tests/ui/`, `tools/ui_test_server/README.md`): MCP 协议层 e2e 验收用例齐备，README 描述服务启动 / 关闭 / 协议示例。`49b85e50`
- **用例 1 探针三修（profile 初始化 / finish_streaming 前置 / 退出析构竞态隔离，T2e-v 定位）** (`tests/ui/`): profile 初始化、finish_streaming 前置、退出期 QThread 析构竞态三处探针补全，定位流式守卫拒收 detach 的根因。`03eb0ba2`
- **用例 1 探针补 finish_streaming 前置与 pids 断言修正（T2e-v 定位：流式守卫拒收 detach）** (`tests/ui/`): 与上一条配合修正 pids 断言，确保 detach 时机后服务侧仍能干净退出。`20ac39e9`
- **agent_trace 时间线缩放锚点测试 + 缩放功能实现** (`plugins/agent_trace/tests/`, `plugins/agent_trace/ui/timeline_panel.py`): 缩放锚点 zoom-anchor 行为测试，UI 侧时间线缩放落地。`cbf020b1`

### 🔧 其他 (Chores & Build) — 重新发布增量 #5

- 无新文件；本次仅追加问题修复与 UI 测试基础设施。

### ✨ 新功能 (New Features) — 重新发布增量 #6

- **历史卡点击记录滚动位置稳定（避免跳回顶部）** (`plugins/history-manager/ui/history_card.py`, `tests/widgets/test_history_scroll_position_stable.py` 新增): 列表下方点击记录时视口跳回上方的根因链是 `set_history` → `_clear_content` → 内容塌缩 → QScrollArea 上限收缩 → value 被 clamp。修复分两层：快路径比对 `_history_signature`（列表形态不变时只换高亮不重建）、锚点兜底（`_capture_scroll_anchor` / `_release_scroll_anchor` 在重建期钉住内容最小高度防 range 塌缩）。回归测试 311 行覆盖点击下方记录后 value 不变。`08d0f49c`

### 🔧 其他 (Chores & Build) — 重新发布增量 #6

- 无新文件；本次仅追加新功能与回归测试。

---

> 累计统计 v0.6.2 (重新发布 #6)：自上一版本以来累计 **115 个 commit** · 触及 **468 个文件** · **+24337/-6920 行** · 贡献者 **dingma, drifox-bot, mading**。

## [v0.6.1] - 2026-09-15

自上一版本以来的变更 | 提交数：8 · 文件变更：27 · +1213/-215 | 贡献者：mading

### ✨ 新功能 (New Features)

- **工具完成块就地插入修复沉底** (`app/widgets/message_card.py`, `plugins/system-skills/skills/drifox-dev/references/known-pitfalls.md`, `tests/debug/tool_completion_sink_repro.py`, `tests/debug/tool_insert_order_check.py` 新增, `tests/debug/tree_expansion_restore_repro.py` 新增): 此前 `bb89a76c` 的 data-order 单调性检查只在 `updateContent` 全量渲染跑，`append_tool_result` 完成后若走差量快路径或 S1 末轮无下一拍永不触发；data-order 还存在 JS 注入块=锚点前 think/tool 计数与 D+ 补齐块=容器 blocks 序号两种尺度，相等时 sort 稳定不纠、严格小于检查也不触发。修复：`append_tool_result` 注入 JS 内置 `_insertByOrder` 就地插位（相等值用 `>=` 插同值块前），三分支全覆盖；新增诊断开关 `DRIFOX_SINK_DIAG=1` 打 `[sink-diag]` 快照日志供复测取证。`6efdb873`

- **临时状态管理迁移到 app_state.json** (`app/main_widget.py`, `app/utils/app_state.py` 新增, `app/utils/config.py`, `app/widgets/tab_panel.py`, `tests/core/test_welcome_plugin_tab.py`, `tests/debug/tool_completion_sink_repro.py`, `tests/perf/test_new_tab_baseline.py`): 历史会话切项目不落盘根因 = `_on_project_selected` 有写 `cfg.current_project`，跨项目历史会话加载只改内存态 `_current_project` 不写盘。改走新增 `app/utils/app_state.py` 写 `<app_data_dir>/cache/app_state.json`，延迟加载 + 原子写 + 值不变短路；启动从旧 `app.config` 一次性迁入三项（`current_project` / `welcome_plugin_tab` / `workspace_tree_expansion`），跳过 `llm_selected_model`（云端 config_sync 链未动）。`29390740`

- **`get_provider_config` 服务商配置检索实现** (`app/main_widget.py`, `app/plugins/contracts/engine_host.py`, `app/plugins/registries/ui_plugin_registry.py`, `docs/plugins/runtime-engines.md`, `tests/plugins/test_engine_host_contract.py`, `tests/plugins/test_prompt_enhancer_plugin.py`): 宿主公开服务 `services["get_provider_config"](provider, model)` 实现 —— 主程序读内存态已解锁明文并叠加模型默认参数；旧版主程序无此服务时回退遍历 `main_widget._valid_configs`（同为内存态）。语义收紧：显式指名的服务商不存在时返回空配置（不再静默串到当前会话模型）；判定改为「配置非空」而非「key 非空」，免鉴权服务商（如 OpenCode 免费模型）不再被误拒；输入按钮 context 补 `services`（此前仅浮动卡有），`main_widget._on_plugin_input_button_clicked` / `UIPluginRegistry.invoke_input_button` 两条派发路径均已覆盖。`523d74f1`

- **延迟组件创建幂等保护** (`app/core/backend.py`, `app/core/deferred_task_queue.py`, `app/main_widget.py`, `tests/core/test_backend_deferred_idempotent.py` 新增, `tests/core/test_deferred_task_queue.py`): 延迟管线三层（进程级 preheat / 应用级 ensure_started / per-window DeferredTaskQueue）在「同一组件被多次触发」场景下，重复 enqueue 全部跑一遍且各自建对象，主窗口在快速切 tab / 重复打开时出现同组件多份实例。修复：backend 与 DeferredTaskQueue 加幂等保护 —— 同一 key 已存在则跳过；新增两套测试覆盖 backend 幂等与 queue 幂等。`60d70b2a`

### 🐛 问题修复 (Bug Fixes)

- **简洁模式末轮工具完成框沉底固化** (`app/widgets/message_card.py`, `plugins/system-skills/skills/drifox-dev/references/known-pitfalls.md`, `tests/widgets/test_message_card_order.py` 新增): `reorganizeContent` 快路径在 restore `appendChild` 沉底 + `append_tool_result` 原地 `replaceChild` 转换后，键序列 diff 与 `_assignedDataOrder` 均探测不到物理顺序异常，导致 S1 后键集合恒同时跳过 sort、工具完成块滞留底部。`_orderChanged` 判定追加 data-order 物理单调性检查（跳过 tool-streaming-block 与无 data-order 块），倒序即强制 sort；同步递增骨架版本号至 34 强制客户端刷新；补 known-pitfalls P035 条目与 AST 单测。`bb89a76c`

### ♻️ 代码重构 (Refactoring)

- **移除滚动诊断代码与对应测试** (`app/main_widget.py`, `tests/widgets/test_stream_finish_bottom_follow.py`): 应用户要求（09-15 12:01）删除 `[scroll-diag]` 诊断日志与对应测试，仅清理诊断输出，保留触发滚动逻辑主线（程序滚动上下文深度计数 + away-set 豁免 + sticky_ms=1500 锚定期每 100ms 强制 `_sync_scroll_maximum()`）。`984e4654`

### 📚 文档 (Documentation)

- **更新 pitfalls 与 plugin-config 文档** (`plugins/system-skills/skills/ui-plugin-creator/references/pitfalls.md`, `plugins/system-skills/skills/ui-plugin-creator/references/plugin-config.md`): 补充 `get_provider_config` 服务契约与使用范例（密钥密文 `enc:v2:` / 空 key 免鉴权 / 显式服务商失效不串号），给 UI 插件作者可参考的避坑指南。`bb6c2130`

### 🔧 其他 (Chores & Build)

- **版本号同步至 v0.6.1** (`pyproject.toml`, `app/utils/config.py`, `dist/installer.iss`, `README.md`): `0.6.0` → `0.6.1` 四文件统一；徽章 `version-0.6.1-brightgreen` 与架构图「DriFox v0.6.1 架构」同步更新。`7c2ef5b9`

## [v0.6.0] - 2026-09-15 (重新发布 #4)

自上一版本以来的变更（累计） | 提交数：39 · 文件变更：125 · +10625/-3979 | 贡献者：mading, drifox-bot, dingma

### ✨ 新功能 (New Features)

- **API Key 加密三档可配置（keyring / password / none）** (`app/utils/secret_store.py`, `app/utils/config.py`, `app/widgets/cards/settings/secret_mode_card.py` 新增, `app/widgets/secret_unlock_dialog.py` 新增, `app/widgets/secret_password_setup_dialog.py` 新增, `app/widgets/cards/settings/llm_settings_card.py`, `app/main_widget.py`, `app/core/config_sync.py`, `tests/config/test_secret_mode.py` 新增, `tests/utils/test_secret_store.py`, `pyproject.toml`): 服务商 API Key 不再只能依赖「本机绑定」的系统钥匙串——新增 `General.SecretMode`（`keyring` / `password` / `none`）实时切换，老用户旧布尔项 `UseSystemKeyring` 一次性迁移到 `keyring`，行为不变。设置卡位于「设置 → 服务商 → 旧版账户服务 账号绑定」下方，切换入口直接调用 `Settings.switch_secret_mode`。密码模式用 scrypt 派生 + Encrypt-then-MAC（`enc:v2:` 前缀），纯 stdlib 零第三方依赖；密文留在 app.config 里随配置云同步，换机器输入同一密码即可解出，不必逐台重填。TabManagerWindow 启动路径延迟服务初始化，加速首屏。`b09126c4`, `687b3298`, `79a50789`, `7075cc13`

- **CodeBuddy 服务商集成 + 认证头重构** (`app/core/auth_headers.py`, `app/core/provider_capabilities.py`, `plugins/codebuddy-provider/`, `tests/plugins/test_codebuddy_provider.py` 新增, `tests/utils/test_secret_store.py`): OAuth 多账户绑定 + 积分直用 + 6h token 自动刷新 + 每日签到；重构 `auth_headers` 让各 provider 共用同一套注入路径，`provider_capabilities` 注册表统一管理每个 provider 的特性探测；SecretStore 适配各平台 keyring 后端（Windows 缺包时 fallback）。`865fce20`, `31a187ed`

- **插件管理：基础监视周期 + 缓存优化** (`app/core/plugin_manager.py`): 加入「目录签名缓存」与 `force reload` 通道，watcher 周期走基准值避免频繁扫描；OpenAI 资源异步预加载不再阻塞主线程。`3b14d026`

- **v0.6.0 发布海报** (`images/release-poster-v0.6.0.png`, `build/poster-v0.6.0/`): 深色科技风（深靛底 + 青绿安全色 + 暖金经济色）海报，含密钥加密 / CodeBuddy / WebDAV 备份 / 语音输入 等 7 张素材图 + 5 个成品尺寸（full / large / share / thumb / preview），标语「更安全 · 更经济」。`bc3ce50e`

### 🐛 问题修复 (Bug Fixes)

- **工具完成块残留** (`app/widgets/message_card.py`, `tests/widgets/test_streaming_output.py`): `<tool>` 协议块缺 `tool_call_id` 时 `data-tool-call-id=""`（空串），`reorganizeContent` 用 `if (_tid)` 判定空串为假，登记/过期清理/去重全失效，每改一次 `block_key` 旧块永不清理即积 N 份。修复：空 id 块按 `tool_name+preview` 生成 `data-block-key="syn-<hash>"` 补身份；`reorganizeContent` 加 `_currentToolBlockKeys` 集合，过期清理分支同时认 `data-block-key`（有 id 用 id，无 id 用 bk）；新增回归测试覆盖缺 `tool_call_id` 场景。`d03fe5cb`, `821bca9e`

- **SecretUnlockDialog 父对象改为主窗口** (`app/widgets/secret_unlock_dialog.py`): 解锁弹窗此前 parent 引用不准，遮罩层盖不到位；改为绑定 `main_window` 后遮罩正确生效。`e048ee6b`

- **splitter 方向改为 Qt.Vertical** (`app/widgets/`): 显式指定 `Qt.Vertical` 消除跨平台方向歧义，修复 macOS / Linux 上分裂条方向偶发反向的问题。`2e0676c9`

- **登录按钮文案统一** (`app/widgets/cards/settings/provider_edit_card.py`): 「自动登录」→「登录」，与设置卡其它登录入口保持一致。`fc9654dd`

### 🔧 其他 (Chores & Build)

- **代码结构清理** (`app/`): 删除一批未使用代码块（增量 `+1480/-727`，主要为重构后的孤立 helper 与实验分支），保留对所有现有功能的引用链。`845fe1c7`

- **版本号同步至 v0.6.0** (`pyproject.toml`, `app/utils/config.py`, `dist/installer.iss`, `README.md`): `0.5.12` → `0.6.0` 四文件统一；徽章与架构图同步更新。`f393110f`

- **marketplace 自动重生** (`plugins/marketplace.json`, `plugins/system/marketplace.json`): GitHub Actions 由 plugin.json 自动同步生成。`03a9df56`

### 🐛 问题修复（重新发布补充）

- **追问标签误匹配吞掉正文** (`app/widgets/message_card.py`, `tests/widgets/test_ask_suggest_block.py`): 正文里出现孤立的 `<ask>`（模型描述格式、think / tool 块内字面量、闭合标签写错）时，跨行非贪婪匹配的起点落在正文中间、终点落在文末真追问的 `</ask>` 上，中间整段正文被当成追问内容摘进胶囊 —— 表现为流式期间正文正常显示、闭合标签一到就整段消失。修复：新增 `_is_ask_content_valid` 熔断（超长 / 跨空行 / 夹带协议标签一律判为误匹配并保留原文），追问内容正则禁止嵌套 `<ask>` 且长度封顶 120 字符，受保护区间从三反引号围栏扩到 `~~~` 围栏、行内代码与 think / tool 协议块；新增 5 条回归测试。`2110883c`

### 🐛 问题修复（重新发布补充 #4）

- **加载长会话渲染配额被架空导致内存暴涨** (`app/main_widget.py`, `tests/widgets/test_render_quota_enforcement.py` 新增, `docs/perf/memory-governance.md`): 加载 20 条消息的会话后内存 +1GB，日志呈现 `rendered=2 quota=12` 与池统计 `acquire=26 hit=0 miss=26 release=0` 的自相矛盾（并发 26 个 WebEngine 页而计数只有 2），单个 renderer 进程 512MB。三处缺陷叠加：① `_recycle_out_of_view_batches` 第一步的补渲染只累加日志用的 `lazy_render_count`，从不写回 `_rendered_card_count`，配额被永久低估 → `_recycle_lru_batches` 首行 `<= quota` 恒成立、淘汰链一次不跑；② 保留范围误用「加载窗口」`_visible_batch_start/_end`（加载完恒为最后 12 批），小表下「可视区 ±1」实际覆盖整张表，回收范围与淘汰候选集双双恒为空；③ 候选耗尽无降级，全批被判保护时计数停在超配额状态。修复：新增 `_viewport_batch_range()` 按真实布局几何 + 占位高度取视口相交批次（几何未就位时 `_resolve_viewport_range()` 回退加载窗口）；补渲染按 `_lazy_rendered` 实况写回 `_sync_global_rendered_pages` 并在超配额时下一帧接续淘汰；新增 `_recount_rendered_cards()` 作为漏记兜底（每 20 次调用对齐一次）；`_recycle_lru_batches` 增加降级通道，主候选耗尽时继续淘汰最远的软保护批次，`_batch_distance == 0`（视口邻域）即刻停止。新增 10 条回归测试。

### 🐛 问题修复（重新发布补充 #3）

- **模型列表获取卡死** (`app/widgets/cards/settings/provider_edit_card.py`, `tests/widgets/test_provider_edit_card_models_hook.py` 新增): 服务商走 `capabilities["models_hook"]` 自定义获取时（CodeBuddy 即此类），UI 侧 `_do_fetch_thread` 零参调用 `fetch_func()`，而插件实现为 `_fetch_models(config)` 需要当前表单值（按 `API_KEY` 里的 refresh_token 换取访问令牌）—— `TypeError` 在线程内抛出后直接杀死线程，`fetchSuccess` / `fetchFailed` 两个信号一个都不发，按钮停在禁用态且无任何提示，用户表现为「一直卡住获取不到」。修复三处：① `_on_fetch_models` 组装当前表单值（`API_URL` / `API_KEY` / `模型名称` / `认证方式`）作为 config 传给 hook；② `_do_fetch_thread` 加异常兜底，任何异常转成 `fetchFailed` 信号，杜绝线程静默死亡；③ `fetchFailed` 信号签名改为 `pyqtSignal(str)` 携带失败原因，`_on_fetch_failed` 直接展示插件给出的具体原因（如「尚未登录：请先点击登录」），取代笼统的「请检查配置」。新增 6 条回归测试，覆盖传参契约、异常透传、空结果、成功刷新下拉框与失败文案。`ce57a5ad`, `cd007556`

### 🆕 重新发布 #4 增量（自重新发布 #3 起）

基于上次重新发布 v0.6.0 (重新发布 #3) 的增量变更 | 提交数：20 · 文件变更：39 · +5265/-2699 | 贡献者：dingma

#### ✨ 新功能 (New Features)

- **流式消息增量式终结，减少全量重绘** (`app/widgets/message_card.py`, `tests/widgets/test_incremental_finalize.py` 新增): 引入增量终结机制，仅对当前活跃块与受影响的尾部片段做增量 DOM 更新，避免每 chunk 触发全卡重渲染，大幅降低流式期主线程负载。`c8c67d11`

- **模型列表编辑器三段式升级 + 能力覆盖层 + 隐藏/别名** (`app/widgets/model_list_edit_dialog.py`, `app/widgets/cards/settings/model_selector_card.py`, `app/widgets/cards/settings/model_config_card.py`, `app/widgets/cards/settings/provider_edit_card.py`, `app/main_widget.py`, `app/core/workers/chat_worker.py`, `app/core/workers/subagent_worker.py`, `app/utils/model_list_ops.py` 新增, `app/utils/model_capability_override.py` 新增, `app/core/model_capabilities.py`, `app/core/provider_profile.py`, `app/constants.py`, `tests/`): 模型列表编辑器由平面单段升级为「工具栏 + 列表 + 元数据」三段式，新增勾选隐藏、别名编辑、批量导入、搜索、元数据展示五类操作；新增模型能力覆盖模块（中文键防泄漏），能力查找链接入用户覆盖层、思考注入独立分支、多模态覆盖，模型配置卡新增「模型能力」分组，能力查询透传 `provider_name`；main_widget / worker 接入隐藏过滤、别名显示与能力覆盖透传；新增纯函数操作模块（增量合并 / 隐藏过滤 / 别名解析）。`951d32ba`, `ef7f7685`, `d9549b4a`, `5facfceb`, `7d3e6cad`, `e060c89a`, `99e43f8b`

- **ChatSession 惰性消息释放与重载** (`app/core/chat_session.py`, `app/core/backend.py`, `app/main_widget.py`, `.gitignore`, `tests/core/test_session_message_release.py` 新增, `tools/diag_session_mem_probe.py` 新增): 会话消息改为按需惰性释放（加载时仅初始化当前可视窗口附近的批次），切换会话时主动释放已加载批次，避免长会话内存暴涨；引入 `.probe/` 目录忽略模式。`51d80207`

- **更新下载代理设置卡 + 链路接入** (`app/utils/update_proxy.py` 新增, `app/utils/config.py`, `app/update_checker.py`, `app/utils/utils.py`, `app/widgets/cards/settings/update_proxy_card.py` 新增, `app/widgets/cards/settings/llm_settings_card.py`, `app/main_widget.py`, `tests/utils/test_update_proxy.py` 新增): 新增 `Update.ProxyMode`（direct / system / prefix / http）配置项 + 代理解析模块；新增「更新下载代理」设置卡组件（位于设置页更新分区），检查更新与下载链路接入代理配置；加速前缀只作用于安装包下载，检查更新始终直连 `api.github.com`。`c74f714e`, `5f0bbd24`, `69a077af`, `a83e1aea`

#### 🐛 问题修复 (Bug Fixes)

- **加载长会话渲染配额被架空导致内存暴涨** (`app/main_widget.py`, `tests/widgets/test_render_quota_enforcement.py` 新增, `docs/perf/memory-governance.md`): `_recycle_out_of_view_batches` 第一步补渲染只累加日志用的 `lazy_render_count` 而不写回 `_rendered_card_count`，配额永久低估 → `_recycle_lru_batches` 淘汰链一次不跑；保留范围误用「加载窗口」、候选耗尽无降级。修复后按真实布局几何取视口相交批次 + 实况写回 + 超配额接续淘汰 + `_recount_rendered_cards` 兜底；新增 10 条回归测试 + 内存治理文档。`e1a59e2e`

- **服务商编辑卡拉取增量合并 + 保存保留未知键 + 写入隐藏/别名** (`app/widgets/cards/settings/provider_edit_card.py`, `tests/widgets/test_model_list_editor.py`): 拉取模型走增量合并，保存时保留未知键并写入隐藏/别名到配置。`dfab4c85`

- **代理设置卡输入框遮挡标题 + 展开后底部空白** (`app/widgets/cards/settings/update_proxy_card.py`): 输入框在未选中模式下浮出遮挡标题；展开后底部残留空白。两处独立修复。`ef4d34d5`, `f3a4324e`

#### ♻️ 代码重构 (Refactoring)

- **代码结构清理** (`app/`): 22 个文件变更（+860/-2422），主要为重构后的孤立 helper 与实验分支清理，保留对所有现有功能的引用链。`9d05553a`

#### 📚 文档 (Documentation)

- **CHANGELOG 增量记录** (`CHANGELOG.md`): 补记模型列表编辑器升级、自定义模型能力配置、下载代理配置变更。`ccf8b0a2`, `94c1b1f1`

## [v0.5.12] - 2026-09-14

自上一版本以来的变更 | 提交数：49 · 文件变更：212 · +10623/-2586 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **插件管理与 UI 组件样式统一** (`app/core/plugin_manager.py`, `app/widgets/cards/floating/command_card.py`, `app/widgets/cards/floating/file_mention_card.py`, `app/widgets/cards/floating/question_widget.py`, `app/widgets/cards/floating/floating_card_mixin.py`, `app/widgets/cards/floating/card_styles.py` 新增, `tests/widgets/`): PluginManager 加入「目录签名缓存 + force reload」参数，OpenAI 资源改为异步预加载不再阻塞主线程；UI 插件注册表新增自动配置卡卸载幂等保护与新的 `CardStyles` 集中样式表（统一 CommandCard / FileMentionCard / QuestionFloatingWidget 等的视觉规范），resize 期间卡片恢复更平滑；测试侧 mock `_load_all_ui_plugins` 保证 `on_done` 回调被调到（修复启动器刷新）。`27d997c0`, `633a0fdd`

- **UI 插件快捷键绑定持久化与旧命令清理** (`app/plugins/registries/ui_plugin_registry.py`, `tests/plugins/test_ui_command_shortcuts.py`): UI 命令快捷键现在落盘到设置文件，重启后仍在；新增绑定持久化回归测试 + 清理历史遗留的旧命令（不破坏现有用户数据）。`36f8ba18`, `0afb5b92`

- **标签切换队列与指示器滑动** (`app/widgets/modules/tab_manager.py`, `app/widgets/workbench_panel.py`, `app/widgets/custom_title_bar.py`, `app/widgets/modules/tray_manager.py`): tab 切换请求走队列收敛（动画中再点不抖）；自定义标题栏的 tab 指示器实现「滑动到 active」过渡 + 延迟 snap（修复布局抖动）；托盘菜单加入「重启 DriFox」项；`workbench-panel` show 事件确保 tab 指示器定位正确。`a4efa2ac`, `自定义标题栏`, `tray-manager`

- **编辑工具运行框的增删行数流式显示** (`app/core/tool_arg_lines.py`, `app/core/workers/chat_worker.py`, `app/widgets/message_card.py`, `plugins/system-tools/tools/_tool_desc.py`): write/edit/multi_edit 在参数流式接收期间显示 `+N/-M` 胶囊（复用完成框 diff 统计的 `.tool-diff-stats` 结构，运行中与完成态形态一致），取代对编辑场景没有信息量的 `(N字符)`。行数从 worker 手里的**半截 JSON 缓冲**估算：按字段取 `"field": "…"` 片段（未闭合截到缓冲末尾），转义感知计数（连续反斜杠奇数才是 `\n`），行数 = 换行转义数 + 1 对齐 diff 语义；同一 tool_call 内只增不减防正则失配抖动，完成后由真实 diff 统计接管。顺带修两处预览缺陷：progress 阶段路径字段扩展 `path/file_path/file/target`，且 path 未到达时显示「编辑文件中」而非空窗「准备中...」；`description` 与文件路径拼接时超 30 字符截断，保证路径不被单行省略裁掉。

- **图像文件魔数校验** (`plugins/system-tools/tools/_file_tools.py`): read 工具读取图像时先用文件头魔数判断真实类型（不再依赖扩展名/Content-Type），避免把同名但非图像文件识别为图片引发的预览/处理错误。

- **跨高度同步驱动（cross-height driver）** (`app/widgets/animation/cross_height_driver.py` 新增, `app/widgets/modules/tab_manager.py`, `app/widgets/history_page.py`): 同一窗口内的「面板」与「列表区」高度过渡走同一驱动，避免两端时长/曲线不一致造成的 1px 缝隙；面板与列表过渡时长同步。

- **历史项目选择面板动画高度过渡** (`plugins/history-manager/ui/history_project_panel.py`, `plugins/history-manager/ui/history_page.py`): 项目切换面板展开/收起带高度动画，项目过滤记忆（上次选的项目重启后仍选中）。

- **历史页项目过滤跟随 + 卡片徽标更新逻辑改进** (`app/widgets/cards/history_*.py`, `app/widgets/message_card.py`): 历史页项目过滤与主页消息卡的徽标状态实时联动，刷新不再依赖重建。

- **崩溃取证增强** (`app/core/crash_handler.py`, `app/main.py`): `qInstallMessageHandler` 把所有 Qt 日志落 `qt_messages.log`（含 `qFatal` abort 前的最后消息），Windows 侧加 `SetUnhandledExceptionFilter` + `MiniDumpWriteDump` 写 `dumps/*.dmp`，崩溃现场可在用户报修后还原；`import` 适配 PyQt5（`sip.isdeleted`）保持与 pyside6 一致。`feat(crash)` 同步 pyside6 `34d9f8dd`

- **卡片重试功能 + 标签展示** (`app/widgets/cards/message_card.py`, `app/widgets/cards/floating/floating_card.py`): 卡片新增重试入口（短描述走 `_ElidedLabel` 避免被省略号裁掉），长文本/窄列下也能完整显示。

- **测试侧 sidebar 折叠与 tab 上下文切换会话** (`tests/widgets/test_sidebar_collapse.py`, `tests/core/test_tab_context_switch_session.py`): 覆盖侧栏折叠状态切换与 tab 上下文切换时的会话延续行为。

- **样式改进（test 模块 docstring 风格统一）** (`tests/`): 各测试模块补模块 docstring 后空行，提升 flake8/编辑器可读性。

- **API Key 加密方式可配置（系统钥匙串 / 密码加密 / 不加密）** (`app/utils/secret_store.py`, `app/utils/config.py`, `app/widgets/cards/settings/secret_mode_card.py` 新增, `app/widgets/secret_unlock_dialog.py` 新增, `app/widgets/cards/settings/llm_settings_card.py`, `app/main_widget.py`, `app/core/config_sync.py`, `tests/config/test_secret_mode.py` 新增, `tests/utils/test_secret_store.py`): 服务商 API Key 不再只能用「本机绑定」的系统钥匙串——新增 `General.SecretMode`（`keyring` / `password` / `none`，旧布尔项 `UseSystemKeyring` 一次性迁移，老用户行为不变），设置卡位于「设置 → 服务商 → 旧版账户服务 账号绑定」下方。密码模式用 scrypt KDF + AES-GCM 加密，密文以 `enc:v1:` 前缀留在 app.config 里随配置云同步，换机器输入同一密码即可解出，不必逐台重填；密码可记在本机钥匙串（无钥匙串时退化成每次启动输入）。本机拿不到密码时密钥处于 locked：内存置空（杜绝把密文当 key 发出去）、落盘用密文备份原样回写（不把云端密文覆盖成空），主窗口显示后弹窗解锁，取消不阻塞使用。配套两处关键防护：`_migrate_saved_providers` 在 locked 时跳过 `config_id = hash(API_URL, API_KEY)` 重算（否则 AES-GCM 随机 nonce 会让 config_id 每次启动漂移、打乱已选模型映射），解锁后补跑；模式切换/改密码时若存在未解密密文必须给出正确旧密码，否则拒绝而不是硬切。云同步下载后复用同一回填入口。

### 🐛 问题修复 (Bug Fixes)

- **密钥存储 Windows 直连系统凭证库（修复 401 回归）** (`app/utils/secret_store.py`): keyring 的 WinVaultKeyring 依赖 pywintypes 动态加载链，部分环境/启动时序下 priority 探测偶发失败，后端被跳过后已入库密钥读不回（文件里 API_KEY 已剥空 → 请求 401 Missing API key）。改为 Windows 下 ctypes 直连 advapi32（CredReadW/CredWriteW/CredDeleteW），零第三方依赖、加载稳定，target 命名与 keyring 完全一致（`username@service`），已存条目直接兼容；卡片侧同步去掉「无可用钥匙串」告警行。


- **输入框主题样式持久化（不依赖裸 `setStyleSheet`）** (`app/widgets/bottom_input_area.py`, `tests/widgets/test_input_theme_style_persistence.py`): `SendableTextEdit` 继承 qfluentwidgets 的 `TextEdit`，构造时被注册进 qfw `styleSheetManager`（LINE_EDIT 源）；DriFox 历史上用裸 `setStyleSheet` 覆盖为「透明融入卡片」样式，但任何一次 qfw `setTheme` 都会 `updateStyleSheet` 遍历重设所有注册 widget 的 Fluent QSS，把自定义样式顶掉——一旦 DriFox 刷新链因幂等跳过或异常中断没盖回，输入框就停留在 Fluent 白底描边样式（楷体 placeholder + 青色下划线，正是「主题更新后输入框变样」的观感）。修复：`_apply_input_style` / `_apply_agent_combo_style`（新增）改走 qfw 官方 `setCustomStyleSheet` 通道，自定义 QSS 并入 styleSheetManager 组合源，主题切换重设时自动携带不再被顶掉；并补 `:hover` / `:focus` / `:disabled` 三态显式透明覆盖（qfw 亮色 qss 的 focus 规则特异性更高，基础规则压不住白底与青色 border-bottom）。3 条回归测试锁死主题 LIGHT/DARK 往返样式存活、`refresh_style` 后仍存活、focus/hover 态不渗入。（同步 pyside6 `74a0d290`）

- **输入框工具计数即时刷新（双数据源直连）** (`app/main_widget.py`, `tests/plugins/test_tool_count_refresh.py`): 输入框「危险/安全」计数（`_tool_count_label`）的刷新此前寄生在懒创建的工具控制卡上——未开过工具卡片的窗口，插件装/卸/热重载（registry 变更）后计数停在启动值；且 agent 激活的 `togglesChanged` emit 先于卡片的转发连接而丢失。修复：`main_widget.__init__` 直连两个数据源——registry `on_change` 回调（可能来自后台 watcher 线程，经新增 `_tool_registry_changed` 信号排队主线程）+ controller 的 `togglesChanged` / `activeAgentChanged` 信号，不再依赖卡片转发；两源统一走 0ms 单发去抖定时器（一次热重载重扫会产生几十次 notify，合并后统一刷 `_refresh_tool_toggle_btn`）。2 条回归测试验证「不创建工具控制卡时」registry 增删与 agent 权限注入都能即时刷新计数。（同步 pyside6 `42d56151`）

- **历史页 SQLite 项目列表走 `sessions ∪ key_documents` 权威口径** (`app/utils/history_manager.py`): 此前 get_project_list 在 SQLite 模式下口径不一致——空项目从切换器消失，且同名项目无法重建。修复：统一从 `sessions` ∪ `key_documents` 派生项目列表，保证空项目可见、同名按预期处理。同步 pyside6 `3c41ee2a`

- **插件 host watcher 误报目录删除 + 插件市场 sparse clone 缺 `--branch`** (`app/core/plugin_host.py`, `app/core/plugin_marketplace.py`): watcher 卸载时只看名字匹配、未做磁盘 `isdir` 核实，偶发误判「插件目录已删除」触发卸载-重载风暴；sparse clone（git-subdir 安装）没传 `--branch ref`，永远拉默认分支。修复：watcher 卸载前先 `isdir` 核实磁盘状态；sparse clone 显式传 `--branch <ref>`。同步 pyside6 `1c37a92f`, `1321d87f`

- **看门狗扫描探活先行 + 失效条目就地剔除** (`app/core/thread_guard.py`): C++ 析构后 `QThread.isRunning()` 会抛 `RuntimeError` 直接打死看门狗线程；修复：先 `sip.isdeleted(obj)` 探活再访问 `isRunning`，失效条目立刻从监控列表剔除。同步 pyside6 `ad524790`

- **卡片关闭接线幂等（不再 widget-is-None 路径下接不上）** (`app/plugins/registries/ui_plugin_registry.py`, `app/widgets/cards/floating/diff_card.py`): 第二个 panel 永远接不上 × 信号；diff 卡接线改实例级标志；吞异常改留痕（异常仍然记到日志而非静默）。同步 pyside6 `ad524790`

- **stophook 执行期间用户插话被吞 + 繁忙发送派发加固** (`app/core/workers/chat_worker.py`, `app/core/hook_manager.py`): stophook 串行执行期间 `_hook_message_queue` 仍按顺序派发，但 stophook 内 emit 的 hook 消息被排到下轮 API 调用前才消费，期间用户发出的插话会被 stophook 队列排出吞掉。修复：插话标记条目在 stophook 队列派发前显式优先处理；繁忙发送派发加固，stophook 链不再饿死插话。

- **message_card 多个问题合集** (`app/widgets/message_card.py`):
  - `QLabel` 改 `_ElidedLabel`：`queue-message-card` 与 `plugin-config-card` 用 `_ElidedLabel` 处理长文本，避免路径/文件名被单行省略裁掉（QLabel 在固定宽度下会直接截断）。
  - **运行框行数徽标改为独立元素**：长文本不再把徽标挤掉。
  - **运行框行数徽标复用完成框 diff 胶囊样式**：运行态与完成态视觉一致。
  - **运行框进度节流放宽 + 未闭合路径提取**：解决「参数接收中长时间不动」的卡顿观感（throttle 间距加大，path 未闭合时按当前缓冲显示「编辑 X 行」而不是停在「准备中」）。
  - **修复工具完成框被吞**（在途异步渲染 + restore 判据）：异步渲染竞态导致某些工具完成后框消失。
  - **question card 关闭栈管理**：用户提交后 question card 不再卡在栈顶关闭不掉。

- **历史页面板/列表区过渡 1px 缝** (`app/widgets/modules/history_manager.py`): cross-height driver 引入后旧高度仍按各自时序推进，相邻元素过渡完成瞬间出现 1px 缝隙；修复走统一驱动同步完成时点。

- **BOTTOM followContent 判定改 all → any** (`app/widgets/cards/floating/*`, `app/widgets/modules/input_card_module.py`): 状态卡共存时 BOTTOM 容器高度误判为空 → 留出额外空白；修复：followContent 判定改 any（任一子卡需要即撑开）。

- **GitHub `.drifox` gitignore 模式** (`.gitignore`): `.drifox` 之前只忽略顶层目录，子目录（如 `plugins/.drifox/`）未覆盖 → 误入库；改为匹配任意子目录模式。

- **tool_desc 有 tail 时截断 description** (`plugins/system-tools/tools/_tool_desc.py`): `description` 与文件路径拼接超 30 字符时优先截 description，保证文件路径始终在可见区。

### ♻️ 代码重构 (Refactoring)

- **tab-indicator 延迟 snap 到 active button** (`app/widgets/modules/tab_indicator.py`): 布局抖动时 snap 到 active 按钮改为延迟执行，避免布局未稳定时算错位置。

- **hover-preview 延迟展开** (`app/widgets/simple_hover_tooltip.py`): hover 触发预览改为带延迟展开 + 自动收起阈值，减少误触。

- **宠物动画 hide/show 计时器优化** (`app/widgets/pixmap_pet.py`): hide/show 状态切换复用单一计时器，减少 QTimer 创建销毁；尊重系统 reduce-motion 设置。

- **UI 系统卡片头部图标 SVG 化 + BOTTOM 卡高度跟随声明 + arc_stack 动画收敛** (`app/widgets/cards/`, `app/widgets/animations/arc_stack.py`): 系统卡头部图标统一走 SVG 资源（避免位图缩放模糊）；BOTTOM 卡片显式声明高度跟随语义；arc_stack 动画收敛到统一驱动，减少重复动画片段。

- **settings 卡片 + 设计令牌 / 图标 / 动效系统收尾** (`app/widgets/cards/settings/`, `app/widgets/design_tokens.py` 新增): 设置卡片样式统一走设计令牌；图标系统收尾；动效系统接入统一驱动。

- **整体代码结构可读性与可维护性提升** (`app/widgets/`, `app/widgets/cards/settings/`): settings 卡片与动画系统重构，整理命名与目录边界，减少跨模块耦合。

### ⚡ 性能优化 (Performance)

- **运行框行数估算按 2000 字符步长重算** (`app/core/tool_arg_lines.py`, `app/widgets/message_card.py`): 避免超长参数 O(n²) 扫描拖住界面，长输入按 2000 字符步长分段估算。

### 📚 文档 (Documentation)

- **CHANGELOG 增补编辑工具运行框增删行数流式显示说明** (`CHANGELOG.md`): 在本版本条目中记录新增流式行数徽标的语义与边界。

### 🔧 其他 (Chores & Build)

- **版本号升级到 v0.5.12** (`pyproject.toml`, `app/utils/config.py`, `dist/installer.iss`, `README.md`): `0.5.11` → `0.5.12`。

### 🆕 重新发布 #5 增量（自重新发布 #4 起）

基于上次重新发布 v0.6.1 (重新发布 #4) 的增量变更 | 提交数：10 · 文件变更：96 · +7290/-1914 | 贡献者：mading, dingma

#### ✨ 新功能 (New Features)

- **托盘右键菜单改 Fluent 风格并补齐入口** (`app/tray_manager.py`, `app/widgets/modules/tray_menu.py` 新增): 原生 `QMenu` + emoji 菜单换成 qfluentwidgets `SystemTrayMenu`（圆角、跟随亮暗主题、Fluent 矢量图标），emoji 全部去除；菜单项改为「打开主界面 / 检查更新（右侧显示当前版本号）/ 打开日志 / 打开日志文件夹 / 重启 / 退出」。新增 `TrayContextMenu` 与 `HintMenuItemDelegate`：Qt 原生菜单项没有「右侧说明文本」概念，版本号走 action 动态属性 + 自定义委托绘制，并把提示宽度计入菜单项右侧留白（覆写 `_longestShortcutWidth`），否则会与菜单项文字重叠。菜单改为一次性构建，不再挂 `aboutToShow` 重建 —— `RoundMenu.clear()` 只清 action 与 subMenu，清不掉 `addSeparator()` 插入的裸 `QListWidgetItem`，反复重建会累积分隔线。日志路径与 `main.py` 传给 `setup_logging` 的 `get_app_data_dir()/logs` 一致：「打开日志」用系统默认程序打开全量 `all.log`，文件尚未落盘时退化为打开目录；检查更新前先拉起主界面，保证结果 InfoBar 有地方落地。`8cb6bcb2`

- **崩溃记录去噪与异常分类** (`app/core/crash_handler.py`, `tests/core/test_crash_handler.py`, `tests/debug/crash_filter_probe.py` 新增): 新增 `_install_seh_classifier` 噪声分流 VEH，按黑名单把 first-chance 异常改道 `anomaly_*.log`；崩溃判据改为「含 `Windows fatal exception` 段」为唯一证据；移除原 minidump 回调链（实测 0 字节 dmp + 升级异常至 fatal）。`9c017d77`

- **Markdown 块渲染升级：QuoteCard + TableBlockWidget** (`app/widgets/message_card.py`, `tests/widgets/...`): 引用块与表格块新组件化渲染。`d3ece7da`

- **opencode 用量获取解析修复 + 错误归因** (`plugins/system-providers/providers/opencode.py`): `usagePercent` 改为 float；HTTP 500 / RSC 缺 cookie / 结构变更三类错误显式归因抛出 `OpenCodeUsageError`。`17f67c11`

- **会话管理 `close_history` 选项** (`app/...`): 新会话支持关闭历史加载。`2042f65f`

- **renderer 进程内存看门狗（已 Revert）** (`app/widgets/...`, `tools/...`): 实施后被 `4e2ea42d` 撤回，stash@{0} 保留改动备查。`d886439c`

- **widget 测试增强：RenderCrashQueue / scroll hot path / WebViewPool / scroll anchor 等回归** (`tests/widgets/...`): 新增 11 个 RenderCrashQueue 用例、scroll hot path 缓存 TTL 调整与增量可见性测试、WebViewPool 信号连接与 viewer 复用、main widget scroll anchor 程序滚动上下文、viewer signal pairing 等。`a9b45c6f`

- **`_sync_scroll_maximum` 微基准 bench_scroll_hot** (`tools/bench_scroll_hot.py`): 高频滚动同步路径性能分析基准。`4cab9d4e`

#### ♻️ 代码重构 (Refactoring)

- **OpenAIChatToolWindow 移除多余性能计时器与滚动同步调试日志** (`app/widgets/openai_chat_tool_window.py`): 性能计时器与调试日志清理。`9533fb5b`

#### 🔧 其他 (Chores & Build)

- **Revert renderer-watchdog 看门狗方案** (`app/widgets/...`, `tools/...`): 撤回 renderer 进程内存看门狗实施，stash@{0} 保留改动备查。`4e2ea42d`

#### 🔄 其他变更

- **整体代码结构可读性与可维护性提升** (`app/widgets/`, `app/widgets/cards/settings/`): 大型重构清理，38 文件 / +3393/-1027，整理命名与目录边界，减少跨模块耦合。`8e883970`

## [Unreleased]

### ✨ 新功能 (New Features)

- **插件市场下载进度条与取消** (`plugins/plugin-marketplace/ui/cancel.py` 新增, `plugins/plugin-marketplace/ui/cards.py`, `plugins/plugin-marketplace/ui/installer.py`, `plugins/plugin-marketplace/ui/archive_downloader.py`, `plugins/plugin-marketplace/.drifox-plugin/plugin.json`, `tests/plugins/test_plugin_marketplace_cancel_progress.py` 新增, `tests/plugins/test_plugin_marketplace_progress_ui.py` 新增): 安装/更新时行内出现 3px 细进度条，按钮变「取消」可点即中止——tarball 通道按 Content-Length 上报真实百分比，git 稀疏克隆改逐行读 stderr 解析 `Counting/Compressing/Receiving/Resolving/Updating` 各阶段百分比并按区间映射到整体进度（首次支持无 Content-Length 时的不确定滚动条）；取消走线程局部 CancelToken，阻塞点用 socket shutdown / `taskkill /F /T` 打断，下载完成后 seal 封盘使落位与装依赖阶段不可中断（避免插件目录停在半移动状态）；取消不计入失败记录、不弹错误、更新取消后自动重载旧版 UI。插件版本 0.5.0 → 0.6.0。
- **上下文交接（handoff）替代被动压缩** (`plugins/system-tools/tools/handoff_tools.py` 新增, `plugins/system-hooks/hooks/inject_handoff.py` 新增, `plugins/system-hooks/hooks/inject_handoff_guide.py` 新增, `app/core/context/handoff.py` 新增, `app/core/conversation/backend.py`, `app/main_widget.py`, `tests/core/test_handoff_context.py` 新增, `tests/core/test_backend_handoff.py` 新增, `tests/plugins/test_handoff_components.py` 新增): 上下文到阈值时不再直接清空会话，改为走交接：①新工具 `update_handoff` 让主智能体在关键节点自主把工作状态写成 `<project_root>/.drifox/handoff/<session_id>.md`（六节结构 + frontmatter 记 `updated_at` / `injected_into`）；②BuildSystemPrompt 注入交接指引（仅 primary）；③触发时先判新鲜度（`updated_at` 之后新增消息 ≤10 条且 ≤3000 token），新鲜直接切会话，过期才让主智能体补写一轮（复用主会话 prompt cache，比新开 context 的子智能体便宜）；④切会话前 `set_pending_handoff` 置位，`create_session` / `trigger_session_event` 两条 SessionStart 路径注入交接后清 pending、记 `injected_into`、发 `handoff_injected`，主窗口据此自动发「继续」指令；⑤旧会话由 `_auto_save_current_session` 完整落库可回查；⑥团队窗口 / 临时对话页 / 子智能体任务中禁用交接，走原 compaction 兜底（`compaction` 子智能体与 `compaction_cache` 全保留）。

- **left 卡片嵌入侧边栏右侧** (`app/widgets/tab_manager_window.py`, `tests/widgets/test_left_card_sidebar_embed.py` 新增, `tests/widgets/test_dock_repro2.py`): `container="left"` 的全局浮动卡（历史会话 / 快捷指令等）宿主从对话区 `dockSplitter` 左停靠区迁到 `#tabFrame` 内部新建的 `sidebarSplitter`，嵌在侧边栏圆角框内、TabPanel 右侧，视觉上从侧边栏长出，与对话区彻底解耦。交互语义：卡片打开时 TabPanel 自动收起让位（46px 图标条）、卡片区展开（默认 300px，按插件 per-card 记忆）、`#tabFrame` 整体加宽、对话区让位；卡片关闭时卡片区收 0、TabPanel 恢复打开前宽度、frame 缩回。拖主 splitter（tabFrame ↔ chatFrame）增量只加卡片宽度、TabPanel 保持不动；拖内部分隔条（TabPanel ↔ 卡片区）两者互借宽度、frame 总宽不变，可把 tab 列表重新拉开。实现：`_DockSideWrapper` 新增 `expandedChanged` 信号与伙伴窗格联动（`set_partner_pane`），`_sync` 重入改为置脏重跑（修卡片关闭后 wrapper 停留展开态）；宿主编排 `_on_left_card_area_toggled` / `_sync_tab_frame_cap` / 拖拽落定（`_on_splitter_manually_moved` + `_on_splitter_idle`）显式锁死内部分配 `[tab宽, 卡片宽]`，避免 QSplitter 按比例重排把 TabPanel 摊窄（实测 46→19）；`_apply_restored_panel_width` 启动补射在卡片展开期跳过。新增 10 条回归测试（结构 / 开关 / 主把手拖拽 / 内把手互借 / frame 上限）。**后续修复（同日）**：① 卡片打开期拖内部分隔条导致整个侧边栏宽度坍缩（实测 frame 被压到 60px、卡片区只剩 19px）——根因是 TabPanel.resizeEvent 的宽度自治在共享 splitter 场景下仍会 emit `sidebarToggled`，宿主随即把 frame 压到面板收起宽；新增 `TabPanel._left_card_present` 占位期抑制开关（卡片显隐时由宿主编排置位/复位），占位期面板只同步紧凑 UI、不发信号不自治。② 分隔条上下留空（未贯穿到 frame 上下内缘）——样式里的 `margin: 10px 2px` 改为 `margin: 0`。③ 主把手拖拽门控失效——`_on_splitter_manually_moved` 硬编码 `index != 0` 早退，而实测 `splitterMoved` 上报的是**右邻**窗格索引（左把手 = 1），导致拖拽会话从未开启；改为按把手位置判定（左邻须是 `_tab_frame`）。回归测试增至 15 条（新增坍缩防回归 / 主把手拖拽会话 / 分隔条贯穿样式）。
- **更新下载代理配置（直连 / 跟随系统 / 加速前缀 / 手动代理）** (`app/utils/update_proxy.py` 新增, `app/widgets/cards/settings/update_proxy_card.py` 新增, `app/utils/config.py`, `app/utils/utils.py`, `app/update_checker.py`, `app/widgets/cards/settings/llm_settings_card.py`, `tests/utils/test_update_proxy.py` 新增): 设置 → 更新页新增「更新下载代理」卡，四选一模式即改即生效。**加速前缀只作用于安装包下载**——实测 8 个主流 GitHub 加速站无一真代理 `api.github.com`（返回 200 的是自家首页 HTML），检查更新始终直连；下载域实测可用（`ghfast.top` 144KB/s vs 直连 38KB/s）。四种模式各自显式指定库参数：`direct`/`prefix` 走 `trust_env=False`（httpx 的 `proxy=None` 不生效，仍会读环境变量代理）、`system` 交给库默认、`http` 转发到指定地址。前缀为自由输入框（默认 `https://ghfast.top/`），带连通性测试按钮——探 release 小资产（287B SHA256SUMS，毫秒级）并**校验响应内容形态**，拦下「加速站返回自家首页 HTML 却给 200」的假阳性；测试在后台线程发起，25s 超时（实测网络受限时 ConnectTimeout 要 21s 才落地）。校验层拒绝 `socks5://` 并说明原因（socksio / PySocks 均未安装）。不做自动故障回退：前缀失败明确报错，静默直连会让用户误以为代理生效。与 plugin-marketplace 的 `proxy.json` 各管各的，互不依赖。25 条单元测试覆盖四模式改写/参数/校验/探测文案/内容判据。

- **系统级密钥存储（keyring）** (`app/utils/secret_store.py` 新增, `app/utils/config.py`, `app/core/config_sync.py`, `build.py`, `Drifox.spec`): 服务商 API Key / 旧版账户服务 OAuth token / GitHub token 迁入操作系统凭证库（Windows 凭据管理器 / macOS 钥匙串 / Linux Secret Service），app.config 落盘与云端同步不再含明文密钥（此前 API_KEY 与 GitHub token 会原样上传 旧版账户服务 私库）。`Settings.save()` 深拷贝后剥钥（toDict 内层与内存共享引用，必须隔离）、`load()` 后回填内存（须早于 config_id hash 迁移）；config_sync 两处「磁盘读回」路径（全量重载 / 旧版账户服务 token 恢复）同步回填，防跨设备同步后本机密钥丢失。降级 fail-open：keyring 未装 / 无后端 / 异常 / 开关关闭（`General/UseSystemKeyring`）→ 完全旁路，明文照旧。密钥不跨设备同步，新设备拉到配置后需重输；PyInstaller 下 keyring 后端发现走 entry points 收不齐，build.py / spec 按平台显式声明后端模块（jaraco/keyring #439/#468）。已知边界：OS 凭证库不防本机同用户进程读取；更换服务商 URL/Key 后旧凭据条目会残留在系统凭据管理器（条目名 `DriFox:provider/xxx`），可手动删除。10 条单元测试 + WinVaultKeyring 真机全链冒烟（迁移/剥钥/回填）。

- **编辑工具运行框的增删行数流式显示** (`app/core/tool_arg_lines.py`, `app/core/workers/chat_worker.py`, `app/widgets/message_card.py`, `plugins/system-tools/tools/_tool_desc.py`): write/edit/multi_edit 在参数流式接收期间显示 `+N/-M` 胶囊（复用完成框 diff 统计的 `.tool-diff-stats` 结构，运行中与完成态形态一致），取代对编辑场景没有信息量的 `(N字符)`。行数从 worker 手里的**半截 JSON 缓冲**估算：按字段取 `"field": "…"` 片段（未闭合截到缓冲末尾），转义感知计数（连续反斜杠奇数才是 `\n`），行数 = 换行转义数 + 1 对齐 diff 语义；同一 tool_call 内只增不减防正则失配抖动，完成后由真实 diff 统计接管。顺带修两处预览缺陷：progress 阶段路径字段扩展 `path/file_path/file/target`，且 path 未到达时显示「编辑文件中」而非空窗「准备中...」；`description` 与文件路径拼接时超 30 字符截断，保证路径不被单行省略裁掉。

- **file-tree 插件：图片 / 文本类文件卡片内预览** (`plugins/file-tree/ui/preview.py` 新增, `plugins/file-tree/ui/cards.py`, `tests/widgets/test_file_tree_preview.py` 新增): 文件树此前对任何文件只能「用默认程序打开」，在 IDE 之外快速看一眼截图、配置、日志都得跳出应用。改为双击可预览文件即在卡片内部切换到预览页（树页不销毁，返回后展开 / 选中 / 滚动原样保留）。①类型判定：图片走 `QImageReader.supportedImageFormats()`（按 Qt 实际能力，不硬编码后缀，跨平台自动跟随）、文本走代码 / 配置 / 文档后缀白名单 + `Dockerfile`/`Makefile`/`LICENSE` 等无后缀常见名，其余类型仍交系统默认程序，右键菜单同步只对可预览文件出现「👁 预览」。②图片视图自绘：以「适应窗口」为 1x 基准（小图不放大），Ctrl+滚轮或按钮 0.05x–20x 缩放且锚定光标位置，左键拖动平移、双击复位，图像小于视口时钳制居中。③文本视图 `QPlainTextEdit` 只读 + 等宽字体 + 左侧自绘行号区，跟随卡片主题（正文 / 行号 / 选区 / 滚动条）。④限流：文本 >1MB 或 >2000 行只读前 2000 行并顶部黄条提示；图片 >50MB 拒绝预览、像素 >2000 万按长边 4096 缩放载入（防 300MB+ QImage 冻结 UI）；含 NUL 字节的文件按二进制拒读。⑤编码 UTF-8（含 BOM）→ GBK → `errors="replace"` 三级兜底，不因编码失败丢预览。⑥预览态下顶栏刷新按钮改为重读当前文件（文件被外部改动可即时看），根目录监听与项目切换不再抢走预览页。39 条单元测试覆盖类型判定 / 行数截断 / GBK 兜底 / 大图缩放 / 缩放钳制 / 平移钳位 / 载入与刷新路径。

- **插件市场代理新增「系统代理」模式** (`plugins/plugin-marketplace/ui/proxy.py`, `plugins/plugin-marketplace/ui/cards.py`, `plugins/plugin-marketplace/ui/archive_downloader.py`, `tests/plugins/test_marketplace_proxy.py`): 市场加速页此前三种模式（前缀加速站 / 自建代理 / HTTP 正向代理）都要手填地址，本机挂着 Clash 等工具时还得去查端口再抄进来。新增 `system` 模式：启用后自动探测系统全局代理——Windows 读注册表 `HKCU\...\Internet Settings`（`ProxyEnable` + `ProxyServer`，兼容 `host:port` 与 `http=...;https=...` 分协议形式、https 优先，与 Clash/v2rayN「系统代理」开关同源），macOS 走 `scutil --proxy`，兜底环境变量（`HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` 大小写兼容）；选中后地址框只读并自动填探测结果，无需手填。行为语义与 HTTP 模式一致（httpx `proxy=` / git `-c http.proxy=` / URL 不改写），但每次使用实时探测：探测不到（系统代理开关关闭）自动直连不报错，测试连接在探测为空时明确提示「请先开启系统代理」；启用开关与保存按钮都会拦截探测空配置，避免保存一个实际直连的空代理。真机验证 `ProxyEnable=0` 时探测返回空走直连。新增 9 条单元测试覆盖 system 模式行为 / 探测地址解析 / 直连回落（fake winreg 隔离注册表依赖）。

### 🐛 问题修复 (Bug Fixes)

- **file-tree 顶栏分隔线呈洋红/黄色亮线（QSS 8 位 hex 被按 ARGB 解析）** (`plugins/file-tree/ui/cards.py`, `plugins/file-tree/ui/preview.py`): 分隔线原写 `border.name() + hex(alpha)[2:].zfill(2)`，产出 `#RRGGBBAA` 形态；而 QSS 与 `QColor` 的 8 位 hex 一律按 `#AARRGGBB` 解析（实测 `#ffffff1e` → `rgb(255,255,30)`，即 alpha 落进蓝通道），于是 `1e` 变成亮度值、alpha 恒为 255 —— 深色卡片上顶栏下方永远挂一条不透明亮线。改为 `rgba(r,g,b,90)` 显式写四通道；树项选中底色同理由 `accent_hex + "40"` 改为 `rgba(...,64)`（原先的 `40` 同样被当成蓝通道值，选中态实际是全不透明的近纯蓝）。新增的预览页头部复制同一写法时同步修正。

- **设置卡展开后底部大块空白 / 未选中模式的输入框浮出遮挡标题** (`app/widgets/cards/settings/update_proxy_card.py`): 两个叠加的 Qt 布局坑。① 说明文字原用 `BodyLabel(wordWrap=True)`，其 C++ `sizeHint` 按**理想宽度**算换行高度（该行理想宽需 52px，实际宽度只需 40px），四行累加使卡片底部空出 90px；改用 `_ElidedLabel`（`QSizePolicy.Ignored` + 单行省略，同 `render_advanced_card`）根治。此前试过覆写 `sizeHint()` 返回 `heightForWidth` —— **无效**，PyQt5 里布局对 `QWidgetItem.sizeHint()` 的调用不派发 Python override。② 隐藏子控件仍被算进行 `sizeHint`，改为从布局 `removeWidget` 真正摘掉；但仅摘布局不够，控件仍留在父控件可见性体系里，父控件 show 时以「无布局子控件」身份在 (0,0) 浮出来压住自己的标题，故摘除路径必须同时 `setVisible(False)`。修复后展开高度 441 → 351，底部余量 93px → 5px。

- **插话可打断 API 自动重试** (`app/core/workers/chat_worker.py`, `tests/core/test_retry_interject_abort.py`): 此前 `_make_api_call` 内部 15 次退避重试（5/10/15…s，累计最长 600s）期间 worker 阻塞在该函数内，而 `_hook_message_queue` 只在每轮 API 调用前由 `_inject_pending_hook_messages` 消费 → 报错重试期间发出的插话要等重试全部跑完才生效，表现为「发了消息 AI 长时间无响应」，实际只有点停止才能打断（停止还会把插话回收回填输入框）。修复：新增 `_has_pending_interject`（只探测不消费，取出后按原顺序放回）与 `_abort_retry_for_interject`（恢复协议错误重试的 partial 备份 + emit `retry_resolved` 收掉重试动画），在每轮 attempt 开头（限 `attempt > 0`，首轮遗留交给循环顶部正常消费）与退避等待循环（沿用 0.5s 粒度）探测插话，命中即放弃剩余重试并返回 `(None, None)`；主循环随后走 `not tool_calls_found` 完成路径把已接收内容落库，再由 `_drain_pending_hooks_before_exit` 注入插话并续跑一轮——保留上下文，不丢已生成内容，也不需要用户点停止。仅认 `_interject` 标记条目，TeamMail / SubAgentFinished 等不触发打断；worker 未持有 tool_executor（单测最小实例）时探测安全返回 False。3 条单元测试锁死：插话打断（只打 1 次 API、队列不被消费、发射 retry_resolved）、空队列照常重试、非插话条目不打断。


- **输入框在主题切换后停留在错误样式（楷体 placeholder + 青色下划线）** (`app/widgets/bottom_input_area.py`, `tests/widgets/test_input_theme_style_persistence.py`): `SendableTextEdit` 继承 qfluentwidgets 的 `TextEdit`，构造时被注册进 qfw `styleSheetManager`（LINE_EDIT 源）；DriFox 历史上用裸 `setStyleSheet` 覆盖为「透明融入卡片」样式，但任何一次 qfw `setTheme` 都会 `updateStyleSheet` 遍历重设所有注册 widget 的 Fluent QSS，把自定义样式顶掉——一旦 DriFox 刷新链因幂等跳过或异常中断没盖回，输入框就停留在 Fluent 白底描边样式（楷体 placeholder + 青色下划线，正是「主题更新后输入框变样」的观感）。修复：`_apply_input_style` / `_apply_agent_combo_style`（新增）改走 qfw 官方 `setCustomStyleSheet` 通道，自定义 QSS 并入 styleSheetManager 组合源，主题切换重设时自动携带不再被顶掉；并补 `:hover` / `:focus` / `:disabled` 三态显式透明覆盖（qfw 亮色 qss 的 focus 规则特异性更高，基础规则压不住白底与青色 border-bottom）。3 条回归测试锁死主题 LIGHT/DARK 往返样式存活、`refresh_style` 后仍存活、focus/hover 态不渗入。（同步 pyside6 74a0d290）

- **输入框工具计数在插件装/卸/热重载后不即时刷新** (`app/main_widget.py`, `tests/plugins/test_tool_count_refresh.py`): 输入框「危险/安全」计数（`_tool_count_label`）的刷新此前寄生在懒创建的工具控制卡上——未开过工具卡片的窗口，插件装/卸/热重载（registry 变更）后计数停在启动值；且 agent 激活的 `togglesChanged` emit 先于卡片的转发连接而丢失。修复：`main_widget.__init__` 直连两个数据源——registry `on_change` 回调（可能来自后台 watcher 线程，经新增 `_tool_registry_changed` 信号排队主线程）+ controller 的 `togglesChanged` / `activeAgentChanged` 信号，不再依赖卡片转发；两源统一走 0ms 单发去抖定时器（一次热重载重扫会产生几十次 notify，合并后统一刷 `_refresh_tool_toggle_btn`）。2 条回归测试验证「不创建工具控制卡时」registry 增删与 agent 权限注入都能即时刷新计数。（同步 pyside6 42d56151）

- **工具块 restore 判据根治（不再假设 markdown 必定重建）** (`app/widgets/message_card.py`, `tests/widgets/test_message_card_tool_box_disappear.py`, `tests/widgets/test_message_card_edit_tool_swallow_inflight.py`): save/restore 的 restore 条件由「未完成（`!_isFinished`）且 DOM 无同 id 块」收紧为「**DOM 无同 id 块**」。旧判据默认「已完成块的 markdown 一定会重建」，把「是否恢复」与「HTML 是否真的含该块」解耦——任何一次全量渲染的 HTML 缺块（在途旧快照落地、`_lazy_markdown_cb` 未刷新、注入失败、md 生成失败）都会让该块被 `el.remove()` 后无人恢复、永久消失，是「工具完成框被吞」的根因族。新判据只看 DOM：markdown 已重建同 id 块 → 跳过（防重复，行为与旧版一致）；没重建 → 把保存的块原样放回（无论是否 finished）。`_finishedSet` 不再参与判定，仅用于给恢复出的已完成块打 `data-restored-finished` 排查标记。既有用例 `test_save_restore_js_finished_blocks_not_restored` 改名为 `test_save_restore_js_restores_finished_block_when_html_missing_it` 并反转断言。

- **编辑类工具完成框偶尔被吞（在途异步渲染落地覆盖）** (`app/widgets/message_card.py`, `tests/widgets/test_message_card_edit_tool_swallow_inflight.py`): 非流式渲染在长正文（> `_ASYNC_HISTORY_RENDER_MIN_CHARS` = 6000 字符）下走线程池异步，HTML 快照在**提交时刻**生成；编辑类工具完成（`append_tool_result` 编辑分支）只做 JS 增量注入、刻意不触发渲染（防闪烁），因而不递增 `_render_seq`，在途旧快照不会被作废。旧结果随后落地时 `_needs_save_restore`（`_restore_finished_ids` 已含该 id）走 save/restore：save 把 DOM 中的完成框 `el.remove()`，`updateContent(旧快照 HTML)` 不含该块，restore 又因该 id 已 finished 跳过恢复 → 完成框永久消失（窗口 = 线程池渲染耗时，故表现为「偶尔」）。修复：编辑分支追加 `viewer.invalidate_inflight_render()`（递增 `_render_seq` + 清 `_render_pending`），在途旧快照过期丢弃；非编辑工具路径不变（`_schedule_render(immediate=True)`，新快照自带该块）。新增 5 条回归测试，其中契约断言锁死吞框组合（落地 JS 的 `_finishedSet` 含 id 而 `updateContent` HTML 不含 `data-tool-call-id`）。

- **提问卡片提交后关不掉、点击无反应** (`app/widgets/cards/card_manager.py`, `tests/widgets/test_question_card_stuck.py`): 修掉一处栈顶记账被抢走的竞态。`CardManager` 用 `visible_cards[容器]` 单值记「谁是栈顶」，而 L2 状态层的 `refresh_layer() → _apply_visible_set()` 会无条件覆写该单值；提问卡注册在 `BOTTOM` 且非 stackable，因此只要提问等待期间状态层刷过一次（子智能体进度刷新 / 紧凑卡 auto_hide 定时器 / 撤销卡 TTL / 新消息进队列，共 4 处可自发触发），记账就被换成状态卡或置空，此后 `hide_card("question")` 命中「记账不匹配」早退，widget 永不 `setVisible(False)`。表现为：提交后卡片仍压在输入框上方、再点提交/忽略全无反应（答案其实每次都送达、正文照常输出），而非提问卡独占的输入区隐藏与卡片隐藏是两条独立动作，前者成功后者失败。修复两处结构性问题且均不硬编码 `question` 字面量：① `_apply_visible_set` 写栈顶记账时，若现栈顶不在本次重算的管辖集内（非本层成员）则不抢，保住「question 覆盖一切」的优先级判定（`is_card_visible` 不再被侵蚀）；② `hide_card` 语义由「按记账判定该不该隐藏」改为「让指定卡消失」，新增 `_hand_over_stack_top` 只在记账确实属于本卡时交接、不动其他卡占位（同修 `multi_visible` 分支同类抢占）。5 条回归测试锁死关不掉路径、反复点击、优先级不被侵蚀，以及状态层在无提问卡时照常接管栈顶。

- **超长 API Key 无法存入系统凭证库，静默退回明文落盘** (`app/utils/secret_store.py`, `tests/utils/test_secret_store.py`): Windows 单个凭证 Blob 上限 2560 字节（`CRED_MAX_CREDENTIAL_BLOB_SIZE = 5*512`，utf-16 下 1280 字符），超出时 `CredWriteW` 直接失败（错误码 1783）。此前 `strip_secrets` 的 fail-open 逻辑「写入失败则保留明文」虽避免双丢，但 Windows 分支的 `set()` 不落任何日志，叠加后表现为**该服务商密钥静默以明文留在 app.config 里**——典型如 CodeBuddy 的 1472 字符 access_token JWT（需 2944 字节，溢出 384 字节），而其余短密钥正常入库，用户只看到「钥匙串已生效」与「某一条仍是明文」并存。修复：超限值自动分片，拆成 `provider/<id>#0..#n-1`，主条目只存 `\x00drifox:chunks:<n>` 标记，读取按标记拼回；向后兼容老条目（无标记按单片直读）；任一分片缺失返回空而非半截密钥；写入中途失败回滚已写分片、主条目保持原值；值改短时清理陈旧分片；删除时主条目与分片一并清理（主条目标记缺失时探测清理脏残留）。同时给 `strip_secrets` 的失败分支补 warning 日志，杜绝同类静默降级。10 条新增用例覆盖分片边界（含代理对不切断）、回滚、残缺分片、收缩清理与 1472 字符 key 的端到端闭环。

- **工作目录失效后自动回落主仓库根** (`app/utils/git_worktree.py`, `app/main_widget.py`, `tests/widgets/test_dead_workdir_recover.py` 新增, `tests/utils/test_git_worktree_zombie.py`): 会话曾在 `<主仓库>/.worktrees/<名>` 下工作时，工作树被删（本程序删 / 外部 `git worktree remove` / 手动删目录）后 `project_workdir` 表与实例缓存里仍是死路径——工作树页长期显示「工作目录不存在」的空态，文件工具也指向不存在的目录，只能手动点「更换」重选。新增 `GitWorktreeDetector.main_repo_from_worktree_path`（纯字符串反推主仓库根，不碰文件系统，工作树目录连同 `.git` 一起消失时仍可用）与 `resolve_workdir_or_main`（活目录原样返回，死路径且能推断主仓库根则回落），`MainWidget._recover_dead_workdir` 在 `_sync_working_directory` 的取值链末端调用一次，回落后同步写回实例缓存与 `project_workdir` 表，避免下次启动再读到死路径。非 `.worktrees` 形态的死路径（他机路径 / 未挂载盘）无法推断归属，保持用户原设置不动，仍走既有「无根目录 → 建临时工作目录」路径。

### ⚡ 性能优化 (Performance)

- **会话消息体惰性释放：长会话常驻内存 −107MB** (`app/core/chat_session.py`, `app/core/backend.py`, `tools/diag_session_mem_probe.py` 新增, `tests/core/test_session_message_release.py` 新增): 加载多个历史会话后，`SessionManager` 会把每个会话的完整消息体一直攥在内存里（默认最多 15 个）。实测（dev 库 283MB / 1721 会话，取最大的 15 个）：15 个会话全量常驻 RSS **+126.8MB**，单会话最大 **+26.9MB**（19.4MB blob / 228 条），而单次从 SQLite 反序列化重载只要 **22-56ms**。改为「当前会话 + 最近 `DEFAULT_KEEP_MESSAGES=3` 个常驻，其余只留元数据」：消息体经 `ChatSession.release_messages()` 释放，访问 `session.messages` 或 `switch_to_session()` 时经 `SessionManager` 注入的 loader 自动重载（对调用方透明）。同一实测场景 RSS 增量 **+126.8MB → +19.9MB**，稳态常驻 4 个会话。安全契约：未注入 loader 时一律不释放；重载器返回 `None`（如 HistoryManager 尚未就绪）时保持「已释放」状态而不写成空消息——空消息一旦被 save 覆盖 SQLite 就是丢历史，这是本次改动唯一的高危点，由 7 条回归测试锁死（含 `to_dict()` 导出路径先重载）。会话对象、索引与淘汰逻辑（`_evict_if_needed`）完全不变，仅消息体可换出。

## [v0.5.11] - 2026-09-13 (重新发布 #3)

自上一版本以来的变更 | 提交数：83 · 文件变更：169 · +12545/-4202 | 贡献者：dingma, drifox-bot

### ✨ 新功能 (New Features)

- **繁忙时 Enter 键行为（插话发送 / 排队发送）** (`app/main_widget.py`, `app/utils/config.py`, `app/widgets/bottom_input_area.py`, `app/widgets/cards/floating/queue_message_card.py`, `app/widgets/modules/input_card_module.py`, `app/core/workers/chat_worker.py`, `app/core/backend.py`, `app/core/conversation/executor.py`, `app/core/conversation/adapters/ui.py`, `app/core/engines/ui/engine.py`, `app/widgets/cards/settings/llm_settings_card.py`): 智能体运行时按 Enter 发消息不再强行停止 worker。通用设置新增「繁忙时 Enter 键行为」下拉（`Ctrl+Enter` 恒为另一行为）：**插话发送**（默认）把消息经 `backend._hook_message_queue` 注入当前 worker 对话流（TeamMail 同通道，worker 每轮 API 调用前消费），LLM 在工具迭代间隙即可看到并回复；worker 消费到插话时经新信号 `queued_user_injected` 通知 UI 结束旧回复卡并开新回复卡承接后续流式（跨线程 queued 保序保证先建卡后收 chunk），插入 API 前剥离 `_interject*` 传输键，落库为干净 user 消息；**排队发送**把消息存入对话内排队卡片（可积累多条，每条 15px 加粗文本 + 插入/编辑/删除三图标按钮，支持行内编辑），worker 自然结束后自动逐条续发（复用 worker 语义无缝开新一轮），手动停止不续发、未消费插话回填输入框不丢失，切会话清空队列（内存态不持久化）；排队消息不提前显示用户气泡，实际发送时才创建。含 `resolve_busy_behavior` 互反判定与排队摘要纯函数 8 条测试。

- **侧边栏智能折叠/展开** (`app/widgets/tab_panel.py`, `app/widgets/tab_manager_window.py`, `app/utils/config.py`, `tests/widgets/test_sidebar_smart_collapse.py`): 四条规则让左右折叠区「懂用户」—— ① **挤压即折叠**：折叠阈值 100px → 200px（对齐面板展开最小可用宽），面板被挤压到最小宽直接折叠成窄条，不再经历「压扁但没折叠」的废物区间，滞回区同步上移（展开 ≥210）；② **双面板协调（右先折）**：窗口放不下「会话栏 + 聊天区 + 工作台」时先瞬切收起工作台让位，释放后够用则保持会话栏展开，仍不够才折会话栏，恢复反向（先展左、再富余展右）；③ **空间恢复即展开**：自动展开的窗口增长门槛 200px → 80px（保留滞后防弹回），手动折叠永不自动展开（删除原 growth 豁免）；④ **启动记忆**：新增 `[UI] SidebarCollapsed` / `[UI] WorkbenchVisible` 两配置项，只记用户手动终态（按钮/拖拽松手落盘），挤压自动折叠不落盘，重启恢复上次选择；窗口大小/位置仍固定默认。19 条新测试 + 既有滞回回归适配。

- **worktree-manager 工作树管理工具** (`plugins/worktree-manager/tools/worktree_tools.py`): 新增 `manager_worktree` 单工具 action 分发（list/create/remove/merge，对齐 `manage_skill` 风格），建/删串行 Git 命令并经 `WorktreeChangeBridge` 跨线程 QueuedConnection 信号 → `SystemWorktreePage` 主线程自动刷新；写操作后清 `GitWorktreeDetector` 缓存；安全约束：拒删主仓库与当前会话工作目录所在工作树，拒合并主仓库自身；merge 冲突返回冲突文件与冲突块内容并保留现场不 abort，指引模型用文件工具解决后提交。

- **EV_PROJECT_CHANGED 项目变更协议** (`app/core/project_changed.py`, `app/main_widget.py`, `app/widgets/workbench_panel.py`, `app/plugins/registries/ui_plugin_registry.py`, `plugins/file-tree/`): 新增可选方法 `on_project_changed(project, workdir, window_id)` 协议 + 派发助手，MainWidget 在 `(project, workdir)` 实际变化处广播事件，工作台面板按可见插件页派发、UI 插件注册表派发当前可见浮动卡；框架处理 window_id 过滤与异常隔离；插件接入实现一行方法即可接收通知（历史卡/文件树均已对接）；`ui-plugin-creator` 文档补项目切换联动可选协议说明。

- **L2 state layer + 排队卡片 + 完成层分离** (`app/widgets/modules/card_manager.py`, `app/widgets/modules/input_card_module.py`, `app/widgets/cards/floating/queue_message_card.py`, `app/widgets/cards/floating/undo_delete_card.py`, `app/widgets/cards/floating/completion_container.py`): 卡片新增 `layer` / `stackable` / `visible_when` 元数据，L2 层允许多卡共存并绕过容器互斥，`visible_when` 谓词按应用状态动态显隐；新增 `COMPLETION` 容器类型让命令补全与 @ 文件提及卡与底部容器隔离避免高度冲突；排队消息卡按反馈重做（垃圾桶/编辑/大字 3 按钮 + 行内编辑 + 插入/删除图标），hover 渐进披露，气泡在「实际发送时」才创建（不预占用户气泡位）。

- **系统提示词剥离 + 消息摘要改进** (`app/core/conversation/executor.py`, `app/core/conversation/adapters/ui.py`, `app/core/engines/ui/engine.py`, `app/core/backend.py`, `app/core/message_content.py`): 新增 `strip_system_reminder()` 在插话消息注入 API 前剥离 `_interject*` 传输键，落库为干净 user 消息；消息摘要路径同步改进。

- **历史会话迁浮动卡 + 行式重构 + 置顶/移动项目** (`plugins/history-manager/ui/history_card.py`, `plugins/history-manager/ui/history_page.py`, `plugins/history-manager/ui/components/`, `app/utils/history_manager.py`, `app/core/store/session_repository.py`, `app/core/store/session_store.py`): 历史会话从侧边栏迁入左侧停靠区常驻浮动卡（`de49617c` + `c90d9f6c`），文件树迁右侧工作台页签并缩写；条目重构为行式布局（去边框/圆角/底色紧凑、padding 4px，hover 浮现重命名/归档）；新增 `pinned` 字段（sessions 表 + `update_session_pinned` 门面），置顶分组渲染 + 行内 📌 图标 + 右键「移动到项目/归档」；项目选择器改为自定义 ComboBox，支持搜索框上方下拉「全部项目」+ 各项目，选全部时行带项目标签，底座 `_load_session_from_record` 自动切工作目录；项目面板迁入历史插件并美化（折叠头+搜索框+180px 限宽+中间省略，「新会话」按钮）。

- **UI 插件热重载精准化 + 主题 QSS 统一注册与重放** (`app/widgets/ui_plugin_hot_reload.py`, `app/plugins/registries/ui_plugin_registry.py`, `app/widgets/theme/style_registry.py`): UI 插件热重载改为基于 slot 声明的精准刷新机制（删除原全量重建），新增弱引用管理防访问冲突；主题切换新增订阅与 `refresh_style()` 公开方法；主题 QSS 统一注册表 + 重放机制让动态 UI 元素也能随主题切换刷新样式；新增 `ExpandSettingCard` 高度动画处理动态内容（含文档坑点说明）。

- **UI 命令版本化 + 侧边栏快捷搜索持久化** (`app/core/ui_command_version.py`, `app/widgets/cards/command/`, `app/widgets/cards/sidebar/`): UI 命令新增版本号支持动态缓存管理（命令卡片与侧边栏条目共享版本链路），刷新后保留搜索过滤词（保存/恢复路径）。

- **Win11 DWM 圆角与边框抑制 + CodeWebViewer 滚动恢复** (`app/widgets/win11_dwm.py`, `app/widgets/code_web_viewer.py`): Win11 平台启用 DWM 圆角并抑制系统边框（含图标资源）；新增滚动位置恢复测试与回归用例。

- **主题感知图标资源** (`plugins/history-manager/ui/history_card.py`, `app/core/plugin_host_service.py`): hover 置顶按钮接入主题感知「置顶」图标；项目选择器图标随主题切换。

- **历史管理器辅助门面** (`app/utils/history_manager.py`): `HistoryManager` 新增 `pinned` 字段支持 + 项目列表门面；`clear_old_subagent_tasks` 返回删除计数便于上层展示。

- **条目 Tag 皮肤与生命周期管理** (`app/widgets/tag_skin.py`, `app/widgets/welcome_card.py`): Tag 皮肤新增动态调色板与图标分配；欢迎卡用弱引用管理防访问冲突；UI 控件生命周期增强防访问越界。

### 🐛 问题修复 (Bug Fixes)

- **默认窗口尺寸调为 960x800** (`app/utils/config.py`): 提升默认显示效果。
- **排队卡 msg_id 赋值前引用崩溃 + followContent 高度不刷新** (`app/widgets/cards/floating/queue_message_card.py`, `app/widgets/modules/card_manager.py`): 修复排队卡构造时 `msg_id` 尚未分配就被引用导致 `NoneType` 异常；声明 `followContent` 后容器出入栈不再丢失高度。
- **SystemCardFrame 高度调整防抖** (`app/widgets/cards/floating/system_card_frame.py`): 加防抖定时器同步父容器高度，避免频繁布局抖动。
- **工作台页残缺 context 自愈** (`app/widgets/workbench_panel.py`, `plugins/file-tree/`): 修复工作台页 `_page_context_incomplete` 判据只查键存在不看值导致 `backend=None` 的坏页被判完整的 bug；文件树页卡在「正在加载」和工作树页未识别工作目录均已修复。
- **hardware 档 GPU 合成闪烁** (`app/utils/render_env.py`): 默认禁 GPU 合成并关低端模式，规避双合成器纹理交换闪烁。
- **system-cleaner 内存释放竞态崩溃** (`plugins/system-cleaner/`): 内存释放改为分拍执行，修复与 WebEngine 回调竞态导致的 access violation 闪退。
- **技术支持图片恢复** (`images/技术支持.jpg`): 修复 cleanup 误删。
- **行式历史条目 hover 操作按钮** (`plugins/history-manager/ui/history_card.py`): 渐进披露与右键菜单修复置顶/移动项目信号链。

### ♻️ 代码重构 (Refactoring)

- **底部工具栏与停止按钮结构调整** (`app/widgets/modules/bottom_toolbar_module.py`, `app/widgets/modules/input_card_module.py`, `app/widgets/cards/floating/queue_message_card.py`): 布局结构调整配合 L2 state layer 与 COMPLETION 容器分离。
- **separate completion layer from bottom container** (`app/widgets/modules/card_manager.py`, `app/widgets/modules/input_card_module.py`): 命令与文件提及卡从 BOTTOM 容器迁出至独立 COMPLETION 容器，避免与底部容器的高度冲突。
- **历史会话数据职责剥离** (`app/main_widget.py`, `app/utils/history_manager.py`): 主窗口不再直接拉历史数据，刷新改为触发插件页自拉；项目切换/置顶/移动直走数据服务。
- **历史会话条目重构为行式** (`plugins/history-manager/ui/history_card.py`): 归档条目收敛为行式布局；hover 渐进披露操作按钮；page_id 引用同步更新。
- **system-ui 拆分为 artifacts-manager + history-manager** (`plugins/system/`): 按职责拆分为两个独立插件，注册表 page_id 引用同步更新。
- **page_id 引用统一** (`app/widgets/workbench_panel.py`, `plugins/`): worktree/history 插件 page_id 引用同步更新。
- **移除调试日志** (`app/widgets/openai_chat_tool_window.py`, `app/widgets/cards/message_card.py`): 清理 OpenAIChatToolWindow 与 MessageCard 的调试日志。

### 🧪 测试 (Tests)

- **侧边栏折叠滞回回归用例** (`tests/widgets/test_sidebar_smart_collapse.py`): 200px 阈值适配既有滞回回归。
- **不闭合图表栅栏与注册标签检测** (`tests/widgets/test_streaming_output.py`): 新增回归测试覆盖未闭合的 echarts 围栏与已注册的自定义标签（streaming 输出场景）。
- **消息防规范化伪造空参数** (`app/core/store/session_repository.py`, tests/): lightweight messages 防止 normalization 伪造空 arguments。
- **滚动位置恢复** (`tests/widgets/test_code_web_viewer.py`): CodeWebViewer 滚动位置恢复回归测试。

### 📚 文档 (Documentation)

- **ui-plugin-creator 补项目切换联动协议说明** (`plugins/system-skills/skills/ui-plugin-creator/references/`): 项目切换联动可选协议说明文档。
- **坑点库补充展开卡高度动画** (`docs/`): `ExpandSettingCard` 动画与动态内容冲突坑点文档化。
- **繁忙时 Enter 行为功能记录** (`docs/`): 功能变更文档记录。
- **侧边栏智能折叠变更记录** (`docs/`): 变更文档记录。

### 🔧 其他 (Chores & Build)

- **plugin.json 自动重新生成** (`plugins/marketplace.json`, `plugins/system/marketplace.json`): 3 次由 GitHub Actions 自动同步生成 [skip ci]。

### 🆕 重新发布 #3 增量（自上次重新发布起）

基于上次重新发布 v0.5.11 的增量变更 | 提交数：7 · 文件变更：32 · +2396/-290 | 贡献者：dingma

#### ✨ 新功能 (New Features)

- **新 Tab 启动性能优化** (`app/core/backend.py`, `app/core/deferred_task_queue.py`, `app/main_widget.py`, `app/utils/preheat.py`, `app/widgets/coding_plan_ring.py`, `app/widgets/modules/bottom_toolbar_module.py`, `app/widgets/modules/system_cards_module.py`, `app/widgets/tab_manager_window.py`, `main.py`, `plugins/worktree-manager/ui/branch_chip.py`, `tests/`): 新增 `DeferredTaskQueue` 延迟任务队列（208 行新模块）把非阻塞初始化任务入队到主循环空闲时段执行；`Preheater` 工具预热器（60 行新模块）把工具注册/Schema 预热从首启路径剥离；首屏卡片渲染、系统卡片懒加载、tree_refresh 防抖（82 行新测试覆盖 50/100/200/300ms 多场景）；main 入口精简与 CodingPlanRing 路径优化；`worktree-manager` BranchChip 修复热路径样式拼接。含 `tests/perf/test_new_tab_baseline.py` (615 行) + `tests/perf/test_shell_first_boot.py` (176 行) + 12 项新单测。7a8cda90。
- **侧边栏自动折叠阈值提升** (`app/widgets/tab_panel.py`, `tests/widgets/test_sidebar_smart_collapse.py`, `tests/widgets/test_tab_panel_compact.py`, `plugins/system-tools/.drifox-plugin/plugin.json`, `tests/plugins/test_websearch_config_card.py`, `plugins/system-skills/skills/plugin-creator/SKILL.md`, `plugins/system-skills/skills/ui-plugin-creator/SKILL.md`): 自动折叠宽度调整改善侧边栏行为，相关测试同步更新；`system-tools` 插件 JSON 补 `tools_dir` 字段；`plugin-creator` / `ui-plugin-creator` SKILL.md 同步说明。f688e5fa。
- **插件配置 select 字段改为下拉 ComboBox** (`app/widgets/cards/settings/plugin_config_card.py`, `tests/plugins/test_plugin_config_card.py`): 渲染层选择字段由单选列表改用下拉 ComboBox，配置更紧凑。24a60aa4。
- **插件配置 select 字段垂直单选列表过渡版** (`app/widgets/cards/settings/plugin_config_card.py`, `tests/plugins/test_plugin_config_card.py`): 过渡 commit，下拉 ComboBox 之前先试垂直单选列表（19+/60- 重构）。219e9eb9。
- **loop policy 增强：退出前消息注入** (`app/core/workers/chat_worker.py`, `tests/core/test_chat_worker_drain_hooks_before_exit.py`): ChatWorker 在退出循环前消费 hook 消息队列，避免插话消息成孤儿；测试用例扩展覆盖退出时序（80+/24- 调整，新增 69 行守卫测试）。456d079f。

#### 🐛 问题修复 (Bug Fixes)

- **SendableTextEdit padding/高度计算微调** (`app/widgets/bottom_input_area.py`): padding 与高度计算调整提升布局一致性（+7/-7 平衡调整）。f982fc38。

#### 📚 文档 (Documentation)

- **ui-plugin-creator 沉淀实战经验** (`plugins/system-skills/skills/ui-plugin-creator/SKILL.md`, `plugins/system-skills/skills/ui-plugin-creator/references/pitfalls.md`, `plugins/system-skills/skills/ui-plugin-creator/references/plugin-config.md`, `plugins/system-skills/skills/ui-plugin-creator/references/templates-entries.md`): 新增 pitfalls.md (57 行) + plugin-config.md (127 行)，覆盖声明式配置、云端 worker、模板生效通道实战经验；templates-entries.md 调整（36 行）。4613eacf。

## [v0.5.10] - 2026-09-11 (重新发布 #5)

自上一版本以来的变更 | 提交数：97 · 文件变更：477 · +31646/-28793 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **附件胶囊悬浮图像预览** (`app/widgets/simple_hover_tooltip.py`, `app/widgets/bottom_input_area.py`): 输入框附件栏的图像附件胶囊，hover 400ms 后自绘气泡内直接预览缩略图（最大边 220px，`QImageReader` 先读尺寸再降采样解码，避免大图全量载入内存；EXIF 自动转正、gif 取首帧），图下方保留原有路径/大小文本；读取失败或非图像（含 svg/ico 插件缺失场景）自动回退纯文本 tooltip，文件失效（`_missing`）不预览。实现上给 `SimpleHoverTooltip` 增加图像绘制分支与 `set_pixmap()`，`_HoverTooltipFilter` 新增 `set_image_loader()` 回调（每次显示重读文件，所见即所得），新增公开入口 `get_hover_filter()` / `load_preview_pixmap()` 供其他控件复用。

- **渲染页手动重启项** (`app/utils/app_restart.py`, `app/widgets/cards/settings/render_restart_card.py`, `app/core/single_instance.py`, `app/widgets/cards/settings/llm_settings_card.py`, `tests/utils/test_app_restart.py`): 「渲染」页首项新增「手动重启」卡 —— 右侧「立即重启」按钮拉起新进程并退出当前实例，左侧文案实时显示「有 N 项变更待重启生效」（挂载时记录 Render 组 10 个配置基线，任一变更即高亮计数）。两个关键点：① 子进程环境必须剥离 `QTWEBENGINE_CHROMIUM_FLAGS` / `QT_OPENGL` / `QT_ANGLE_PLATFORM`（否则 apply_render_env 的 setdefault 让新进程沿用旧值，重启等于白重启）；② 剥离一次性内部参数 `--configure-auto-start=*` / `--startup-error-file=*`（重放会让新进程走 helper 分支直接退出）。另给 `single_instance` 增加 `release_current_lock()`：开启「单实例限制」时先放锁再拉起，避免新进程 try_lock 失败后「通知旧窗口并退出」导致点了重启程序反而没了；4 条单元测试覆盖命令构造与环境变量剥离。
- **移除「自动」渲染后端 + 说明随档位变化** (`app/utils/render_env.py`, `app/utils/config.py`, `app/widgets/cards/settings/render_backend_card.py`, `app/widgets/cards/settings/llm_settings_card.py`): 原 `auto` 档名不副实 —— 它不检测机器，只是读人工放置的 `~/.drifox/software_render` 标记文件 / `DRIFOX_SOFTWARE_RENDER` 环境变量，故从 UI 与校验器中移除，**默认值改为 `software`（WARP，CPU 光栅，不碰显卡驱动）** —— 出厂即最稳路径，硬件档由用户显式选择；旧检测链（`DRIFOX_SOFTWARE_RENDER` / `~/.drifox/software_render` 标记文件）一并删除，配置里残留的 `auto` / 手改非法值 / 缺 key 一律按出厂默认 software 处理。同时新增 `RenderBackendCard`：头部说明**跟着所选档位变**（如「真实显卡跑 D3D11，最快」/「Qt + Chromium 双侧 CPU 兜底」），展开后每个单选项挂 tooltip 写清实现路径与适用场景 —— 基类只有一个共用 content，6 个档位挤一行说不清差别。
- **渲染后端新增三个排障档** (`app/utils/render_env.py`, `app/utils/config.py`, `app/widgets/cards/settings/llm_settings_card.py`, `app/widgets/cards/settings/render_status_card.py`, `tests/utils/test_render_env.py`): `RenderBackend` 在 auto / hardware(D3D11) / software(WARP) / software_gl(Mesa) 之外补上 —— **Vulkan**（`QT_ANGLE_PLATFORM=vulkan`，新显卡/新驱动上可能比 D3D11 稳）、**D3D9**（老机器 / Win7 这类没有 D3D11 的系统）、**SwiftShader**（Qt 侧走 WARP + Chromium 追加 `--use-angle=swiftshader --enable-unsafe-swiftshader`，Qt/Chromium 双侧都绕开显卡驱动的双保险）。三者均为排障档，下拉里标注「排障 / 老机器 / 双保险」；GPU 段联动也跟着改：vulkan / d3d9 与 hardware 同路径（保留 GPU 进程），swiftshader 与 WebGL 开同路径（保留 GPU + 软件光栅兜底）。回显侧 SwiftShader 无法从 QT_ANGLE_PLATFORM 认出（它仍是 warp），改靠 `--use-angle=swiftshader` 识别；4 条单测覆盖档位映射、GPU 段联动与回显识别。
- **GL 上下文/ES 属性纳入渲染配置** (`main.py`, `app/utils/render_env.py`, `app/utils/config.py`, `app/widgets/cards/settings/llm_settings_card.py`, `app/widgets/cards/settings/render_status_card.py`, `tests/utils/test_render_env.py`): 原 main.py 无条件设置的 `Qt.AA_ShareOpenGLContexts` / `Qt.AA_UseOpenGLES` 纳入 `[Render]` 组管控 —— ① 新增 `ShareGLContexts`（默认开 = 历史行为）：共享 GL 上下文省约 12.7% per-view 常驻内存，代价是所有消息卡共用一个上下文，多卡/图表闪烁排查时可一键关闭；渲染页新增开关卡。② `AA_UseOpenGLES` **不单独暴露**，改由 `RenderBackend` 推导：ANGLE 档（hardware/software）开启、`software_gl`（Mesa llvmpipe 桌面 GL）关闭 —— 此前它对兜底档也强制 ES，与「最慢最稳」初衷冲突，本次一并修正。二者都是 Qt 属性而非环境变量，故 `apply_render_env` 新增 `applied_settings()` 留档，「当前生效参数」卡的文案与复制内容都会显示这两个开关的实际状态；3 条单测覆盖推导、非法值回退与留档读取。
- **渲染页「当前生效参数」回显 + 后台渲染节流开关** (`app/utils/render_env.py`, `app/widgets/cards/settings/render_status_card.py`, `app/utils/config.py`, `app/widgets/cards/settings/llm_settings_card.py`, `tests/utils/test_render_env.py`): 渲染页新增只读「当前生效参数」卡，读环境变量反查本次进程真正生效的后端（`QT_OPENGL` / `QT_ANGLE_PLATFORM`）与 flags 摘要（进程上限 / JS 堆 / 开关数），hover 看完整串、icon-only 按钮一键复制、另一按钮把 Render 组全部写回默认值（仍需重启）—— 解决「改完不知道生没生效、误调没退路」。新增 `[Render] DisableBackgroundThrottling`（默认关 = 保持 Chromium 原生节流），开启后追加 `--disable-renderer-backgrounding` + `--disable-backgrounding-occluded-windows`，针对长对话离屏卡片被降优先级导致的流式卡顿；6 条单测覆盖默认值/非法值回退与回显解析（含非 Windows 未设 ANGLE 场景）。
- **渲染页高级配置折叠卡（开关列表）** (`app/widgets/cards/settings/render_advanced_card.py`, `app/widgets/cards/settings/llm_settings_card.py`): `DisabledFeatures` / `ExtraChromiumFlags` 两项此前只能手改 `app.config` [Render] 组，现收进渲染页末尾的「高级配置」折叠卡 —— 折叠态显示「已调整 N 项 / 全部保持默认」，展开后**一条一项 + 右侧 SwitchButton 的扁平列表**（不分组、不用 chip）：每行「名称 | 描述 | 开关」，列布局与「工具配置」ItemRow 对齐（名称固定 150px、描述用省略号标签居中撑开、开关在最右），共 13 项（7 个 Chromium 开关：LCD 文字渲染 / 垂直同步 / 部分光栅 / 声音 / 本地文件访问 / 自动播放 / sRGB 色彩统一；6 个 feature：网页翻译 / 投屏 / 加载优化提示 / 窗口遮挡计算 / 前进后退缓存 / 音频独立进程）。开关一律读作「这个能力开不开」：`disable` 类（能力默认开）关掉才写入值、`allow` 类（能力默认关）打开才写入值，mode 写在清单里不会搞反；底层仍写回 `DisabledFeatures`（逗号分隔）/ `ExtraChromiumFlags`（空白分隔），预设之外的旧值原样保留。chip 文案直接显示当前状态（「垂直同步：开 / 关」，点一下翻转），消除「勾选是开还是关」的歧义；chip 容器高度主动管理（`FlowLayout` 容器在布局未激活时 `QWidget.sizeHint()` 会累加子项 sizeHint，撑出约 150px 空白）；
- **单实例限制开关** (`main.py`, `app/utils/config.py`, `app/widgets/cards/settings/llm_settings_card.py`): 通用设置页新增「单实例限制」开关，开启后同时只允许运行一个 Drifox 实例（二次启动通过 IPC 激活已有窗口后退出），关闭可多实例并行；默认关闭，与历史行为一致，修改后重启生效。
- **Webview 渲染环境变量配置化** (`main.py`, `app/utils/render_env.py`, `app/utils/config.py`, `app/widgets/cards/settings/llm_settings_card.py`, `tests/utils/test_render_env.py`): main.py 硬编码的 `QT_OPENGL` / `QT_ANGLE_PLATFORM` / `QTWEBENGINE_CHROMIUM_FLAGS` 换算抽到新模块 `render_env.py`（Qt 加载前裸 JSON 读取 `app.config` [Render] 组，纯 stdlib 零依赖）；设置界面新增「渲染」页（渲染后端 auto/hardware/software/software_gl、WebGL 解禁、renderer 进程上限、单卡 JS 堆、低内存模式、平滑滚动、Canvas 抗锯齿，共 7 张卡片，全部重启生效）；默认值与历史硬编码逐字一致，升级零变化；旧检测链（`DRIFOX_SOFTWARE_RENDER` / `DRIFOX_ENABLE_WEBGL` 环境变量 → `~/.drifox` 标记文件）保留为 auto 档；外部已设相关环境变量时保持 setdefault 优先；DisabledFeatures / ExtraChromiumFlags 两项为高级项，走配置文件直达；25 条单元测试覆盖档位/钳制/非法值回退/外部优先级/非 Windows 平台限定。
- **渲染状态卡简化后端显示** (`app/widgets/cards/settings/render_status_card.py`): 去除冗余的 GL 模式信息，文案只保留后端类型与运行时状态。
- **移除未用 gateway 通信平台配置** (`app/gateway/`): 清理未启用的通讯平台注册项，缩减依赖面与维护成本。
- **桌面宠物功能默认关闭** (`app/widgets/pixmap_pet.py`、`app/utils/config.py`): UI 设置中桌面宠物开关默认关闭，避免对部分用户造成视觉干扰。
- **清理/更新/新增图片资源** (`assets/`、`app/widgets/`): 删除未引用图片优化体积，更新并补充部分图标/插画改善视觉效果。
- **应用内更新改为半静默安装** (`app/update_checker.py`, `dist/installer.iss`): 点「立即更新」后不再需要一步步点完 Inno 向导 —— 下载完成即以 `/SILENT` 拉起安装器（只留进度条窗口，进度可见、全程零点击），配 `/NORESTART` `/SP-` `/CLOSEAPPLICATIONS`，并写 `%TEMP%\Drifox-Setup.log` 便于失败回溯。安装器侧配套三项：`CloseApplications=yes` + `CloseApplicationsFilter=*.exe,*.dll,*.chm`，让没退干净的旧进程被直接结束（否则 `[InstallDelete]` 清 `{app}` 会因文件占用失败）；`RestartApplications=no` 避免与下面的自动启动双开；`[Run]` 新增一条 `skipifnotsilent` + `runasoriginaluser` 条目，静默装完自动以原用户身份拉起新版本（不继承安装时的管理员权限），而双击交互安装仍走完成页复选框。刻意**不加** `/SUPPRESSMSGBOXES`：安装出错时保留提示，否则静默失败用户无从得知。下载进度框收尾改为「正在安装更新，完成后将自动启动…」后随主程序退出，交接给安装器自己的进度条。
- **plugin-creator / ui-plugin-creator 技能重建为轻量路由形态** (`plugins/system-skills/skills/plugin-creator/`, `plugins/system-skills/skills/ui-plugin-creator/`): 两份 SKILL.md 由长文压成纯路由表（plugin-creator 681→139 行、ui-plugin-creator 229→122 行），正文只留「做什么 → 读哪个 reference」的调度，细节下沉到 references/ 按需加载（plugin-creator 6 件：components/manifest/publishing/testing/troubleshooting/workflow；ui-plugin-creator 19 件：architecture/checklist/modifying/patterns/pitfalls/workflow + widgets 系列 6 件 + templates 系列 6 件 + testing-vendor）；新增 `evals/trigger-eval.json`（16 / 15 cases）做触发准确率回归；新增 `scripts/check_skill_package.py` 校验包结构、frontmatter 与引用完整性；examples/ 补齐 tool-plugin、config-schema-plugin、gateway、floating-card、welcome-tab 五类可跑样例。

### 🐛 问题修复 (Bug Fixes)

- **恢复 qframelesswindow TitleBarBase.eventFilter 的 setMaxState 鸭子类型** (`app/main_widget.py`): eventFilter 拦截路径补回 `setMaxState` 调用，修复最大化按钮在某些情况下失效的问题。
- **修复仓库根路径解析与跨模块导入（archive 移动后断裂）** (`tests/`、`conftest.py`): 多文件依赖的 `REPO_ROOT` 相对路径改为 pytest 注入或环境变量派生。
- **补齐 8 个文件缺失的 typing 导入** (`app/`、`tests/`): 修复 `NameError: name 'Optional' is not defined` 等未定义名称错误。
- **修复 Python2 风格 except 与未闭合字符串（59+1 处，P0）** (`app/`、`tests/`): 残留的 `except A, B:` 与多行字符串未闭合语法统一改为 Python3 风格，解除 pytest collection 阻塞。
- **导航图标主题感知动态切换** (`app/widgets/navigation/_resolve_nav_icon.py`): 根据当前主题返回对应图标，修复深色/浅色主题切换后图标不更新的问题。
- **ui-plugin-creator 模板文档断链** (`plugins/system-skills/skills/ui-plugin-creator/`): 2076 行的 `references/templates.md` 按用途拆为 templates-cards / templates-entries / templates-plugins / templates-renderers / templates-welcome-tab / templates-workbench 六件，示例代码 `card_template.py` 从 `references/` 迁到 `assets/`，并同步修正各文档内链；`check_skill_package.py` 一并修掉跨包路径误判（`drifox-dev/references/...` 曾被当作本包断链）。

### ♻️ 代码重构 (Refactoring)

- **改进内存管理与渲染回退逻辑** (`app/utils/render_env.py`、`app/main_widget.py`): 优化渲染管线内存回收路径，回退档不再盲目重置 WebEngine profile。
- **finish_streaming 强制 dock 状态管理** (`app/widgets/message_card.py`): 中断/异常路径下也保证 dock 状态一致，避免 UI 状态泄漏。
- **抽出 diff_highlight 模块解除 utils→widgets 反向依赖** (`app/utils/diff_highlight.py`、`app/widgets/`): 高亮工具下沉到 utils，widgets 改为调用方。
- **移除未引用死代码（T1 高置信集合）** (`app/`): 静态分析 + 引用检查确认无引用的函数/类/变量批量删除。
- **清理死分支与未用导入** (`app/`): 去除明显的死代码与未使用 import。
- **gateway 死代码裁剪（20 符号）与协议/休眠 API 恢复（6 符号）** (`app/gateway/`): 按裁定结果批量删除已确认无引用的符号，同时恢复被误删的协议接口。
- **移除未引用的 widget 方法（Qt-callback 筛选后）** (`app/widgets/`): 通过回调信号链筛选出无上游调用的 slot 方法并删除。
- **测试文件归档与诊断脚本清理** (`tests/`): 73 个平铺测试文件按模块归档到子目录，10 个过期诊断脚本删除。
- **测试 fixture 重命名消歧义** (`tests/`): 把 `tm` / `fresh_tm` / `fresh_registry` 等易混淆 fixture 名统一为可区分的命名。
- **测试 fixture 合并到 conftest** (`tests/conftest.py`): 跨多个测试文件重复定义的 fixture 集中到 conftest，净减少 297 行。

### 🔧 其他 (Chores & Build)

- 升级版本号至 v0.5.10（`pyproject.toml`、`app/utils/config.py`、`dist/installer.iss`、`README.md`）
- **移除未用依赖 qtpy/jsonschema/aiohttp** (`pyproject.toml`): 三方依赖清单清理。
- **重组 docs/reports 目录、精简 8 篇过时文档、采用严格 gitignore 白名单（A2）** (`docs/`、`.gitignore`): 文档结构整理与仓库 ignore 规则强化。
- **清理未用脚本/临时文件/未引用资产** (`scripts/`、`assets/`): 仓库批量瘦身。
- **移除或跳过孤立测试（引用已删除插件）** (`tests/`): 配合插件清理同步移除/标记失效测试。

### ✨ 新功能 (New Features)

- **hover 热路径样式防抖 + `_parse_branch_header` 历史缺陷修复** (`app/widgets/hover_style_guard.py`、`app/widgets/cards/settings/model_selector_card.py`、`app/widgets/cards/settings/project_selector_card.py`、`app/widgets/cards/floating/question_floating_widget.py`、`plugins/assistant_hub/hooks/project_notes.py`、`tests/utils/test_worktree_create_switch.py`): ① 新增 `app/widgets/hover_style_guard.py` —— `style_if_changed(target, ss)` 仅在样式串与当前不同时才 `setStyleSheet`，并返回是否真正应用。背景：Qt 对 `setStyleSheet` 不论内容是否变化都会全量重解析 QSS + unpolish/polish + relayout，平滑滚动区（qfw SmoothScroll 引擎 60fps 合成 wheel 事件）里鼠标下的行持续变化，enter/leave 若无条件 `setStyleSheet` 会叠加成每帧两次的样式风暴，表现为滚动掉帧。统一约定三态样式收敛到一个纯函数（state → 样式串），enter/leave 各调一次，串未变则零开销跳过。已接入 ModelItem（model_selector_card.py，内联同款串比较）/ ProjectItem（project_selector_card.py） / `_CustomInputCard`（question_floating_widget.py）三处。同时顺手修了 assistant_hub `project_notes._parse_branch_header` 的三处历史缺陷：空仓库头行 `## No commits yet on main` 解析为 branch="No"、单独 `[behind N]` 形态丢失 behind、点号分支名 `release/1.2.3` 被截断为 `release/1`；ahead/behind 改用裸词独立匹配，兼容 `[ahead N]` / `[behind N]` / `[ahead N, behind N]` 三种形态。配套新增 `tests/utils/test_worktree_create_switch.py`（169 行，覆盖 worktree 复用/创建/重命名路径 + 全部 branch header 解析形态）。

### 📚 文档 (Documentation)

- **ui-plugin-creator 新增 5 条 UI 插件陷阱与 plugin-creator 热重载排查** (`plugins/system-skills/skills/plugin-creator/references/troubleshooting.md`、`plugins/system-skills/skills/ui-plugin-creator/references/pitfalls.md`): pitfalls 新增 `QPlainTextEdit 高度自适应：document().size() 返回行数非像素，需按 fontMetrics + viewport 宽估算`、`ExpandSettingCard 覆写 _adjustViewSize 后折叠失效（setExpand 调 _adjustViewSize 覆盖 setFixedHeight(0) hack）` 等 5 条踩坑；plugin-creator troubleshooting 补充 `SkillNotFoundException` 排查步骤。

### 🔧 其他 (Chores & Build)

- **uv.lock 依赖锁更新** (`uv.lock`): `uv lock` 同步三方依赖到当前 lock 状态，1410 行变更（705 +/-）。

### 🆕 重新发布 #3 增量（自 v0.5.10 #2 起）

基于 `v0.5.10` (重新发布 #2) 标签的增量变更 | 提交数：5 · 文件变更：28 · +1366/-525 | 贡献者：dingma, mading

#### ✨ 新功能 (New Features)

- **工作树管理插件化（worktree-manager）+ 分支标签消失修复** (`plugins/worktree-manager/`, `app/main_widget.py`, `app/widgets/modules/title_bar_module.py`, `app/plugins/registries/ui_plugin_registry.py`, `plugins/system-ui/ui/__init__.py`): 工作树管理从 system-ui 与 main_widget 拆出为独立插件 `plugins/worktree-manager`（工作台工作树页 + worktree 树组件 + 分支标签 chip + WorktreeService），主程序仅留 5 个同名门面方法转发服务，19 处存量调用点零改动；插件缺失时门面 no-op（无分支标签、无自动切换，会话功能完整）。`UIPluginRegistry` 新增 `register_titlebar_widget`（标题栏 slot 装配）与 `register_service`（服务查询）两个扩展点。顺带修复分支标签「经常莫名其妙消失」三缺陷：① git 检测失败（超时/文件锁）不再把空结果写进类级缓存（旧实现一旦污染则标签永久隐藏）；② 检测回调携带任务 workdir 写对缓存槽 + 上屏前校验当前 workdir（切换项目竞态不再串显/写错槽）；③ 复制窗口继承时若源处于检测中，200ms 后兜底重检（消除复制瞬态永久隐藏）。设计文档见 `docs/superpowers/specs/2026-09-11-worktree-plugin-design.md`。
- **plugin-marketplace 滚动基准脚本** (`scripts/bench_marketplace_scroll.py`): 帧级滚动模拟 + 计时统计（平均/p95），便于回归量化性能变化（5f2cfcec）。
- **SquircleAvatar 渲染位图缓存 + icon_cache_patch 重构** (`plugins/plugin-marketplace/ui/_icon_cache_patch.py`, `plugins/plugin-marketplace/ui/_squircle_avatar.py`, `plugins/plugin-marketplace/ui/cards.py`): 根因 qfluentwidgets 图标渲染每次新建 QSvgRenderer 全量解析光栅化零缓存；两处修复（FluentIcon 渲染缓存 + SquircleAvatar 位图缓存），列表页 p95 从 128.7ms 降至 60.3ms（-53%）。
- **`description_param` 支持可选 `required` 标记** (`plugins/system-tools/tools/_tool_desc.py`, `plugins/system-tools/tools/file_tools.py`): schema 描述参数化新增 `required` 可选开关，让不带必填字段的工具描述也能透出默认值；同时刷新相关 schemas。
- **release workflow 支持重新发布与 force 操作** (`plugins/system-commands/commands/release.md`): 新增 `--republish`（明确意图重建同名版本）与 `--force`（跳过全部确认问句），并落地「双删重建 + GitHub Release 同步删除」流程。

#### 🐛 问题修复 (Bug Fixes)

- **team_workdir 注入点静态校验跟随插件化迁移** (`tests/core/test_team_workdir.py`): B7 注入点断言中 `_switch_to_worktree` / `_restore_main_repo` 的广播检查随实现迁移改为校验 `WorktreeService` 源码，并顺带暴露修复了搬运遗漏的 `restore_main_repo` 尾部团队广播。
- **存量坏测试标注** (`tests/utils/test_worktree_create_switch.py`): 50479ce9 重命名 `_ensure_worktree_job` 后未同步该测试（自诞生即 ImportError 阻塞全量收集），现模块级 skip 并注明根因，待按 `_create_worktree_job` 现状重写。

#### ♻️ 代码重构 (Refactoring)

- **`OpenAIChatToolWindow._branch_widget` 改用 `__dict__` 直查** (`app/main_widget.py`, `plugins/worktree-manager/icon.svg`, `plugins/worktree-manager/icon_dark.svg`): Qt 桥在裸实例上对缺失属性的访问可能抛 RuntimeError（getattr 默认值只兜 AttributeError），且避免误读类属性；同步替换 worktree-manager 图标资源（去除多余 `</svg>` 行 + 新增 dark 版）。

### 🆕 重新发布 #4 增量（自 v0.5.10 #3 起）

基于 `v0.5.10` (重新发布 #3) 标签的增量变更 | 提交数：2 · 文件变更：7 · +231/-6 | 贡献者：dingma, mading

#### ✨ 新功能 (New Features)

- **feat(gateway): 新增插件主动投递服务面 send_to_platform / list_platforms** (`app/core/gateway_service.py`, `app/gateway/base.py`, `app/gateway/manager.py`, `app/main_widget.py`, `app/plugins/contracts/engine_host.py`, `tests/plugins/test_engine_host_contract.py`): 修复插件无法向通讯平台主动发消息的问题。根因是 adapter 的平台标识被静默丢弃：`BasePlatformAdapter.platform` 是类属性，子类按惯例调用 `super().__init__(config, Platform.FEISHU)`，而基类 `__init__` 的第二个位置参数是 `message_handler`，平台标识被当处理器存下又随后丢弃，导致 `adapter.platform` 恒为类属性默认值 `Platform.WECOM`。按平台查适配器（`gateway_service._send_message` 的 `get_adapter`）因此永远返回 `None`，发送静默失败于 `SendResult(success=False, error="No adapter")`。
  - `app/gateway/base.py`：`__init__` 识别第二位置参数的三种语义（None / 平台标识 / 消息处理器），新增 `_platform_id` 与 `platform_id` 属性。判定用鸭子类型而非 `isinstance` —— `MessageHandler` 是泛型别名，`isinstance` 会抛 `TypeError`。
  - `app/gateway/manager.py`：`get_adapter` 增加 adapter 实例直通兜底。
  - `app/core/gateway_service.py`：新增公开服务面 `send_to_platform`（在 manager 持久事件循环上调度协程并等待，任意线程可调；服务未就绪返回 `SendResult` 而非抛异常）与 `list_platforms`（平台连接状态，与会话列表正交 —— 平台已连接但未收到消息时会话为空而平台列表非空）。
  - `app/main_widget.py`：`_build_ui_services` 注册两个新服务。
  - `app/plugins/contracts/engine_host.py`：契约同步（17 → 18 键）。
  - tests：守卫测试 6 → 9。
  消费侧见 `drifox-plugins2` 仓库 cron-tasks 插件。

#### 🐛 问题修复 (Bug Fixes)

- **fix: add creation flags to subprocess call in _delete_worktree_job for Windows compatibility** (`plugins/worktree-manager/ui/worktree_section.py`): Windows 下 `_delete_worktree_job` 调用的 `subprocess.Popen` 补齐 `creationflags=CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW`，避免 worktree 删除作业的子进程被父进程控制台绑定 / 信号传递阻塞，导致切换/清理路径在 Windows 上偶发挂起或僵尸进程残留。

### 🆕 重新发布 #5 增量（自 v0.5.10 #4 起）

基于 `v0.5.10` (重新发布 #4) 标签的增量变更 | 提交数：8 · 文件变更：28 · +2243/-1015 | 贡献者：mading

#### ✨ 新功能 (New Features)

- **feat: add image preview for attachments in tooltip and enhance tooltip functionality** (`app/widgets/simple_hover_tooltip.py`, `app/widgets/bottom_input_area.py`): 输入框附件栏的图像附件胶囊在 hover 时支持内嵌缩略图预览（继承自前一轮独立提交，落到 #5 增量内一并整理）。
- **feat: enhance EngineSession with hook events and improve ComboBox integration in MarketplaceCard** (`app/core/conversation/engine_session.py`, `app/plugins/contracts/hook_policy.py`, `plugins/plugin-marketplace/ui/cards.py`): `EngineSession` 接入完整 hook 事件流（新增 `BuildSystemPromptEvent` 与统一 `_trigger_engine` 通道，`turn()` 补齐 `PreUserMessage`/`PostUserMessage` 触发点），8 个 hook 引擎事件点全链路打通；`MarketplaceCard` 的 ComboBox 集成同步增强。
- **feat: improve layout handling in MarketplaceCard to prevent text clipping and enhance size calculations** (`plugins/plugin-marketplace/ui/cards.py`): 卡片布局防文本截断，尺寸计算增强；回归后单元测试覆盖。
- **feat: add detail dialog tests for homepage link and button management** (`tests/plugins/test_plugin_marketplace_render.py`): 详情对话框首页链接与按钮管理相关测试补齐。

#### 🐛 问题修复 (Bug Fixes)

- **fix: 插件市场 - 打开插件目录前将相对路径转为绝对路径** (`plugins/plugin-marketplace/ui/cards.py`): `_on_open_plugin_dir` 中对非绝对路径先以 `Path.cwd()` 解析为绝对路径，再调用 `explorer` / `open` / `xdg-open`。提升健壮性：应用从其他目录启动或后续 CWD 变化时仍可正确打开插件目录。

#### ♻️ 代码重构 (Refactoring)

- **refactor(plugin-creator): components 按组件拆分至独立文件（渐进加载）** (`plugins/system-skills/skills/plugin-creator/references/components.md` → `components/`): 原 752 行单文件 `components.md` 拆分为 13 个独立子文件（agents/commands/engines/gateways/hook-policies/hooks/loop-policies/lsp/mcp/model-adapters/providers/serializers/skills/storages/team-templates/themes/tools/ui 共 18 类组件，对应 14 个 md 文件 + 旧的根文件清理），加载按需；`troubleshooting.md` 同步补 3 条实战坑（`qfluentwidgets userData` / 热重载信号脱钩 / daemon 线程看门狗）。`SKILL.md` 触发词表 +10。

#### 📚 文档 (Documentation)

- **docs(plugin-creator): 组件文档补全至 18 类 + 实战排障条目** (`plugins/system-skills/skills/plugin-creator/SKILL.md`, `plugins/system-skills/skills/plugin-creator/references/troubleshooting.md`): components 章节从 11 类扩展到 18 类（新增 HookPolicies/LoopPolicies/Engines/Storages/Serializers/Gateways/ModelAdapters 7 章），由 4 个 explore 子智能体分别调研 loop_policies / storages_serializers / engines / gateways_model_adapters 契约与案例得出素材；troubleshooting 章节补 3 条实战坑。

#### 🧪 测试 (Tests)

- **Add tests to ensure description labels are not squeezed in card rows** (`plugins/plugin-marketplace/ui/cards.py`, `tests/plugins/test_plugin_marketplace_render.py`): 实现 `_desc_squeezed` 识别描述被压缩的行；新增 `test_rows_not_squeezed_desc_visible` 验证行高能容纳描述标签不被压缩、`test_rows_not_squeezed_after_resize` 验证窗口缩放后描述不被压缩；调整布局高度算法防止底部出现过多留白。

### 🆕 重新发布 #6 增量（自 v0.5.10 #5 起）

基于 `v0.5.10` (重新发布 #5) 标签的增量变更 | 提交数：4 · 文件变更：10 · +1134/-290 | 贡献者：mading

#### ✨ 新功能 (New Features)

- **feat: add safe attribute access method to prevent RuntimeError in PyQt instances** (`app/main_widget.py`): 新增 `_safe_instance_attr(obj, name, default)` 静态方法（直接读 `__dict__`，绕开 sip 属性转发），替换 `getattr(obj, name, default)` —— PyQt 对象在 `__init__` 未执行时（测试用 `__new__` 构造的桩实例、构造中途实例）执行 getattr 会抛 `RuntimeError: super-class __init__() ... was never called` 直接打断调用方（2026-09-11 实测：`_display_current_session` 的会话切换钩子让一批 `__new__` 桩测试集体报错）。`_undo_store` / `_show_undo_delete_card` / `_hide_undo_delete_card` / `_clear_undo_store_for_session_switch` 等 5 处全部改用安全读取；顺手给中部恢复（`appends_at_tail=False`）加上滚动锚点保留：恢复前记滚动值，恢复后立即 `_restore_scroll_value` 还原，120ms 后二次设值抵消 WebEngine 异步上报的视口漂移，尾部恢复仍按原行为 `QTimer.singleShot(200, _scroll_to_bottom)`。

- **feat: implement UndoDeleteStore for managing undo entries and enhance UndoDeleteCard functionality** (`app/main_widget.py`, `app/widgets/cards/floating/undo_delete_card.py`, `app/widgets/cards/floating/undo_delete_store.py`, `app/widgets/modules/input_card_module.py`, `docs/plugins/ui-modules.md`, `tests/plugins/test_input_card_module.py`, `tests/widgets/test_undo_delete_store.py`): 引入 `UndoDeleteStore` 替换原单步缓存，允许多条撤销条目 + 最大条数上限；`UndoDeleteCard` 加 TTL —— 被其他卡片遮挡时不清条目（遮挡 ≠ 放弃撤销）；UI 元素升级（按钮样式、tooltip）；新增 `tests/widgets/test_undo_delete_store.py`（264 行）覆盖 `UndoDeleteStore` / `UndoDeleteCard` 行为。

- **feat: add 'plugin-creator' and 'ui-plugin-creator' to enabled LLM skills** (`app/utils/config.py`): `llm_enabled_skills` 列表追加 `plugin-creator` 与 `ui-plugin-creator`，主程序默认加载这两个技能。

#### 🐛 问题修复 (Bug Fixes)

- **fix(plugins): UIPluginRegistry 加载/卸载加锁并修正卸载判据，修复插件实例泄漏** (`app/plugins/registries/ui_plugin_registry.py`): `load_plugin` / `unload_plugin` 套 `_serialized`（`threading.RLock`，可重入 —— `load_plugin` 内部会调 `unload_plugin`）—— 安装路径与 watchfiles 热重载路径并发到达时，交错执行会让旧模块 `unload_ui` 永不执行、插件单例的 QTimer / 线程 / 子进程永久泄漏（2026-09-11 实测：进程内并存 3 套调度器，任务卡死后只能重启软件）。同时修正卸载判据：除 `_loaded_plugins` 集合外还要看 `sys.modules` 是否真存在模块（异常路径下集合与真实加载状态失配，导致「连续两次 Load 零 Unload」）；幂等退出条件同步把 `sys.modules` 算进来。

## [v0.5.10b4] - 2026-09-09

自上一版本以来的变更 | 提交数：20 · 文件变更：57 · +4617/-895 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **占位符 ask 处理过滤非问题消息** (`app/widgets/message_card.py`, `plugins/system-hooks/hooks/hooks.json`, `tests/widgets/test_ask_suggest_block.py`): 消息渲染时识别并过滤非问题的占位符 ask 提示，配套单元测试。
- **聊天滚动最大值与 height commit batch 同步** (`app/main_widget.py`, `app/widgets/height_commit_batch.py`, `app/widgets/message_card.py`): 聊天区滚动最大值与 height commit batch 同步，确保滚动行为准确。
- **插件组件卡和消息卡增强 ask 处理** (`app/main_widget.py`, `app/plugins/component_items.py`, `app/widgets/cards/settings/llm_settings_card.py`, `app/widgets/cards/settings/plugin_components_card.py`, `app/widgets/cards/settings/list_setting_card.py`, `app/widgets/message_card.py`, `tests/widgets/test_ask_suggest_block.py`, `tests/widgets/test_font_size_stepper.py`): 重构 `plugin_components_card.py` 项目行布局与描述处理；为 `ComponentRow` 引入新 `CardWidget` 对齐设计规范；搜索清除后恢复项目可见性；`message_card.py` 将 `<ask>` 标签合并到消息末尾单个块；新增 ask 建议块样式；新增 ask 建议块测试与字号 stepper 测试更新。
- **预览文本渲染与打字机集成回归测试** (`tests/debug/preview_typewriter_repro.py`, `tests/widgets/test_preview_typewriter.py`): 新增预览文本与打字机集成回归测试。
- **长内容渲染逻辑增强 + 终态同步防缓存** (`app/main_widget.py`, `app/widgets/message_card.py`, `plugins/file-tree/ui/_smoke_ft.py`, `tests/widgets/test_streaming_smoothness_wiring.py`): 长内容渲染逻辑增强；终态渲染强制同步，防止缓存问题。
- **全 UI 组件平滑滚动 + viewer 复用保留骨架** (`app/widgets/message_card.py`, `plugins/agent_trace/ui/detail_panel.py`, `plugins/agent_trace/ui/turn_list_widget.py`, `plugins/assistant_hub/ui/overlays.py`, `plugins/file-tree/ui/`, `plugins/plugin-marketplace/ui/cards.py`, `plugins/system-cleaner/ui/cards.py`, `plugins/system-ui/ui/_artifacts_page.py`, `tests/widgets/test_streaming_smoothness_wiring.py`, `tests/widgets/test_webview_pool_skeleton_reload.py`): 实现跨 UI 组件的平滑滚动；viewer 复用时保留骨架并清理内容。
- **终端会话处理与 UI 响应性增强** (`app/core/engines/ui/engine.py`, `app/core/plugin_host_service.py`, `app/main_widget.py`, `app/tools/pty_session.py`, `app/tray_manager.py`, `app/widgets/message_card.py`, `benchmarks/bench_startup.py`, `tests/core/test_plugin_host_mcp_autoconnect.py`, `tests/widgets/test_main_widget_scroll_anchor.py`, `tests/widgets/test_main_widget_smoke.py`, `tests/widgets/test_streaming_smoothness_wiring.py`, `tests/widgets/test_webview_pool_skeleton_reload.py`): `pty_session.py` 预编译 ANSI 正则；`_strip_ansi` 改用预编译正则；`tray_manager.py` 全局热键延迟初始化；`message_card.py` 新增 finish height 动画及开关（支持环境变量/运行时设置）；新增延迟 LSP 初始化测试；消息卡高度处理优化避免突变；viewer 高度重置修复。
- **设计模式/场景文档与性能排查手册** (`plugins/system-skills/skills/drifox-dev/`): 强化 `patterns.md` 注册表与多窗口隔离策略；新增 `perf-playbook.md` 性能排查指南；新增 `rendering-pipeline.md` 渲染管线文档；精简 `scenarios.md` 新功能/Bug/插件流程；`state-reference.md` 加入 known-pitfalls 决策指南；全面更新 `testing-build.md`；`snapshot_project.py` 包含更多关键文件。

### 🐛 问题修复 (Bug Fixes)

- **OpenGL 处理与环境变量清理增强稳定性** (`main.py`): 增强 OpenGL 处理与环境变量清理，提升 Windows 打包版稳定性。
- **快捷键提示优化** (`app/widgets/bottom_input_area.py`): 简化快捷键提示文案，改善可用性与清晰度。
- **message_card 流式差量渲染吞内容** (`app/widgets/message_card.py`, `tests/debug/_stream_swallow_harness.py`, `tests/widgets/test_message_card_diff_tail_loss.py`, `tests/widgets/test_streaming_diff_no_swallow.py`): 修复流式输出过程中正文/正文区工具结果框偶发吞内容。三处根因：(A) 差量 tail 含未闭合 <think>/`<tool>` 时被整段丢弃，JS updateContentAppend 仍无条件 remove 全部 `[data-incremental]` 节点，导致未闭合块**之前**已显示的正文被一并抹掉；新增 `_tail_before_unclosed_block` / `_last_unpaired_open_pos`，丢弃只发生在未闭合块起点之后；(B) 全量渲染落地后的末尾打标只认 `<p>`，末尾是代码块/列表/引用时漏标，导致同一段重复出现；放宽到可重建块级元素（P/PRE/UL/OL/BLOCKQUOTE/H1-6/含 `<pre>` 的 DIV），排除图表/公式容器；md 含未闭合块时基线不推进，置 `_needs_full_render` 强制下一次走全量；(C) 全量渲染提交的是 md 快照，线程池在途期间到达的 chunk 只存在于 DOM 增量节点，`updateContent` 整体替换 innerHTML 会连它们一起抹掉；新增 `_push_unrendered_tail_text()` 在渲染落地后把快照之后的增量补回 DOM。验证：`_stream_swallow_harness.py` 修复前 26/44 失败 → 修复后 0/44；`test_streaming_diff_no_swallow.py` 11 条回归测试先红后绿；`test_message_card_diff_tail_loss.py` 18 条按新行为通过。
- **加载会话时滚动位置污染防护** (`app/main_widget.py`, `tests/widgets/test_main_widget_scroll_anchor.py`): 加载会话时阻止滚动位置污染，尊重用户意图。
- **非流式分支守卫异步渲染历史实例修正** (`app/widgets/message_card.py`, `tests/widgets/test_streaming_smoothness_wiring.py`): 修正异步渲染历史实例的非流式分支守卫。
- **渲染卡上限与流式终态处理** (`app/main_widget.py`, `app/widgets/message_card.py`): 流式渲染时调整最大渲染卡数做内存管理，改善终态渲染处理。
- **think 块翻转动画增强** (`app/widgets/message_card.py`): think 块渲染支持翻转动画，过渡更平滑。
- **骨架缓存版本与打字机揭示队列** (`app/widgets/message_card.py`): 提升骨架缓存版本；实现打字机揭示队列，文本渲染更平滑。
- **池化 WebView 骨架重载与 JS 就绪重置防白卡** (`app/widgets/message_card.py`, `tests/widgets/test_webview_pool_skeleton_reload.py`): 池化 WebView 归还时重载骨架并重置 JS 就绪状态，避免复用出现空白卡。
- **命令热重载 QShortcut 二义性销毁旧快捷键** (`app/core/builtin_commands.py`, `app/main_widget.py`, `app/tray_manager.py`, `tests/widgets/test_command_shortcut_hot_reload.py`): 命令热重载时彻底销毁旧 QShortcut，避免同名快捷键冲突。

### 🔧 其他 (Chores & Build)

- 升级版本号至 v0.5.10b4（`pyproject.toml`、`app/utils/config.py`、`dist/installer.iss`、`README.md`）
- 同步 uv.lock 版本至 0.5.10b3（`uv.lock`）
## [v0.5.10b3] - 2026-09-08

自上一版本以来的变更 | 提交数：1 · 文件变更：6 · +17/-8 | 贡献者：mading

### 🐛 问题修复 (Bug Fixes)

- **打包版启动崩溃 "Failed to create OpenGL context"** (`build.py`, `tests/debug/gl_context_repro.py`): v0.5.10b2 起 `main.py` 强制 ANGLE（`AA_UseOpenGLES`→D3D11），但打包精简列表仍在删除 ANGLE 必需的 `libGLESv2.dll`（GLES2 实现）与 `d3dcompiler_47.dll`（shader 编译器），desktop OpenGL 不可用的机器（远程虚拟屏、老显卡驱动）启动即崩；将两者从 Windows 删除列表移除，`opengl32sw.dll` 继续精简（强制 ANGLE 后不参与加载）。附 GL 后端最小复现脚本。

## [v0.5.10b2] - 2026-09-08

自上一版本以来的变更 | 提交数：10 · 文件变更：45 · +3273/-302 | 贡献者：mading

### ✨ 新功能 (New Features)

- **WebView 池化复用** (`app/widgets/webview_pool.py`, `app/widgets/message_card.py`, `app/main_widget.py`): 引入 `WebViewPool` 统一管理 `CodeWebViewer` 实例，新增 `reset_for_reuse` 在归还前清理状态；`MessageCard` 切到池化获取释放路径，避免每次新建 Chromium 初始化开销；同步重构 viewer 切换时的信号重连。
- **Height Commit Batch 协同提交** (`app/widgets/height_commit_batch.py`, `app/widgets/resize_orchestrator.py`, `app/widgets/tab_manager_window.py`): 新增 `HeightCommitBatch` 合并多张卡片在 resize 期间的 height 提交，提升窗口缩放视觉稳定性；`ResizeOrchestrator` 统一协调多标签页的同步，阻止非活跃页面干扰当前页；`CodeWebViewer` 在 resize 锁期间延后 height 上报，结束后统一补偿。
- **_x_idx 透传保护 tool 参数预览** (`app/core/message_content.py`, `plugins/agent_trace/ui/detail_panel.py`): 消息归一化阶段保留 `_x_idx`，避免预览页因序号丢失导致 tool arguments 显示为空。
- **provider 卡内嵌模型列表编辑器** (`app/widgets/cards/settings/provider_edit_card.py`, `app/widgets/cards/global_card_controller.py`, `app/widgets/model_list_edit_dialog.py`): provider 编辑卡下方嵌入模型列表编辑器（编辑按钮切换），配置名行下沉到 provider 行下方；`ModelListEditorWidget` 最大高度 200 + 统一滚动条样式 + `refresh_style` 实时响应主题/字号；新增 `GlobalCardController.refresh_theme_styles()` 让挂在 TabManager 层的全局卡片（主窗 `findChildren` 不可见）也能即时响应主题变更。
- **首 token 时延统计 (ttft_ms)** (`app/core/message_content.py`, `app/core/workers/chat_worker.py`, `plugins/agent_trace/ui/detail_panel.py`, `plugins/agent_trace/ui/trace_collector.py`): 消息归一化阶段记录首 token 延迟 `ttft_ms`，UI 统计与 trace 详情同步展示。
- **OpenGL ANGLE 支持 + Intel 集显崩溃捕获** (`main.py`, `app/utils/veh_minidump.py`): 启用 ANGLE 后端兜底 Intel 集显渲染异常；新增 `veh_minidump` 模块对崩溃做进程内 minidump 捕获，配套自检单测。
- **新建项目流式护栏** (`app/main_widget.py`): 新建项目动作期间阻断流式响应进入会话上下文，避免上下文污染。
- **临时助手 session override 持久化 + 注入加固** (`plugins/assistant_hub/assistant_manager.py`, `plugins/assistant_hub/hooks/inject_assistant.py`, `plugins/assistant_hub/hooks/project_notes.py`): 临时助手的 session override 持久化落地，注入路径同步加固，新增相关 hook 与 manager 单测。

### ⚡ 性能优化 (Performance)

- **agent_trace 详情文本页懒构建** (`plugins/agent_trace/ui/detail_panel.py`): 详情页首开由 0.9s 降至 ~0.3s，避免切换 tab 时全量构建未激活页。
- **content stack overlay keep-alive** (`app/widgets/tab_manager_window.py`): 全卡片 tab 切换场景下取消 overlay 的 `show` 传递，省去 300ms 传播耗时。

## [v0.5.9] - 2026-09-08 (重新发布 v2)

自上一版本以来的变更 | 提交数：35 · 文件变更：389 · +18620/-16233 | 贡献者：dingma, drifox-bot, mading

> 🔄 重新发布 v2：在初版 v0.5.9 (重新发布) 基础上，合并 11 个关键修复/功能（v0.5.9..HEAD），重点修复流式响应线程安全崩溃、websearch 工具搜索失效，补齐 reasoning_content 流式提取工具函数、assistant prompt 重构与插件缺失 git 错误处理。

### ✨ 新功能 (New Features)

- **会话 UI 态字段离屏化** (`app/core/store/session_repository.py`, `app/core/store/session_store.py`): 新增 `session_msg_extras` 表，将 reasoning_content / tool_calls / arguments 等 UI 态字段在保存时离屏写入，降低会话内存占用；暴露 `load_msg_extras` / `get_full_messages` 门面供回看完整消息。
- **渲染批次物化** (`app/widgets/ui_helpers.py`, `app/main_widget.py`): 离屏 UI 态字段的渲染批次按需物化，sentinel 命中/未命中场景均有测试覆盖。
- **思考标签页惰性加载** (`plugins/agent_trace/ui/`): 离屏 reasoning content 在思考标签页按需懒加载。
- **opencode 网关会话头** (`app/core/workers/chat_worker.py`, `plugins/system/providers/opencode.py`): LLM 请求自动注入 `x-opencode-session` 会话头，满足网关会话绑定要求。

### 🐛 问题修复 (Bug Fixes)

- **滚动时服务商 icon 闪烁** (`app/widgets/ui_helpers.py`): 修复 sticky header 滚动时服务商 icon 闪烁。
- **分享导出合并 extras** (`app/core/store/session_repository.py`): 离屏会话导出时合并 extras，保证导出消息完整。
- **级联删除顺序** (`app/core/store/session_repository.py`): 倒置删除顺序，先删主表再删 extras，避免部分失败导致 extras 丢失。
- **extras 写入失败隔离** (`app/core/store/session_repository.py`): extras 写入失败不影响主保存结果。

### ♻️ 代码重构 (Refactoring)

- **插件路径与目录结构调整** (`plugins/`, `app/`): 反映新目录结构与文档清晰度改进。
- **importlib 动态加载** (`plugins/`, `app/`): 改用 importlib 动态加载插件，精简代码结构。
- **插件路径与组件清理** (`plugins/`, `app/`): 更新插件路径，清理冗余组件。
- **删除过时 DriFox 插件文件** (`plugins/`): 移除 command format 文档、LSP 配置与 system README，剔除未使用组件。

### 🎨 样式改进 (Style)

- **会话内存诊断脚本格式化** (`tools/diag_session_fields.py`, `tools/diag_session_memory.py`): ruff format 统一风格。

### 🔧 其他 (Chores & Build)

- **测试** (`tests/`): 修复插件命名空间劫持导致的混合目录收集失败；覆盖 batch materialize sentinel 命中/未命中场景；加固 load_msg_extras 边界用例与契约文档。
- **依赖锁定** (`uv.lock`): 同步 jsonschema 依赖与 drifox 版本号。
- **marketplace 同步** (`marketplace.json`): 由 plugin.json 自动重新生成（`[skip ci]`）。

### 🧪 新增补强 (v0.5.9..HEAD 增量)

#### ✨ 新功能 (New Features)

- **extract_reasoning_delta 推理内容提取** (`app/core/message_content.py`, `app/core/model_capabilities.py`, `app/core/workers/chat_worker.py`, `app/core/workers/subagent_worker.py`): 新增推理内容增量提取工具函数 `extract_reasoning_delta`，供 reasoning_content 流式渲染与子智能体工作线程复用，模型能力表同步更新。
- **assistant prompt 重构与会话启动 memory 注入** (`app/core/`, `app/workers/`): 重构 assistant prompt 处理流程；会话启动时自动注入关键 memory，提升首轮回复上下文一致性。
- **插件安装 git 缺失错误处理** (`app/core/plugin_installer.py`, `app/gateway/`): 增强插件安装过程对 git 缺失场景的错误处理与用户提示。

#### 🐛 问题修复 (Bug Fixes)

- **流式响应线程安全** (`app/core/workers/chat_worker.py`): 为流式响应增加线程安全处理，防止跨线程访问冲突触发 Access Violation 崩溃；附 `reports/crash_stream_access_violation_analysis.md` 根因分析报告。
- **websearch 搜索失效** (`plugins/system-tools/.drifox-plugin/plugin.json`, `plugins/system-tools/tools/web_tools.py`, `tests/plugins/`): 修复 plugin_name 拆分后 plugin.json 配置项未同步导致的 websearch 工具搜索失效，同步新增/更新测试契约。

#### 📚 文档 (Documentation)

- **plugin 契约文档与 marketplace 测试** (`docs/plugins/`, `tests/plugins/`): 同步 plugin 契约文档与真实实现，新增 marketplace git-missing 缺失 git 场景的契约测试。

#### 🔧 其他 (Chores & Build)

- **provider 插件版本同步** (`plugins/system-providers/.drifox-plugin/plugin.json`): provider 插件内部版本号更新至 1.1.0。
- **marketplace 自动重新生成** (`marketplace.json`): 多次 `[skip ci]` 自动同步提交。

## [v0.5.8] - 2026-09-07 (重新发布)

自上一版本以来的变更 | 提交数：18 · 文件变更：36 · +1384/-250 | 贡献者：mading

> 🔄 重新发布：在 v0.5.8 首次发布基础上，合并 18 个关键修复，覆盖 plugin-host reload 链路、InfoBar 崩溃提示、跨插件可见性切换、窗口窄宽度自适应、AST 审计豁免与 TraceCard 布局稳定性。

### ✨ 新功能 (New Features)

- **崩溃提示改用 InfoBar** (`app/core/crash_handler.py`): 替换原有弹窗，使用 InfoBar 持久显示崩溃报告，并提供"打开报告目录"按钮。
- **git worktree 僵尸检测** (`app/core/`, `tests/`): 检测失效 worktree 软链、增强校验逻辑；配套单测覆盖。
- **窗口窄宽度自适应** (`app/widgets/cards/floating/`, `app/widgets/cards/trace_card_widget.py`): 浮动卡片/TraceCardWidget 重写最小尺寸提示，支持窄窗口下压缩；标题栏与图标标签同步放行宽度。
- **config_sync 防止云同步覆盖本地 AutoStart** (`app/core/config_sync.py`, `app/widgets/cards/settings/llm_settings_card.py`): 云同步不再覆盖本地 AutoStart 设置，LLM 设置卡配合更新。
- **自定义输入草稿保留 + 答案提交改进** (`app/widgets/cards/floating/question_floating_widget.py`): 自定义输入处理优化，保留草稿文本，改进答案提交逻辑。
- **鼠标按下激活自定义输入** (`app/widgets/cards/floating/question_floating_widget.py`): 鼠标按下事件激活自定义输入并发出信号。
- **TraceCardWidget 辅助数据刷新加防抖** (`app/widgets/cards/floating/question_floating_widget.py`, `app/widgets/message_card.py`, `main.py`, `plugins/agent_trace/`): 实现防抖机制，避免高频刷新。

### 🐛 问题修复 (Bug Fixes)

- **plugin-host 单次 full reload** (`app/core/plugin_host_service.py`): 跨插件变更合并为单次 full reload 请求，避免重载风暴。
- **ui_plugin_registry 工作台卡片 toggle** (`app/plugins/registries/ui_plugin_registry.py`): 工作台卡片可见性切换行为对齐标题栏「右侧边栏」按钮；backend_dispatch mock 同步更新；新增 toggle 测试。
- **streaming dock 最大高度** (`app/widgets/message_card.py`): 增加流式 dock 最大高度，调整相关测试断言。
- **InfoBarIcon.WARNING 替换** (`plugins/system/mcp`): qfluentwidgets 不存在 ATTENTION 图标，改用 WARNING；同步修复 plugin root path 与 need_confirm 门控 UI、抑制 retry storm。
- **urllib.request 延迟导入** (`plugins/system/`, `app/gateway/providers/`): 5 个 provider 的 urllib.request 延迟导入至用量查询函数，消音 AST 审计告警。
- **urllib.parse/error 审计豁免** (`app/plugins/loaders/_ast_guard.py`): 新增 _URBLIB_EXEMPT_SUBMODULES，urllib.parse/error 豁免危险导入审计。

### ⚡ 性能优化 (Performance)

- **plugin-host 重载去重** (`app/core/plugin_host_service.py`): 引用计数观察者抑制，批量安装/卸载 reload 去重。

## [v0.5.8] - 2026-09-06

自上一版本以来的变更 | 提交数：70 · 文件变更：87 · +9063/-5329 | 贡献者：mading, dingma

### ✨ 新功能 (New Features)

- **workflow 插件完整落地** (`plugins/system/workflow/`): 从骨架 (manifest/icons/readme)、受限沙箱与运行状态、`tool`/`agent` 钩子（同步事件等待、dual-arg 信号签名、TypeError 翻译层、模型别名解析+降级日志、schema-validated 结构化输出与单次重试、动态工具描述与 agent roster），到 `parallel`/`pipeline` 组合器（pool-worker 死锁守护 + 嵌套守护）、后台执行（run registry / journal wiring / status action）、saved store 与 from_saved 重载、resume 通过 fingerprint 重放已完成 agent 仅重跑变更段、RunJournal 指纹 + completed_map + 原子状态快照、run status card renderer（agent snapshot + status html）、`phase` 钩子接受 detail 与 log 容忍多余参数、配置项（model_aliases / default_foreground / card_refresh_ms / max_agent_wait_sec）、save 校验与 runs lifecycle（含 max_runs_kept 滚动裁剪）、import 预检 + preset listing + 工具描述全契约改写、status.json 仅保留 result 预览 / running status 携带 render keys、`workflow_tool` 增强结果渲染与 JSON 处理、长输出截断拯救、下划线前缀名预检、终端状态清理注册表。
- **workflow 使用文档** (`plugins/system/workflow/`): 包含声明与 max_runs_kept、claudecode-parity 使用指南含集成测试。
- **ChartViewerCard HTML 导出与源码保存** (`app/widgets/cards/`): PNG 导出 + HTML 源码保存。
- **WorkbenchPanel 主题刷新** (`app/widgets/`): refresh_theme 接入 + KeyDocumentItemWidget 样式更新。
- **输入框插件按钮右键回调** (`plugins/system/ui_registry`): `on_right_click` 支持。
- **Tool Registry 能力扩展** (`app/core/`): tool_search / tool_execute、schema filter 注册与应用、tool access levels、session ID 检索与 tool access 策略更新。
- **原生 hover preview 体系** (`app/widgets/sidebar_hover_preview/`): 标题栏按钮发出 hover 信号、可取消控制器、原生 overlay、点击行为匹配 spec、workbench 切到嵌入打开。
- **SystemWorktreePage offscreen 渲染** (`app/widgets/`): 时间线面板滚动条增强。
- **SVG / Mermaid / WebGL 增强** (`app/widgets/cards/`): chart_viewer 内联 SVG 无 width/height 时 viewBox 兜底；mermaid 严格语法规则防解析错误；WebGL 支持增强与 tool block 处理改进。
- **逻辑日期处理** (`plugins/system/`): experience icons 更新。
- **plugin pages UI 上下文** (`app/widgets/`): hover preview 时确保完整 UI 上下文。
- **fenced code 保护** (`app/core/`): 抽取与还原协议标签。
- **apply_webview_render_p4f_patch** (`app/`): 修复插件 fence 初始化时桥接装配的时序问题。

### 🐛 问题修复 (Bug Fixes)

- **workflow 修复** (`plugins/system/workflow/`): NameError 状态持久化、schema 重试 key 复用、preset-import 提示、空文本原因；schema 校验提取 fenced/前缀 JSON 避免失败；用户禁用同步时 config 覆盖 model 显式拒绝前台；dual-arg 信号签名匹配修复事件死锁；status.json 仅保留 result 预览、running status 携带 render keys；调整自动高度滚动区与选项卡宽度处理避免布局问题。
- **worktree QSize NameError** (`app/widgets/_worktree_page.py`): 补顶部 QSize 导入修复尺寸回调。
- **sidebar hover preview 修复** (`app/widgets/`): 禁用原生 hover overlay 默认（WA_NativeWindow 破坏无边框边缘 resize）；slide-in 动画改为 reveal 语义（内容钉住，不从屏幕边缘飞入）；workbench 帧重新附着到 splitter 前隐藏消除聊天闪烁。
- **timeline 显示逻辑** (`app/widgets/`): 精简展示 + duration 切换增强。

### ⚡ 性能优化 (Performance)

- **hover preview 几何动画** (`app/widgets/sidebar_hover_preview/`): 原生 geometry anim 滑动，splitter 稳定、宽度跨 hover 一致、无聊天回流闪烁。

### ♻️ 代码重构 (Refactoring)

- **subagent_dag 移除** (`app/core/`, `app/tools/`): 移除 subagent_dag 工具及 DAG 编排引擎。
- **AssistantManager skills 移除** (`app/widgets/`): skills 功能及关联 UI 组件下架。
- **sidebar hover overlay 改写** (`app/widgets/sidebar_hover_preview/`): 重写为 Qt.Tool toplevel owned window（route C）。

### 📚 文档 (Documentation)

- **workflow README** (`plugins/system/workflow/`): 包含声明与 max_runs_kept。
- **workflow claudecode-parity 使用指南** (`plugins/system/workflow/`): 含集成测试。

### 🔧 其他 (Chores & Build)

- **版本升级至 v0.5.8** (`pyproject.toml`, `app/utils/config.py`, `dist/installer.iss`, `README.md`): 四文件版本号统一更新（v0.5.8b2 → v0.5.8 正式版）。
- **marketplace 自动重新生成** (`plugins/system/`): 3 次 `[skip ci]` 自动提交。
- **.gitignore 更新**: 添加 `.superpowers/`（sdd 工作区）、`.worktrees/`（隔离 worktree 开发）。
- **workflow 临时 cc 文档引用移除** (`plugins/system/workflow/`): 清理临时文档。
- **CodeWebViewer.refresh_theme 回归测试** (`tests/`): 防止 NameError 复发。
- **workflow 沙箱测试修正** (`tests/`): 模块属性访问 fix。

## [v0.5.8b2] - 2026-09-04

自上一版本以来的变更 | 提交数：71 · 文件变更：239 · +11258/-6616 | 贡献者：mading, dingma

> ⚠️ Pre-release 版本：quick-screenshot 插件迁移至 drifox-plugins2 市场发布；KaTeX 公式渲染全套接入；assistant_hub Dream 遗忘步上线；skills 管理系统与 agent trace 推理支持。稳定性尚未充分验证。

### ✨ 新功能 (New Features)

- **quick-screenshot 截图插件** (`plugins/system/quick-screenshot/`): 输入框按钮注册、剪贴板写入、单实例防护、选区遮罩窗（冻结底图+高DPI换算+误触取消）、按钮锚定新建会话左侧、InfoBar 成功提示；后续移除系统副本迁至 drifox-plugins2 市场发布。
- **KaTeX 公式渲染全套** (`app/widgets/message_card.py` 等): 0.16.22 vendor 落库；公式提取纯函数（GitHub 规则 + CJK 收紧，14 条测试矩阵）；接入 markdown 管线（cached_impl + worker + 差量/增量/类内流式共 6 处）；JS 渲染层（懒加载 + 流式防重 + 失败回退）；`build.py` 收集 `vendor/katex`。
- **SVG 渲染增强** (`app/widgets/cards/`): 内联 SVG 多行块保护；SVG widget 源码保存与图表展开功能；code block 内 SVG 处理；SVG 规范补 CSS 动画规则与最佳实践。
- **visualization 技能 v3.0 → v3.1** (`plugins/system/skills/visualization/`): quadrantChart 中文象限改路由 echarts scatter+markLine；同步 KaTeX 公式通道（正文 LaTeX 定界符 + GitHub 规则说明）；eval 包增至 25 用例；技能触发评测脚本与参考文档。
- **assistant_hub Dream 遗忘步** (`plugins/system/assistant_hub/`): 第六步遗忘（火灾取物·物竞天择，记忆限额压缩）；`apply_sections` 支持 daily 状态同步；遗忘步 prompt；新增遗忘步确定性硬截兜底。
- **skills 管理系统** (`plugins/system/` 等): enable/disable 功能、白名单/黑名单、UI 集成；技能描述优化与用法引导。
- **Agent Trace 推理支持** (`app/widgets/cards/trace_card_widget.py` 等): reasoning 透传与 UI 改进；TraceCollector 增量投影 + 性能基准；session 处理稳定性增强；tab 切换与主题应用性能优化。
- **session 模型扩展** (`app/core/`): `created_at` 字段 + session duration（active session 实时计算）；session ownership mapping for memory filtering。
- **Vision 内容注入 + `<think>` 剥离** (`app/core/engines/`): 视觉内容注入逻辑增强，含 vision notice 抑制测试。
- **placeholder → mention 转换** (`app/widgets/cards/message_card.py`): SendableTextEdit 附件占位符转 mention。
- **插件页面管理** (`app/widgets/`): 强制重建与同步逻辑更新。
- **SessionStart hook** (`plugins/system/`): 团队成员 agent identity 提示注入。
- **经验自动/手动合并** (`plugins/system/assistant_hub/`): LLM 集成 consolidation。
- **UI 改进** (`app/widgets/`): 对话框尺寸自适应与内容对齐（plugin-marketplace 模式）；custom title bar macOS/Windows padding 调整；session item badge 激活样式；reduced motion 支持与动画增强。
- **hook 策略 ID 映射** (`app/core/engines/`): EngineSession 增加 hook 策略 ID 映射与陈旧 worker 处理。

### 🐛 问题修复 (Bug Fixes)

- **message_card 渲染链路修复** (`app/widgets/message_card.py`): vault 回插一次性消费（同内容多图防挪位空白）；覆盖前 dispose 旧实例；接 `renderProcessTerminated` 自愈（renderer 崩溃重载骨架补渲，连续崩溃重建兜底）；SVG toolbar 渲染逻辑；行尾统一 CRLF + join 单行化（ruff format）。
- **多行 fence markdown 块提取** (`app/widgets/message_card.py`): 修复完整块提取（多行代码 fence 边界识别）。
- **bottom_input_area 附件芯片** (`app/widgets/bottom_input_area.py`): 粘贴图片兼容剪贴板 QPixmap 类型（同进程 `setPixmap` 回读不过 CF_DIB 转换）；异步落盘完成信号刷新附件芯片（修 0KB/不存在误报）。
- **插件输入按钮锚点清理** (`app/main_widget.py`, `app/widgets/bottom_toolbar_module.py`): memory/history 零尺寸锚点移除（`f58cfe46`）。
- **visualization quadrantChart 中文** (`plugins/system/skills/visualization/`): axis/点名拒中文词法限制实测同步。
- **assistant_hub** (`plugins/system/assistant_hub/`): core 加载器 mtime 自检 + 插件声明式 `module_prefixes` 热重载清理；遗忘步 LLM 无视名额时按行截断保重要度序。
- **孤儿工具消息双向清理** (`app/core/engines/`): tool results 无 declarations 时双向清理。
- **hover tooltip 清理测试** (`tests/`): qapp fixture + filter lookup + post-destroy timer 语义修复。

### ⚡ 性能优化 (Performance)

- **message_card 图表 vault** (`app/widgets/message_card.py`): echarts init rAF 排队每帧 1 个 + mermaid 渲染并发限 2（多图不再单帧长任务卡死）；图表节点 vault 全量渲染零重建零闪烁；dispose 堵 echarts 孤儿实例泄漏；主题切换重渲染；差量路径 echarts init 硬编码 dark 主题修复。
- **gateway 启动优化** (`app/gateway/`): engine construction 推迟到首帧后，砍 8.5s 启动关键路径。
- **bench DeferredDelete** (`tests/perf/`): 采样前 flush，对齐生产事件循环语义。

### ♻️ 代码重构 (Refactoring)

- 经验文件路径处理 (`app/core/`): `rebuild_index` 函数路径处理更新。
- 崩溃检查函数重命名 (`app/core/`): `check_last_crash` → `check_pending_crashes`，更新相关调用。
- 代码结构重构：改善可读性与可维护性。

### 📚 文档 (Documentation)

- **ui-plugin-creator 技能补全** (`plugins/system/skills/ui-plugin-creator/`): 输入框按钮 / 标题栏 tab / 工作台页模板 + 剪贴板与提示通道坑 + 覆盖窗模式（quick-screenshot 实战沉淀）。

### 🔧 其他 (Chores & Build)

- **quick-screenshot 插件迁移** (`plugins/system/`): 系统副本移除，迁移至 drifox-plugins2 市场发布。
- **dead code 清理**: 移除死模块、过期测试与孤儿图片。
- **ruff format 收尾**: quick-screenshot + assistant_hub prompts 格式化。
- **scripts 重命名** (`scripts/`): `tmp_check_skeleton_js` → `check_skeleton_js`（去 tmp_ 前缀，长期保留的骨架 JS 语法检查工具）。
- **visualization skill eval cases unignore**: `.gitignore` 中 skill 包评测 JSON 解除忽略。
- **回归测试补全**: 流式图表渲染与资源管理回归测试（test 分类混入）。

## [v0.5.8-beta] - 2026-09-03

自上一版本以来的变更 | 提交数：100 · 文件变更：654 · +61169/-44175 | 贡献者：mading, dingma

> ⚠️ Pre-release 版本：用于测试，包含 assistant_hub、workbench、crash 报告与 persona 等大量新增与重构功能，稳定性尚未充分验证。

### ✨ 新功能 (New Features)

- **原生崩溃处理与上报机制** (`app/core/`): 实现 native crash handling；集成 Windows WER；persona 创建流程新增头像处理；崩溃报告注册表与上报链路打通。
- **插件安装器 git 命令防护** (`plugins/system/`): git 命令增加超时与停滞检测，避免长时间挂起阻塞插件安装。
- **assistant_hub 全套能力** (`plugins/system/assistant_hub/`): 落地完整 assistant_hub 子系统——
  - persona 注册表与内置构建模板（build / hanako / none / viper / butter / ming）
  - 默认助手种子化、活跃助手高亮、自适应全宽卡片行、屏蔽对话框、ComboBox 替代
  - 弧形卡片堆叠（扇形折叠 / hover 展开）、分区控件（persona chips / memory / experience）
  - 提示注入重写（persona + 静默记忆规则 + Stop turn counter）、`recall` / `record_experience` 工具
  - 记忆 ticker（基于轮次的轻链 + 逻辑日批处理）、经验存储与 reflect、Dream LLM 流水线（修订快照 + 日级自动）
  - 四段式记忆传送带编译器（水位递增）、memory/dream/reflect 提示模板、read-only 会话存储、单次 llm_client
- **WorkbenchPanel 工作台** (`app/widgets/workbench_panel.py` 等): 新增右侧工作台面板与切换功能——
  - 任务 dock、artifacts 管理、独立 tab 记忆、动态 tab 处理（迁移历史卡 / 任务列表 / 内存页）
  - `WorkbenchTabInfo` 注册方法、`_SidebarSplitter` 光标处理、插件 tab 支持、内存页子标签
  - 系统插件 UI 组件、SystemArtifactsPage 文件处理、OpenAIChatToolWindow 命令增强
- **PinnedSection 与项目笔记** (`plugins/system/assistant_hub/` 等): 实现手动提示的 PinnedSection；新增项目笔记与助手上下文注入。
- **Dream 与记忆增强** (`plugins/system/assistant_hub/`): Dream 处理流水线消除长期重复并加强验证警告；增强 dream 进度上报与 LLM 请求上限。
- **用户称呼与画像** (`plugins/system/assistant_hub/`): 新增用户称呼功能个性化助手交互。
- **图像附件透传** (`app/core/engines/ui/engine.py`): 发送消息时透传图像附件至引擎，确保历史记录渲染正确。
- **主线程回调守护** (`app/widgets/cards/`): `AssistantCardWidget` 守护线程回调主线程执行，避免守护线程 UI 更新崩溃。
- **Hook 策略 ID 映射** (`app/core/engines/`): EngineSession 增加 hook 策略 ID 映射与陈旧 worker 处理。
- **循环策略集成与标签管理** (`app/core/`): 增强 loop policy 集成与 tab 管理；AssistantHub 改用主对话引擎 + 单轮循环策略。
- **标签页删除保护** (`app/widgets/`): 标题栏永久标签禁止关闭；卡片定位增强新增卡片对齐方式。
- **插件组件主题刷新** (`app/widgets/`): Workbench 面板与插件组件主题变化时样式自动刷新，保证 UI 一致性。
- **动态头像尺寸** (`app/widgets/`): `set_avatar_size` 动态调整头像尺寸支持缩放动画。
- **persona 头像与人格定义** (`plugins/system/assistant_hub/personas/`): 新增 butter / ming / viper 人格定义与头像图；persona 创建指南补充访谈阶段与行为洞察描述。
- **assistant 编辑标签页** (`plugins/system/assistant_hub/`): 编辑器标签页覆盖 identity / prompts / public persona / avatar / memory / skills；utility model 与 session prompt cache 失效；移除未使用的 identity injection hook。

### 🐛 问题修复 (Bug Fixes)

- **流式文本内联渲染** (`app/widgets/render_helpers.py`): 修复完整重渲染后流式文本被切到新块；停止软边界句子分割撕裂同一段落。
- **active assistant id 持久化** (`plugins/system/assistant_hub/`): 修复重启后活动助手丢失并回退到主助手。
- **assistant_hub UI 一组修复** (`plugins/system/assistant_hub/`): 切到 qfluentwidgets ComboBox + 防抖自动保存；弹窗容器高度（含 view+window）而非仅 view；卡片重新加载后 show() 显示；persona 模板兜底 identity/AGENTS.md；chip objectName 与 z-order；头像剪影底色填充；头像对话框关闭缺陷；persona chips 带头像 + 加高编辑器 + 中性输入框 + 折叠名称隐藏 + 遮罩尺寸。
- **assistant_hub hooks 解忽略** (`.gitignore`): 取消忽略 `assistant_hub/hooks.json` 与 personas/build 模板，避免被误删。
- **窗口拖拽防回弹** (`app/widgets/`): 嵌套 `SC_MOVE` 重入守护防止拖拽回弹到原点。
- **workbench 头像尺寸还原** (`app/widgets/`): 还原头像尺寸到 26px，并清理依赖被回滚实现的测试。
- **标题栏头像尺寸** (`app/widgets/custom_title_bar.py`): 项目头像尺寸 22px → 26px（用户反馈）。
- **插件安装器 BOM 修复** (`plugins/system/`): 修复 marketplace 源管理器读取 UTF-8 with BOM 的 JSON 文件。
- **不可禁用核心插件** (`app/plugins/managers/`): 引入黑名单机制，核心插件不可被禁用。
- **内层宽度自适应** (`app/widgets/`): 调整内层内容区域最大宽度以改善布局响应。

### ♻️ 代码重构 (Refactoring)

- **assistant_hub 单列滚动** (`plugins/system/assistant_hub/`): 主卡片重写为单列滚动页面；提示注入统一。
- **代码结构与可读性** (`app/`): 重构改进代码结构与会话存储路径获取 + 对话处理；增强编码实践与问题求解准则。
- **批量移除测试覆盖** (`tests/widgets/test_tab_panel_batch_remove.py`): 重构批量移除功能测试用例，提升覆盖清晰度。
- **ChangelogFetcher 与欢迎卡失效** (`tests/`): 测试用例更新与重构。

### 🧪 测试 (Tests)

- **assistant_hub 测试完善** (`tests/`): 修复 `fake resolve` 签名适配 `config_id`；放弃 qt-normalized 样式断言；放宽横幅样式断言；修复体验列表断言。
- **WorkbenchPanel 测试** (`tests/`): 复用 session `qapp` fixture 修复跨文件隔离；断言圆角卡片样式。
- **`_SidebarSplitter` 测试** (`tests/`): 补充光标行为测试。

### 🔧 其他 (Chores & Build)

- **全项目死代码清理** (`app/` + `plugins/system/`): 三轮存量死代码清理——存量 175 处自动修复 + 47 处人工验证（F841 带副作用保留 / F811 重定义删除）+ 保留 `__init__` 公共转口；记忆/项目笔记迁移残留 19 个失联方法；标签页与主窗口 25 死方法 / 20 死导入 / 9 死变量，存量失败测试已排除。
- **代码格式与插件类型** (`app/` + `plugins/`): 全项目 ruff format；插件类型统一为 `user`；移除过时图标文件。
- **marketplace 自动同步** (`marketplace.json`): 多次自动重新生成（`[skip ci]`）。
- **assistant_hub 整理** (`plugins/system/assistant_hub/`): ruff format 并删除旧版 `editor_tabs`。

### 🔄 其他变更 (Other Changes)

- **Revert workbench 系列提交**: 回滚 workbench / tab-manager / avatar 相关 4 个提交（afc64241, 814decc1, 501fd11a, 28727046），随后以更稳态路径重新实现。
- **删除过时测试**: 移除 `format_memory_context` hook 的过时测试。

## [v0.5.7] - 2026-08-31

自上一版本以来的变更 | 提交数：37 · 文件变更：84 · +17407/-5717 | 贡献者：mading, dingma

### ✨ 新功能 (New Features)

- **TabPanel 树模式与设置持久化** (`app/widgets/tab_panel.py`): 实现工作区树模式，含警告对话框 UI 更新；优化样式应用以减少冗余 QSS 更新；增强设置持久化，覆盖树模式与展开状态。
- **WorkspaceTree 树视图** (`app/widgets/workspace_tree.py`): 新增工作区树视图组件，优化 appearance sync 逻辑与样式应用。
- **时间线面板增强** (`plugins/agent_trace/ui/timeline_panel.py`): 改进时间映射与柱状几何处理，长链路展示更稳定。
- **工具执行相位计时** (`plugins/agent_trace/ui/trace_collector.py`): 实现 phase timing 用于工具执行阶段追踪，并增强 trace collector 的参数处理。
- **毫秒时间戳** (`app/core/`): 为消息与信号添加 `ts_ms`（毫秒时间戳），确保事件排序精确。
- **CustomTitleBar 与 TabManagerWindow 增强** (`app/widgets/custom_title_bar.py` + `app/widgets/tab_manager_window.py`): 增加 hover 状态管理与动画改进，标题栏交互更细腻。
- **TraceCard 时间范围过滤** (`plugins/agent_trace/ui/trace_card.py`): 新增时间范围过滤与 UI 改进，定位关键执行段更高效。
- **滚动到底部按钮** (`app/widgets/scroll_to_bottom_button.py` 等): 实现 ScrollToBottomButton，支持主题感知图标；增强滚动体验并引入滚动守护补丁脚本。
- **工具 description 参数约定** (`plugins/system/tools/`): 实现共享 description 参数约定；为文件工具增强 preview 功能；改善任务预览体验。
- **插件组件卡** (`app/widgets/cards/settings/plugin_components_card.py`): 新增插件组件卡管理插件项开关；tools/agents 分管；显示 token 用量并优化组件行信号；引入 `DynamicHeightExpandCardMixin` 管理动态高度与滚动。
- **技能与 LSP 懒加载** (`app/core/`): 实现 skills 与 LSP 组件的懒加载，启动性能更佳。
- **插件组件热重载** (`app/plugins/managers/plugin_manager.py`): 实现插件 components 的热重载，并优化渲染性能。

### 🐛 问题修复 (Bug Fixes)

- **agent-trace stream 重复发射** (`plugins/agent_trace/ui/trace_collector.py` + `app/core/engines/ui/engine.py`): 移除重复的 `stream_started` 发射，加固 stream tail 生命周期，修复 turn list 底部残留僵尸 stream 问题。
- **agent-trace turn list 水平滚动条** (`plugins/agent_trace/ui/turn_list_widget.py`): 修复 frozen row width 导致的死水平滚动条。
- **trace-collector token 用量计算** (`plugins/agent_trace/ui/trace_collector.py`): 更新 token 用量计算以反映实际输出。
- **message-card 短消息高度钉死** (`app/widgets/message_card.py`): 恢复 `_measure_document` 以防止短消息高度异常。
- **message-card 文本布局** (`app/widgets/render_helpers.py`): 改进 PlainTextViewer 文本布局管理，防止错误高度计算。
- **插件组件卡细项列表** (`app/widgets/cards/settings/plugin_components_card.py`): 修复组件总项重新开启后细项列表不全的问题——同步枚举早于热重载且 `_rebuild_target` 未被消费，开启方向改由热重载完成后按目标重建。
- **tool-window 图标尺寸** (`app/widgets/`): 图标 widget 尺寸从 16x16 增大到 20x20。

### ♻️ 代码重构 (Refactoring)

- **代码结构改进** (`app/`): 多处重构以提升可读性与可维护性。
- **TabPanel 批量移除测试** (`tests/widgets/test_tab_panel_batch_remove.py`): 重构批量移除功能的测试用例，提升覆盖清晰度。

### 🧪 测试 (Tests)

- **ScrollToBottomButton 测试** (`tests/widgets/`): 补充主题变更处理与样式应用的测试覆盖。
- **agent-trace 复现测试** (`tests/debug/`): 新增 stream 重复发射与 token 用量计算的复现测试。

## [v0.5.6] - 2026-08-30

自上一版本以来的变更 | 提交数：34 · 文件变更：138 · +123285/-115066 | 贡献者：dingma

### ✨ 新功能 (New Features)

- **`agent_trace` 插件完整实现** (`plugins/agent_trace/`): 新增 agent_trace 插件，含 trace collector、models 与 UI 组件（TurnListWidget、TraceCard、TimelinePanel、DetailPanel、SegmentedWidget），完整打通 agent 执行轨迹的采集、渲染与交互。
- **TraceCard 时间线增强** (`plugins/agent_trace/ui/trace_card.py`): 时间线改为可滚动 + 固定高度布局，长链路可平移浏览。
- **Mermaid 图表模式增强** (`app/widgets/chart_viewer.py`): 支持容器级 pan/zoom；新增图表展开与 PNG 导出能力。
- **CustomTitleBar 自绘标题栏** (`app/widgets/custom_title_bar.py` + `app/widgets/tab_manager_window.py`): TabManagerWindow 切换无边框窗口（FramelessWindow + 自绘顶栏 + Win11 圆角 + 构造期几何事件守卫）；CustomTitleBar 提供 tab 扩展 API、macOS 分支与主题适配；现代化系统按钮与 tab 管理；增加 hover 效果、动效与样式改进。
- **CustomTabButton 增强** (`app/widgets/custom_title_bar.py`): 增加动画与样式改进；新增居中 tab 的 balance widgets；macOS 分支高度调整。
- **主题感知 icon label** (`app/widgets/custom_title_bar.py`): 标题栏图标 label 支持主题感知动态颜色更新。
- **CI 双轨发布流程** (`.github/workflows/release.yml`): dev/pyside6 共用 tag，产物加 `-qt5` / `-pyside6` 后缀，避免 PySide6 与 PyQt5 分支产物互盖。

### 🐛 问题修复 (Bug Fixes)

- **message_card 增量渲染** (`app/widgets/message_card.py`): 修复流式增量渲染的文本碎片化与段落处理；改进流式增量文本渲染并修复布局抖动问题。
- **SegmentedWidget 字体与详情面板可见性** (`plugins/agent_trace/ui/segmented_widget.py` + `plugins/agent_trace/ui/detail_panel.py`): 更新 SegmentedWidget 字体处理；改进详情面板可见性逻辑。
- **sidebar resize 过渡** (`app/widgets/tab_panel.py`): 防止 resize 过渡期间的 sidebar 自动折叠。
- **CI 单边后缀** (`.github/workflows/release.yml` + `dist/installer.iss`): dev 保持原名；pyside6 加 `-pyside6` 后缀；Inno Setup `#if` 字符串比较不稳定导致产物名缺失后缀，改为 CI 决定 `OutputBaseFilename` 通过 `/D` 传入 `iscc.exe`。
- **零时长显示** (`plugins/agent_trace/ui/detail_panel.py` + `plugins/agent_trace/ui/turn_list_widget.py` + `plugins/agent_trace/ui/trace_collector.py`): 详情面板与条目代理中零时长（0ms）正确展示，避免被误判为未知。
- **文件行尾保留** (`plugins/system/tools/file_tools.py`): write/edit/multi_edit 写回时保留原文件行尾（CRLF/LF），避免跨平台编辑破坏既有文件格式。
- **关闭临时 tab 时永久插件 tab 自动激活** (`app/widgets/tab_manager_window.py` + `tests/widgets/test_titlebar_replace_cards.py`): 修复关闭最后一个临时 tab 后永久插件 tab 被自动激活的问题；补充 titlebar replace cards 测试覆盖。
- **自定义插件滚动高度动态调整** (`app/widgets/tab_panel.py`): 修复自定义插件 scroll 高度在内容更新后未及时重算的 bug，改为依据内容动态更新。
- **CI 检出与触发逻辑** (`.github/workflows/release.yml`): checkout 加 `fetch-depth:0` + `fetch-tags:true`，让 `git branch --contains` 能拿到完整 ref；tag 触发时 `github.ref_name` 是 tag 名不是分支，改用 `git branch --contains HEAD` 反查。

### ♻️ 代码重构 (Refactoring)

- **TurnListWidget UI 与功能重构** (`plugins/agent_trace/ui/turn_list_widget.py`): 重塑 entry 布局对齐 DeepSeek Harness 风格；引入带圆角的 type badges 与色彩编码；右侧列区分 TOOL/ASSISTANT 精确时长与 SYSTEM/USER/CONTEXT 绝对时间；增加类型筛选 chips 与搜索功能；改用尾增量更新避免全列表重建，减少更新闪烁；按 turn 分组添加视觉分隔与编号；统一颜色为 hex + alpha 透明度防止渲染异常。
- **CustomTitleBar 简化与现代化** (`app/widgets/custom_title_bar.py`): 移除 brand 与 version 显示以保持极简风；现代化系统按钮；重构 TabManagerWindow native window style 处理。
- **TabPanel 图标与布局** (`app/widgets/tab_panel.py`): 调整图标尺寸与布局 margin 提升 UI 一致性。

### 🎨 样式改进 (Style)

- **agent_trace 动态字号与样式** (`plugins/agent_trace/ui/`): 跨组件实现动态字号与样式调整，让轨迹详情面板在多主题与多密度下保持可读。

### 🔧 其他 (Chores & Build)

- **marketplace 自动重新生成** (`marketplace.json`): `[skip ci]` 从 plugin.json 自动同步。
- **23:00 自动提交**: 定时任务自动提交累积改动。

### 🔄 其他变更 (Other)

- **CustomTitleBar 功能与样式测试** (`tests/widgets/test_custom_title_bar.py`): 补充 CustomTitleBar 功能与样式测试用例；TabManagerWindow 与 titlebar tab 功能测试增强。
- **Mermaid pan/zoom 增强** (`app/widgets/chart_viewer.py`): 容器级 pan/zoom 支持（Mermaid 模式）。

## [v0.5.5] - 2026-08-29

自上一版本以来的变更 | 提交数：49 · 文件变更：111 · +10739/-4406 | 贡献者：dingma, mading, martin98-afk

### ✨ 新功能 (New Features)

- **插件欢迎动作增强与配置存储迁移** (`app/main_widget.py` + `app/plugins/managers/plugin_config_store.py` + `app/plugins/registries/ui_plugin_registry.py`): 增强插件欢迎 tab 动作；插件配置存储迁移至统一 store；补充侧栏/品牌图标资源。
- **scanner 工具执行结果缓存** (`plugins/system-cleaner/ui/scanner.py` + `app/widgets/message_card.py`): 新增工具执行结果缓存定义，减少重复扫描开销。
- **纯几何自动滚动** (`app/core/conversation/engine_session.py` + `executor.py` + `app/widgets/message_card.py`): 内容区与工具区改用纯几何自动滚动逻辑，消除抖动。
- **多 tab 动态 widget 路由 API** (`app/gateway/local_service/session_handler.py` + `app/main_widget.py` + `app/widgets/tab_manager_window.py`): 重构 API session 处理，支持多 tab 环境动态 widget 路由。
- **GatewayEngine 内置命令与 CardKit 流式协议** (`app/core/engines/gateway/engine.py`): 新增 /stop /status /compact 内置命令，联调飞书 CardKit 流式协议。
- **usage_service force 参数与 tab_sync_guard** (`app/core/usage_service.py` + `app/plugins/registries/ui_plugin_registry.py` + `app/widgets/tab_manager_window.py`): request_coding_plan/request_balance 新增 force 绕过缓存；tab 切换用 tab_sync_guard 防止卡片误隐藏。
- **team 静默预热与新窗口保活** (`app/main_widget.py` + `app/widgets/tab_manager_window.py`): spawn keep_current_active 静默预热新窗口；_spawn_team_members 支持 keep_current_active 保持原 tab 焦点。
- **插件平台多平台 deps 统一加载** (`app/plugins/deps_loader.py` + `app/plugins/managers/plugin_manager.py` + `plugins/plugin-marketplace/ui/`): 插件平台声明与多平台 deps 统一加载与安装。
- **plugin_config int/integer 类型别名** (`app/plugins/contracts/plugin_config.py`): 新增 int/integer → number 类型别名归一化。
- **Gateway 消息瘦身** (`app/core/backend.py`): 工具进度仅流式平台内联，非流式平台只发正文。
- **ConfigSyncService 主题模式同步** (`app/core/config_sync.py`): 改进主题模式同步处理与刷新逻辑。
- **平台 session key 与 ToolActionSpec 尺寸** (`app/core/backend.py` + `app/gateway/` + `app/plugins/contracts/plugin_config.py`): 增强平台 session key 获取；ToolActionSpec 增加 image/dialog 尺寸。
- **插件流式支持与动作按钮** (`app/core/backend.py` + `app/gateway/base.py` + `app/plugins/loaders/plugin_tool_loader.py` + `app/tools/`): 跨插件实现流式支持与动作按钮功能。
- **TabManager tab 生成统一** (`app/main_widget.py`): 统一 tab 生成逻辑并增强流式 session 处理。
- **工具区行为与 UI 一致性增强** (`app/main_widget.py` + `app/widgets/message_card.py` + `app/widgets/cards/floating/file_mention_card.py` + `app/utils/design_tokens.py` + `app/widgets/bottom_input_area.py` + `plugins/system/tools/file_tools.py`): 流式 dock 日志最大高度调整为 220px 提升工具内容可见性；`ToolSectionWidget` 默认展开状态对齐用户反馈与 WebEngine 行为；`exit_dock` 退出后保留展开状态；代码块与工具按钮改用主题感知变量提升多主题可见性；补充 `FileMentionCard` 性能优化回归测试。
- **Mermaid 图表渲染支持与 Chromium 83 兼容** (`app/widgets/message_card.py` + `build.py` + `app/resources/web/vendor/mermaid.min.js` + `app/resources/web/vendor/chromium83-polyfill.js`): 新增 Mermaid 代码块动态渲染能力；按需懒加载 polyfill 与 Mermaid 库减少首载体积；提升 skeleton 缓存版本失效旧缓存；新增 Mermaid 容器 CSS 与错误处理；`build.py` 打包本地资源以兼容无 CDN 环境。

### 🐛 问题修复 (Bug Fixes)

- **team-manager run_id 粒度工作区存储** (`app/core/team_manager.py` + `app/main_widget.py`): 按 run_id 粒度隔离团队工作区，防止跨项目污染。
- **changelog-fetcher 线程安全** (`app/widgets/message_card.py`): 改用 thread-local Markdown 实例防止跨线程问题。
- **plugin-host 热重载补载** (`app/core/plugin_host_service.py`): 空转分支增加组件差异检查补载，修复去抖吞组件导致精准型组件永漏载。
- **auto-scroll 行为增强与测试** (`app/widgets/message_card.py` + `plugins/system/tools/file_tools.py`): 增强自动滚动体验；补充 evolution_log_query 测试，移除废弃测试。
- **context link 处理** (`app/widgets/message_card.py`): 弃用旧 markdown 格式，改进 tag 渲染。
- **PluginHostService 引用迁移** (`app/core/config_sync.py` + `plugins/plugin-marketplace/ui/installer.py`): 更新 installer 与测试中的 PluginHostService 引用。
- **mcp 启动自动连接恢复** (`app/core/plugin_host_service.py`): 恢复 PluginHostService 迁移中丢失的启动自动连接。
- **AgentManager/HookManager 初始化** (`app/core/agent.py` + `app/core/hook_manager.py`): 确保 AgentManager 单例中 hook manager 正确初始化，防止静默失败并正确加载 hook。
- **模型引用统一** (`app/cli.py` + `app/core/engines/gateway/engine.py` + `app/core/gateway_service.py`): 更新模型引用使用 llm_selected_model 保持一致。
- **scroll_behavior 上滚不打断** (`app/main_widget.py` + `app/widgets/message_card.py` + `app/widgets/ui_helpers.py`): 用户上滚时阻止自动滚动打断。
- **shortcuts QShortcut 归属** (`app/main_widget.py` + `main.py`): QShortcut 归属权改窗口级幂等 ensure，修复 Tab 模式快捷键失效。
- **gateway adapter 泄漏修复** (`app/gateway/manager.py`): 重建前停止旧实例防止 adapter 泄漏。
- **gateway _ensure_adapter 配置补齐** (`app/gateway/manager.py`): 配置补齐后重建旧实例，扫码后开开关即可连。
- **message-card 流式正文上滚位置保持** (`app/widgets/message_card.py`): wheel 同步置位替代 scroll 事件推断，修复流式上滚被拉偏。
- **window macOS 置顶与最小化** (`app/widgets/tab_manager_window.py` + `app/widgets/cards/settings/旧账户卡`): macOS 改软置顶修复最小化无响应；修复 AA_DontUseNativeMenuBar 崩溃。
- **README 软件界面图** (`README.md` + `images/`): 补缺失的软件界面图。
- **工具区折叠行为对齐 WebEngine 版本** (`app/main_widget.py` + `app/widgets/message_card.py` + `app/core/hook_manager.py`): 工具区折叠行为与 WebEngine 版本对齐，确保 spinner 正常渲染。
- **思考块内联字体样式更新** (`app/widgets/markdown_block_viewer.py`): 修正思考块内联字体渲染样式。
- **思考块字体大小对齐折叠框样式** (`app/widgets/message_card.py`): 思考块字体大小与折叠框样式对齐。
- **历史会话加载误用流式架构** (`app/widgets/message_card.py` + `app/widgets/ui_helpers.py`): 修复历史会话加载时误走流式路径导致工具区未折叠、正文受 dock 限制。

### ♻️ 代码重构 (Refactoring)

- **Gateway 上移应用级 GatewayService** (`app/core/backend.py` + `app/core/engines/gateway/engine.py` + `app/core/gateway_service.py` + `app/widgets/tab_manager_window.py`): GatewayService 上移为应用级，与 tab/ChatWindow 生命周期彻底解耦。

### 🎨 样式改进 (Style)

- **思考标签图标与分隔线间距** (`app/widgets/message_card.py` + `app/widgets/tab_panel.py`): 调整思考标签蛇形图标尺寸（18→12）；标签页分隔线改用 DIVIDER_COLOR 并加 margin；插件卡内边距调整。

### 🔧 其他 (Chores & Build)

- **版本号升级至 v0.5.5** (`pyproject.toml` + `app/utils/config.py` + `dist/installer.iss` + `README.md`): 同步升级四处版本号。
- **忽略临时调试脚本** (`.gitignore`): 将 _diag*.py 调试脚本加入忽略。
- **忽略 _spec*/_extract* 临时调试脚本** (`.gitignore`): 扩大临时调试脚本忽略范围。
- **依赖锁文件更新** (`uv.lock`): 同步依赖锁文件版本。
- **23:00 自动提交**: 定时任务自动提交累积改动。

### 🔄 其他变更 (Other)

- **TabPanel 品牌布局重构与侧栏图标** (`app/widgets/tab_panel.py` + `app/utils/icon_name_map*.py` + `icons/`): 重构品牌布局并新增侧栏图标。
- **logging 设置与自动滚动重构** (`app/core/logging_setup.py` + `app/core/team_manager.py` + `main.py`): 重构日志设置；增强自动滚动行为。
- **插件管理重构使用 PluginHostService** (`app/core/backend.py` + `app/core/config_sync.py` + `app/core/plugin_host_service.py` + `app/main_widget.py` + `main.py`): 插件管理迁移至 PluginHostService 统一管理。
- **revert 撤销 d435668d** (`app/core/`): 撤销 AgentManager/HookManager 无效修复（探针/冗余兜底），回到基线。

## [v0.5.4] - 2026-08-23

自上一版本以来的变更 | 提交数：83 · 文件变更：160 · +14963/-1976 | 贡献者：dingma

### ✨ 新功能 (New Features)

- **事件驱动插件管理 HookPolicy 与 EngineSession** (`app/core/engine/` + `app/core/hook_manager/` + `plugins/system/hooks/`): 引入 `HookPolicy`（三档规范化）与 `EngineSession` 通用驱动原语；新增 `PluginChanged`（工具变更）钩子；实现 team member hook policy 并增强 registry 激活；触发条件扩展至 `SessionStartEvent`。按 run_id 粒度实现团队项目管理。
- **UI 组件化与插槽体系** (`app/widgets/` + `app/plugins/registries/ui_plugin_registry.py`): 新增 `UIModule` 契约与模块插槽注册表、`compose()` 驱动组装；注册 5 个系统 `UIModule` 插槽（plugin 可整体覆盖 region）；将 `setup_ui` 拆解为 `title_bar` / `bottom_toolbar` / `input_card` / `system_cards` / `chat_area` 模块（行为等价）；集成 `ChatAreaModule` 并支持 plugin override。
- **UI 事件总线与通用插槽模型** (`app/plugins/registries/ui_plugin_registry.py`): 新增 `UIEventBus`（插件作用域自动取消订阅）并埋点 theme / tab / card-visibility 发布；新增 `Region` / `SlotEntry` 通用挂载模型，将 4 类 Phase-D 插槽统一迁移到单一 region storage（API 兼容）。
- **UI 扩展点补全** (`app/widgets/`): 新增 `IWindowHost` 协议（兼容旧 duck-typing）；settings-card section 路由；context-menu 开放 input_area 区域；input-button 支持 start/before/after/end 位置锚定；sidebar 优先级排序优于标题排序；tab_manager 将 UI 上下文构建委派给活动聊天窗。
- **卡片多卡堆叠与 workspace 页** (`app/widgets/cards/` + `app/widgets/workspace/`): 新增 `card-manager` 堆叠模型、`CardStackContainer`（Pivot + 堆叠）widget、`card-dock` 多卡堆叠联动；workspace-page 懒加载宿主接入 tab manager 内容区，新增页面级扩展槽与有序注册。
- **子代理循环策略与工具加载安全** (`app/core/loop_policies/` + `app/tools/`): 实现 subagent loop policy（轮次上限 + 最终总结提示）；`plugin_tool_loader` 增强工具入口模块校验，防止 `sys.modules` 污染并确保有效 `register` 函数。
- **性能基建与可观测性** (`tests/` + `scripts/`): 新增 perf baseline 测试（内存/动画/上传/初始化）、`baseline_extra.py` 扩展指标、`measure_perf.py` 回归 harness；`singleton-signals` 迁移 `UsageService.coding_plan_ready` 至 `_reg_sig`；`image-attach` 抽取 `_image_path_to_data_uri`（三档尺寸）；`thread-guard` 卡死 QThread 看门狗（>60s）；`cleanup` 延迟 worker 清理看门狗。
- **tab 面板增强** (`app/widgets/tab_panel.py`): splitter 拖拽防抖 + 内容区渲染优化；自定义插件卡新增可旋转箭头与样式。
- **任务列表功能增强** (`app/widgets/`): 增强任务列表并修复 UI 抖动。

### 🐛 问题修复 (Bug Fixes)

- **chat-worker / hook-policies** (`app/core/workers/chat_worker.py` + `app/core/hook_manager/`): 预计算当前消息文本避免 `UnboundLocalError`；hook 触发条件纳入 `SessionStartEvent`。
- **welcome 稳定性** (`app/widgets/`): 补全渲染回调链路 DEBUG 日志 + `_show_initial_welcome` 异常兜底；修复插件热重载后欢迎卡片消失 / 新建会话失败的契约属性防御。
- **dock / card 渲染** (`app/widgets/streaming_dock.py` + `app/widgets/cards/`): 修复 streaming-dock 水平滚动条与用户滚动时自动滚动打断；修复隐藏控件 resize 死循环；card-dock wrapper 初始折叠态立即同步且可见性联动 splitter 尺寸。
- **streaming-dock 自动滚动误判** (`app/widgets/streaming_dock.py`): DOM 更新期间忽略程序化滚动事件，避免被误判为用户滚动而打断自动滚动（补 `46993d3f` 热修）。
- **card-dock splitter 记忆** (`app/widgets/cards/card_container.py` + `app/widgets/tab_manager_window.py`): 修复左右栏 splitter 按插件记忆失效与切换双跳回归（补 `26df65f2` 热修）。
- **message-card 滚动位置** (`app/widgets/message_card.py`): 工具更新不再影响内容滚动位置（补 `6693093d` 热修）。
- **agents / OpenAIChatToolWindow** (`plugins/system/agents/` + `app/widgets/`): 更新 build / explore 步骤数并移除 summary agent；改进 `ToolResult` 与 dict 格式的内容处理。
- **message_card 滚动与缓存** (`app/widgets/message_card.py`): 移除 CodeWebViewer 进度文本前导 emoji；更新 skeleton 缓存版本并改进 in-progress / streaming 滚动行为。
- **tab_panel 滚动态** (`app/widgets/tab_panel.py`): 刷新时保留自定义插件滚动状态（展开 / 折叠模式）。
- **团队邮件丢失根因 G1** (`app/core/`): 流结束时重排队被回滚的 pending 邮件，修复团队邮件丢失。
- **信号与生命周期** (`app/widgets/` + `app/main_widget.py`): QObject 初始化后安全连接 `destroyed` 信号；应用退出时停止全局 subagent 日志清理定时器；`tool_permission` 信号注册避免悬挂引用；baseline 子进程调用编码与错误处理；`slow_hooks` 阻塞 sleep 钩子函数签名一致性；`profile_create_session` 扩展模式选项并改进钩子注册日志。

### ♻️ 代码重构 (Refactoring)

- **ui-module 抽取（Phase 2）** (`app/widgets/`): 收敛系统模块注册顺序并补 e2e override 测试；将 title_bar / bottom_toolbar / input_card / system_cards / chat_area 从 `setup_ui` 抽取为独立模块（行为等价）。
- **ui-slots 收敛** (`app/plugins/registries/ui_plugin_registry.py`): 将 4 类 Phase-D 插槽迁移至单一 region storage（API 兼容）。
- **tray-manager** (`app/widgets/`): 提取托盘切换防抖为命名常量。

### ⚡ 性能优化 (Performance)

- **缓存与重绘控制** (`app/`): 模块级 icon / render 缓存以 OrderedDict LRU（上限 256）；main-widget resize 防抖 32ms→80ms（命名常量）；pixel-pet 动画重绘率上限（最小帧间隔）；tray 切换防抖抽取常量。

### 📚 文档 (Documentation)

- **UI 模块化文档** (`docs/`): 补 UIModule 契约、系统模块与 override 指南、UIEventBus / Region / IWindowHost / slot 增强、dock 堆叠与 workspace page 指南。
- **插件架构文档** (`docs/plugin-architecture.md`): HookPolicy 三档规范化与 EngineSession 通用驱动原语（含 PluginChanged 遗漏段落）。
- **其他** (`AGENTS.md` + `docs/reports/`): 更新 AGENTS.md 结构清晰度；归档 #4 perf 环境 / 可观测性 / 蓝图交付物；补 ui-events / workspace-page 测试与验收 fixture。

### 🔧 其他 (Chores & Build)

- **单例信号 / 测试修正**: `pyqtBoundSignal` 无 `.receivers()`，改用方法存在性 + 源字符串匹配验证结构性配对；修正测试假设（`__init__` 已注册单例 connect，断言 `copy_state_from` 不再向 dst 追加 src 条目）；为 3 个缺失文件补 `_reg_sig()`。

### 🔄 Hotfix 重新发布 (Re-release · 2026-08-24)

基于 `v0.5.4` 标签的增量变更 | 提交数：5 · 文件变更：11 · +1430/-160 | 贡献者：mading

#### ✨ 新功能 (New Features)

- **ReplaceTabBar 全容器卡片 tab 管理** (`app/widgets/`): 实现 `ReplaceTabBar` 用于管理全容器卡片 tab，与 tab-manager 顶层结构衔接。
- **replace tab 窗口级状态隔离** (`app/widgets/tab_manager_window.py`): 增强 replace tab 管理，按活动窗口隔离状态，避免多窗口串扰。

#### 🐛 问题修复 (Bug Fixes)

- **card-container / tab-manager 居中与 margin** (`app/widgets/`): 调整叠加层居中行为与 margin 同步。
- **对话按钮保留开启的 tab 并抑制关闭事件** (`app/widgets/replace_tab_bar.py` + `app/widgets/tab_manager_window.py`): 增强对话按钮行为，保留已开启的 tab 并抑制关闭事件，避免误关。
- **replace tab 状态按对话隔离** (`app/widgets/tab_manager_window.py` + `plugins/plugin-marketplace/ui/cards.py`): 隔离 replace tab 状态按对话单元存储，防止跨会话串扰，并扩展 `test_replace_tab_bar` 用例覆盖。

### 🔄 Hotfix 重新发布 (Re-release · 2026-08-25)

基于 `v0.5.4` 标签的增量变更 | 提交数：9 · 文件变更：48 · +2280/-550 | 贡献者：dingma, mading

#### ✨ 新功能 (New Features)

- **字号步进器与 legacy key 迁移** (`app/widgets/cards/settings/llm_settings_card.py` + `app/widgets/cards/settings/plugin_config_card.py` + `app/utils/design_tokens.py` + `app/utils/config.py` + `app/main_widget.py` + `app/widgets/tab_manager_window.py`): 字号 stepper 用 delta 映射替代离散档位；旧字号键名平滑迁移；设置卡片字号面板与插件配置卡片扩展；新增 `tests/widgets/test_font_size_stepper.py` 与 `test_replace_tab_bar` 回归测试。
- **多区主题基建 scene/decoration layer** (`app/widgets/scene_layer.py` + `app/widgets/decoration_layer.py` + `app/utils/theme_manager.py` + `app/widgets/modules/chat_area_module.py` + `app/main_widget.py` + `app/widgets/cards/settings/llm_settings_card.py` + `app/widgets/tab_manager_window.py`): 引入 scene layer（场景切换与刷新钩子）与 decoration layer（装饰叠加层）；主题管理器增强；chat_area 模块接入；新增 `test_font_size_stepper` 用例。
- **欢迎卡片 tab 字号适配与 replace tab bar 样式** (`app/main_widget.py` + `app/widgets/message_card.py` + `app/widgets/replace_tab_bar.py`): 增强欢迎卡片 tab 字号自适应能力；replace tab bar 样式优化。
- **scene layer 落地与欢迎卡片软刷新** (`app/widgets/scene_layer.py` + `app/widgets/message_card.py` + `app/utils/theme_manager.py` + `app/widgets/modules/chat_area_module.py` + `app/widgets/tab_manager_window.py`): 落地 scene layer；欢迎卡片软刷新行为改进（避免重建抖动）；新增 `tests/widgets/test_scene_layer_mount.py` 与 `test_welcome_card_enter_anim.py`。

#### 🐛 问题修复 (Bug Fixes)

- **字号/字族切换即时重建左侧导航按钮样式** (`app/widgets/cards/settings/llm_settings_card.py`): 字号/字族切换即时重建左侧导航按钮样式（不等切 tab），并使刻度条大字号标签高度自适应；新增 `test_font_size_stepper` 用例。
- **CodeWebViewer 水平滚动条抑制** (`app/utils/design_tokens.py` + `app/widgets/message_card.py`): 显式设置 `overflow-x: hidden`，防止 CodeWebViewer 水平滚动条出现。
- **默认字号 key 与 superlarge 配置对齐** (`app/utils/design_tokens.py`): 默认字号 key 更新以匹配新 superlarge 配置。

#### ♻️ 代码重构 (Refactoring)

- **window_registry 收敛窗口实例管理** (`app/core/window_registry.py` + `app/main_widget.py` + `app/widgets/tab_manager_window.py` + `app/widgets/pixel_pet.py` + `app/widgets/cards/global_card_controller.py` + `app/widgets/cards/settings/旧账户卡` + `app/core/builtin_commands.py` + `app/core/team_manager.py`): 新增 `window_registry` 模块统一管理窗口实例，主窗口/团队管理/内置命令/像素宠物迁移至注册表；新增/更新 `test_main_widget_smoke` / `test_team_add_member` / `test_input_button_hot_reload` 测试。
- **scene/decoration layer 代码结构优化** (`app/widgets/scene_layer.py` + `app/widgets/decoration_layer.py` + `app/widgets/tab_manager_window.py` + `tests/widgets/test_decoration_layer.py`): 提升可读性与可维护性；scene/decoration layer 内部结构清理；新增 decoration_layer 测试覆盖。

### 🔄 Hotfix 重新发布 (Re-release · 2026-08-25 · Round 2)

基于 `v0.5.4` 标签的增量变更 | 提交数：23 · 文件变更：83 · +5753/-553 | 贡献者：dingma

#### ✨ 新功能 (New Features)

- **动态 value provider 注册** (`app/widgets/cards/floating/command_card.py`): 引入动态 value provider 注册机制，统一 value 选项获取路径，便于插件扩展设置面板选项。
- **插件变更钩子广播到所有活跃 backend** (`app/core/backend.py` + `app/core/hook_manager.py` + `app/widgets/cards/global_card_controller.py` + `app/widgets/tab_manager_window.py`): `PluginChanged` 钩子事件广播到所有活跃 backend（含多 tab 场景）；改善 `GlobalCardController` 卡片关闭逻辑。
- **本地 token 估算比例解析** (`app/core/context_usage.py` + `app/core/engines/ui/engine.py` + `app/core/provider_profile.py` + `app/core/token_estimator.py` + `app/core/workers/chat_worker.py` + `plugins/system/providers/{baidu,dashscope,deepseek}.py`): 实现 token ratio 解析机制，统一各 provider 本地估算比例来源。
- **LLMSettingsCard 动态字族与标签渲染** (`app/widgets/cards/settings/llm_settings_card.py`): 字体族动态切换与标签渲染优化。
- **百炼（Bailian）控制台用量查询增强** (`plugins/system/providers/dashscope.py`): 用量查询新增额外配额字段（基于既有 fetcher 框架扩展）。

#### 🐛 问题修复 (Bug Fixes)

- **初始显示高度抖动修复** (`app/widgets/cards/floating/question_floating_widget.py`): 修正首次显示时高度计算，避免内容抖动（用户反馈）。
- **tooltip 父对象弱引用 + 定位改用父控件位置** (`app/widgets/simple_hover_tooltip.py`): `_HoverTooltipFilter` 父对象改弱引用，断开 filter↔父 引用环（避免 per-tab 泄漏）；定位改父控件位置，跨 DPI/主题对齐更稳；cleanup 兜底置 None。
- **禁用后台模型拉取避免窗口销毁崩溃** (`main.py`): 禁用后台 models.dev 拉取，避免后台线程在窗口销毁后回调到已删除 C++ 对象触发原生崩溃（`STATUS_STACK_BUFFER_OVERRUN`）。
- **资源管理与多 backend 清理** (`app/main_widget.py` + `app/widgets/cards/settings/history_card.py` + `app/widgets/message_card.py` + `app/widgets/simple_hover_tooltip.py`): 改进各组件资源管理与清理流程（懒加载 + 安全关闭），避免悬挂引用与延迟初始化空指针。
- **window_registry 弱引用重构** (`app/core/builtin_commands.py` + `app/core/window_registry.py` + `app/main_widget.py` + `app/widgets/cards/card_manager.py` + `app/widgets/cards/global_card_controller.py` + `app/widgets/cards/settings/旧账户卡` + `app/widgets/tab_manager_window.py`): `window_registry` 改弱引用管理窗口实例，防止多 tab 切换/关闭时内存泄漏。
- **token ratio 估算统一为 1.0** (`app/core/token_estimator.py` + `plugins/system/providers/{baidu,dashscope,deepseek,gemini,minimax,siliconflow,volcengine}.py`): 基于 cl100k_base 验证将各 provider 的 token 比例统一为 1.0，避免本地估算与官方 API 偏差。
- **默认字号 key 与 superlarge 配置对齐** (`app/utils/design_tokens.py`): 默认字号 key 更新以匹配新 superlarge 配置。

#### ♻️ 代码重构 (Refactoring)

- **`vDockSplitter` → `chatVsplitter` 重命名** (`app/widgets/tab_manager_window.py`): 命名更清晰，与聊天垂直分割条语义一致；同步更新所有引用点。
- **`window_registry` 收敛窗口实例管理** (`app/core/window_registry.py` + `app/core/builtin_commands.py` + `app/core/team_manager.py` + `app/main_widget.py` + `app/widgets/cards/global_card_controller.py` + `app/widgets/cards/settings/旧账户卡` + `app/widgets/pixel_pet.py` + `app/widgets/tab_manager_window.py`): 提取 `window_registry` 模块统一管理窗口实例；补 `test_main_widget_smoke` / `test_team_add_member` / `test_input_button_hot_reload` 测试。

#### 📚 文档 (Documentation)

- **Midnight Aurora 主题实验与归档** (`plugins/system/themes/midnight_aurora/` + `scripts/generate_midnight_aurora_sidebar.py` + `docs/superpowers/{plans,specs}/2026-08-25-midnight-aurora-theme*.md`): 实验性深色极光侧栏主题（YAML/PNG 资产 + 生成脚本 + 设计文档）；后续评估后整体移除（回滚实现、设计与测试），保留生成脚本与文档做未来参考。

#### ✅ 测试 (Tests)

- **Aurora PNG 颜色模式校验** (`tests/utils/test_midnight_aurora_sidebar.py`): 校验生成 aurora 渐变 PNG 的颜色模式与基础形状（与移除同步归档）。
- **插件变更钩子集成 + tab-manager 卡片关闭** (`tests/core/test_plugin_changed_hook_integration.py` + `tests/widgets/test_tab_manager_window.py`): 覆盖 `PluginChanged` 钩子在多 backend/多 tab 场景的广播；补 tab-manager 卡片关闭用例。

### 🔄 Hotfix 重新发布 (Re-release · 2026-08-25 · Round 3)

基于 `v0.5.4` Round 2 的增量变更 | 提交数：2 · 文件变更：24 · +3791/-26 | 贡献者：dingma

#### 🐛 问题修复 (Bug Fixes)

- **shimmer gradient 缓存导致 stop 累积脏色** (`app/widgets/message_card.py`): 移除未使用的 `_grad_shimmer` 模板缓存（`setColorAt` 持续追加 stop 会残留脏色，每帧 paint 仍新建 gradient，缓存不仅无效还可能造成误用）；补注释说明 stop 位置随相位连续变化必须每帧新建 gradient，修复 shimmer 流光拖影/脏色残留。

#### ⚡ 性能优化 (Performance)

- **shimmer 渐变按帧创建避免 stop 累积** (`app/widgets/message_card.py`): 每帧根据 `shimmer_pos` 连续变化新建 `QLinearGradient`，移除冗余缓存读取分支，减少 paintEvent 内对象引用与冗余路径。

#### ✅ 测试 (Tests)

- **长跑内存泄漏压测场景** (`tests/perf/long_run/` + `app/core/{backend,hook_manager,lsp/lsp_manager}.py` + `app/core/workers/subagent_worker.py` + `app/gateway/manager.py` + `app/main_widget.py` + `app/utils/drag_stall_profiler.py` + `app/widgets/{message_card,pixel_pet}.py`): 新增运行时采样器（RSS / QObject 计数 / tracemalloc 快照），三个压测场景（消息流压测 / 会话切换压测 / 插件热重载压测）+ pytest 阈值断言 + markdown 报告生成；`.gitignore` 忽略压测输出。
- **最小化复现脚本** (`tests/debug/memleak_repro/`): 消息流 / 信号定时器 / 综合 repro / 中途 verify 四个最小化复现脚本，便于内存泄漏根因定位。


### 🔄 Hotfix 重新发布 (Re-release · 2026-08-27 · Round 4)

基于 `v0.5.4` Round 3 的增量变更 | 提交数：9 · 文件变更：11 · +2281/-17 | 贡献者：dingma

#### ✨ 新功能 (New Features)

- **Qt 渲染器接入消息卡片（带回退）** (`app/widgets/message_card.py`): 引入 Qt 原生 `MarkdownBlockViewer` 渲染消息内容（性能优于 WebEngine），WebEngine 作为回退路径。新增 `markdown_block_viewer.py`（1767 行 Qt 块级渲染实现）。
- **`PlainTextViewer` 大文本高度计算优化** (`app/widgets/`): 大文本内容的高度计算优化，避免长消息初次渲染耗时过高。
- **`ToolCardWidget` 工具图标与参数预览** (`app/widgets/cards/`): 工具卡片新增工具图标加载与参数预览，让 LLM 调用结果更直观可读。
- **MessageCard 流式渲染节流性能回归测试** (`tests/widgets/test_message_card_streaming_resize_throttle.py`): 新增流式渲染 resize 节流的性能回归用例，避免回归导致卡顿。

#### 🐛 问题修复 (Bug Fixes)

- **ChatBackend 父路径解析** (`app/core/backend.py` + `app/utils/config.py`): resolve parent path correctly，避免插件注册时因路径拼接错误导致加载失败（`e730fdff`）。
- **Tooltip 隐藏守卫** (`app/widgets/simple_hover_tooltip.py`): 增加 cursor leave / app deactivate 时的 tooltip 隐藏守卫，避免关闭应用后还会触发 tooltip 显示导致崩溃或残留。
- **`LLMSettingsCard` Qt 渲染器描述冗余清理** (`app/widgets/cards/settings/llm_settings_card.py`): 移除 Qt renderer 描述中的冗余 text，简化文案。
- **插件热重载 Python hook 缓存** (`app/core/hook_manager.py`): 插件热重载时清除 Python hook 函数缓存，避免旧 hook 残留导致重复触发或错误响应。
- **插件 watcher 新装插件识别** (`app/plugins/contracts/plugin_config.py` + `app/widgets/cards/settings/plugin_config_card.py`): watcher 识别新装插件——未注册 manifest 在监控根下时交给 rescan 注入，修复新装插件立即可见但 manifest 未在监控列表内的情况。


### 🔄 Hotfix 重新发布 (Re-release · 2026-08-27 · Round 5)

基于 `v0.5.4` Round 4 的增量变更 | 提交数：1 · 文件变更：1 · +4/-3 | 贡献者：dingma

#### 🐛 问题修复 (Bug Fixes)

- **`ToolControlCard` 描述标签对齐** (`app/widgets/cards/settings/tool_control_card.py`): 移除冗余 `QSizePolicy` 设置，将描述标签的 stretch 改为 1，让 `_ElidedLabel` 吃掉 source/name 之后的全部剩余水平空间，把开关按钮推到行尾靠右对齐（原 SizePolicy 设置失效导致开关位置不固定）。

## [v0.5.3] - 2026-08-22

自上一版本以来的变更 | 提交数：175 · 文件变更：303 · +28058/-15698 | 贡献者：dingma, mading, drifox-bot, builder

### ✨ 新功能 (New Features)

- **models.dev 数据优先从 DriFox 镜像仓库拉取** (`app/core/models_dev_sync.py`): 优先从 DriFox 镜像仓库拉取 models.dev 数据，官方源作为保底；镜像不可达时自动降级官方源，提升服务商模型列表加载的可靠性。

- **UI 扩展点补全（Phase D）** (`app/plugins/registries/ui_plugin_registry.py` + `app/widgets/tab_panel.py` + `app/main_widget.py` + `app/widgets/message_card.py` + `app/widgets/cards/settings/llm_settings_card.py`): 新增四类 UI 扩展点——侧边栏项（`SidebarItemInfo`，与 floating card 解耦，存量兼容映射）/ 输入区按钮（`InputButtonInfo`，per-window 实例化 + 热重载经 `_on_plugin_hot_reload` 重建）/ 右键菜单项（`ContextMenuActionInfo`，统一聚合器注入 message_card/tab 菜单，enabled_func 置灰 + 返回 False 关菜单语义）/ 设置卡片（`SettingsCardInfo`，LLMSettingsCard 末尾插件分区滚动区，初始隐藏，打开时重建）。`unregister_plugin` 清理四类新注册（幂等）。UI 插件生态从「卡片 + 渲染」升级为「全区域可插拔」（E2E：临时插件文件注册四类 → 卸载全清）。
- **序列化单入口（Phase C）** (`app/plugins/contracts/message_serializer.py` + `app/core/workers/chat_worker.py` + `subagent_worker.py`): 新增 `SerializeResult`（messages/input_items/instructions）+ `MessageSerializer.serialize` 单入口（内部按 `ctx.flags.use_responses_api` 路由 chat/responses 形态）；worker 从「按协议形态调 3 个函数」收敛为 1 个入口，`ProtocolFlags.serializer_id` 真正被消费（adapter 可指定专属序列化器，默认 openai）；薄壳函数内部转发单入口（导出与调用形态不变）。
- **协议家族适配器拆分（Phase C）** (`plugins/system/model_adapters/`): 单适配器拆为三家族——`openai-family`（matches=1 兜底）/ `gemini-family`（2）/ `deepseek-family`（3），判定器共享 `_detectors.py`（`_` 前缀不当作插件），`resolve` 取最高分；flags 与拆分前逐点等价（等价矩阵 13 用例全过）。
- **UI 层存储收口（Phase C）** (`app/core/backend.py` + `plugins/system/storages/sqlite.py`): `backend.session_store` 切到 `StorageRegistry.get_active()`（冷启动防御复用门面 warmup）；SQLite 引擎补 SessionStore 兼容方法集（`clear_old_subagent_tasks / force_cleanup_project / record_file_operation` 等，委托内部 SessionStore 单例），main_widget 与 FileOperationRecorder 调用点零改动迁移，db 连接不分叉。
- **消息序列化插件化（Phase B）** (`app/plugins/contracts/message_serializer.py` + `app/plugins/registries/serializer_registry.py` + `plugins/system/serializers/openai.py`): 新增 `MessageSerializer` 契约（`serialize_messages` ≡ 旧 `messages_to_api` / `serialize_responses` ≡ 旧 `messages_to_responses_input`）+ `SerializeContext` + `SerializerRegistry` 单例（按 id 解析，回退 `openai`）；`message_content` 三函数变薄壳委托（签名与导出不变，调用点零改动，行为逐点等价）；`ProtocolFlags` 扩展 `serializer_id` 字段（本阶段只立不消费，走覆盖式替换）；kernel/plugin_manager/reloaders/plugin.json 登记 serializers 组件（热重载 watcher 生效）。插件可替换消息序列化行为（E2E 验收：user 根覆盖 system 默认 openai）。
- **存储契约能力接口（Phase B）** (`app/plugins/contracts/storage.py` + `plugins/system/storages/sqlite.py`): 新增可选能力接口 `SessionTitleCapability` / `SessionCountsCapability` / `InputHistoryCapability`（消费方 `isinstance` 探测，无能力安全降级）；SQLite 引擎声明实现并覆盖消费方方法（`save_session/get_sessions_lightweight/get_session_count/update_session_project/archive_sessions_by_project` 等委托 SessionStore，行为零变化）；backend 新增 `get_session_storage()` 门面（注册表空时幂等加载系统插件），history_manager / memory_manager / session_handler 改走门面（UI 层消费点迁移属 Phase C）。
- **冷启动回归修复（Phase B）** (`app/core/workers/chat_worker.py` + `subagent_worker.py`): ModelAdapter resolve 空注册表时幂等触发系统插件扫描再重试（仍空才抛错），`tests/test_reasoning_content_required.py` 恢复全绿。
- **运行时三接口插件化（Phase A）** (`app/plugins/` + `app/core/workers/chat_worker.py`): 「万物即插件」运行时层——新增 `contracts/`（ModelAdapter / LoopPolicy / SessionStorageEngine 契约）+ 三注册表 + 系统插件默认实现（`plugins/system/{model_adapters,loop_policies,storages}/`，行为与旧 `builtin_runtime` 逐点等价）；chat_worker 协议检测与循环判定委托注册表（行为零变化）；kernel 登记三个新组件类型，插件可替换模型适配/循环策略/存储引擎（附 minimal 极简策略验收插件）。
- **服务商插件化（providers 组件）** (`app/plugins/` + `plugins/system/providers/`): 「万物为插件」——服务商支持全面插件化。新增 `app/plugins/registries/provider_registry.py`（ProviderDef + ProviderRegistry 单例，聚合 models/icon/default_config/quota_keys/models_dev_map/family_caps/余额/套餐用量查询）+ `app/plugins/loaders/provider_loader.py`（扫描 `plugins/*/providers/*.py` + 热重载 watcher + user 覆盖 system + 插件启用过滤 + 插件图标目录注入）。PluginManager 组件检测新增 providers 组件
- **14 家内置服务商迁移为系统插件** (`plugins/system/providers/`): DeepSeek/SiliconFlow（余额查询 fetcher）、MiniMax/智谱AI/OpenAI/火山方舟/OpenCode Zen/OpenCode Go（套餐用量 fetcher 逻辑迁入插件），Anthropic/Gemini/Groq/Ollama/百度千帆/阿里云 纯数据声明；用量查询额外字段（server_id/cookie/workspace_id/csrf_token/x_web_id）随插件声明并在编辑卡片动态渲染
- **服务商图标插件化** (`app/utils/provider_icons.py`): 新增 `get_provider_icon`——插件自带图标目录（`providers/icons/` 深色 + `icons_light/` 浅色，主题感知）优先，缺省回退 qrc；与 tools 图标机制对称
- **服务商注册表懒加载预热** (`app/plugins/registries/provider_registry.py`): `ensure_loaded()` 幂等预热，兼容启动早期 Settings → opencode 免费模型注入链路
- **Gateway 平台插件化（E2）** (`app/gateway/` + `plugins/system/gateways/` + 社区仓 drifox-plugins2): 6 个内置平台适配器迁出主程序，新增 `GatewayPlatformDef` 契约与 `GatewayPlatformRegistry` 注册表（零平台 if 分支）；Platform 枚举 str-mixin 化打通第三方平台 id；设置卡 registry 驱动自动渲染；Telegram 试点全链路迁出主程序，行为等价
- **插件配置契约（E1）** (`app/plugins/` + `plugins/system/`): 新增 `PluginConfigStore`（env→存储→默认三级链）+ `PluginConfigRegistry`（`config_schema` 声明式渲染卡）+ 统一存储 `<app_data>/plugins/<plugin>/config.json`；websearch 工具/配置卡零主程序改动迁移到自包含配置
- **性能基准测试套件** (`benchmarks/`): 新增 memory/import/startup/session-leak 基准脚本，用于回归对比与性能监控

- **插件热重载增强（事件编排 + 活跃窗口 UI 刷新）** (`app/core/backend.py` + `app/main_widget.py` + `app/plugins/registries/ui_plugin_registry.py` + `app/widgets/message_card.py` + `tests/`): 热重载事件按序编排（event sequencing），重建后主动刷新活跃窗口 UI（输入区按钮/右键菜单/设置卡经 `_on_plugin_hot_reload` 重建）；backend 调度与 config_sync 协同；新增 `tests/plugins/test_input_button_hot_reload.py`（117 行）等收敛热重载回归
- **AutoLoop 完全插件化** (`plugins/autoloop/`): AutoLoop 对话引擎从 `app/core/` 迁移至独立插件 `plugins/autoloop/`，主程序移除 `AutoLoopController` 实现（仅保留 11 行薄壳委托），对话卡与运行卡随插件自带 UI 资源加载；运行卡生命周期（懒创建时序 + 作用域绑定）改由插件自治。
- **浮动卡 hide_sidebar 元数据** (`app/plugins/registries/ui_plugin_registry.py`): `FloatingCardInfo` 新增 `hide_sidebar: bool` 字段，autoloop 等双卡型插件声明 `hide_sidebar=True` 后，对应的对话卡 / 运行卡不进入侧边栏聚合列表，避免侧边栏出现冗余入口。
- **浮动卡 per-tab 可见集合投影** (`app/plugins/registries/ui_plugin_registry.py` + `app/widgets/tab_panel.py`): 浮动卡可见集合按当前 tab 投影，切换 tab 时仅渲染该 tab 注册的浮动卡，避免跨 tab 状态串扰与不必要的卡片驻留。

### 🐛 Bug 修复 (Bug Fixes)

- **system-cleaner 插件版本与缓存目录处理** (`plugins/system-cleaner/.drifox-plugin/plugin.json` + `plugins/system-cleaner/ui/scanner.py`): 插件版本升至 0.1.1，增强缓存目录处理健壮性，修复扫描器在缓存路径下的异常行为。

- **PyInstaller 打包缺失懒加载模块致启动崩溃** (`build.py`): `app.core` 使用 PEP 562 懒加载（`__getattr__` + `importlib.import_module` 动态字符串导入），PyInstaller 静态分析无法发现，需在 `build.py` 的 `_hidden_imports` 用 `collect_submodules("app.core")` 显式收集（含 `app.core.workers.topic_summary` 等）。修复前打包后运行报 `ModuleNotFoundError: No module named 'app.core.workers.topic_summary'`。已补入 build.py 并重发 v0.5.3。
- **新建项目 NameError 中断链** (`app/main_widget.py`): 补 `TAB_KEY_DOCUMENTS` 局部导入，恢复新建会话/Tab 图标同步。
- **关键文档项根目录按钮位置** (`app/widgets/`): 根目录按钮从行尾移到行首（icon 之前）。
- **团队构建继承构建者标签页模型** (`app/main_widget.py`): 恢复时还原成员最后使用的模型。
- **file-tree 右键「在资源管理器中打开」层级错位** (`plugins/file-tree/ui/cards.py`): 目录原本用 `explorer /select,` 会打开父目录并高亮（层级往外多一层），改为 `explorer <dir>` 直接打开该目录；文件仍用 `/select,` 打开所在文件夹并选中；上层对文件不再取 `dirname`（否则传入目录再次退回父目录）。macOS/Linux 同步按目录/文件分派。
- **Gateway 连接泄漏修复** (`app/manager/` + `app/core/`): 卸载/重装 gateway 插件先关闭平台连接并清理模块引用，热更新重建 adapter 生效；adapter 实例清理防连接泄漏；builtin_reloaders 等待平台 stop 再 purge/rebuild
- **幽灵窗口根因修复** (`app/widgets/`): 卡片销毁路径 `setParent(None)` 前先 `hide`；欢迎卡片 `_is_effectively_visible` 遍历全部 QStackedWidget 层级解决幽灵窗口
- **团队 auto-compact 竞态** (`app/core/team/`): 修复 auto-compact 清空与团队邮件重发/子智能体回调竞态导致回复丢失
- **安装器锁定文件处理** (`app/plugins/marketplace/` + installer): 卸载/安装时 robust_move 重定位被锁 `.pyd` 文件并抑制 watcher，修复首次 WinError 5；plugin-marketplace 修复 QFileDialog 改变 cwd 致缓存写入 FileNotFoundError
- **启动时运行卡未绑定即中止** (`plugins/autoloop/`): 修复启动序列中运行卡在尚未绑定到会话时即触发中止逻辑的时序 bug——改为懒创建（lazy create）+ 会话作用域（session-scoped binding），首次访问会话时才创建并绑定，避免启动期空绑定导致的误终止。
- **用户气泡宽度与主题颜色透明度** (`app/widgets/message_card.py`): 调整用户气泡最大宽度并优化主题色透明度变量，在浅色/深色主题下均有更舒适的视觉对比度。
- **对话框自适应与插件精确加载** (`app/widgets/dialogs.py` + `app/plugins/`): 对话框自适应尺寸与内容拟合；单插件 unload/reload 不影响其余工具，轮询 watcher 退役并入 watchfiles 主链

### ♻️ 代码重构 (Refactoring)

- **openai 适配器拆协议家族（Phase C）** (`plugins/system/model_adapters/`): 旧单适配器 `openai.py` 删除，拆为 `openai_family.py / gemini_family.py / deepseek_family.py` + 共享判定器 `_detectors.py`；worker 序列化调用全部收敛到 `_serialize_for_api` 单入口（chat_worker 9 处 + subagent_worker 2 处）。
- **openai 适配器判定器拆分（Phase B 铺路）** (`plugins/system/model_adapters/openai.py`): 三个 `_method` 拆为模块级纯函数 `detect_is_gemini / detect_requires_reasoning / detect_use_responses`（逻辑逐字搬运，行为零变化），`protocol_flags` 组合之，为协议家族适配器铺路。
- **插件体系收口 `app/plugins` 独立包** (`app/plugins/`): 插件相关代码从 `app/core/` 与 `app/tools/` 迁入 `app/plugins/managers/`（PluginManager）、`registries/`（ProviderRegistry/UIPluginRegistry/coding_plan_fetcher）、`loaders/`（plugin_tool_loader/provider_loader），按职责分子目录
- **服务商硬编码全部移除** (`app/constants.py` 等): 删除 `PROVIDER_MODELS`/`FREE_PROVIDERS`/`PROVIDER_ICONS`/`QUOTA_EXCLUDE_KEYS` 常量（保留函数委托）；`MODELS_DEV_PROVIDER_MAP`/`PROVIDER_CAPABILITIES`/`BALANCE_APIS`/`coding_plan_fetcher` 注册表全部迁移至 ProviderRegistry 聚合（后两者变薄壳委托）；消费方（usage_service/balance_display/model_capabilities/models_dev_sync/provider_profile/workers/UI 卡片/main_widget/config/cli）全部改读注册表
- **opencode 免费模型注入保留** (`app/utils/config.py`): `_ensure_default_opencode_provider` 逻辑不变，数据源从 `FREE_PROVIDERS` 改为注册表 `OpenCode Zen` 插件定义，回归测试通过
- **Gateways 其余 5 平台迁出主程序** (`app/gateway/`): manager/config 零平台分支，平台插件定居社区仓 drifox-plugins2
- **插件体系收口 `app/plugins` 独立包** (`app/plugins/`): backend/worker 去 `ensure_builtin_*` 调用，依赖系统插件加载；轮询 watcher 退役，tools/providers 变更并入 watchfiles 主链

- **gitignore 处理简化与用户配置尊重** (`plugins/system/hooks/format_memory_context.py`): 重写 `.gitignore` 处理逻辑，尊重用户既有配置，移除冗余分支（净 -82 行）
- **autoloop 图标统一复用主程序 `无限.svg`** (`plugins/autoloop/`): 删除插件自带的 `无限.svg` 副本，统一引用主程序 `resources/icons/`，消除图标重复维护。
- **AGENTS.md 精简执行路径** (`AGENTS.md`): 梳理项目规范与命令速查，移除冗余描述并强化关键约束（铁律/插件化/提交规范）。

### ⚡ 性能优化 (Performance)

- **模块懒加载** (`app/`): 实施模块懒加载降低导入耗时，改善启动与冷启动性能

### 📚 文档 (Documentation)

- **服务商插件开发指南** (`plugins/system/providers/README.md`): ProviderDef 字段、查询函数签名、额外配置字段机制、旧硬编码迁移对照表
- **系统插件声明 providers 组件** (`plugins/system/.drifox-plugin/plugin.json`)
- **Gateway 断连纪律** (`docs/gateway/`): 适配器断连清理协议——lark SDK 无停止机制的泄漏教训与连接泄漏修复记录
- **AGENTS.md 同步** (`AGENTS.md`): 同步插件配置契约（E1）与 Gateway 平台插件化（E2）说明；hooks caveman 压缩追问预测 prompt 降 token

### 🔧 其他 (Chores & Build)

- **测试**: 新增 `tests/core/test_provider_registry.py`（8 用例：注册/聚合/余额/用量/系统 14 家加载）；更新 `test_models_dev_sync.py`/`test_default_opencode_provider.py`/`test_provider_icon_widget.py`
- **插件市场自动重建** (`plugins/`): `chore(marketplace): auto-regenerate from plugin.json [skip ci]` 重复提交
- **Py2 except 残留括号化** (`app/` + `plugins/`): dev 长期遗留的 Python 2 风格 `except X, Y:` 语法（52 处，零业务语义）在某些语法高亮/解析器下损坏，统一改为 `except (X, Y):` 括号写法以提升可读性与跨工具兼容性。
- **AutoLoopController 实现移除** (`app/core/team/`): 配合 autoloop 插件化，从 `controller.py` 移除 `AutoLoopController` 实现类，逻辑全部下沉到 `plugins/autoloop/`，主程序仅保留 11 行薄壳委托。

#### 📦 附加变更（v0.5.3 重发补丁 | 自初次 tag 之后 24 个新提交）

> v0.5.3 初次 tag（`6a6e49c4` "re-release with autoloop plugin + late fixes"）后追加的优化与修复：对话引擎（Engines）插件化体系打通、`cache` 命中率口径与服务商对齐、`config_schema` 字段类型扩展、UI 细节优化与文档补全。

##### ✨ 新功能 (New Features, 14)

- **对话引擎（Engines）插件化体系打通** (`app/plugins/contracts/` + `app/core/conversation/stack_factory.py` + `app/core/backend.py` + `app/core/isolated_context.py` + `app/plugins/registries/` + `app/core/kernel.py` + `app/core/plugin_manager.py` + `app/plugins/loaders/`): 新增引擎工厂契约 `EngineFactory` + `ClassEngineFactory`、`EngineRegistry` 单例 + `create_engine_for_slot` 实例化入口（`isinstance` 安全网）、`EngineHost` Protocol 服务面语义契约 + 漂移守卫、`ConversationStackFactory` 执行栈构建面契约；后端/isolated_context 的 ChatEngine 经工厂创建（单例语义保留），加载器经 `_make_engine_loader + ensure_engine_watcher + warmup` 接入 engines 组件；kernel.PROBES + builtin_reloaders 完成组件类型登记；gateway 槽位经工厂接入（单例语义保留）。补 `plugins/runtime-engines.md` 端到端开发指南。
- **UI 引擎槽位选择卡** (`app/widgets/cards/settings/llm_settings_card.py` + `app/utils/config.py`): 设置页展示/选择各槽位引擎（选择持久化，消费后补）
- **ui-services 加 conversation_stack 入口（EP2 主仓前置）** (`app/core/conversation/stack_factory.py` + `app/main_widget.py` + `app/plugins/contracts/engine_host.py`): 执行栈服务面经 `EngineHost.conversation_stack` 暴露
- **`hide_floating_card_globally` 公开 API（EP6）** (`app/plugins/registries/`): 插件隐藏浮动卡片无需再触碰 `_card_manager / _window_id` 内部细节
- **`config_schema` 扩展 `select` / `number` / `textarea` 字段类型（L2）** (`app/plugins/contracts/plugin_config.py` + `app/widgets/cards/settings/plugin_config_card.py`): 自动卡字段文字换 `BodyLabel` 随主题刷新，`textarea` 用主题感知 `TextEdit`，`select` 用自绘 `ComboBox`；兼容旧 `text / password / bool` schema 零迁移
- **简洁模式下助手消息气泡悬浮动作按钮** (`app/widgets/message_card.py`): `reduced mode` 下 `assistant` 消息气泡 hover 浮现动作按钮
- **移除独占模式的新建会话/发送消息软件级拦截** (`app/main_widget.py`): 移除独占模式下对新建会话/发送消息的软件级拦截，回归自然行为

##### 🐛 问题修复 (Bug Fixes, 6)

- **缓存命中率口径与服务商对齐** (`app/core/workers/cache_tracker.py` + `app/core/workers/chat_worker.py` + `app/main_widget.py` + `app/plugins/registries/provider_registry.py`): 修复启发式误判（非白名单前缀模型真实 99% 命中被估算拉低至 70%）与刷新不及时（工具循环期间显示旧快照）。根因：模型名前缀白名单误判 + 虚构 `cache_write`；`backend` 旧快照优先于活 worker。统一口径 `read / (read + uncached_input)`；`ProviderDef` 新增 `usage_semantics / usage_normalizer` 钩子供插件自定义 usage 解析
- **deepseek-v4 思考强度不生效** (`app/core/models_dev_sync.py`): `reasoning_options` 同时含 `toggle + effort` 时 `effort` 优先，`thinking_param` 统一 `reasoning_effort`，修复参数卡/输入区无思考强度调节且请求只发 `thinking` 布尔的问题
- **输入区插件按钮图标随深浅主题切换** (`app/main_widget.py` + `app/plugins/registries/ui_plugin_registry.py`): `InputButtonInfo` 增加 `icon_light_path`，构建/刷新按主题选图标
- **dock 停靠区按卡片独立记忆 splitter 尺寸** (`app/widgets/cards/card_container.py`): 修复 tab 切换折叠重开后宽度恢复默认的问题。根因：横向恢复逻辑记忆 < natural 时丢弃回默认（拖窄必丢）；`_dock_last_size` 容器级单值（不同插件卡片互相覆盖）。修复：`_dock_card_sizes` 按 `card_id` 记忆，`splitterMoved` 实时写入可见卡片，折叠兜底记忆到最后可见卡片；LEFT/RIGHT 宽度 + BOTTOM 高度均生效
- **横向 dock 最小宽度调整与异常语法修正** (`app/widgets/cards/card_container.py`): 调整水平停靠区最小宽度，修正遗留的 Python2 `except X, Y:` 异常处理语法
- **预览模式宽度上限随尺寸更新** (`app/widgets/message_card.py`): 修复预览模式下窗口 resize 时宽度上限未及时更新导致文本截断的问题

##### ♻️ 代码重构 (Refactoring, 3)

- **改进短消息气泡宽度计算** (`app/widgets/message_card.py`): `bubble width calculation` 优化短消息宽度估算
- **版本与状态标签清理 emoji** (`plugins/plugin-marketplace/ui/cards.py` + `plugins/plugin-marketplace/ui/proxy.py`): 移除版本号/状态标签中的 emoji 字符，显示更整洁
- **删除未使用的 `EngineSlotCard`** (`app/widgets/cards/settings/engine_slot_card.py`): 已由 `LLMSettingsCard` 集成，统一设置入口

##### 📚 文档 (Docs, 3)

- **`runtime-engines.md` 文档补全** (`docs/plugins/runtime-engines.md`): 补 `conversation_stack` 服务入口 + `EngineHost` / `ConversationStack` 契约文件入相关表；补 gateway 槽位/契约/选择卡说明 + 修 Task 8 收尾遗留测试；对话引擎插件开发指南 + 架构文档补 engines 一行

##### 🔄 其他变更 (Other, 1)

- **引擎插件端到端测试** (`tests/plugins/`): 引擎插件 e2e 测试覆盖扫描/替换/安全网回退/卸载场景

#### 📦 附加变更（v0.5.3 二次重发补丁 | 自上一 tag d488ea4d 之后 4 个新提交）

> v0.5.3 上一 tag（`d488ea4d` "docs: add v0.5.3 re-release changelog"）后追加的 bug 修复：message_card 编辑工具结果后补全框、tab_panel 手动折叠/归档后 icon 刷新、card_container 窗口缩放后 dock 记忆。

##### 🐛 问题修复 (Bug Fixes, 4)

- **编辑工具结果后补全框消失** (`app/widgets/message_card.py` + `app/main_widget.py`): 编辑工具结果后确保 lazy markdown 回调被重置，防止补全框消失（新增 `tests/widgets/test_message_card_edit_tool_stop_swallow.py` 回归）
- **手动折叠后拉宽窗口自动退出折叠** (`app/widgets/tab_panel.py` + `app/widgets/tab_manager_window.py`): 修复手动折叠（点按钮）后拉宽窗口/面板自动退出折叠模式的问题（新增 `tests/widgets/test_tab_manager_window.py` 回归）
- **归档项目后左侧 tab 项目 icon 未刷新** (`app/main_widget.py`): 归档当前项目后同步刷新左侧 tab 项目 icon（新增 `tests/widgets/test_tab_project_icon_new_project.py` 回归）
- **窗口缩放后 dock 记忆丢失** (`app/widgets/cards/card_container.py`): splitter 几何变化补恢复记忆尺寸，修复窗口缩放后 dock 记忆丢失（新增 `tests/widgets/test_card_container_dock_card_size_memory.py` 回归）

## [v0.5.2] - 2026-08-17

自上一版本以来的变更 | 提交数：50 · 文件变更：373 · +19359/-10585 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **工具系统插件化** (`plugins/system/tools/` + `app/tools/`): 实施"工具即插件"架构，34 个内置工具全部迁移为系统插件 `plugins/system/tools/*.py`，通过 `register(registry)` 统一注册 schema/impl/icon/cn_name/danger/group/description/aliases；registry 单一数据源驱动 LLM schema、消息渲染、权限卡片、ToolNameMapper 别名；支持文件增删改自动热插拔/热更新（跨根优先级保护 + 轮询检测）
- **工具逻辑自包含** (`plugins/system/tools/`): 纯逻辑工具（文件 9 个/网络 2 个/桌面 3 个）impl 用标准库/第三方库独立实现（mtime 检测、unified diff、图片 base64、命令安全等），不依赖主程序 BuiltinTools；平台工具（bash/subagent/MCP/LSP/CodeGraph/团队/todo/question/skill/上传）通过 `tool_ctx["services"]` 能力接口调用（不暴露 BuiltinTools 内部）；图标随插件（`tools/icons/` 深色 + `tools/icons_light/` 浅色，主题感知 data URI 加载）
- **四类系统工具插件齐套** (`plugins/system/tools/`): subagents / tasks / terminal / web utilities 完整实现（含 mtime 检测、unified diff、图片 base64、命令安全、JOB 进程树、紧急停止热键、reactive diff 渲染），主程序对应实现全部下沉
- **工具权限卡片动态分组 + 源标签** (`app/widgets/cards/settings/tool_control_card.py`): 分组与描述、源标签、社区/系统徽章全部从 registry 读取（功能域分组，危险工具 🔥 标记 + 组内危险在前），registry 热更新自动重建卡片
- **registry 变更信号 + 防抖重建** (`app/widgets/cards/settings/tool_control_card.py`): 新增 registry 变化信号，UI 接收信号后防抖重建（避免热重载时频繁刷新）
- **单工具权限策略 + UI 集成** (`app/core/tool_executor.py` + `app/widgets/cards/settings/tool_control_card.py`): 单工具 ask/always/deny 权限模型，UI 卡片可视化编辑
- **工具热重载风险提示** (`app/widgets/cards/settings/tool_control_card.py`): 工具热重载后弹出 MaskDialog 风险提示，可永久关闭
- **插件市场 + 系统插件保护** (`app/plugins/marketplace/`): 新增 `drifox-system` 市场源，系统插件在"已禁插件"列表中显示禁用按钮（普通插件移除此按钮，避免误卸载系统插件）
- **插件市场统一生成** (`app/plugins/marketplace/`): 整合 drifox-system 源与社区插件源，新增插件更新机制及 UI 交互
- **drifox-system 市场源** (`app/plugins/marketplace/`): 新增系统市场源，区别于社区插件源，便于集中管理
- **团队解散空白会话守卫** (`app/core/team/`): 团队解散时检测空白会话，拦截并保存有效会话逻辑
- **ToolExecutor / IsolatedChatContext todo 增强** (`app/core/tool_executor.py` + `app/core/engines/`): 改进 todo 状态管理与错误处理，状态迁移到 `app/tools/`
- **window_state 服务** (`app/tools/services/`): 通用窗口隔离状态服务，工具可注册窗口作用域状态（替换硬编码全局状态）
- **render_mode expand** (`plugins/system/tools/`): 工具新增 `expand` 渲染模式，禁用折叠统一渲染；render/preview/summarize 闭包完整迁移到插件
- **message_card 增量渲染** (`app/widgets/message_card.py`): 流式输出长段落软边界检测；流式渲染时 tail inline 即时刷新；不再阻塞 diff-render 在 stale tool_dom_dirty
- **Windows Job Object 进程树管理** (`app/tools/process_job.py`): 创建 → kill-on-close → 子进程入 Job 的进程树容器；`command_safety.run_safe/run_with_shell` 新增可选 `job=` 参数，命令启动后自动入 Job（S3）
- **后台任务 Job 杀树 + 事件广播** (`app/tools/terminal_tools.py`): `BackgroundTaskManager.stop` 优先用 Job Object 杀进程树（内核级），新增 `on_task_event` 事件广播（started/stopped/completed），UI 可观测（S4）
- **持久 Shell 会话** (`app/tools/pty_session.py`): Windows ConPTY（pywinpty）交互式会话，cwd/env/函数跨调用保留，超时可配置（默认 300s）；生命周期挂靠 ProcessJob kill-on-close（S5）
- **工具结果截断** (`app/core/context_builder.py`): 超过 8192 字符的工具输出保留头 4096 + 尾 1024，中间省略标记（DSH tool-result-pruner 对齐）；仅在发送给 LLM 的上下文层裁剪，会话原始存储不受影响（S1）
- **上下文用量投影对齐** (`app/core/engines/ui/engine.py` + `app/widgets/context_usage_ring.py` + `context_usage_tooltip.py`): 用量快照按截断后口径估算（与实际发送一致），环形图 tooltip 显示「工具结果截断节省 X tokens」（S2）
- **视觉工具集成增强** (`app/core/tool_executor.py` + `plugins/system/tools/`): 视觉工具完善图片处理与测试，新增图像处理能力
- **文件树增量刷新** (`app/widgets/file_tree.py`): 文件树模型实现子节点与根节点的增量刷新，保留节点状态（展开/选中/滚动）
- **多团队支持 TeamManager** (`app/core/team/team_manager.py` + `app/widgets/team_management.py`): 实现多团队创建/切换/解散；团队管理 UI 适配多团队场景，TeamManager 状态机与成员表同步

### 🐛 问题修复 (Bug Fixes)

- **QMenu 菜单项样式** (`app/widgets/`): 调优 QMenu 菜单项样式，修复在浅色/深色主题下可见性差的问题（**v0.5.2 重发修复**）
- **plugin-marketplace 系统插件禁用按钮** (`app/plugins/marketplace/`): 为 `system-cleaner` 等系统插件暴露禁用按钮，修复此前无法停用的问题
- **tool control card SysShadow 幽灵窗口** (`app/widgets/cards/settings/tool_control_card.py`): 修复 SysShadow 幽灵窗口 + 策略下拉懒创建
- **tool control card 双重重建 + 重建卡顿** (`app/widgets/cards/settings/tool_control_card.py`): 修复幽灵窗口、registry 变化双重重建；防抖优化重建性能
- **command card 可见项计算** (`app/widgets/cards/settings/command_card.py`): 调整可见项计算逻辑，避免过多空白；分割线高度与项数/分割线对齐
- **tool reload notice 元组化** (`app/widgets/cards/settings/tool_control_card.py`): 拖尾逗号导致"工具重载通知"内容变为元组
- **BodyLabel 旧版兼容** (`app/widgets/`): 用 `BodyLabel(parent)+setText` 兼容旧版 qfluentwidgets
- **团队成员批量创建后激活首个 tab** (`app/widgets/team_management.py`): 修复批量创建团队成员后未激活第一个成员 tab
- **tab manager 项目图标同步** (`app/widgets/tab_manager_window.py`): 新建项目后同步 tab 项目图标
- **团队消息发送者角色** (`app/core/team/`): 修复团队消息中发送者角色与成员表不一致
- **tools 窗口隔离 todo 状态恢复** (`app/tools/services/`): 恢复 window-isolated todo 状态（M5）
- **tools inline diff 渲染恢复** (`app/tools/` + `app/widgets/`): 恢复 inline diff 渲染，状态迁移到 `app/tools/`，权限参数统一化
- **message_card 软边界检测** (`app/widgets/message_card.py`): 长段落软边界检测，增强增量渲染
- **message_card 流式 tail inline** (`app/widgets/message_card.py`): 流式渲染时由 diff 路径切换回 inline tail 即时刷新
- **message_card 解除 stale tool_dom_dirty 阻塞** (`app/widgets/message_card.py`): 解除 stale tool_dom_dirty 对 diff-render 的阻塞，让流式 body 及时刷新为 html
- **message_card finished tool id 误判** (`app/widgets/message_card.py`): 停止将已完成的 tool id 视为 active tool DOM，恢复流式 diff-render
- **context/tools pruned_tokens 联动** (`app/core/context_builder.py` + `app/widgets/context_usage_ring.py`): 将 pruned_tokens 接入环形图 tooltip；后台任务 completed 状态守卫
- **pty session 生命周期挂靠** (`app/tools/pty_session.py`): pty 会话生命周期挂靠 ProcessJob kill-on-close（S5）
- **subagent/title 默认模型服务商记录歧义** (`app/main_widget.py`): 修复通过命令卡枚举选择「服务商名+模型名」配置 `/subagents`、`/title-gen` 默认模型时，保存的是 `provider_name` 而非 `display_name`；存在两个同 `provider_name` 的配置（如两个 OpenCode Zen：`df810bab` 与当前主用 `68ea6d92`）时，重新解析因 `_resolve_service_provider` 按 `display_name` 优先匹配，歧义命中错误的 config——表现为「用的服务商与保存记录的不一致」。保存改为使用 `display_name`（与枚举 value 一致且唯一），闭环无歧义

### ♻️ 代码重构 (Refactoring)

- **tools diff 渲染全插件驱动** (`plugins/system/tools/` + `app/tools/`): diff 渲染完全由插件驱动，移除主程序 fallback
- **tools 权限/总结/保护/交互迁插件 registry** (`plugins/system/tools/`): permission/summarize/protect/interactive 逻辑全部迁移到 plugin registry
- **tools 消除硬编码工具名渲染分支** (`plugins/system/tools/`): 消除所有硬编码工具名渲染分支，全部使用 render/preview 闭包
- **task/team 工具迁插件架构** (`plugins/system/tools/`): 任务与团队工具全部迁移到插件架构
- **mcp_list_servers 工具分组迁移** (`plugins/system/tools/`): `mcp_list_servers` 工具分组从原位置迁移到 interaction & skills
- **移除废弃 automation 工具插件** (`plugins/system/tools/`): 移除已废弃的 automation 工具插件（410 行删除）

### 📚 文档 (Documentation)

- **plugin-creator 渲染闭包文档** (`docs/plugins/plugin-creator.md`): 文档化 render/preview/summarize 闭包、`render_mode=expand`、metadata flags、group capability 语义
- **S1-S5 Unreleased 变更记录** (`CHANGELOG.md`): 增补工具截断/用量投影/Job 杀树/pty 会话等 S1-S5 阶段的 Unreleased 变更记录

### 🔧 其他 (Chores & Build)

- **废弃 automation 工具插件** (`plugins/system/tools/`): 移除已废弃的 `tools/automation_tools.py`（被 process_job + 插件化实现取代）
- **依赖移除**: `app/tools/__init__.py` 中静态 `TOOL_SCHEMAS`（~860 行）删除，schema 聚合改读 ToolRegistry（版本号驱动缓存失效）
- **web 搜索 token 迁移至环境变量** (`app/utils/config.py` + `app/core/tool_executor.py` + `plugins/system/tools/web_tools.py`): `websearch` 的 `TAVILY_API_KEY`/`TINYFISH_API_KEY` 不再存储于应用配置（config.py 硬编码默认值移除），改由环境变量提供；未设置时 `websearch` 返回「搜索失败：无可用搜索引擎」
- **依赖新增**: `pywinpty>=3.0.5; sys_platform == 'win32'`（持久 shell 会话基础，S5）
- **测试**：新增 `tests/test_tool_plugin_system.py`（19 用例：registry/系统插件/热插拔/渲染/权限联动）+ `tests/test_codegraph_plugin_contracts.py`（codegraph 插件加载与错误处理契约测试）+ `tests/test_plugin_system_isolation.py`（插件系统窗口状态隔离增强）
- **版本号**: v0.5.1 → v0.5.2（`pyproject.toml` + `app/utils/config.py` + `dist/installer.iss` + `README.md` 同步）

### 🚑 Hotfix (2026-08-17 第二次重发布)

> **重大缓存失效 bug 修复**：chat_worker 工具迭代路径（发送全量）与 `build_messages` 路径（S1 截断）对同一工具结果产生不同 content，导致 prompt 前缀分叉、API 提示词缓存命中失效。

#### ✨ 新功能 (New Features)

- **API 工具内容截断统一** (`app/core/message_content.py`): 在 `to_api_message` 与 `messages_to_responses_input` 转换层统一调用 `prune_tool_result`（S1 截断，与 `context_builder.build_messages` 同参数），消除两条发送路径对同一工具结果的字节分叉；`build_messages` 已截断内容 < 阈值时再截断为 no-op，无副作用；修复 API 缓存命中失效（`6e98e1fe`）

#### 📚 文档 (Documentation)

- **README + leader.md 表述优化** (`README.md` + `docs/leader.md`): 文档表述优化与功能描述补充（`57f885eb`）

### 🚑 Hotfix (2026-08-18 第四次重发布)

> **自上一 tag (v0.5.2 `d5f65d33`) 以来的变更** | 提交数：12 · 文件变更：28 · +2449/-2182 | 贡献者：dingma, mading, drifox-bot

#### ✨ 新功能 (New Features)

- **Marketplace 探索模式（网格卡片）** (`plugins/plugin-marketplace/`): 新增 `_ExploreCard`（固定宽度垂直布局网格展示插件）+ `_ExploreGridSection`（分类插件网格分组）；`MarketplaceCard` 默认打开 featured explore 页并带刷新随机化分类；列表/探索视图插件状态同步（安装/更新时 UI 一致更新）（`2ef28807`）
- **模型推理能力动态支持（reasoning_effort_values）** (`app/core/model_capabilities.py` + `app/core/models_dev_sync.py` + `app/core/usage_service.py` + `app/widgets/cards/settings/model_config_card.py` + `app/widgets/cards/settings/model_selector_card.py`): 模型能力表新增 `reasoning_effort_values` 字段，动态读取每个模型支持的推理档位（下拉枚举）；`models_dev` 同步、`usage_service` 轮询、模型选择器/配置卡片均接入；新增 `test_models_dev_sync` 与 `test_usage_service_poll` 覆盖（`0c7256b3`）

#### ♻️ 代码重构 (Refactoring)

- **Hook 配置存储双轨化** (`app/core/`): 重构 Hook 配置存储，支持插件 hooks 与系统 hooks 双轨，确保状态持久化与旧数据迁移（`6ffe9c73`）

#### 🐛 问题修复 (Bug Fixes)

- **输入区字体样式刷新** (`app/main_widget.py`): 修复输入区字体样式刷新异常（`1a1d9baa`）
- **团队权限恢复真正生效** (`app/core/team/`): 恢复用户权限现已实际生效——agent 模板仅在 agent 命令激活时拦截（`42a651a9`）；成员快照调用守卫 None `team_run_id`（`91d20157`）；高频保存中成员快照按 run_id 过滤并携带 `team_members`（`db9714f5`）
- **Explore 网格文字颜色** (`plugins/plugin-marketplace/`): 修正 Explore 网格区标题与工具提示文字颜色，提升浅色/深色主题可见性（`550705e5`）
- **消息卡片与欢迎卡片** (`app/widgets/message_card.py` + `app/widgets/welcome_card.py`): 修复消息卡片渲染与欢迎卡片幽灵窗口问题（`1a1d9baa`）
- **Marketplace featured 空数据** (`plugins/plugin-marketplace/`): 修复 featured 无数据场景处理（`1a1d9baa`）
- **团队延迟注册保留权威 run_id** (`app/main_widget.py`): 延迟注册新成员时强制 `keep_team_name=True`，确保权威 `run_id` 不被覆盖（`aeb15f9e`）
- **多团队成员归属严格匹配 + 批量建标签页幽灵窗口** (`app/core/team_manager.py` + `app/main_widget.py` + `app/widgets/message_card.py`):
    - `get_team_member_snapshot` 多团队并存下严格按 `run_id` 匹配，不再兜底无 `run_id` 的遗留记录（修复合并条目混入其他团队成员）
    - `new_team_member_window` 透传 `run_id`/`team_label`/`team_name`，由调用方锁定目标团队，避免新成员窗口漂移到错误团队框
    - `MessageCard` 新增 `_is_effectively_visible` 守卫，按 `QStackedWidget` 当前页判断真实可见性，修复批量建标签页时 `QWebEngineView` 弹出幽灵窗口
    - 同步更新 `test_team_member_snapshot` 与 `test_welcome_card_ghost_window`（`21307e72`）

#### 🔧 其他 (Chores & Build)

- **插件市场自动生成** (`plugins/plugin-marketplace/`): 由 GitHub Actions 依据 `plugin.json` 自动重新生成 [skip ci]（`c1d79b24`）
- **插件市场版本** (`plugins/plugin-marketplace/`): 升级至 0.3.1（`a0584068`）

### 🚑 Hotfix (2026-08-18 第五次重发布)

> **自上一 tag (v0.5.2 `23c2c93`) 以来的变更** | 提交数：10 · 文件变更：23 · +1048/-47 | 贡献者：mading

#### 🐛 问题修复 (Bug Fixes)

- **历史会话空消息覆盖** (`app/utils/history_manager.py` + `app/widgets/`): 修复内存消息释放与延迟保存竞态导致历史会话被空消息覆盖（`ce75a506`）
- **思考强度徽章配色区分** (`app/widgets/cards/settings/model_selector_card.py` + `model_config_card.py`): 思考强度徽章改紫色与多模态青蓝彻底区分，low 等级用饱和绿提对比度（`b482e0d3`）
- **compact 短会话覆盖** (`app/widgets/` + `tests/widgets/test_auto_compact_clear.py`): 调整消息清理阈值，避免短会话中被清空覆盖（`026ab08d`）
- **团队 workdir 重置** (`app/core/team/` + `tests/core/test_team_workdir_reset.py`): 新团队加载时 `team_workdir` 重置回源目录（`c3ee8bb8`）
- **团队新建任务死锁** (`app/core/team/` + `tests/core/test_team_new_task_interrupt.py`): 修复"团队新建任务"打断流式导致的收发死锁 + `run_id` 成员数据回写（`418b7232`）

#### 🎨 样式改进 (Style)

- **Badge 主题自适应配色** (`app/widgets/cards/settings/`): 根据主题动态调整 badge 颜色提升可见性（`19c035d0`）
- **模型胶囊纵向分隔** (`app/widgets/tab_panel.py`): 模型胶囊内增加纵向分隔线区分布局（`bafca7af`）
- **思考强度胶囊可点轮换** (`app/widgets/cards/settings/model_selector_card.py`): 思考强度胶囊独立可点，点击直接循环轮换等级（`db907099`）
- **思考强度胶囊按等级变色** (`app/core/model_capabilities.py` + `app/widgets/cards/settings/` + `app/core/workers/`): 思考强度胶囊按等级变色 + 等级强制校验回退中间值（`a47a8077`）
- **分支/新建标签按钮字号** (`app/widgets/tab_panel.py`): 统一分支与新建标签按钮字号提升一致性（`58d48041`）

### 🚑 Hotfix (2026-08-19 第六次重发布)

> **自上一 tag (v0.5.2 `70b78cff`) 以来的变更** | 提交数：1 · 文件变更：2 · +132/-9 | 贡献者：mading

#### 🐛 问题修复 (Bug Fixes)

- **缓存内容版本机制** (`app/core/models_dev_sync.py` + `tests/core/test_models_dev_sync.py`): 将"内容版本"从 schema 结构版本中分离，新增 `CACHE_CONTENT_VERSION` 与 `_is_content_version_stale`；开发者改了产出内容代码（解析/映射逻辑、服务商白名单、免费模型源、默认值、合并规则等非结构变更）后将该值 +1，本地缓存即便仍在 24h TTL 内也判定为内容过期、后台强制重拉 models.dev，让用户及时用上新逻辑而无需等 TTL 自然到期（`a1b3468b`）

## [v0.5.1] - 2026-08-14

自上一版本以来的变更 | 提交数：22 · 文件变更：22 · +3472/-380 | 贡献者：mading

### ✨ 新功能 (New Features)

- **Responses API 推理渲染支持** (`app/core/`): 支持 GPT-5.x 模型与子智能体 Responses API，解析更多 reasoning 事件并渲染思考内容
- **Hook 配置源文件写回** (`app/core/` + 插件 hooks.json): 插件 Hook 开关和配置直接写回源文件，系统 Hook 使用覆盖层持久化
- **旧版 Hook 状态一次性迁移** (`app/core/`): 启动时将旧版状态迁移到新的存储结构
- **对话区滚轮事件转发** (`app/widgets/tab_manager_window.py`): TabManagerWindow 在限宽居中的左右留白区拦截滚轮事件并转发给当前对话/覆盖层的滚动区域，避免留白处滚轮失效

### 🐛 问题修复 (Bug Fixes)

- **MCP 连接并发竞态** (`app/core/`): 防止启动全量连接与插件热重载单服务器连接互相取消，避免后台线程长时间阻塞
- **插件热重载 MCP 连接** (`app/core/`): 热重载后自动连接新增且启用的 MCP 服务器
- **Hook 热重载顺序与索引** (`app/core/`): 恢复规则位置并重新对齐 Hook 索引，保持事件顺序和分组映射稳定
- **Hook 状态持久化重复与覆盖** (`app/core/`): 修复文件顺序变化导致的重复 ID、错误覆盖及多实例状态竞争
- **Hook 源标签热重载后失真** (`app/core/hook_manager.py`, P021): 修复热重载后 Hook 所属来源/插件标签错位，确保 `plugins/<name>` 与系统来源标签稳定
- **OpenAI 模块导入死锁** (`app/core/`): 预加载资源子模块，避免启动时导入死锁

### ♻️ 代码重构 (Refactoring)

- **Hook 状态共享** (`app/core/`): 在 HookManager 实例间共享状态，避免快照互相覆盖

### 🔧 其他 (Chores & Build)

- **版本号升级到 v0.5.1** (`pyproject.toml` + `app/utils/config.py` + `dist/installer.iss` + `README.md`): 同步更新项目、配置、安装器和 README 版本号
- **移除过时设计文档** (`docs/`): 清理项目 dashboard、Hook 配置重构和 Responses API 支持的过时设计文档

## [v0.5.0] - 2026-08-13

自上一版本以来的变更 | 提交数：38 · 文件变更：N · +5085/-1282 | 贡献者：dingma, mading

> 重点：**插件市场 GitHub 代理 + 下载/更新记录**（内置代理直连回退、代理开关配置化、下载更新历史持久化与失败一键重试、并发任务队列）；**欢迎卡片动态 Tab 与模式切换**（插件注册欢迎 tab、sessions/changelog 模式切换、echarts 骨架加载、主题注入）；**OpenCode 免 key 改造**（移除内置共享 key、剥离 Authorization 头匿名调用）；**CommandCard 虚拟化**（性能优化）；**消息卡片渲染重构**（灵活分节与样式更新）。

### ✨ 新功能 (New Features)

- **插件市场下载/更新记录** (`plugins/plugin-marketplace/ui/records.py` + `cards.py` + `installer.py`): 「代理」页新增「下载 / 更新记录」区块，持久化记录安装/更新的成功/失败事件（上限 100 条，跨会话可见），失败记录保留插件元数据并支持一键重试原动作（安装失败→重新安装，更新失败→重新更新），记录区占满代理页剩余空间
- **插件市场 GitHub 代理管理器** (`plugins/plugin-marketplace/ui/proxy.py`): 新增 GitHub 代理配置管理器，支持 URL 重写与直连回退；「代理」页新增代理配置 Tab 与分组卡片 UI，应用 ComboBoxStyles 与上下文字体
- **插件市场实时下载量** (`plugins/plugin-marketplace/`): 实现社区插件实时下载量获取，`DownloadsFetcher` 带 TTL 缓存与失败去重，市场合并时按同名插件累加下载数
- **欢迎卡片动态 Tab 与模式切换** (`app/widgets/welcome_card.py` + `plugins/system/hooks/ui_plugin_registry.py`): 支持插件动态注册欢迎 tab；欢迎模式新增 sessions/changelog 切换与 changelog 展示支持
- **欢迎 Tab ECharts 骨架加载** (`app/widgets/welcome_card.py` + UI 插件创建器): 在轻量骨架中预加载 ECharts 供插件 tab 使用，附加 echarts 支持与校验清单
- **ui-plugin-creator 欢迎 tab 开发** (`plugins/system/skills/ui-plugin-creator/`): 增强欢迎 tab 的 echarts 支持与校验清单；同步欢迎 tab (HTML 注入式 session 卡片) 开发技术到参考文档；长参考文档加行号目录
- **CommandCard 虚拟化** (`app/widgets/cards/command_card.py`): 实现 CommandCard 虚拟化渲染，提升大量命令项下的滚动性能

### 🐛 问题修复 (Bug Fixes)

- **OpenCode 免 key 改造** (`app/core/conversation/`): keyless 请求剥离 Authorization 头而不是使用占位 key；允许无 API key 发送消息
- **插件市场 git clone 错误处理** (`plugins/plugin-marketplace/ui/installer.py`): 增强 git clone 错误处理，GitHub URL 自动补 `.git` 后缀
- **插件市场 row busy 状态** (`plugins/plugin-marketplace/ui/`): 修复 tab 切换重渲染后 row busy 状态丢失；披露行需尊重当前搜索过滤器，避免过滤被重置
- **插件市场更新失败兜底** (`plugins/plugin-marketplace/ui/installer.py`): 更新失败时保留旧版本，先下载成功再切换
- **插件市场代理 Tab 渲染** (`plugins/plugin-marketplace/ui/proxy.py` + 代理卡片): 代理 Tab 折叠为单层外框加 section 分隔线，移除内层卡片边框；卡片背景使用 `WA_StyledBackground` 渲染，未保存的开关状态跨 tab 切换保持；模块顶部导入 `get_proxy_config` 避免 NameError
- **插件市场代理开关自动保存** (`plugins/plugin-marketplace/ui/proxy.py`): 代理开关切换自动保存启用状态，配置立即生效
- **欢迎 Tab 主题注入** (`app/widgets/welcome_card.py`): 将 Qt 主题 `is_dark` 注入插件渲染上下文，修复深浅色不匹配
- **欢迎 Tab 配置持久化** (`app/widgets/welcome_card.py` + `app/utils/config.py`): 插件注入的欢迎 tab 通过专用配置字段持久化
- **全局卡片防重入** (`app/widgets/cards/global_card.py`): `ensure_settings_popup` 防止重入，避免重复设置卡片
- **插件市场安装缓存预热** (`plugins/plugin-marketplace/ui/`): 在任务线程预热 installed/status 缓存，避免安装完成时 UI 卡顿
- **插件市场任务序列化** (`plugins/plugin-marketplace/ui/`): 安装/更新/管理任务串行入队，防止并发安装互相打断

### ♻️ 代码重构 (Refactoring)

- **OpenCode 移除内置共享 key** (`app/utils/config.py`): 移除 OpenCode 历史内置共享 key，迁移到免 key 匿名调用，清理 `_LEGACY_OPENCODE_BUILTIN_KEYS` 常量与对应迁移方法
- **消息卡片渲染重构** (`app/widgets/message_card.py`): 会话历史渲染改用灵活分节与更新样式
- **插件市场命令重载与缓存** (`plugins/plugin-marketplace/ui/installer.py`): 增强插件安装器命令重载逻辑与缓存管理
- **插件市场 FlowContainer 清理** (`plugins/plugin-marketplace/ui/`): 移除未使用的 `_FlowContainer` 及相关高度处理逻辑
- **插件市场 busy 状态加固** (`plugins/plugin-marketplace/ui/`): 根据 review 加固 busy 状态恢复

### 🎨 样式改进 (Style)

- **插件市场代理 Tab 样式** (`plugins/plugin-marketplace/ui/proxy.py`): 代理 Tab 重命名为「代理」，使用 Fluent PushButton 与右对齐图标，应用上下文字体族
- **插件市场 ComboBox 样式统一** (`plugins/plugin-marketplace/ui/`): 代理模式下拉框统一为应用全局 ComboBoxStyles；代理 Tab 标签使用上下文字体大小

### 📚 文档 (Docs)

- **ui-plugin-creator 文档同步** (`plugins/system/skills/ui-plugin-creator/`): 同步欢迎 tab (HTML 注入式 session 卡片) 开发技术到参考文档；长参考文档加行号目录
- **移除过时的 issue 跟踪文档** (`docs/`): 移除与 issue 跟踪与 triage 流程相关的过时文档与技能
- **移除 widgets-utils 冗余工具** (`docs/` + `plugins/`): 移除数字格式化、token 估算、日期格式化等冗余工具的文档与工具函数，简化插件功能

### 🔧 其他 (Chores & Build)

- **版本号升级到 v0.5.0** (`pyproject.toml` + `app/utils/config.py` + `dist/installer.iss` + `README.md`): 跨版本号 (v0.4.14 → v0.5.0) 同步更新


#### 📦 附加变更（v0.5.0 一次重发补丁 | 自初次 tag 之后 14 个新提交）

> v0.5.0 初次 tag 后追加的启动性能优化与 bug 修复：SQLite 初始化后台化（首帧省 ~2s）、backend 非首帧组件 QTimer 错峰创建、config-sync 写回 diff 短路与主题刷新分片、watcher 同步窗口抑制、主题 reload mtime 指纹缓存短路；修复命令卡片过滤后高度跟随收缩、插件市场更新后 UI 重载、错峰/会话存储审查问题；更新 release 海报资源。贡献者：mading, dingma

##### ⚡ 性能优化 (Performance, 5)

- **SQLite 初始化后台化** (`app/core/store/session_store.py`): 会话存储 SQLite 初始化移出主线程，首帧节省 ~2s
- **非首帧组件 QTimer 错峰创建** (`app/core/backend.py`): 非首帧组件延迟错峰创建，避免启动集中构建
- **config-sync 写回 diff 短路** (`app/core/config_sync.py`): ConfigItem 写回 diff 短路，主题刷新拆 QTimer 分片
- **watcher 同步窗口抑制** (`app/core/backend.py` + `app/core/config_sync.py`): watcher 同步窗口抑制 + pending 合并重载
- **主题 reload mtime 指纹缓存** (`app/utils/theme_manager.py`): 主题未变时短路跳过重载

##### 🐛 问题修复 (Bug Fixes, 3)

- **命令卡片过滤后高度跟随** (`app/widgets/cards/`): 过滤后容器高度跟随卡片收缩，消除底部留白
- **插件市场更新后 UI 重载** (`plugins/plugin-marketplace/`): 更新后重载插件 UI（watchfiles 空组件不触发）
- **错峰/会话存储审查修复** (`app/core/` + `app/utils/`): 修复错峰与会话存储审查问题

##### 🔧 其他 (Chores & Build, 2)

- **release 海报资源更新** (`images/` + `release-poster-v0.5.0.html`): 新增 release 海报，移除过时海报图片与 HTML

#### 📦 附加变更（v0.5.0 二次重发补丁 | 自初次 tag 之后 11 个新提交）

> v0.5.0 一次重发后追加的 project-dashboard 插件完整生命周期：设计规范与实现规划文档 → 插件骨架 → 数据采集层（git 统计 + 文件扫描） → HTML 生成层（4 图 echarts 报告） → welcome tab 与 function 命令注册 → 修复 iframe 概要 markdown 与贡献者姓名 → 异步采集并直接嵌入 echarts、移除 command 与 iframe → 4 图改 2×2 四宫格 + 全局 tooltip → 回滚整套插件；同时修复 project_root 被软件启动路径错误继承的 bug，以及插件市场卡片在数据无变化时的重复渲染与闪烁。贡献者：mading

##### ✨ 新功能 (New Features, 5)

- **project-dashboard 插件骨架** (`plugins/project-dashboard/.drifox-plugin/` + `commands/` + `icon*.svg`): 搭建 plugin.json 元数据、命令定义与亮/暗图标
- **project-dashboard 数据采集层** (`plugins/project-dashboard/ui/dashboard.py` + `tests/test_project_dashboard_data.py`): 基于 git log + 文件扫描采集提交统计、贡献者、文件树、近期变更
- **project-dashboard HTML 生成层** (`plugins/project-dashboard/ui/dashboard.py` + `tests/test_project_dashboard_html.py`): 输出 4 图 echarts 报告 HTML（趋势/分布/类型/作者）
- **project-dashboard welcome tab 与 function 命令注册** (`plugins/project-dashboard/ui/__init__.py`): 注册欢迎 tab 与 `/project-dashboard` function 命令
- **project-dashboard 2×2 四宫格 + 全局 tooltip** (`plugins/project-dashboard/ui/dashboard.py` + `tests/test_project_dashboard_html.py`): 4 图改为 2×2 网格布局，加入全局 tooltip 提升可读性

##### 🐛 问题修复 (Bug Fixes, 2)

- **project-dashboard iframe 渲染** (`plugins/project-dashboard/ui/dashboard.py`): iframe 概要行去除 markdown 语法，贡献者只取姓名（不再带邮箱）
- **project_root 错误继承修复** (`app/core/backend.py` + `app/core/tool_executor.py` + `app/main_widget.py` + `plugins/plugin-marketplace/ui/cards.py`): 未配置项目工作目录时 `_workdir` 默认为初始化兜底路径，`get_workdir()` 在 `_sync_working_directory` 同步前会返回软件启动路径被 PreUserMessage hook 误注入为"项目根目录"；新增 `_workdir_user_set` 区分用户显式设置与初始化兜底，统一转为空串；同步修复插件市场卡片在数据无变化时的重复渲染与闪烁（`_render_pending` 防重入 + 顺序未变时复用已有行）

##### ♻️ 代码重构 (Refactoring, 2)

- **project-dashboard 异步采集 + 直接嵌入 echarts** (`plugins/project-dashboard/ui/__init__.py` + `dashboard.py` + `collector.py` + `tests/test_project_dashboard_html.py`): 数据采集改为异步线程，HTML 直接嵌入 echarts，移除 command 调用与 iframe 包装
- **移除 project-dashboard 插件** (`plugins/plugin-manager/__init` + `plugins/project-dashboard/`): 回滚整套插件骨架与 UI 组件，清理空 plugin-manager 模块

##### 📚 文档 (Docs, 2)

- **project-dashboard 设计规范** (`docs/.../specs/2026-08-13-project-dashboard-design.md`): 新增 project-dashboard 插件设计 spec（架构、数据流、ECharts 选型）
- **project-dashboard 实现规划** (`docs/.../plans/2026-08-13-project-dashboard.md`): 新增 project-dashboard 完整实现规划（分阶段交付、回滚策略）


#### 📦 附加变更（v0.5.0 三次重发补丁 | 自二次 tag 之后 6 个新提交）

> v0.5.0 二次 tag 后追加的欢迎卡片会话 Tab 体验深化与稳定性修复：会话列表改卡片行列表（图标徽章 / hover 高亮 / 箭头滑入）+ 双列 3 行网格 + 重排序（最活跃优先于最近）+ 内置 mode 跳过重渲染修复动画播两遍；同时修复多窗口下欢迎卡片内容串项目、UI 插件多次同步重建卡顿、project_root 误注入软件启动目录、加载更多按钮主题切换文字色不更新。贡献者：dingma

##### ✨ 新功能 (New Features, 4)

- **欢迎卡片会话 Tab 视觉升级** (`app/widgets/message_card.py` `_render_sessions_body`): 「会话」模式从胶囊流改为卡片行列表——每行左侧渐变图标徽章（最近 💬 / 最活跃 ⚡）+ 标题省略号 + 副标题（时间/消息数），hover 时背景加深、蓝色边框高亮、箭头滑入并轻微右移；分区标题改为「图标 + 标题 + 数量徽章」。复用 `.context-tag` 点击事件链（`data-type="session"` + `data-session-id` 不变），JS 拦截逻辑与打开会话行为不受影响
- **欢迎卡片会话 Tab 双列 3 行** (`app/widgets/message_card.py` `_render_sessions_body` + `app/main_widget.py`): 会话列表改双列网格，最近/最活跃各固定显示 3 行（6 张），无折叠与加载更多；`main_widget.py` 数据量提升到最近 6 / 最活跃 6，stagger 进入动画跨分区全局连贯
- **欢迎卡片会话 Tab 重排序** (`app/widgets/message_card.py` `_render_sessions_body`): 「最活跃」分区置于「最近」之上，推荐优先展示高频会话；调整对应 `start_idx` 偏移保证 stagger 动画索引连续
- **加载更多按钮主题切换文字色同步** (`plugins/plugin-marketplace/ui/cards.py` `MarketplaceCard`): 加载更多按钮 `objectName` 标记为 `loadMoreBtn`，主题刷新时正则替换 stylesheet 中的 `color` 字段；创建按钮时即注入当前主题文字色，主题切换后旧主题色不再残留

##### 🐛 问题修复 (Bug Fixes, 4)

- **欢迎卡片会话 Tab 动画播两遍修复** (`app/main_widget.py` `_rerender_welcome_card`): workdir 延迟同步（启动 2s / 项目切换）后 `_sync_working_directory` 调用 `_rerender_welcome_card` 强制重渲染——sessions/changelog 内置 mode 不依赖 project_root，重渲染纯属多余，且 `_render_welcome_with_body` 每次生成随机 greeting 使 HTML 必然变化，`updateContent` 重建 DOM 导致卡片进入动画（stagger fade-in）重复播放一遍。修复：内置 mode 跳过重渲染，仅插件 tab（project-dashboard 类）保留强制刷新
- **多标签页欢迎卡片内容串项目** (`app/widgets/message_card.py` + `app/main_widget.py`): 欢迎卡片渲染插件 tab 时只传 `{"is_dark"}`，插件只能回读全局状态（`Settings.current_project` / 全局 workdir）取项目信息，多窗口下 A 窗口欢迎卡片会被渲染成 B 窗口的项目内容。修复：`create_welcome_card` 新增 `context_provider` 参数（传入窗口 `_build_ui_context`），`_render_welcome_body` 把窗口级 project_root / project_name / window_id 合并注入插件 `render_func(ctx)`，每个窗口渲染自己项目的内容
- **UI 插件多时欢迎卡片重建卡顿** (`app/core/ui_plugin_registry.py`): 插件批量加载/卸载时每个注册 welcome tab 的插件都同步触发 `_refresh_welcome_cards`，N 个插件 = N 次 QWebEngineView 重建（100-500ms/次）。修复：① `_schedule_welcome_refresh` debounce（`QTimer.singleShot(0)` 合并同一事件批次为单次刷新）；② 刷新重建走 `_schedule_initial_welcome` 交错时间片调度，不再同步阻塞。注意：**主程序不缓存插件 render_func 结果**——异步采集型插件（如 project-dashboard）首次渲染返回「加载中」占位，采集完成后重渲染拿真实图表，缓存占位会阻塞该机制（插件自身缓存数据即可）
- **UI 插件 project_root 误注入软件启动目录** (`app/main_widget.py` `_build_ui_context` + `_sync_working_directory`): UI 插件上下文 workdir 兜底原为 `os.getcwd()`，软件启动/项目切换瞬间 workdir 尚未同步到 tool_executor 时会把**软件启动目录**（源码根/exe 目录）当作 project_root 注入；若该目录本身是 git 仓库（如 `D:/work/DriFox`），project-dashboard 看板会误展示启动目录的 git 信息。修复：① `_build_ui_context` 未设置 workdir 时返回空串（与 `backend._build_worktree_context` 修复模式一致，绝不回退 `os.getcwd()`）；② `_sync_working_directory` workdir 变化后强制重渲染欢迎卡片（新增 `_rerender_welcome_card`，同 mode 重渲染 body 不重建 QWebEngineView），看板自动从"未检测到 git 项目"恢复为正确项目。配套 project-dashboard 插件 v0.2.2 移除自身 `os.getcwd()` 兜底

##### 🔧 其他 (Chores & Build, 1)

- **v0.5.0 三次重发 tag 覆盖** (`CHANGELOG.md` + git tag): 删除远程/本地 v0.5.0 tag 重新打在当前 HEAD，覆盖二次重发 tag 指向三次重发补丁后的最新代码


#### 📦 附加变更（v0.5.0 四次重发补丁 | 自三次 tag 之后 1 个新提交）

> v0.5.0 三次 tag 后追加的历史面板 UI 同步 bug 修复：会话保存/自动保存后历史面板 UI 仍停留在保存前快照，导致「历史面板已展开但列表缺失最新会话」。修复：新建/保存/自动保存三处触发点调用 `refresh_history_card_if_visible` 同步内存缓存到 UI（仅历史卡片可见时执行，0 开销）；配套回归测试覆盖。贡献者：mading

##### 🐛 问题修复 (Bug Fixes, 1)

- **历史面板保存后刷新（避免快照过时）** (`app/main_widget.py` `_create_new_session` / `_save_current_session` / `_auto_save_current_session` + `tests/widgets/test_history_panel_refresh_on_save.py`): 旧版 `_auto_save_current_session` 与 `_save_current_session` 完成后仅清脏标记 + 更新预览，未触发历史面板 UI 同步——历史面板若已展开，列表会停留在保存前快照（旧会话缺失 / 标题过时）；`_create_new_session` 同理。修复：上述三处触发点新增 `refresh_history_card_if_visible(self._history_card, self._refresh_history_toggle_panel)` 调用，仅在历史卡片可见时执行刷新（不可见时 0 开销），保证 UI 与内存缓存同步；新增 `test_history_panel_refresh_on_save.py` 覆盖三处调用点

##### 🔧 其他 (Chores & Build, 1)

- **v0.5.0 四次重发 tag 覆盖** (`CHANGELOG.md` + git tag): 删除远程/本地 v0.5.0 tag 重新打在当前 HEAD，覆盖三次重发 tag 指向四次重发补丁后的最新代码

## [v0.4.14] - 2026-08-09

自上一版本以来的变更 | 提交数：20 · 文件变更：37 · +2207/-2245 | 贡献者：dingma

> 重点：**团队工作目录管理**（团队级工作目录同步与成员牵引）；**tab_panel 自动展开体验系列**（挤压态自动展开、动画时序与用户交互处理、宽度管理）；**插件市场管理增强**（安装组件展示与按钮态更新、插件管理器模块、卸载流程 UI 主线程卸载与锁释放）；**消息卡片流式渲染修复**（骨架缓存、未闭合尾部即时格式化）。

### ✨ 新功能 (New Features)

- **插件管理器模块** (`plugins/plugin-manager/`): 新增插件管理器模块初始实现
- **插件市场 UI 主线程卸载** (`plugins/plugin-marketplace/ui/`): 后台操作前在主线程卸载插件 UI 组件，规避线程问题
- **插件卸载锁提前释放** (`plugins/plugin-marketplace/ui/installer.py`): 卸载前释放 UI 插件锁，修复 Windows 文件占用
- **团队工作目录管理与同步** (`app/`): 团队成员工作目录统一管理，tab 顺序优先团队负责人并保持成员
- **tab_panel 自动展开系列** (`app/widgets/tab_panel.py` + `app/widgets/tab_manager.py`): 挤压态自动展开与按钮样式统一、相对增长条件扩展逻辑、动画时序与用户交互适配、宽度配置优化
- **插件市场管理增强** (`app/widgets/` + `app/core/`): 插件详情对话框展示已安装组件与更新按钮态、插件管理功能整体增强
- **筛选栏重构与布局优化** (`app/widgets/`): 来源/标签筛选栏重构，标题与布局优化
- **UI 组件更新** (`app/widgets/`): 上下文使用统计、快捷键管理器等组件标题与布局调整

### 🐛 问题修复 (Bug Fixes)

- **消息卡片流式渲染修复** (`app/widgets/message_card.py` + `app/core/workers/`): 骨架缓存版本号递增 + tail 节点改 div 修复流式期间不渲染、流式期间即时格式化未闭合尾部消除最终内容不符
- **tab_manager 侧边栏修复** (`app/widgets/tab_manager.py`): 启动时恢复侧边栏宽度，修复欢迎卡片渲染后左面板被挤压误折叠

### ♻️ 代码重构 (Refactoring)

- **卸载确认对话框简化** (`plugins/plugin-marketplace/ui/cards.py`): 确认处理改用 accept/reject 方法简化流程

### 🎨 样式改进 (Style)

- **系统插件样式优化** (`plugins/`): 优化所有系统插件样式

### 🔧 其他 (Chores & Build)

- **版本号同步** (`pyproject.toml` + `app/utils/config.py` + `dist/installer.iss` + `README.md`): v0.4.14 版本号升级与同步


#### 📦 附加变更（v0.4.14 一次重发补丁 | 自初次 tag 之后 10 个新提交）

> v0.4.14 初次 tag 后追加的 bug 修复与体验优化：插件市场卡片布局/渲染稳定性、问题卡片布局、图标尺寸一致性、市场列表滚动性能、回归测试覆盖、Windows 构建清理冗余 libcrypto DLL。贡献者：mading

##### 🐛 问题修复 (Bug Fixes, 6)

- **插件市场卡片渲染稳定性** (`plugins/plugin-marketplace/`): 修复渲染稳定性，避免压缩帧
- **内容尺寸同步** (`app/widgets/`): 视口与窗口 resize 时同步内容尺寸，消除布局不一致
- **市场获取 worker 信号增强** (`plugins/plugin-marketplace/`): 信号包含 generation 跟踪，提升数据一致性
- **卡片容器布局处理** (`app/widgets/`): 增强卡片容器与问题部件的布局处理，避免多余空白
- **图标尺寸处理增强** (`app/widgets/`): `PluginIconWidget` 与 `SquircleAvatar` 图标尺寸处理增强，视觉一致性提升
- **Windows 构建移除冗余 libcrypto DLL** (`build.py` 或 `dist/`): 从 Windows 构建配置中移除不必要的 libcrypto DLL

##### ⚡ 性能优化 (Performance, 1)

- **插件市场列表滚动优化** (`plugins/plugin-marketplace/`): 优化列表滚动流畅度

##### 🔄 其他变更 (Other, 3)

- **插件市场体验优化** (`plugins/plugin-marketplace/`): 整体使用体验优化
- **MarketplaceCard 过滤与 resize 测试** (`tests/`): 新增过滤与 resize 测试，防止空白间隙
- **问题卡片布局测试** (`tests/`): 布局诊断中 pump 事件循环以保证 headless 检查可靠


#### 📦 附加变更（v0.4.14 二次重发补丁 | 自初次 tag 之后 7 个新提交）

> v0.4.14 初次 tag 后再追加的优化：models.dev 动态数据后台刷新与线程安全 UI 更新、问题卡片动态高度、config-sync token 本地独立性、tab-manager 面板宽度常量、流截断 finish_reason 检测、tab 面板宽度持久化移除、PluginIconWidget 下载超时重试。贡献者：mading, dingma

##### ✨ 新功能 (New Features, 3)

- **models.dev 动态数据后台刷新** (`app/core/models_dev_sync.py` + 相关): 实现后台刷新与线程安全的 UI 更新，避免阻塞主线程
- **问题卡片动态高度计算** (`app/widgets/cards/question_card.py`): 改进动态高度计算以解决换行布局问题
- **PluginIconWidget 下载超时与重试** (`app/widgets/plugin_icon_widget.py`): 增加图标下载超时控制与重试逻辑，提升稳定性

##### 🐛 问题修复 (Bug Fixes, 2)

- **tab-manager 默认面板宽度** (`app/widgets/tab_manager.py`): 默认面板宽度改用常量统一管理
- **chat-worker 流截断检测** (`app/core/workers/chat_worker.py`): 通过 finish_reason 检测流式截断，避免静默中途停止

##### ♻️ 代码重构 (Refactoring, 2)

- **config-sync token 本地独立性** (`app/core/config_sync.py`): 更新 token 处理以保证本地独立，防止多设备冲突
- **tab 面板宽度持久化移除** (`app/widgets/tab_panel.py` + `app/widgets/tab_manager.py`): 移除 tab 面板宽度与折叠状态持久化，改为固定默认几何


#### 📦 附加变更（v0.4.14 三次重发补丁 | 自初次 tag 之后 1 个新提交）

> v0.4.14 初次 tag 后追加：插件安装/更新下载量统计上报。贡献者：mading

##### ✨ 新功能 (New Features, 1)

- **插件下载量统计上报** (`plugins/plugin-marketplace/ui/installer.py` + `cards.py`): 安装/更新成功后向 CountAPI 异步上报 +1（countapi.mileshilliard.com），详情对话框与插件行展示下载量徽标，失败不影响安装流程


## [v0.4.13] - 2026-08-07

自上一版本以来的变更 | 提交数：107 · 文件变更：371 · +33168/-8048 | 贡献者：mading, dingma

> 重点：**流式渲染性能大修**（差量化渲染末帧渲染量降 98%、渲染移出主线程、WebEngine renderer 内存强回收、会话历史驻留清理、关闭窗口异步化）；**tab_panel 侧边栏体验系列**（自动折叠/展开、滞回阈值、宽度动画）；**团队协作链路完善**（团队框按钮返工、会话记录支持同角色多成员、模板列表直读 user-custom）；**MCP stdio 命令安全校验**；**文件工具 glob 标准语义修复**。

### ✨ 新功能 (New Features)

- **模型选择卡片成本展示与思考字段一致性修复** (`app/widgets/cards/settings/model_selector_card.py` + `app/core/models_dev_sync.py` + `app/core/model_capabilities.py`): 解析 models.dev 的 cost 字段（$/M tokens），卡片行内显示 💰input/output/cache_read 紧凑格式、悬停显示 Input/Output/Cache read/write 明细；修复三处思考字段不一致——`reasoning=True` 但 `reasoning_options=[]` 的模型（deepseek-reasoner、MiniMax-M2.7 等）不再被误判为不支持思考、跨 provider 同名模型合并取"更支持"、动态数据不再把硬编码的 supports_thinking=True 降为 False；缓存 schema v2 强制重拉一次带上新字段。模型选择卡片服务商内部 🧠🖼️ emoji 列按最长模型名对齐，🧠/🖼️ 各自悬停显示能力说明（支持思考开关/支持多模态输入），模型描述改为 ❓ emoji 悬停显示完整描述
- **Tab 内联关闭确认 + 关闭按钮 tooltip 增强** (`app/widgets/tab_panel.py`): 关闭内联确认（防误关）、关闭按钮 tooltip 与样式调整、品牌标题与版本左对齐
- **MCP stdio 命令安全校验** (`app/tools/mcp_tools.py`): stdio 命令白名单/黑名单校验，防止任意命令执行
- **文件提及卡片预编译忽略规则与后台扫描** (`app/widgets/cards/floating/file_mention_card.py`): 忽略规则预编译 + 后台扫描避免阻塞 UI
- **卡片槽位小窗口优先显示** (`app/widgets/`): 小窗口优先显示 / dock 卡片布局改善
- **任务中断协议增强与错误处理** (`app/core/`): 中断协议完善、异常处理增强
- **团队框按钮返工** (`app/main_widget.py`): 新建任务（全员新会话+新 run_id）/ 快速新建成员（可重复角色）按钮
- **团队协作链路整体完善** (`app/main_widget.py` + `app/widgets/team/`): 邮件状态机修复、round 口径统一、成员按钮、能力可见性
- **UIPluginRegistry 支持 unload_ui 回调** (`app/core/ui_plugin_registry.py`): 热重载/卸载时释放子进程资源
- **组件测试补充** (`tests/`): tab_panel 关闭按钮、团队分组头、streaming dock、viewer 等测试

### 🐛 问题修复 (Bug Fixes)

- **流式渲染性能修复系列** (`app/widgets/message_card.py` + `app/core/workers/`): 差量化渲染（自然边界闭合段增量追加，末帧渲染量降 98%）、渲染移出主线程（线程池+序号校验）、WebEngine renderer 强回收（LRU+护栏 kill 离屏进程）、虚拟滚动回收保留数据、词法缓存限容、worker QThread 释放与 cleanup 竞态收敛、tooltip 注册表自注销、关闭窗口异步化不阻塞、历史驻留清理、IPC 瘦身
- **tab_panel 侧栏体验修复** (`app/widgets/tab_panel.py` + `app/widgets/tab_manager.py`): 自动折叠/展开逻辑与阈值统一（消除灰色区间）、展开阈值滞回区（>=110）、侧边栏宽度动画、品牌标题与版本左对齐 stretch、展开/折叠图标一致性
- **团队修复** (`app/main_widget.py` + `app/widgets/team/`): 会话记录支持同角色多成员（window_id 维度）、成员能力标签不再显示禁用标记、load 模板列表直接解析 user-custom 目录、恢复路径清理历史窗口快照（窗口数不随恢复膨胀）
- **config_sync 修复** (`app/core/config_sync.py`): 多设备 refresh_token 轮换导致的误清绑、启动同步延迟到空闲窗口并合并上传往返
- **widgets 布局修复** (`app/widgets/`): dock 最小宽度对齐硬约束 300、中等窗口卡片被压扁/裁切、卡片关闭/移除后释放 min 锁
- **消息卡片修复** (`app/widgets/message_card.py`): 全局事件过滤器判活加固与对称卸载、合并为单例注册表、compact 渲染 think/tool 块、问题卡片内容自适应高度
- **命令/子智能体修复** (`app/core/command_manager.py`): 手打参数行尾空格误判为离开、subagents --create= 降级 prompt 注入、hot_reload 新增插件子智能体触发全量重载
- **其他修复** (`app/widgets/` + `app/main.py`): tooltip eventFilter 漏捕 HideToParent 残留、后台 finalize 访问已销毁 node_preview 崩溃守卫、streaming dock 状态管理、懒加载兜底 None 崩溃
- **右侧对话区恢复半透明背景** (`app/widgets/tab_manager_window.py`): `#chatFrame` 背景由 `CARD_BG_SOLID`（实色）改回 `CARD_BG.format(alpha=150)`，与左侧 `#tabFrame` 对称，恢复窗口背景图在右侧对话区透出
- **对话框内容区背景完全透明** (`app/main_widget.py`): `OpenAIChatToolWindow` 移除自身 `QPalette window_bg` + `setAutoFillBackground(True)` 背景层及主题刷新/透明度更新的半透明背景设置，改为 `background: transparent`——对话框内容不再叠加独立背景，直接透出外层 `#chatFrame` 半透明背景与全局背景图；仅保留 `_window_bg_color` 字段兼容旧引用
- **套餐用量圆环轮询失效修复** (`app/core/usage_service.py` + `tests/core/test_usage_service_poll.py`): 轮询 QTimer 为 singleShot，`request_coding_plan` 的缓存命中/in_flight 路径不重启 timer，导致 tick 触发一次后轮询永久死亡——用量圆环只在新建标签页重新请求时才刷新一次。修复：缓存命中/并发去重路径保持 timer 存活，`_on_poll_tick` 尾部兜底重启；新增 4 条轮询回归测试

### ♻️ 代码重构 (Refactoring)

- **移除旧多窗口模式** (`app/widgets/`): ToolPopupDialog 删除、相关符号迁移、死代码清理、注释残留清理

### ⚡ 性能优化 (Performance)

- **主题 YAML 加载缓存** (`app/utils/theme_manager.py`): 主题加载加缓存
- **config_sync 后台化** (`app/core/config_sync.py`): 启动同步延迟到空闲窗口并合并上传往返
- **UI 多标签渲染优化** (`app/widgets/`): 隐藏页零空转、卡片懒加载、主题补刷收窄、粘贴图异步、广播过滤
- **SQLite 批量事务与 IO 异步化** (`app/core/`): SQLite 批量事务、历史预热、配置/服务/worktree IO 异步化
- **hook SessionStart 异步化** (`app/core/hook_manager.py`): command 异步化与注入顺序修复、timeout 收紧、sid 校验、PostAssistantMessage 语义恢复
- **团队批量解散优化** (`app/main_widget.py`): 批量删除 O(N²)→O(N)、同步去重、rmtree 异步、写盘合并、watcher 时序、sendPostedEvents 异步化

### 🔧 其他 (Chores & Build)

- **worker 完成日志降级为 debug** (`app/core/`): 减少噪声日志
- **subagents 命令测试修正** (`tests/`): ruff format 适配
- **移除过时参考文档与配置校验工具** (docs/): 删除 CONFIG-REFERENCE、NODE-GUIDE、OUTPUT-FORMAT、PITFALLS、PROMPT-TEMPLATE、sanitize_config.py

---

#### 📦 附加变更（v0.4.13 重发补丁 | 自初次 tag 之后 30 个新提交）

#### 📦 附加变更（v0.4.13 重发补丁 | 自初次 tag 之后 34 个新提交）

> v0.4.13 初次 tag 后追加的优化与修复：性能大修（10 项 perf）、模型选择器体验、tab 状态反馈、scanner 进程清理、卡片高度/宽度同步布局修复、插件市场体验优化。

##### 🐛 二次重发补丁 (Bug Fixes, 3)

- **卡片高度上限 80% 窗口高** (`app/`): SystemCardFrame 溢出内容限高防遮挡
- **卡片宽度同步改用视口直查** (`app/`): 防止布局同步错位
- **模型 tooltip 增强** (`app/widgets/model_selector.py`): 补充成本详情与能力信息

##### ✨ 三次重发补丁 (New Features & Fixes, 4)

- **增量更新尾文本丢失修复** (`app/`): updateContentAppend 传参 tailText 防止增量更新丢失尾部文本
- **插件安装与更新流程优化** (`app/widgets/cards/`): 优化插件安装/更新流程
- **更新徽标替换为 InfoBadge** (`app/widgets/cards/`): MarketplaceCard 徽标可见性提升
- **插件市场字体大小体验优化** (`app/widgets/cards/`): 市场界面字号适配

##### ⚡ 性能优化 (Performance, 10)

- **B4 强回收双重阈值** (`app/`): web 子进程 RSS 双重阈值 + kill 统计日志
- **懒渲染批量时间片预算** (`app/`): 批量渲染时间片预算分配
- **设置弹窗按需构建** (`app/`): 取消 3.5s 预构建，改为按需构建
- **file_mention 增量扫描防抖与上限** (`app/widgets/cards/floating/file_mention_card.py`): 减少 tab 切换卡顿
- **perf_regression --quick 快速启动门禁** (`tools/perf_regression.py`): 快速启动回归门禁模式
- **流式高度报告批量化** (`app/`): 高度上报 3 帧批量，降低流式期间 IPC 次数
- **卡片宽度同步仅视口可见** (`app/`): resize 时仅同步视口可见卡片宽度
- **markdown 渲染缓存收缩** (`app/`): 64→16 收缩 markdown 渲染缓存以降低每轮内存
- **tool start processEvents 限次** (`app/`): 减少主线程阻塞

##### ✨ 新功能 (New Features, 6)

- **模型名 tooltip 显示成本与能力** (`app/widgets/model_selector.py`): ModelItem 名称 tooltip 展示成本与能力
- **UI 响应性与主题支持增强** (`app/widgets/`): 跨组件 UI 响应式与主题适配（模型选择器、命令卡片等）
- **tab 错误/提问状态 shimmer 动效** (`app/widgets/tab_panel.py`): tab item 错误/提问状态 shimmer 效果
- **tab_panel 布局增强** (`app/widgets/tab_panel.py`): footer stretch + 独立 emoji 标签
- **模型能力展示与架构版本化** (`app/widgets/model_selector.py`): 成本显示 + schema 版本号
- **scanner 遗留 QtWebEngine 进程清理** (`app/core/scanner.py`): 主动终止残留 WebEngine 进程以释放内存

##### 🐛 问题修复 (Bug Fixes, 10)

- **模型能力动态处理细化** (`app/`): 准确支持 thinking 特性
- **tooltip 在鼠标按下/分组删除前隐藏** (`app/widgets/`): 防止 tooltip 残留显示
- **team load 时项目重置为源 tab 项目** (`app/widgets/team/`): 团队加载时项目重置
- **cost 显示格式化去尾空格** (`app/`): 移除 cost 末尾空格
- **shimmer 与左指示器选中态联动** (`app/widgets/tab_panel.py`): 根据选中态更新 shimmer 与左指示器可见性
- **thinking 开关严格跟随 models.dev** (`app/widgets/model_selector.py`): 不再用硬编码覆盖动态数据
- **model selector thinking 开关显式控制** (`app/widgets/model_selector.py`): 仅在 models.dev 给出显式 reasoning 控制时显示
- **file_mention set 切片崩溃修复** (`app/widgets/cards/floating/file_mention_card.py`): 增量扫描 set 切片崩溃修复
- **图片资源版本更新** (`assets/`): 替换为新版本图标
- **prompt 规则更新** (`app/`): 强化简洁输出与禁止冗余规则

##### ♻️ 代码重构 (Refactoring, 1)

- **问题滚动高度管理简化** (`app/widgets/`): 移除冗余计算，简化高度管理
- 版本号升级至 v0.4.13（pyproject / config / installer / README）

## [v0.4.12] - 2026-08-04

自上一版本以来的变更 | 提交数：18 · 文件变更：67 · +4599/-781 | 贡献者：dingma, mading

> 重点：**消息卡片工具/思考折叠框顺序修复收官**（data-order 计算修正 + 简洁模式/流式完成瞬间时序 + 清缓存）；**config-sync 模型/主题跟随修复**（仅未手动选模型的窗口跟随云端、自定义主题不被静默回退、窗口模型选择跟随云端 SelectedModel）；**DeepSeek 思考模式兼容**（reasoning_content 必填处理）；**diff-viewer 默认统一视图**；**SSE 流内 503 自动重试**；**provider 图标系统字号适配**；**团队协作工具与图标**；**插件 watcher 重启修复**。

### ✨ 新功能 (New Features)

- **窗口模型选择跟随云端 SelectedModel** (`app/core/config_sync.py` + `app/main_widget.py`): 旧版账户服务 同步后窗口模型选择跟随云端 SelectedModel
- **DeepSeek 思考模式兼容** (`app/core/message_content.py` + `app/core/workers/chat_worker.py` + `app/core/workers/subagent_worker.py`): 实现 reasoning_content 必填要求，thinking 模式下兼容 DeepSeek
- **团队协作工具与图标** (`app/utils/icon_name_map.py` + `app/widgets/render_helpers.py` + `icons/`): 新增团队消息/成员列表工具及「团队」「邮件-发送」SVG 图标（明暗双主题）
- **消息卡片渲染与团队模板创建增强** (`app/widgets/message_card.py` + `app/main_widget.py`): skeleton HTML 缓存版本化、innerHTML 替换容错、团队模板子代理创建公共规范抽取
- **命令执行流程与错误处理增强** (`app/core/command_manager.py` + `app/main_widget.py`): 命令降级为 prompt 注入机制、缺失团队成员时的降级流程

### 🐛 问题修复 (Bug Fixes)

- **流式工具块 data-order 计算修正** (`app/widgets/message_card.py`): 修复流式工具块 data-order 计算，确保思考与工具顺序正确；简洁模式与流式完成瞬间折叠框顺序错乱修复（方案D + 清缓存 + 补齐 data-order）
- **SSE 流内 503 请求队列已满自动重试** (`app/core/workers/chat_worker.py`): 503 请求队列已满错误加入自动重试
- **云端主题同步后全量刷新** (`app/core/config_sync.py` + `app/utils/theme_manager.py`): 主题变化时完整刷新所有窗口
- **仅未手动选模型的窗口同步跟随云端** (`app/main_widget.py`): 手动选过模型的窗口不再被云端覆盖
- **diff-viewer 默认统一直列视图** (`app/utils/diff_viewer.py`): 默认进入 unified 视图而非并排 split
- **provider 图标系统字号适配** (`app/widgets/cards/settings/provider_setting_card.py`): 适配系统字号 + 字母回退跳过非字母字符
- **插件 watcher 重启** (`app/core/backend.py`): 所有窗口关闭后重新打开时重启插件 watcher

### ♻️ 代码重构 (Refactoring)

- **团队加载与会话恢复逻辑重构** (`app/main_widget.py` + `app/core/message_content.py`): `_handle_team_load` 缺失成员改为 CommandNeedDegrade 异常、废弃 `_degrade_team_load_to_prompt`、消息卡片渲染顺序增强

### 🔧 其他 (Chores & Build)

- 版本号升级至 v0.4.12（pyproject / config / installer / README）

## [v0.4.11] - 2026-08-03

自上一版本以来的变更 | 提交数：60 · 文件变更：204 · +14300/-2486 | 贡献者：dingma, mading

> 重点：**团队协作重大升级（方案 A 阶段 1-5）** —— 会话团队元数据落库（team_run_id/team_name/agent_name 列）、TeamManager run_id 注入、历史面板按 run_id 分组与一键恢复、合并展示 + 归档按钮；**Leader 智能体** —— 并行-DAG 任务编排、角色描述、多窗口上下文工具 schema；**Tab 视觉分组** —— 同团队标签页用 QFrame 容器圈出，独立 tab 与团队框分层；**侧边栏折叠态紧凑化** —— Tab/团队框折叠态不再破版（图标 + 状态条 + 团队首字符头像）；**opencode 免费模型实例级刷新去重** —— 300s 缓存 + in-flight 合并；**OpenCode 默认服务商配置** —— `OPENCODE_SHARED_API_KEY`；**legacy API key 升级机制**；**perf 工具链** —— pympler 对象跟踪与泄漏回归脚手架；**主题摘要 fallback**。

### ✨ 新功能 (New Features)

- **历史面板团队会话合并为单条展示（方案 A 阶段 4-5）** (`app/utils/history_manager.py` + `app/widgets/cards/settings/history_card.py` + `app/main_widget.py`): 取消历史面板顶部团队分组区，团队会话在普通会话列表内按 run_id 合并为单一条目（`get_history_list(merge_team=True)`）并与普通会话按 last_time 天然混排。合并条目卡片（`_TeamGroupCard` 改造）显示 👥 团队名 + 相对时间 + 「N 位成员 · M 轮」元信息 + 团队首问预览（`get_team_first_question` 取最早会话的第一条 user 消息）+ 「恢复团队」「归档」按钮；点击卡片仅切换成员列表展开/收起（不再触发恢复），展开区渲染成员行（角色胶囊 + 标题 + 相对时间），点击成员行直接进入该成员会话（`_load_session_from_record` 公共逻辑，不依赖面板 index 规避漂移）。数据层 `_merge_team_lightweight` 合并条目含 `members` 成员轻量记录列表
- **团队合并条目「归档」按钮** (`app/widgets/cards/settings/history_card.py` + `app/main_widget.py`): 合并条目卡片新增 `archiveRequested(run_id)` 信号 → `HistoryCard.teamArchiveRequested` → `_on_team_archive_requested`：按 run_id 收集全部成员会话 → `archive_sessions_by_run_id` 逐条归档（写 JSON + 从内存/SQLite 删除）；若当前会话属于该团队，归档后自动切换新会话（复用 `create_new_session_state` + `init_new_session_after_archive`）；归档区逐条显示成员会话不合并
- **恢复团队前自动解散现有团队** (`app/main_widget.py` `_disband_current_team_for_restore`): 一键恢复前解散当前团队并关闭全部团队窗口——每个团队窗口停 watcher（幂等）+ `leave_team` + 清空团队标记；主窗口保留并刷新独立模式 UI + 新建空白会话（`_create_new_session` 在 `_team_run_id` 清空后调用，避免污染旧团队会话记录）；其他团队窗口从 Tab 管理器移除 + close。恢复窗口补全 `_join_new_window_for_template` 完整初始化（`track_arrange=False` 旁路模板排列计数、`keep_team_name=True` 保留会话记录团队名）

### 🐛 问题修复 (Bug Fixes)

- **侧边栏折叠态 Tab/团队框紧凑化，折叠后不再破版** (`app/widgets/tab_panel.py`): 折叠侧边栏（46px）时 Tab 项与团队分组框不再挤成一团。折叠态下 TabItem 仅保留图标 + 状态指示条（标题/角色胶囊/关闭按钮隐藏，margin 收紧）；团队框 header 仅保留团队 icon（无项目 icon 时用团队名首字 + 主题色占位，tooltip 显示完整团队名）；团队成员在团队模式下用**角色首字符 + 胶囊同色**绘制头像（原本团队模式隐藏项目 icon，折叠后成员可区分）；展开侧边栏逐控件完整还原（含图标数据/可见性/margin 恢复现场，往返无残留）。三入口（手动 toggle / 启动恢复 / 拖拽展开）统一收口；折叠态新建 Tab、加入团队、布局重建均即时应用紧凑态；hover 不再误弹关闭按钮；团队分组框背景对比度折叠态提升（alpha 40→70）。配套测试 `tests/widgets/test_tab_panel_compact.py`（19 用例）
- **opencode 免费模型实例级刷新去重** (`app/core/models_dev_sync.py`): 新建多标签页时同一实例被重复拉取（每窗口初始化 3s 后各拉一次）。新增模块级 300s 时间窗口缓存 + in-flight 并发合并（同实例并发只发 1 路）+ 失败可重试（仅成功写缓存）+ 缓存键含实例参数 `(config_id, api_url, api_key)`（用户修改 URL/Key 后不命中旧缓存）+ 惰性清理过期条目
- **新建标签页日志刷屏收敛** (`app/main_widget.py` `_on_coding_plan_result`): 无 fetcher 的 provider 每次 request 同步广播 None 到所有窗口，导致「[CodingPlan] 无数据，隐藏圆环」DEBUG 一秒刷 5~8 次。新增 `_coding_plan_hidden` 状态标志，仅显示→隐藏状态变化时打日志，已隐藏则静默返回。配套 `app/core/agent.py`：`[TeamToolsSchema]` 日志 INFO→DEBUG 降级
- **save_session 分支清空被挤出内存的团队会话元数据（数据损坏）** (`app/utils/history_manager.py`): `save_session` 的 `team_run_id/team_name/agent_name` 默认值由 `""` 改为 `None`，新增 None→保留现值语义（与 `update_session` 对齐）——会话被 `_history_limit` 挤出内存（`find_index_by_session_id` 返回 None）后走 save 分支（INSERT OR REPLACE）时不再用空串覆盖团队元数据，防止团队会话从历史分组消失（不可逆）；显式传空串仍清空，全新会话回落空串
- **团队首问预览选错成员** (`app/utils/history_manager.py` `get_team_first_question`): 最早会话判断由轻量记录 last_time（=updated_at 保存时刻，同轮保存区分度不足）改为完整记录 `messages[-1].timestamp` 参与 min 比较，确保选到真正最早产出的成员
- **恢复窗口补全完整初始化** (`app/main_widget.py`): 恢复路径为每个恢复窗口调度 `_join_new_window_for_template`（`_on_agent_changed`/`_apply_agent_command_permissions`/`_refresh_team_ui`/`_start_team_watcher`），恢复后成员窗口可正常收发团队邮件

- **历史面板团队分组 + 一键恢复（方案 A 阶段 3）** (`app/widgets/cards/settings/history_card.py` + `app/main_widget.py` + `app/widgets/tab_manager_window.py`): 历史面板列表顶部新增「团队对话」分组区块——按 run_id 聚合（`_build_team_groups`：agent 去重、按最后活跃时间倒序、无 run_id 会话不进分组），每组显示团队名 + 成员角色胶囊 + 「恢复团队」按钮（`teamRestoreRequested(run_id)` 信号）。点击恢复：`_on_team_restore_requested` 按 run_id 从 SQLite 会话记录收集成员（权威数据源，不受 team.json 成员清理影响）→ `_create_fresh_window` 为每个角色建窗口 + `_branch_session_data` 复用分支机制（showEvent 自动加载历史消息，避免与 `_create_new_session` 竞态）+ 团队标记 + `join_team` 重新登记 + `start_team_run` 新 run_id + 延后网格排列。Tab 分组 key 从 `_team_name` 改为 `_team_run_id`（`_resolve_tab_team_id`：run_id 优先，老窗口回落团队名，非团队空串）——同模板多次加载的多个团队不再混组。新增 11 个测试（tests/widgets/test_team_restore.py）
- **团队运行标识 run_id 注入（方案 A 阶段 2）** (`app/core/team_manager.py` + `app/main_widget.py`): TeamManager 新增 `start_team_run()` / `get_team_run_id()`——`/team --load` 加载模板时生成 uuid4 写入 team.json **顶层**（与 members 平级，`_cleanup_stale_members` 清理成员不丢失），幂等复用；`main_widget` 窗口新增 `_team_run_id` 属性，模板加载/手动加入/延后 join 各路径注入，`_auto_save_current_session` 把 `team_run_id`/`team_name`/`agent_name` 透传到 save_session（update_session 仅当 `_team_run_id` 非空才传，None 保留现值避免普通编辑清空团队元数据）。老团队无 run_id 时保持空串不注入，行为与现状一致。新增 10 个测试（tests/core/test_team_run_id.py）+ 1 个 update_session 保留现值回归用例
- **会话团队元数据落库（方案 A 阶段 1 数据层）** (`app/core/store/session_store.py` / `app/core/store/session_repository.py` / `app/utils/history_manager.py`): sessions 表新增 `team_run_id` / `team_name` / `agent_name` 三列（TEXT DEFAULT ''，第 8 个迁移 `_migrate_add_team_columns`，新库建表即含、老库 ALTER 非破坏性兼容）；`save_session` / `_build_session_record` 签名加 3 个 team 参数（默认空串向后兼容），`update_session` 最小侵入（传 None 保留现有值），`get_history_list` 轻量记录透传 3 字段。为团队会话一键恢复（方案 A）打基础，本阶段不注入、不改 UI。新增 6 个测试（tests/core/test_session_team_columns.py：新库建表/老库迁移/save-load 往返/轻量透传/history_manager 透传）
- **Tab 面板同团队标签页视觉分组** (`app/widgets/tab_panel.py`): `TabPanel` 新增 `set_tab_team(index, team_id)` 公开方法 + `_item_team`/`_team_groups` 数据层；同 team 的 TabItem 被一个 QFrame 容器（`objectName="teamGroup"`）包裹，QSS 给容器加 1px 边框 + 卡片背景 + 6px 圆角；`_rebuild_team_layout()` 按"team 容器置顶在上、独立区在下、stretch 始终在最末"规则重建视觉布局，**`_items` 保持扁平索引不破坏现有索引 API**；`refresh_style` 同步刷新团队分组框样式（主题切换跟随）。`TabManagerWindow.refresh_capsule_for_window` 与 `add_window` 在已有胶囊同步基础上追加 `set_tab_team` 调用，胶囊与分组框共同表达团队归属；新增 `_rebuild_team_layout` 快照保护（`_item_team` 内容 + `_items` 数量未变时直接 return），add_tab/remove_tab 重复调用零开销

### 🐛 问题修复 (Bug Fixes)

- **团队一键恢复成员不全 + 历史会话无法加载** (`app/main_widget.py` + `app/core/team_manager.py` + `app/core/store/session_repository.py` / `session_store.py` + `app/utils/history_manager.py` + `app/widgets/cards/settings/history_card.py`): 恢复后成员从 4 个只剩 1 个、且无法加载历史会话的两个根因修复 —— ①高频保存路径（`_save_current_session_to_history` 三处 save/update + `_on_topic_summary_generated` 首存）缺 team 元数据透传，导致仅 leader 会话落库团队字段，其余成员会话无 run_id/agent_name 无法聚合；②`_create_fresh_window` 分支数据赋值晚于 add_window（showEvent 已触发）导致竞态走 `_create_new_session`，历史消息无法加载。修复：`_create_fresh_window(branch_data=...)` 在 add_window 前赋值 `_branch_session_data` 并透传 project（同步 `_project_label`/backend/tool_executor）；`start_team_run(force=True)` 恢复时强制生成新 run_id；恢复按 agent_name 去重（每组取最新会话、空消息 agent 不跳过建窗口）；恢复路径去掉 `set_template` 篡改（团队名直接用会话记录）；`_TeamGroupCard.update_group` 增量刷新成员胶囊 + `set_team_groups` 清理过期缓存 + 分组用全量历史构建；SessionRepository 新增 `get_by_team_run_id` 直查 SQLite 绕开 `_history_limit=500` 截断。新增 12 个回归用例
- **弹窗遮罩 parent 统一为顶层主窗口（4 处）** (`app/main_widget.py`): `_handle_team_load`（加载团队模板确认框）、`_on_archived_session_deleted`（删除归档会话确认框）、`_on_import_project_from_url`（URL 导入项目输入框）、`_on_project_folder_dropped`（拖拽文件夹新建项目输入框）的 ConfirmDialog / SingleInputDialog parent 由 `self`（嵌入 TabManagerWindow QStackedWidget 的子 widget）改为 `self.window()`（顶层主窗口 TabManagerWindow）。MaskDialogBase 用 parent 尺寸铺遮罩（`setGeometry(0, 0, parent.width(), parent.height())`），传子 widget 导致遮罩只覆盖聊天区、弹窗层级/定位异常；改为顶层窗口后遮罩铺满主窗口、随窗口 resize 同步、以主窗口为中心居中
- **命令卡片枚举值模式 tooltip 显示当前值描述** (`app/widgets/cards/floating/command_card.py` + `app/main_widget.py`): 值选择列表（`--model=` / `--join=` / `--load=` / `--delete=` / `--plugin=` 等枚举参数）原来只显示枚举值本身、无任何描述。现在枚举值条目支持 `{"value", "description"}` 结构（兼容纯字符串），`ValueItemWidget` 携带描述字段，值选择模式下复用列表模式的顶部悬浮气泡（`_desc_tooltip_label`）显示当前选中枚举值的描述；无描述时隐藏气泡（与列表模式空描述行为一致）。数据源带描述：model 用 models.dev/硬编码能力字典 note、agent 用 `Agent.description`、模板用 `Template.description`、插件用 `PluginInfo.description`
- **枚举值选中后 tooltip 残留（review 补充修复）** (`app/widgets/cards/floating/command_card.py`): `_exit_value_selection` 退出值选择模式后不清理 tooltip，气泡残留显示刚选中值的描述直到下次切换/关闭。在方法末尾补 `self._update_desc_tooltip()`（此时 `_value_selection_mode=False`，走 detail 分支自动隐藏气泡）。新增回归用例 `test_exit_value_selection_hides_tooltip`
- **团队模板加载完全新建窗口，不劫持已有标签页** (`app/main_widget.py` `_handle_team_load`): 加载模板时不再把模板 agents 按序分配给所有活跃窗口；模板 N 个角色全部通过 `_safe_duplicate_window` 新建独立窗口，已有窗口保持原样（不切换 agent、不改标题、不改变团队状态、不参与选中/排列）；新增 `before_ids` 用于识别新建窗口；保留 `set_template` 模板上下文注入与 `_do_team_window_arrange` 窗口排列；`_handle_team_save` 描述计数修正为"实际非已关闭窗口数"
- **新建团队成员无会话标题时胶囊不显示** (`app/main_widget.py` `_refresh_team_ui` / `app/widgets/tab_manager_window.py`): 新建空白窗口默认标题为 "飘狐"；`setWindowTitle` 在标题未变时不发射 `windowTitleChanged` 信号，导致 `TabManagerWindow._on_win_title_changed` 胶囊更新分支不执行。新增 `TabManagerWindow.refresh_capsule_for_window(window)` 公开方法，主动基于 `_team_agent_name` 调用 `update_tab_capsule`/`clear_tab_capsule`，不依赖信号触发；`_refresh_team_ui` 末尾在 Tab 模式下调用，胶囊加入/离开团队时立即生效；`TabPanel._update_tab_title` 中团队窗口标题改用会话标题（保持 Windows 任务栏可区分各窗口），不再被 agent 名覆盖
- **团队模式下 Tab 标题被角色名覆盖** (`app/widgets/tab_manager_window.py`): 团队窗口的 Tab 标题改用 `_get_window_session_title` 取会话标题（topic_summary/name），不再用 `windowTitle()`（会被 `_refresh_team_ui` 设为角色名覆盖）；宿主窗口标题同样修复。角色名只进胶囊/边框颜色，不进标题
- **团队分组框背景过透明（review Bug #1）**: `Colors.HOVER_BG = "rgba(255, 255, 255, 0.08)"` 不含 `{alpha}` 占位符，原写法 `.format(alpha=40)` 是空操作（alpha 始终是字面 0.08）。改用 `Colors.CARD_BG.format(alpha=40)`（`"rgba(33, 33, 38, {alpha})"`，含占位符）正确代入 alpha，背景透明度足够高，分组框明显
- **add_tab/remove_tab 未触发布局重建，独立 tab 与 team 容器顺序错乱（review Bug #2）**: `add_tab` 用 `insertWidget(idx, item)` 在已有 team 容器时会把新独立 tab 插到容器之后，违反"team 容器置顶"；`remove_tab` 只脱绑 widget，不重新排序。改为 `add_tab`/`remove_tab` 末尾均追加 `self._rebuild_team_layout()`（有快照保护，开销可忽略），保证布局顺序正确
- **Tab 面板布局损坏：stretch 丢失 + 同一 widget 重复入布局（回归修复）** (`app/widgets/tab_panel.py`): 上述 Bug #2 的浅层修复未覆盖根因 —— `add_tab` 的 `insertWidget(idx)` 使用扁平索引（= 独立 + 团队 tab 数），在团队容器含多 tab 时 idx ≥ 布局实际项数（= 独立 + 容器数 + 1），Qt 将其越界追加到 stretch **之后**；随后 `_rebuild_team_layout` 的 `takeAt(count-1)` 假定"stretch 恒在最末"被破坏，取到的是新 tab 而非 stretch —— 真 stretch 在清空循环中被静默丢弃（永久丢失），新 tab 的 widget item 又被 `addItem` 误当 stretch 加回（同一 widget 重复入布局），引发 tab 框撑开空白 / 加入团队后 tab 消失。修复：`add_tab` 不再直接 `insertWidget`（统一交 `_rebuild_team_layout` 摆放）；`_rebuild_team_layout` 改为扫描全布局定位 `QSpacerItem` 再 takeAt，找不到时重建末尾 `addStretch()` 自愈（修复历史损坏），且只有真 stretch 会被 `addItem`；`_maybe_remove_empty_group` 删除容器前先脱绑内部残留 widget，避免 `deleteLater` 连带销毁仍在 `_items` 管理的 tab。新增 4 个回归用例（`TestTeamGroupLayout`：单 stretch 无重复/团队框置顶独立在后、新 tab 入队不重复、stretch 丢失自愈、移除团队 tab 重建）
- **权限请求回调未触发 TabPanel 问题动画 + 浅色主题「预览参数」按钮文字不可读** (`app/main_widget.py` + `app/widgets/cards/floating/question_floating_widget.py`): ①权限请求回调 `_on_permission_approval_requested` 没有像 `_on_question_asked` 那样调 `_set_ai_state("question")`，导致 `TabManagerWindow._on_ai_state_changed` 听不到 state 变化、`update_tab_question` 不被调用，多 Tab 场景下用户分不清"哪个窗口在等权限"。在权限回调顶部补 `_set_ai_state("question")`（与回答/取消路径的 `streaming` / `idle` 切换对齐）。②`_preview_btn` QSS 硬编码 `color: rgba(255,255,255,0.72)` / `0.95`（白字），浅色主题（如 crema：`realtime_bg: rgba(244, 234, 212, 248)` 浅奶 + `realtime_tag_bg` 浅黄）下变成"白字淡黄底"几乎不可读。改用 `Colors.REALTIME_TEXT` 跟主题走：深色主题=浅色字、浅色主题=深色字，与卡片整体配色一致。新增 2 个回归文件（`test_permission_ai_state_emit.py` AST 检查 + `test_question_floating_preview_button_theme.py` QSS 校验）

### 📝 文档 (Docs)

- **`plugins/system/commands/team.md`**: 新增「用户可见行为」节，明确加载团队模板完全新建窗口（已有窗口不动）、Tab 标题保持会话名/胶囊仅显示角色、团队分组框圈出同团队标签页等行为
- **`CHANGELOG.md`**: 本条目

## [v0.4.10] - 2026-08-01

自上一版本以来的变更 | 提交数：14 · 文件变更：39 · +2192/-403 | 贡献者：dingma

> 重点：**MCP 系统全面强化** — 状态指示灯四态化、事件循环死锁修复、多窗口连接踩踏、超时子进程残留、环境变量继承、mcp 2.0 不兼容兼容、stderr 落盘、超时调整至 90s、缓存 TTL 失效、热重载链路修正、stdio 服务器类型识别、http/sse headers 拉伸、编辑默认 JSON 模式、插件路径占位符兜底；**插件市场** — 源配置迁移至 user-custom、官网跳转、内容查看、字体修复、加载更多按钮跨筛选防御；**CardManager 三向容器共存** — LEFT/RIGHT/BOTTOM 同时启用且系统卡片按可见性切换；**PluginRow 本地目录快捷打开**；**TrayManager 最小化恢复**；**ConfigSyncService 云端单一来源**。

### ✨ 新功能 (New Features)

- **MCP 状态指示灯四态化**: 新增 `MCPState` 状态机（`connecting`/`connected`/`failed`/`disabled`），设置页 MCP 列表左侧圆点按状态着色 —— 启动中**黄色**（全程保持，不再被 3 秒轮询覆盖成灰色）、启动失败**红色**（tooltip 展示子进程真实报错）、已关闭**黑色**（暗色主题降级为深灰保证可辨识）、连接成功**绿色**（tooltip 展示工具数量）。`get_status()` 现在返回注册表中的全部 server（含失败/启动中/已关闭），旧实现只返回连接成功的条目，UI 因此永远读不到"启动中"和"失败"
- **MCP 超时延长与 per-server 配置**: 默认连接超时从 30s 提升至 90s，适配 `npx`/`uvx` 首次冷启动（联网拉包）；支持 per-server `timeout` 字段；`connect_all` 外层不再叠加 60s 超时（服务器较多时会提前放弃并误报失败）
- **MCP 启动失败 stderr 落盘**: 子进程 stderr 默认指向 `sys.stderr`，打包后无控制台导致错误信息全部丢失。改为落盘到 `<appdata>/logs/mcp/<name>.stderr.log`，失败时回读尾部内容拼进错误提示与 tooltip
- **插件市场源配置迁移到 user-custom**: 市场源列表（`sources.json`）从 `.drifox/cache/marketplaces/` 迁移到 `.drifox/plugins/user-custom/marketplaces/`，随 user-custom 插件一起被云端备份/同步；旧版 cache 中的配置首次启动自动迁移（旧文件改名 `.bak` 备份）；拉取的市场数据缓存仍保留在 cache 目录
- **插件市场条目新增官网跳转**: 每个插件条目右侧新增链接按钮，点击在浏览器中打开插件官网 —— URL 优先取元数据 `homepage`/`website`/`url` 字段，无则回退到 `source` 仓库地址（github repo / git-subdir url / raw 地址自动转为仓库主页）
- **插件市场已安装条目新增内容查看**: 已安装插件按钮由禁用的「已安装」改为可点击的「查看」（**绿色高亮**，与「安装」默认蓝、「更新」橙色区分），点击弹出 MaskDialogBase 风格详情弹窗，展示该插件包含的组件清单 —— 🧩 技能、🔌 MCP、📁 命令、🤖 Agents、🔗 Hooks、🎨 主题（内容区可滚动，组件名可选中复制）；未安装仍为「安装」，有新版仍为「更新」
- **PluginRow 本地目录快捷打开**: 已安装插件条目新增 📁 文件夹按钮，点击在系统文件管理器中打开插件所在目录（仅已安装时可见，安装完成后自动出现）；单行渲染失败时不再中断整个批次，错误状态降级展示（160a709e）
- **MCPTools 占位符兜底展开**: 插件 `.mcp.json` 中 `command`/`args` 的 `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}` 占位符，运行时在 `MCPClientManager._connect_single` 真正拉起子进程前调用 `_resolve_plugin_paths()`，以 `config['_source']`（`.mcp.json` 路径）反推 plugin_root 解析为绝对路径 —— 防御旧进程或旧版打包产物残留字面量占位符导致 `python can't open file '...\${CLAUDE_PLUGIN_ROOT}\mcp\server.py'` 错误；已展开的绝对路径不受影响（幂等）。新增回归测试 `TestResolvePluginPaths`（db8d924e）
- **CardManager 三向容器共存**: LEFT/RIGHT/BOTTOM 三个容器同时启用并存，新增系统卡片可见性更新逻辑，按容器位置独立管理（fef27d20）
- **MCP 缓存失效机制**: `PluginManager.rescan_plugin()` / `rescan()` 在每次重扫后主动调用 `invalidate_mcp_cache()`；热重载处理器在刷新/断连前再兜底失效一次（直接以 `PluginManager` 取最新列表，不依赖卡片存活）。新增回归测试 `tests/test_plugin_manager_mcp_cache.py`

### 🐛 问题修复 (Bug Fixes)

- **MCP 事件循环死锁（服务经常启动不起来的主因）**: `MCPClientManager._disconnect_single` 在持有 `self._lock`（`threading.Lock`）的情况下 `await` 生命周期 Task。事件循环线程持锁挂起期间，其它协程或 UI 线程（3 秒轮询 `get_status()`）一旦 `with self._lock` 就会阻塞该线程，导致锁永远无法释放 —— 整个 MCP 事件循环死锁、设置页卡死。改为锁内只做摘取与状态标记，`await` 全部移到锁外；等待 Task 退出改用 `asyncio.wait`（不会把 `CancelledError` 抛给调用方）
- **MCP 多窗口连接踩踏**: 每个窗口 `_init_mcp_connections` 都会调一次 `connect_all_background`，而 `_connect_all` 开头无条件执行 `_disconnect_all()`，后启动的窗口会把前一个窗口刚连好的连接全部拆掉。改为增量同步：跳过已连接且配置未变的 server、只断开已移除/禁用的 server，并在 `connect_all_background` 增加全局去重（已有一轮进行中则跳过）
- **MCP 超时后子进程残留**: `_connect_single` 超时仅 `task.cancel()` 就返回，不等待回收，且失败记录不入 `_connections`，导致下次连接同名 server 时不会清理旧进程 —— 残留进程占住端口/文件锁使新进程起不来。改为超时后等待 Task 完全退出，并保留失败记录供下次连接前清理
- **MCP 子进程环境变量丢失**: stdio 连接直接把用户 `env` 传给 SDK，而 SDK 仅继承 `DEFAULT_INHERITED_ENV_VARS`（PATH/APPDATA 等十余个），丢掉 `HTTP_PROXY`/`HTTPS_PROXY`/`NODE_EXTRA_CA_CERTS`/npm 镜像等变量，导致 `npx`/`uvx` 拉包失败后超时。新增 `_build_stdio_env()` 显式继承完整父进程环境（过滤 shell 函数导出）；同时丢弃超过 Windows 单变量 32766 字符上限的超长变量（宿主注入的 `ACC_PRODUCT_CONFIG_V3` 等），否则 `subprocess.Popen` 会直接抛 `ValueError: the environment variable is longer than 32767 characters`，使 stdio 子进程创建失败、服务起不来
- **MCP 服务端 mcp 2.0 不兼容（MiniMax 启动即崩）**: `minimax-coding-plan-mcp` 0.0.4 用 `from mcp.server.fastmcp import FastMCP`，但其依赖只写下限 `mcp>=1.6.0` 未锁上界，uvx 拉到最新的 2.0.0 后该模块已被移除 → `ModuleNotFoundError` → 子进程启动即崩、stdio 管道关闭报 `Connection closed`。在 `.mcp.json` 的启动参数加 `--with "mcp<2"` 将 mcp 锁在 1.x（含 `fastmcp`），已对 system 默认与 user-custom/pre_bind 配置同步修改（其它 uvx 启动的 MCP server 若用旧 `fastmcp` API，遇到 mcp 2.0 会同样崩，需同样加 `--with "mcp<2"`）
- **MCP 热重载后列表行不刷新（计数更新、列表不更新）**: `_on_plugin_hot_reload` 仅当 `result['mcp']` 为真才调用 `MCPListSettingCard._refresh()`。但 `PluginManager.rescan_plugin` 在【每次】插件热重载时都会失效 MCP 缓存（`invalidate_mcp_cache`），MCP 列表头部的 `x/x` 计数由 3 秒定时器读取新缓存会自动更新，而列表行（仅由 `_refresh()` 重建）在触发重载的并非 `.mcp.json`（例如插件 Python 代码变更被归类到其它 component）时便残留旧数据。改为只要发生了插件重载（任一组件标志为真）就刷新一次 MCP 列表（仍尊重自触发抑制，避免开关时整卡闪烁）
- **MCP 热重载后列表仍不刷新（抑制标记卡死）**: 上一轮放宽 `result['mcp']` 触发条件后仍无效的根因是 `MCPListSettingCard._suppress_hot_reload` 是布尔标记——全局开关写入的是 `settings`（不触发插件热重载），导致标记永久停在 `True`，把后续所有热重载的列表刷新全部吞掉（现象：头部 `x/x` 计数更新、列表行不更新，因为计数由独立 3 秒定时器读取已失效的缓存）。改为带时间戳的自动过期抑制（窗口 3s > watchfiles 的 2s 防抖）：自触发刷新在窗口内仍被正确抑制，窗口过后自动失效，彻底避免卡死
- **MCP 开关整卡重建（性能）**: 开关 MCP 服务器/全局开关时，`serversChanged` 信号经 GlobalCardController 无条件触发 `MCPListSettingCard._refresh()` 全量重建（删行+重建+processEvents+高度重算），叠加连接结果回调与多窗口热重载广播对共享卡片的重复刷新，一次开关最多触发 3 次整卡重建。改为：开关操作仅做行级更新（`row.set_enabled`/`set_status`），连接结果仅刷状态灯，增删改在操作点自行 `_refresh()`，热重载 MCP 广播对全局唯一共享卡片只刷新一次；断开 `serversChanged → _on_mcp_servers_toggled` 全量刷新链路
- **MCP 编辑卡 http/sse headers 不拉伸**: 类型为 `http`/`sse` 时，headers 输入框原固定 `maxHeight=100` 且行不可拉伸。现改为该类型下 header 行 `setStretchFactor=1`、输入框 `verticalSizePolicy=Expanding`、取消 100px 上限，拉伸填满剩余纵向空间；切回 `stdio` 时恢复约束
- **MCP 编辑卡进入编辑默认 JSON 模式**: 编辑已有服务器时默认进入 JSON 模式（`_stack` 显示 JSON 页），因表单字段不易配置；新增服务器仍默认表单模式。同时修复切回表单模式时未重新调用 `_on_type_changed` 导致 http/sse 字段显隐错乱的既有 bug（切换后 `url`/`headers` 不显示或 `command`/`args` 残留可见）
- **MCP 编辑卡 stdio 服务器被误判为 sse**: 编辑一个同时带 `url` 字段的 stdio 服务器（模板/复制配置常见残留），切到表单后类型下拉框显示 `sse`。根因：`_build_json_from_data` 对 stdio 省略 `type` 但保留 `url`，而 `_normalize_server_data` 的自动识别规则 `elif "url" in data: type="sse"` 把带 url 的 stdio 误判成 sse。修复识别优先级：有 `command` 即判定为 `stdio`（优先于 `url`），其次 `--transport http/sse`、再次 `url`→`sse`、最后兜底 `stdio`
- **插件删除/服务器移除后已启动的 MCP 未断开**: 插件热重载删除插件或 `.mcp.json` 移除服务器后，子进程一直残留运行。新增 `MCPClientManager.disconnect_missing(valid_names)`，并在 `main_widget._on_plugin_hot_reload` 的 MCP 分支刷新列表后调用，断开所有不在「启用服务器列表」中的运行连接（后端删除分支已置 `result['mcp']=True` 以触发此分支）
- **插件市场 item 字体丢失系统字体**: `_retheme` 对 QPushButton 无条件追加 `font-family: '{ff}'`，上下文未提供字体家族（`ff` 为空）时产生 `font-family: ''` 空值，导致按钮/条目字体异常。改为仅当 `ff` 非空时才追加字体家族，否则保持系统默认字体
- **插件市场加载更多按钮跨筛选残留/重复插件**: 防御性修复 —— ① 单行渲染失败（异常市场数据，如 `source` 非 dict）不再中断整个批次，避免部分渲染后 `_rendered_count` 未推进导致后续批次从头重复渲染；② `_compute_homepage` 增加 `source` 类型校验；③ `_remove_load_more_button` 删除全部匹配按钮而非仅第一个；④ `_on_load_more` 增加越界防御，已全部加载时只移除按钮不重复渲染
- **chat-window 欢迎卡片缓存失效**: 项目 / 代理 / 会话变更时使欢迎卡片缓存失效，防止切换到不同上下文后仍展示旧项目/旧代理的欢迎卡片（配合 v0.4.9 的 `_welcome_card_cache` 生命周期管理）
- **OpenAIChatToolWindow 快捷键去重**: 命令重载时清除快捷方式缓存，防止重复注册导致快捷键触发多次
- **message-card 右键复制选中文本**: 修复右键点击消息卡片时复制全部内容的问题，改为仅复制用户选中的文本
- **CodeWebViewer 对话框处理增强**: 修复非遮罩对话框（无 mask）导致 WebView 被意外隐藏的问题，改进对话框显示/隐藏交互
- **TrayManager 最小化窗口状态恢复**: 修复 Windows 上最小化窗口状态恢复异常的问题（4dfc3aaa）

### 🔧 其他 (Chores & Build)

- **版本号升级**: config / installer / README / pyproject 同步更新至 v0.4.10
- **changelog 增量更新**: v0.4.10 changelog 因 re-release 与 bug 修复多次增补合并

## [v0.4.9] - 2026-07-31

自上一版本以来的变更 | 提交数：59 · 文件变更：187 · +6768/-5624 | 贡献者：dingma, mading

> 重点：**Tab 卡片系统全面重构** — 引入 `GlobalCardController` 统一管理全局卡片生命周期，新增 `TabManagerWindow` / `CardContainer` dock 模式与可调分割器比例；**内嵌卡片替代弹窗** —— file-undo、sub-agent 会话改为全局内嵌卡片；**diff-viewer 增强** —— 侧边栏折叠/窄屏自动折叠/默认视图改为 unified；**团队协作系统 (Team)** 全面升级 —— leader 强制首位、team mail 流式注入、`.teams/` 文件级结果存储、self-identity 步骤、成员状态汇总；**UI 插件行增强** —— 卡片位置右键菜单 + SVG 位置图标 + 插件选项帮助；**消息卡片性能 v2 优化** —— `reorganizeContent` 单次扫描 + 顺序哈希 diff，跳过简洁模式 think-block save/restore；**旧版账户服务 OAuth token 双入口收敛** —— 统一到 `_ensure_valid_token()`。

### ✨ 新功能 (New Features)

- **Tab/卡片系统重构** (`GlobalCardController` 上线): 全局卡片控制器统一管理 file-undo、diff-viewer、sub-agent、settings 等系统级卡片的生命周期（注册/显示/隐藏/销毁/缓存失效）；新增 `TabManagerWindow` / `CardContainer` dock 模式与可调分割器比例；`enable_tab_manager` / `panel_width` 等配置项接入；`TabPanel` 内嵌 UI 插件列表完全承担插件入口（旧 `UIPluginEdgeLauncher` 移除）；后台图片迁移到 `TabManagerWindow` 单例以优化多 Tab 性能
- **Tab 管理器增强**: 新增 icon-only 新标签按钮（紧凑模式）；标签标题管理与 UI 更新跨组件统一；侧边栏折叠状态同步；floating card container 新增 `full` 选项用于沉浸式展示
- **内嵌卡片替代弹窗**: `file-undo` 不再使用独立弹窗，改为 global card 内嵌显示并通过 diff viewer 切换；`sub-agent` 会话日志改为内嵌卡片实时刷新（替代 `SubAgentSessionDialog` 弹窗）
- **diff-viewer 折叠与视图优化**: view-bar 新增 `sidebar-toggle` 按钮（chevron 图标）手动折叠侧边栏；窗口宽度 <900px 时自动折叠且不覆盖用户手动选择；`generate_html_report` 默认视图由 `"split"` 改为 `"unified"`
- **团队协作 (Team) 全面升级**: 强制 leader 角色为团队模板首位；新增团队模板上下文管理并接入 session-start hook；成员会话启动增加 self-identity 步骤；成员结果强制写入 `.teams/` 目录；team mail 作为 hook 消息在流式期间注入（`_inject_team_mail_as_hook` + `_injected_team_mails` 跟踪 + 手动停止同步 + 流结束时固化）；成员状态展示包含任务摘要；`TeamManager` 新增 `get_running_tasks` 方法；`TeamManager` / `TeamTools` 增强成员状态上报与代码可读性
- **UI 插件行增强**: `ui-plugin-row` 新增右键菜单用于选择卡片位置（positionChanged 信号）；新增 SVG 位置图标并附 tooltip；插件管理支持 options 与帮助文档
- **使用统计卡片字体自适应**: 根据 context 设置动态调整 usage stats card 字体大小

### ♻️ 代码重构 (Refactoring)

- **团队协作机制重构**: 重构 team 模块并优化对话框层级管理（`refactor(team)`）
- **移除 UI 插件左侧边缘入口**: 彻底删除 `UIPluginEdgeLauncher` 及其辅助函数 `_find_edge_launchers` / `_hide_edge_launcher` / `_show_edge_launcher` / `_hide_shared_launcher`，移除 `main_widget.py` 中的导入/实例化/resizeEvent/主题刷新/热重载调用，插件入口完全由 `TabPanel` 内嵌 UI 插件列表承担

### ⚡ 性能优化 (Performance)

- **消息卡片 `reorganizeContent` 增量重排 v2**: 将原版 4 次独立 forEach 重复扫描合并为单次扫描；过期 think-block / tool-block 清理合并为单次遍历；引入"顺序哈希 diff"取代无脑 sort+appendChild（流式期间 ~80% updateContent 走快路径跳过 sort）。理论加速 1.4x~2.6x（按块数），长会话（100+ 块）卡顿显著改善
- **简洁模式跳过 `think-block` 展开状态 save/restore**: 简洁模式下 completed 思考块是 `think-compact` 纯文本行（无折叠），`expandedStates` Map 始终为空。短路 save/restore 两段 querySelectorAll + Map 操作；非简洁模式行为不变
- **Tab 管理器批量更新**: `TabManagerWindow` 新增窗口添加时的批量更新机制，减少布局开销

### 🐛 问题修复 (Bug Fixes)

- **chat-window 欢迎卡片生命周期**: `_hide_welcome_cards` 仅调用 `hide()` 而未 `removeWidget()`，导致多次显示/隐藏循环后布局中累积孤儿 widget；`_load_message_batch` 卡片提取循环改用逆序遍历避免索引漂移；显式跳过 `_is_welcome` 标记的卡片，防止被 `_cache_current_session_cards` 的 `deleteLater` 误删（欢迎卡片由 `_welcome_card_cache` 独立管理生命周期）
- **chat-window 欢迎卡片不刷新（点击新建 / 切换项目后）**: `_welcome_card_cache` 仅按 `_window_id` 缓存，但卡片内容依赖 `_current_project` / `_current_agent`；原唯一失效路径 `sip.isdeleted(cached)` 存在竞态——`_clear_chat_area` 之后 `QTimer.singleShot(0, _show_initial_welcome)` 可能在 `deleteLater` 实际执行前先触发，导致缓存命中返回旧卡片。新增 `_invalidate_welcome_card()` 显式失效辅助，在 `_create_new_session` 入口、`_on_project_selected`、`_on_agent_changed`、`_on_archived_session_deleted/renamed` 等变更点同步 pop 缓存 + `setParent(None)` + `deleteLater()`，消除竞态。同窗口内无变化的重复调用仍走缓存命中路径，性能优化保留
- **MaskDialog 遮罩穿透 webview 文字**: 提升 `ConfirmDialog` / `InfoDialog` 遮罩 alpha（76 → 180 / 140），避免暗色遮罩被 Chromium GPU 合成的代码块文字"透出"
- **message-card 紧凑模式流式滚动**: 防止 compact 模式下 tool-content 在流式输出时意外滚动到顶部
- **OpenAIChatToolWindow 压缩缓存**: 简化 `_compaction_cache_summary` 消息逻辑
- **团队邮件流式注入**: team mail 在流式期间未通过 hook 注入（Qt 事件循环调度延迟导致）；新增直接 `TeamManager` 检查解决；后续 revert 后再次以更准确方案修复
- **团队模板输出目录**: 修正 team template 文件创建的输出目录描述与实际行为不一致
- **message_card 事件过滤器**: 修正事件过滤器事件号（24→17、9→8）及信号（`destroyed` → `finished`）
- **persister JSON 死循环**: 格式化持久化内容避免单行 JSON 死循环
- **tab 命令带后缀不触发参数卡片**: 带 `-agent` / `-prompt` 后缀的命令名无法触发参数卡片（命令解析修正）
- **strip system-reminder wrapper**: 团队邮件与 subagent 消息中剥除 `system-reminder` 包装（防止其意外泄漏给模型）
- **team tools 权限检查**: 团队成员绕过所有权限检查（安全修复）
- **异常处理统一**: 多文件改用元组语法捕获多个异常，提升代码可读性和一致性
- **CommandCard 可见性同步**: 在 show/hide 事件中同步可见性状态，防止数据刷新问题
- **TrayManager / TabManagerWindow 注册**: 改进异常处理并确保 `TabManager` 引用正确注册
- **label styling 优化**: 统一标签样式与刷新逻辑，提升性能与一致性
- **CardContainer resize + CommandItem + SystemCardFrame**: 优化 resize 处理与动画性能，防止布局级联问题；精简 `CommandItemWidget` 标签样式应用以提升状态变更性能；细化 `SystemCardFrame` 样式刷新逻辑与布局处理
- **系统 UI 插件硬编码优化**: 清理 `app/widgets/` 内 UI 插件的硬编码内容

### 🔧 其他 (Chores & Build)

- **question-floating 主题色 token**: ruff format + 改用主题色 token（导航按钮颜色统一从主题读取）
- **global-card 占位符**: 为 file-undo diff 相关辅助方法新增占位签名

### 📚 文档 (Docs)

- **消息卡片紧凑模式性能优化说明**: 文档化 `reorganizeContent` v2 与 think-block save/restore 跳过的设计权衡

## [v0.4.8] - 2026-07-29

自上一版本以来的变更 | 提交数：115 · 文件变更：275 · +17684/-9501 | 贡献者：dingma, mading, martin98-afk

> 重点：**Tab 管理器全面重构** — 自定义标题栏、侧边栏折叠/展开、渐变玻璃风格、项目级图标感知、旧版账户服务 账户快捷入口；Hook 管理器并行执行；消息卡片渲染性能优化；异常处理元组语法一致性重构；窗口拖拽性能优化与卡顿分析器。

### ✨ 新功能 (New Features)

- **Tab 管理器全面重构**: 全新的 Tab 模式 UI —— 自定义标题栏（拖拽/最大化/恢复）、侧边栏折叠/展开动画（QVariantAnimation）、渐变玻璃风格面板（glow 指示器、渐变激活态）；品牌头部、新标签按钮、分割线、会话计数；标签分支信号（tabBranchRequested）、项目级图标感知（DPI 感知、颜色缓存、主题变更失效）；侧边栏折叠/展开同步（IconStripWidget）
- **Tab 管理器开关与环境集成**: LLM 设置页添加 Tab 管理器切换开关；系统托盘支持 Tab 模式（简化菜单、热键切换）；新增 `enable_tab_manager`、`panel_width` 等配置项；main.py 添加 Tab 模式启动路径；`_duplicate_window` 添加 Tab 模式分支
- **消息卡片性能优化**: 减少安全渲染间隔，使用异步 JavaScript 执行；缓存渲染 HTML，延迟移除字符计数；ElidedLabel 悬停时展示完整文本
- **Hook 管理器并行执行**: 实现 UI 线程安全的并行 Hook 执行机制；增强命令执行和环境变量处理，兼容第三方插件
- **主题刷新协调器**: 实现 ThemeRefreshCoordinator 优化主题管理和缓存刷新
- **FileTreeView 重构**: 将 FileTreeWidget 重构为 FileTreeView，增强模型和委托结构
- **UI 插件注册增强**: 新增 `system_card` 参数，支持更好的卡片管理
- **卡片容器智能展开**: showEvent 检测可见卡片时自动展开
- **Tab 管理器 resize 处理增强**: 优化 resize 事件处理和事件过滤，实现更流畅的 UI 体验
- **ChatBackend hook_states.json 变更检测**: 新增对 hook_states.json 文件的变更检测支持，提升 Hook 状态管理的实时性和可靠性
- **Tab 管理器窗口置顶功能**: TabManagerWindow 实现窗口置顶功能（基于配置开关），方便用户固定管理窗口
- **拖拽卡顿分析器 (Drag Stall Profiler)**: 实现窗口拖拽期间的 UI 卡顿检测与分析功能，优化 LSP/MCP 命令可用性检查机制，提升拖拽场景下的 UI 响应性能

### 🎨 样式改进 (Style)

- **文件树字体样式统一**: 更新文件树字体大小和样式，提升 UI 一致性
- **Tab 管理器标签区域视觉增强**: 为标签区域添加圆角边框和统一边距，提升细节质感

### 🐛 问题修复 (Bug Fixes)

- **Tab 管理器窗口稳定性增强**: 修复 macOS 隐藏适配（hide() 替代 close() 保留状态）；SIP 保护；QColor 解析、windowTitle 同步、任务栏标志修复；首次启动居中、保存/恢复位置限制到屏幕边界；销毁 title_bar 重建修复；拖拽性能诊断；主题刷新处理增强；流式/错误状态指示修正；标签图标缩放和主题变更刷新；EdgeLauncher 检测与保护；关闭时事件处理优化；分割器手柄宽度优化，在 relayout 时保留用户调整
- **代码查看器滚动修复**: 优化 CodeWebViewer 滚动事件处理，防止意外自动滚动
- **差异视图主题适配**: render_helpers 中差异分隔符颜色跟随主题切换
- **UI 插件处理增强**: 改进 TabPanel 和 TabManagerWindow 中问题状态指示
- **ConfigSyncService 全量手动同步修复**: 确保配置文件到内存的全量手动同步，绕过静默加载失败问题
- **Tab 管理器 Aero Snap 修复**: 在 showEvent 中重新应用 _enable_snap_layout 并清理原生拖拽状态，支持 Windows Aero Snap
- **ToolPopupDialog Aero Snap 支持**: 添加 nativeEvent 和 WS_THICKFRAME 实现 Windows Aero Snap 窗口吸附
- **ChatBackend 热重载修复**: 跳过未知组件目录外的插件变更，避免无效热重载
- **输入框高度抖动修复**: 调整底部输入框高度计算，添加 resize 消除回弹
- **ChatBackend 插件根目录删除卸载修复**: 修复插件根目录被删除时无法触发完整组件卸载的问题，提升插件生命周期管理可靠性
- **拖拽卡顿分析器默认禁用**: 默认关闭拖拽分析器，避免在非调试场景下产生意外性能影响
- **Tab 管理器拖拽检测增强 (nativeEvent)**: 使用原生 Windows 事件（WM_NCHITTEST/WM_MOVING）增强拖拽检测，提升拖拽期间性能表现
- **Tab 管理器拖拽处理与布局优化**: 优化拖拽处理和布局更新逻辑，防止拖拽窗口时 UI 阻塞
- **Tab 管理器窗口拖拽检测与性能优化**: 实现窗口拖拽检测与性能优化机制；FileTreeCard 拖放确认对话框增强；FileTreeView 外部拖放处理优化与自拖拽防护

### ♻️ 代码重构 (Refactoring)

- **异常处理语法统一**: 多处改用元组语法捕获多个异常，提升代码可读性和一致性（涉及 25+ 个文件）
- **LSP 集成重构**: 优化 CodeWebViewer 的 LSP 集成，提升性能
- **清理废弃规范**: 移除 Tab 面板渐变玻璃设计规范及相关测试文件
- **TabManagerWindow 标准窗口重构**: 切换到标准系统窗口以支持原生 Aero Snap，大幅精简代码（-743 行）

### ⚡ 性能优化 (Performance)

- **快照与保存性能优化**: O-01 token 单次扫描累加计算 + O-04 _content_hash_cache 线程安全改进，减少重复计算提升响应速度

### 📚 文档 (Docs)

- Tab 面板渐变玻璃设计实现计划与规范（含折叠功能）
- UI 插件列表实现计划与设计规范
- Tab 管理器设计规范更新与审查反馈

## [v0.4.7] - 2026-07-25

自上一版本以来的变更 | 提交数：16 · 文件变更：24 · +1543/-608 | 贡献者：dingma, mading

> 重点：实现 **旧版账户服务 OAuth Token 自动刷新机制**，access_token 过期后自动通过 refresh_token 续期，ConfigSync 全链路同步有效 token，不再因 token 过期导致 401 中断服务。

### ✨ 新功能 (New Features)

- **快捷键绑定同步与新窗口操作**: 重构快捷键绑定同步机制，确保命令管理器中的快捷键与系统注册保持同步；托盘菜单新增「新建窗口」「切换窗口」「新建对话」等窗口管理操作，提升多窗口场景的使用便捷性
- **ConfigSync Token 全链路同步**: 新增 `_sync_token()` 方法，在 _do_upload / _do_download / _initial_sync / _check_remote_file 四个入口统一同步有效 token，解决 ConfigSync 持有过期 token 导致 401 的问题
- **远程下载 Token 保护**: Settings 重载时保存当前刷新后的 token，防止远端旧配置覆盖本地刚刷新的 token
- **PlainTextViewer 最大高度约束**: 限制消息卡片中纯文本视图的最大高度，提升消息列表可用性
- **子智能体工具结果展示增强**: 改进 subagent_para / subagent_dag 工具结果的展示逻辑
- **配置同步增强**: 在加载过程中从文件到内存同步关键配置段，确保配置一致性

### 🐛 问题修复 (Bug Fixes)

- **子智能体/标题生成模型描述修复**: 内置命令重注册后重新应用模型描述，配置变更时自动刷新参数描述，强制刷新命令卡片详情视图，确保显示与实际配置同步
- **命令重载防抖**: 为命令重载实现防抖机制，避免冗余调用，提升系统响应性

### ♻️ 代码重构 (Refactoring)

- **分享卡片默认格式改为 JSON**: 将分享卡片默认导出格式从 Markdown 改为 JSON，提升数据结构完整性与后续处理兼容性

### ⚡ 性能优化 (Performance)

- **定时器与渲染优化**: 调整定时器间隔以减少冗余布局重算，合并渲染调用，动态重建托盘菜单，增强窗口标题同步功能

### 🔧 其他 (Chores & Build)

- **快捷键冲突检测**: ShortcutManagerCard 新增快捷键冲突检测与提示功能

## [v0.4.6] - 2026-07-24

自上一版本以来的变更 | 提交数：40 · 文件变更：38 · +3551/-722 | 贡献者：dingma, mading, martin98-afk

> 重点：包含 **旧版账户服务 账号绑定与 OAuth 集成**、**云配置同步服务**、**旧版账户服务 配置修复与同步增强**、**文件下载 QThread 重构**、**分享记录管理系统**，以及多项重大 bug 修复与 UI 优化。

### ✨ 新功能 (New Features)

- **云配置同步服务**: 实现云端配置同步引擎，支持自动启用、远程 SHA 缓存、用户自定义插件备份恢复、文件变更事件抑制
- **分享记录管理系统**: 基于 JSON 存储的分享记录管理，支持下载功能与记录增删改查
- **文件下载 QThread 重构**: 重构文件下载流程为 QThread+信号模式，提升 UI 响应性
- **后台导出线程**: 实现项目后台导出线程，防止导出时 UI 冻结；增加 ZIP 归档文件大小限制，防止重复导出
- **上下文压缩与工具块渲染**: 实现自动上下文压缩功能，增强工具块紧凑模式渲染
- **UI 性能优化**: 优化命令注册时机、延迟设置弹窗加载、默认主题从 fallout 改为 lumia
- **插件发现增强**: 确保用户自定义插件具有有效 manifest，能被 PluginManager 发现

### 🐛 问题修复 (Bug Fixes)

- **ConfigSyncService 增强**: 改进设置重载逻辑与批量变更处理，提升配置同步的健壮性；精简 message_card 相关冗余代码
- **ToolPermissionController 同步刷新**: 监听 Settings 变更，使配置同步后自动刷新工具权限列表，无需手动重启
- **配置变更检测修复**: 改进配置变更检测逻辑，更优雅地处理异常；确保旧监视线程正确清理，防止重复触发
- **用户自定义备份路径修复**: 修复用户自定义备份路径触发插件监视的问题，优化提取流程
- **下载处理优化**: 增强下载处理，防止内存泄漏并修复 URL 编码问题
- **QT_PLUGIN_PATH 冲突修复**: 修复 macOS 上与 Drifox.app 的 QT_PLUGIN_PATH 冲突
- **文档显示修复**: 修复 CodeWebViewer 文档高度计算与滚动行为，增强图表工具提示字体族支持

### ♻️ 代码重构 (Refactoring)


### 🔧 其他 (Chores & Build)

- 版本号更新至 v0.4.6

## [v0.4.5] - 2026-07-22

自上一版本以来的变更 | 提交数：55 · 文件变更：79 · +7210/-1211 | 贡献者：dingma, mading

> 重点：包含 **AnimatedStopButton 呼吸按钮组件**、**ShareHistory 分享历史功能**、自定义 Tooltip 系统、SubAgentCompact 高度重构、以及大量性能优化与修复。

### ✨ 新功能 (New Features)

- **AnimatedStopButton 呼吸按钮**: 集成到 BottomInputArea，支持呼吸缩放动画效果
- **ShareHistory 分享历史系统**: 新增分享历史插件、UI 组件与数据库集成，支持直接写入 sessions.db
- **ShareHistoryCard 增强**: 主题色管理、图标样式更新、InfoBar 复制确认提示，支持字体族
- **自定义 Tooltip 系统**: 全面替换原生 QToolTip 为自定义悬停 Tooltip，修复深色模式 Chromium 黑色提示框问题
- **流式渲染稳定性优化**: 流式内容防抖高度调整，减少 viewer 尺寸抖动
- **工具与思维块区域自动折叠**: 流式结束后自动折叠工具/思维区域，优化 UI 体验
- **思维块动态图标渲染**: 根据主题动态渲染思维块图标，改善视觉一致性
- **历史记录分页**: 历史卡片添加分页功能，提升性能
- **主题化图标标签**: 新增 ThemedIconLabel 支持自适应颜色，更新工具控制卡片图标
- **Overflow-anchor 属性支持**: 流式 dock 与代码 viewer 添加 overflow-anchor，提升布局稳定性
- **滚动条样式统一**: 模型选择器与项目选择器卡片刷新滚动条样式，适配主题
- **SendableTextEdit 高度优化**: 增加最大高度并调整内边距

### 🐛 问题修复 (Bug Fixes)

- **SubAgentCompact 高度重构**: 修复高度计算错误导致行被裁剪的问题，提取 `_calculate_total_height()`、优化布局失效链，增强动画处理
- **深色模式 Tooltip 修复**: 使用 CSS 自绘 Tooltip 替代 HTML title，避免 Chromium 黑色提示框
- **SendStopButton 颜色修复**: 禁用状态使用 50% 透明度而非 QIcon.Disabled；统一使用纯黑/白图标；修复 QPainter 兼容性
- **禁用状态视觉修复**: 保持金色渐变背景仅调暗图标、使用 CAPSULE_BG 替代 TOOLBAR_BG、统一 40% 整体透明度
- **呼吸方块尺寸调整**: 基础尺寸 20→17，振幅 0.12→0.10
- **工具分隔符提示**: 默认启用浅色模式并添加 Tooltip
- **QPushButton 兼容性**: Tooltip 过滤器添加 HoverEnter/HoverLeave 事件处理

### ♻️ 代码重构 (Refactoring)

- 提取 SubAgentCompact 高度计算方法，提升常量定义
- 消除发送按钮 resize 事件防抖定时器
- 统一 SendStopButton 替代双按钮方案
- 重构子智能体组件与图标结构
- 分离分享历史记录处理逻辑，直接写入 sessions.db

### ⚡ 性能优化 (Performance)

- **增量内存优化**: 增量式会话保存，指纹去重，减少冗余消息拷贝
- **差异渲染**: 仅在自然边界执行完整 HTML 渲染
- **MCP 超时缩短**: 工具调用超时从 120s 降至 60s
- **清理死代码**: 移除 `_accumulated_content` 属性（内容已由 MessageCard 追踪）
- **图标与字号缓存**: 缓存图标前缀与字号，减少重复计算

### 📚 文档 (Documentation)

- 停止按钮呼吸效果设计说明 Spec

### 🔧 其他 (Chores & Build)

- 版本号更新至 v0.4.5
- 集成完整性验证
- 新增并更新 SVG 图标资源

## [v0.4.4] - 2026-07-21

自上一版本以来的变更 | 提交数：36 · 文件变更：20 · +2278/-307 | 贡献者：dingma (8), mading (28)

> 重点：包含 **codegraph-py v1.4.0 升级**、项目导入导出能力，以及消息卡片流式渲染与思维块处理优化。

### ✨ 新功能 (New Features)

- **CodeGraph 能力升级**: 同步 codegraph-py v1.3.5、v1.3.7 与 v1.4.0，支持批量探索、子串匹配、可见性过滤、大小写敏感搜索与风险排序，并增强文件摘要处理
- **项目导入/导出系统**: ZIP 归档打包导出、拖放支持 .drifox_project 文件、导入/导出对话框与背景下载功能
- **项目根目录恢复处理**: 文件恢复时根目录路径处理优化
- **历史记录限制提升至 500**: 与 SQLite 懒加载保持一致性，优化会话处理
- **紧凑模式思维块渲染优化**: 思维块以纯文本行渲染，消除闪烁问题
- **工具内容自动滚动与渲染修复**: 历史会话工具内容渲染与自动滚动行为实现
- **工具内容管理优化**: 清理过期 think-blocks、保证时间顺序
- **SubAgent 任务清理**: 新增 `cancel_all` 方法，在窗口关闭时清理运行中的任务
- **SubAgentCompactFloatingWidget 增强**: 布局计算与滚动行为适配动态内容高度

### 🐛 问题修复 (Bug Fixes)

- **流式工具块自动展开**: 添加新流式工具时自动展开工具区域
- **工具区域 UI 调整**: 简化标题移除动态计数、描述清晰化、紧凑模式增强
- **None 类型与 Markdown 渲染修复**: kind 解析处理 None 类型、紧凑模式适配
- **Skill 解析与命令缓存修复**: 改进技能名称解析与命令处理缓存失效逻辑
- **CodeGraph 同步稳定性**: 将同步冷却时间提升至 30 秒，并修复升级后的文件摘要处理
- **Body 滚动修复**: 添加 overflow-y:auto、移除 max-height 滚动定位问题
- **流式工具块超时移除**: 移除 30s 自动超时限制
- **思维块闪烁与流式处理修复**: 延迟 _thinking_finalized 重置、block-key 一致性、闭合标签管理与内容吞咽修复
- **消息卡片工具调用修复**: 异常处理语法统一并改进工具调用处理
- **消息卡片思维状态修复**: 修复 `<think>` 标签模型思考状态闪烁与工具块在简洁模式下残留问题

### ⚡ 性能优化 (Performance)

- **消息卡片增量渲染**: 工具结果缓存增量 Markdown 构建，减少全量重绘
- **流式文本高度报告优化**: `_append_text_incremental` 改用防抖高度报告，减少布局抖动

### 🔧 其他 (Chores & Build)

- 版本号更新至 v0.4.4

## [v0.4.3] - 2026-07-20

自上一版本以来的变更 | 提交数：54 · 文件变更：73 · +6764/-3362 | 贡献者：dingma, mading

> 重点：包含 **21 个新功能**、**15 个问题修复**、**4 次性能优化**、**4 项样式改进**、**3 项测试增强**、**2 项重构**。

### ✨ 新功能 (New Features)

- **插件市场全量重构**: 集成 Claude Code 插件市场协议，支持多源聚合；新增筛选标签（全部/已安装/未安装/待更新）、刷新按钮（跳过缓存）、加载更多（每次 30 个）、全局搜索；安装/更新/失败时推送 InfoBar 通知；自动识别 GitHub URL 并转换为 github 源；支持相对路径源通过仓库克隆；市场名自动取路径末段，附带链接跳转按钮；防止重复条目
- **文件树组件 (FileTree)**: 异步目录扫描、拖拽式文件树小部件、目录变更监听器，侧边栏文件管理全链路
- **通用对话框统一 (MaskDialogBase)**: 为 PluginManagerCard、Dialogs 等组件提供主题感知的统一弹出对话框，支持确认/信息/自定义场景
- **消息卡片增强 (MessageCard)**: 思考块 UI 增加图标与状态指示，提升可视性
- **Shortcut Manager 增强**: 命令文件处理支持 Windows 兼容路径，系统级快捷键注册与内存释放功能
- **分享卡片 (ShareCardContent)**: 保存文件后支持打开所在文件夹并选中文件
- **插件管理器卡片 (PluginManagerCard)**: 实现主题感知的确认对话框
- **FileTreeWidget**: 新增主题色解析，统一对话框样式集成
- **Agent 身份注入增强**: 钩子中优化身份信息输出格式
- **缓存管理组件**: 新增 UI 组件支持缓存管理与对话样式设置
- **插件市场搜索增强 (Marketplace Search)**: 搜索框接入 300ms 防抖与缓存机制，避免每敲一个字就全量重建；打开卡片时自动清理旧搜索状态与防抖定时器；`_compute_tags` 升级为支持 `categories` / `category` / `keywords` 三字段去重合并，补齐单数 `category` 字段
- **插件行尺寸与滚动布局改进 (Plugin Row Layout)**: `_PluginRow` 设置最小宽度为 0 + `QSizePolicy.Ignored` 横向策略，让插件行在搜索与刷新时能更合理地参与流式布局与滚动区收缩

### 🐛 问题修复 (Bug Fixes)

- **Backend 插件发现修复**: `_try_identify_new_plugins` 现在返回所有新插件而非仅第一个
- **UI 插件边缘启动器**: 打开菜单前刷新插件列表，确保数据显示最新
- **Marketplace 多处修复**: 刷新按钮跳过全部缓存；恢复按钮样式、用 QFont 替代 QSS；字号调整至 13px；交换刷新/关闭按钮顺序；移除 ThreadPoolExecutor，改用延迟刷新 + processEvents 防止 UI 阻塞；将 tab 栏移至标题下方、改用 Pivot 替代 SegmentedToggleToolWidget；修复重复市场条目问题；静默验证错误并在 UI 显示添加反馈
- **MainWidget**: MCP 编辑卡片高度模式改为 content
- **主窗口（main）**: 属性装饰器格式调整；`ui_plugin_edge_launcher` 启用半透明背景并记录卡片信息
- **测试体系重构**: conftest.py 修复 Qt 静默初始化失败（`QT_VERSION` → `QT_VERSION_STR`）；UIPluginRegistry 重置兼容性；QMessageBox → ConfirmDialog AST 适配；main_widget 冒烟测试

### ⚡ 性能优化 (Performance)

- **Marketplace 批量渲染**: 每次渲染 30 个插件、移除 hover QSS，并行拉取所有源 + 缓存复用
- **CodeWebViewer**: 增量文本渲染优化，减少 JS bridge 开销
- **消息卡片**: 工具结果缓存增量 Markdown 构建，减少全量重绘

### 🎨 样式改进 (Style)

- **Marketplace 按钮**: 统一 install/update 按钮上下文字号，13px 基准
- **Marketplace 行字号**: 市场行标题升至 18px、副标题 14px

### ♻️ 代码重构 (Refactoring)

- **UIPluginRegistry.reset() 隔离**: 重置后重新 `get_instance()` 保证测试隔离性

### 🔧 其他 (Chores & Build)

- **测试归档**: 已删除的 Cron 子系统测试模块以 `pytest.skip` 归档保留，备未来复用
- **陈旧断言修复**: `test_default_opencode_provider` 中模型列表字段断言改为存在性检测
- **Agent 冒烟测试**: 为 Agent 数据类、PermissionResolver、AgentManager 单例添加 93 个冒烟用例

## [v0.4.2] - 2026-07-18

自上一版本以来的变更 | 提交数：49 · 文件变更：82 · +6362/-1046 | 贡献者：dingma (30), mading (20), DriFox Dev (2)

> 重点：包含 **19 个问题修复**、**23 个新功能**、**4 次重构**、**2 篇设计文档**、**1 项清理**。

### ✨ 新功能 (New Features)

- **插件图标体系**: 为系统插件添加 SVG 图标，新增 `PluginIconWidget`，统一插件市场 / 插件管理器 / 边缘启动器菜单展示
- **Shortcut Manager 插件**: 系统级快捷键管理 UI，支持命令与技能管理，含图标与卡片 UI
- **UI 插件 — 左侧边缘启动器**: 独立窗口模式、位置追踪与可见性管理优化
- **工具流预览动画增强**: 渐变背景动画 + 旋转提示文字 + 左→右渐变扫描
- **Buddy 多模态生成客户端**: 支持视频 / 图片 / 3D 模型
- **OpenCode Zen 免费模型**: 跨多家 provider 异步拉取与自动刷新
- **通用对话框统一**: 用 `ConfirmDialog` / `InfoDialog` 替换原生 QMessageBox
- **Plugin Creator 文档集**: components / manifest / publishing / testing / troubleshooting / workflow 全套文档
- **Shortcut Manager 命令参数保留**: 在快捷键执行时保留原命令参数

### 🐛 问题修复 (Bug Fixes)

- **流式思考 / 工具执行 UI**: 修复 spinner SVG 误清除、移除黄色背景、保留工具块 DOM 位置、精确化 think tip 选择器、新增旋转提示
- **历史会话延迟加载**: 优化卡片渲染性能
- **托盘热键**: `toggle-window` 改用 `RegisterHotKey` 并自动回退 keyboard
- **主题管理**: 插件主题提前加载、重启后主题保持、防止未初始化前主题重载、刷新逻辑优化
- **边缘启动器**: 位置追踪与可见性管理、菜单间距 / 边距 / 图标尺寸调整、移除无效 `QMenu.setIconSize`、禁用左边缘 resize
- **技能检索**: 支持文件夹名匹配，提升插件发现准确率
- **插件管理器图标**: 重设计为 2x2 模块网格风格
- **InfoBar**: 位置改为 `TOP_RIGHT`，错误降级为 `Warning`
- **CodeWebViewer 缓存清理**: 修复缓存清理后消息内容获取失败
- **README 图片格式**: 修正支持图片格式，更新版本一致性文档

### ♻️ 代码重构 (Refactoring)

- **model_capabilities / models_dev_sync**: 移除写死的免费模型 capability，改为基于 models.dev 动态继承
- **ShortcutManagerCard**: UI 代码清理与一致性优化（双 commit 合并）
- **导入与延迟加载**: 减少模块加载开销

### 🎨 样式改进 (Style)

- **message_card**: 调整 think block 字体大小，提升可读性

### 📚 文档 (Documentation)

- **插件图标支持设计文档**
- **UI 插件边缘启动器设计文档**

### 🔧 其他 (Chores & Build)

- 删除已废弃的 `buddy-cloud.py` 脚本
- 删除过时的 UI 插件边缘启动器设计文档

## [v0.4.1] - 2026-07-16

自上一版本以来的变更 | 提交数：13 · 文件变更：7 · +428/-208 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **历史会话记录按索引安全检索**: 实现通过索引安全获取历史会话记录的功能，增强数据访问的便捷性与健壮性
- **截图工具结果添加视觉提示**: 为截图工具结果添加可视化提示，防止重复截图循环（后经重构改为 hook 注入模式）

### 🐛 问题修复 (Bug Fixes)

- **视觉内容注入机制重构**: 将截图工具结果提示重构为通过 hook 模式注入视觉内容，避免无限工具循环；添加 `_hook_event` 标记防止 UI 渲染注入消息；同步 `_current_session_messages` 以匹配 hook 持久化模式；为工具结果添加非视觉声明，防止模型对图像读取/截图产生幻觉
- **Hook 消息确认规则增强**: 补充系统提醒确认规则，防止 hook 消息被误判为用户输入，确保 agent 等待用户真实响应
- **会话切换 sentinel 保护**: 实现会话切换哨兵机制，防止会话间消息内容互相覆盖
- **视觉注入文本包裹优化**: 将视觉注入文本包裹在 system-reminder 标签中，保持上下文一致性
- **图片体积自动压缩防止 API 400**: 为 `screenshot`/`read` 工具结果注入和用户图片附件添加 >5MB 自动压缩（基于 PyQt5 QImage 等比缩小 + JPEG quality=85），避免 4K 截图因 base64 过大导致 API "media exceeds size limit" 错误，解决 PyInstaller 打包后因 PIL 缺失 PNG 略大而更容易触发的问题

### ♻️ 代码重构 (Refactoring)

- **移除截图工具结果视觉提示**: 清理旧的截图工具结果视觉提示代码，为后续 hook 注入模式做准备

### 🎨 样式改进 (Style)

- **视觉注入文本标签包装**: 将视觉注入文本用 system-reminder 标签包裹，提升系统消息的可辨识性

## [v0.4.0] - 2026-07-16

自上一版本以来的变更 | 提交数：19 · 文件变更：48 · +1492/-435 | 贡献者：mading

### ✨ 新功能 (New Features)

- **models.dev 同步与动态模型能力集成**: 实现 models.dev 平台同步机制，支持动态模型能力（capabilities）的自动获取与集成，增强多平台模型兼容性
- **OpenCode Go 增强与代码格式化**: 增强 provider 对 OpenCode Go 的支持，同时改进代码格式化输出效果
- **默认 OpenCode 免费 Provider 自动注入**: 新增默认 OpenCode 免费 provider，对所有用户自动注入，并限制仅开放 4 个免费模型
- **模型参数按 Provider 隔离**: 实现模型参数按 provider 独立管理，增强多 provider 场景下的配置隔离性与灵活性
- **模型能力处理增强与 thinking 字段一致性**: 增强模型 capabilities 处理逻辑，确保 thinking 相关字段在不同模型间的一致表现
- **模型选择器信息增强**: 为模型项添加能力 emoji 图标、模型描述信息和增强 tooltip，显著提升选模型时的信息密度与直观性

### 🐛 问题修复 (Bug Fixes)

- **单实例检查修复**: 修复主应用流程中单实例检查的逻辑问题，确保多开窗口按预期运行
- **工具 Schema 5s TTL 缓存**: 为 `get_builtin_tools_schema` 添加 5 秒 TTL 缓存，减少重复构建开销；将 MCP 注入日志降级为 debug 级别，减少日志噪声
- **CardManager 撤销操作缓存清空修复**: 修复撤销操作时 CardManager 状态处理不当导致缓存被意外清空的问题
- **默认 OpenCode Provider 用户删除后重建**: 修复用户删除默认 OpenCode 免费 provider 后未正确重建，再次创建时出现竞态条件的问题
- **LLM 默认字体族优化**: 将默认 LLM 字体族依次更新为微软雅黑和楷体，优化中文显示效果

### ⚡ 性能优化 (Performance)

- **非关键插件与 WebEngine 延迟初始化**: 将非关键插件初始化、共享 WebEngine Profile 设置延迟至主窗口显示后，显著提升 UI 启动响应速度
- **get_tool_counts 延迟导入**: 延迟导入 `get_tool_counts` 函数调用，减少模块加载阶段的初始化开销

### ♻️ 代码重构 (Refactoring)

- **多处代码结构可读性优化**: 重构多处代码结构，提升整体可读性与可维护性

### 🔧 其他 (Chores & Build)

- 版本号更新至 v0.4.0，同步更新 pyproject.toml、配置文件和安装脚本

## [v0.3.11] - 2026-07-15

自上一版本以来的变更 | 提交数：23 · 文件变更：31 · +2805/-2472 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **后台线程加载余额与 URL 导入**: 将余额获取与 URL 导入操作移至后台线程，避免阻塞 UI 主线程，显著提升界面响应流畅度
- **Gemini 模型 thought_signature 支持**: 增强 Gemini 模型消息处理，兼容 thought_signature 字段，提升多模型兼容性
- **会话脏标记机制**: 引入会话脏标记（dirty flag），仅在内容变更时持久化消息，避免冗余保存操作
- **重型卡片内容延迟加载**: 对重型卡片内容实施延迟加载策略，优化初始窗口显示速度
- **UI 插件延迟加载与浮动组件回流优化**: 实现 UI 插件懒加载，并优化 SubAgentCompactFloatingWidget 回流处理，提升布局准确性
- **性能日志与 Token 跟踪增强**: UI 消息处理及上下文构建增加性能日志；SubAgentExecutor 及相关组件增强 Token 跟踪与上下文用量显示
- **实时日志流与任务统计增强**: SubAgentSessionDialog 增加实时日志流（logs_provider），并补充任务统计信息与日志渲染优化

### 🐛 问题修复 (Bug Fixes)

- **日志过滤增强**: 优化 SubAgentSessionDialog 日志过滤逻辑，跳过空的 ai_response/thinking 条目，减少无效展示
- **字体兼容性修复**: 更新 SubAgentSessionDialog 字体处理方式，提升跨平台兼容性
- **会话摘要背景色修正**: 更新会话摘要背景色，统一使用实时标签样式
- **SubAgentSessionDialog 布局重构**: 重构对话框布局，新增侧边栏导航与内容分区，提升使用体验
- **移除过期记忆文件并修复命令崩溃**: 删除过期 memory 文件，修复 toggle-window 命令偶发崩溃与内容差异问题
- **托盘 toggle-window 快捷键修复**: 修复托盘 toggle-window 快捷键间歇性失效问题，增加热键健康检查与 QShortcut 回退机制
- **搜索引擎切换 Tavily + TinyFish**: 因 DuckDuckGo 搜索引擎失效，全面切换至 Tavily（主要）+ TinyFish（备用）双搜索引擎，重写 web_tools 搜索逻辑，更新配置项与使用文档

### ♻️ 代码重构 (Refactoring)

- **移除 tooltip 阴影效果**: 移除 QGraphicsDropShadowEffect，防止分层窗口上的渲染异常
- **移除冗余计时代码**: 清理 context builder、UI engine 和 main widget 中已不再使用的计时逻辑

### 🔧 其他 (Chores & Build)

- **清理废弃文件**: 移除过期的 app_line_counts.txt 和工作记忆文件
- **代码结构优化**: 重构多处代码结构，提升可读性与可维护性

### 📚 文档 (Docs)

- **性能优化实施方案**: 新增完整的性能优化实施计划文档，涵盖 P0/P1/P2 共 10 项优化任务

### 🔧 其他 (Chores & Build)

- 版本号更新至 v0.3.11，同步更新 pyproject.toml、配置文件和安装脚本

## [v0.3.10] - 2026-07-15

> 本版本为 v0.3.9 重大 bug 修复版。补入 v0.3.9 标签之后遗漏的 3 个修复 commit：导入功能重构、PyInstaller 路径处理优化、命令卡片 tooltip 短文本裁切修复。

自上一版本以来的变更 | 提交数：3 · 文件变更：11 · +456/-135 | 贡献者：mading

### 🐛 问题修复 (Bug Fixes)

- **PyInstaller 路径处理与 Git 超时配置优化**: 改进 `PyInstaller` 打包路径处理逻辑，修正打包后资源定位问题；同步调整 Git 相关超时设置，避免长时间无响应阻塞
- **导入功能增强（专用对话框与 tooltip 支持）**: 引入专用导入对话框替换原有简易流程，配合 tooltip 提示提升用户操作引导；同步支持更完整的导入预览与确认步骤
- **command_card tooltip 短文本底部 1/3 裁切修复**: 修复 `command_card` 中 tooltip 在显示短文本时底部 1/3 区域被裁切的问题，改用 `math.ceil` 计算并增加 4px 安全边距，确保不同长度文本均能完整显示

## [v0.3.9] - 2026-07-15

> 本版本为重新发布，**补入 v0.3.9 标签之后遗漏的 6 个修复 commit**（命令处理增强、命令安全加固、Windows PATHEXT 回退、diff 回退机制、provider 配置优化、变量使用修正）及后续 1 个模型标签点击修复。

自上一版本以来的变更 | 提交数：30 · 文件变更：29 · +1996/-1560 | 贡献者：dingma

### ✨ 新功能 (New Features)

- **消息处理用户文本指纹识别**: 增强消息处理流程，基于用户文本生成指纹用于 worker 身份识别，便于会话回溯与调试定位
- **toggle-window 与 clear 命令及快捷键**: 新增 `toggle-window`（隐藏/显示主窗口）与 `clear`（清空当前会话）两条内置命令及其快捷键支持，同步更新对应的命令说明文档
- **命令处理与快捷键管理增强**: 新增用户自定义 function 命令的 Python 处理器检查逻辑（`_has_command_handler`），无处理器时回退到在输入框插入 `/command` 文本，与命令卡片选中行为一致；改进快捷键读取机制，优先使用 `CommandManager` 中注册的快捷键，回退到系统命令文件；统一多模块异常处理风格

### 🐛 问题修复 (Bug Fixes)

- **卡片宽度同步循环依赖优化**: 重构 `main_widget` 与 `message_card` 在窗口 resize 时的宽度同步逻辑，避免信号相互触发导致的循环依赖问题，提升大窗口拖动时的稳定性
- **toggle-window 命令启动崩溃与全局热键支持**: 解决注册 `toggle-window` 命令后应用启动时偶发的崩溃问题，并实现全局热键注册以支持系统级快捷键唤起主窗口
- **MessageCard 用户头像与标题本地化**: 将 `MessageCard` 中硬编码的用户头像与标题替换为本地化文本，匹配界面整体语言切换
- **check_update 静默模式与用户反馈**: 重构 `update_checker` 的 `check_update` 方法以支持静默模式，优化检查过程中的用户反馈提示；同步精简 `CardManager` 中的冗余调用
- **布局边距与命令卡片对齐优化**: 调整 `OpenAIChatToolWindow`、`CardContainer`、`bottom_input_area` 的布局边距以改进整体间距；将命令卡片标签对齐到顶部避免不均匀的内边距；新增 `CardManager` 方法支持跨容器隐藏非系统卡片
- **command_card tooltip 首次显示延迟**: 修复 `command_card` 中 tooltip 在首次显示时的位置延迟问题，提升交互即时感
- **Windows 命令找不到自动回退 cmd /c**: `command_safety.run_safe` 在 Windows 上找不到可执行文件时自动回退到 `cmd /c` 包装，支持 PATHEXT 扩展名解析（如 `pip → pip.exe`、`tsc → tsc.cmd`），解决 `shell=False` 模式下的 PATH 查找问题
- **Windows Shell 元字符正则增强**: 修正 `WINDOWS_SHELL_META` 正则匹配逻辑，正确处理 Windows 路径分隔符 `` 与字面 `^`，避免路径误判
- **command_safety 字符串风格与内置命令列表统一**: `command_safety` 模块统一使用双引号字符串风格（替换单引号）；扩展 Windows Shell 内置命令列表，覆盖 cmd.exe 内置命令全集
- **diff 生成会话消息回退机制**: 实现从会话消息生成 diff 的回退路径，当工具调用结果不可用时仍能生成可读 diff；同步新增 `app.tools` 模块相关 diff 生成入口
- **provider 配置处理与消息卡片交互优化**: 增强 `main_widget` 中 provider 配置的处理逻辑；改进 `tool_popup`、`terminal_tools`、`message_card` 等模块的交互流程，提升多 provider 切换与命令触发场景下的稳定性
- **BackgroundTaskManager 命令编码变量修正**: 修正 `BackgroundTaskManager` 中命令编码相关的变量使用，避免编码错误引发的隐性 bug
- **模型标签点击使用 config_id 而非 provider_name**: 修复 `message_card` 中模型标签点击事件使用 `provider_name` 而非 `config_id` 的问题，确保在多配置场景下正确切换模型

### ♻️ 代码重构 (Refactoring)

- **浮动 tooltip 独立窗口化**: 将命令卡片中的浮动 tooltip 重构为独立窗口实现，统一布局与可见性管理逻辑，便于跨组件复用
- **ToolPopupDialog 平滑淡入动画**: 在 `ToolPopupDialog` 中引入 `QGraphicsOpacityEffect` 实现更平滑的渐隐淡入动画效果，替换原有硬切换过渡

## [v0.3.8] - 2026-07-13

自上一版本以来的变更 | 提交数：6 · 文件变更：18 · +239/-147 | 贡献者：dingma

> 本版本为重新发布，修复了上一版 v0.3.8 之后发现的问题并补入性能与重构改进。

### 🐛 问题修复 (Bug Fixes)

- **message_card 正则匹配灾难性回溯修复**: 修复 `message_card` 中部分正则模式因使用 `.*+DOTALL` 而吞掉整行文本的问题，避免当用户消息包含 `<system-reminder>` 时出现卡片解析灾难性损坏
- **JSON 序列化兼容性与可读性修复**: 切换 JSON 序列化选项为 `OPT_SORT_KEYS` 并解码为 UTF-8，提升跨平台序列化稳定性与可读性

### ⚡ 性能优化 (Performance)

- **Token 估算缓存性能优化**: 优化 `token_estimator` 的 token 缓存实现，减少重复计算开销并提升统计清晰度，同步调整 `main.py` 调用入口

### ♻️ 代码重构 (Refactoring)

- **核心代码结构可读性优化**: 重构 `message_content`、`token_estimator`、`chat_worker` 等核心模块代码结构，提升可读性与可维护性
- **锁屏远程与本地服务 API 入口整理**: 简化 `lock_screen_remote` 与 `local_service/api_server` 入口逻辑，统一调用风格
- **ProviderIconWidget 绘制逻辑简化**: 精简 `ProviderIconWidget` 的 `paintEvent` 实现，统一多个 SVG 图标尺寸规格，提升跨图标视觉一致性

### 🔧 其他 (Chores & Build)

- 更新版本号至 v0.3.8

## [v0.3.7] - 2026-07-13

自上一版本以来的变更 | 提交数：13 · 文件变更：106 · +6653/-758 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **浅色主题与图标资源**: 新增浅色主题（light theme）及对应图标资源，统一多个主题配色提升整体观感一致性，并同步刷新主题相关配置
- **主题管理与样式刷新机制全面优化**: 细化主题管理 UI 刷新逻辑、增加变更类型检测；优化组件树遍历与主题处理性能，增强样式刷新对主题切换的响应；统一 tooltip 字号管理并在主题变更时同步刷新
- **主题感知组件样式与代码高亮增强**: 多种组件（卡片、设置、tooltip 等）实现主题感知样式；增强 Pygments 语法高亮在多主题下的视觉一致性
- **会话上下文使用追踪增强**: 为 `ChatSession` 新增 `last_api_message_count` 与 `last_api_prompt_tokens` 字段，并实现模型 token 比率计算，强化上下文用量与 API 使用情况的追踪能力

### 🐛 问题修复 (Bug Fixes)

- **message_card 主题适配修复**: 修复 `message_card` 背景色透明度未跟随系统透明度变化、代码框按钮图标在浅色主题下显示异常的问题

### 🔧 其他 (Chores & Build)

- 更新版本号至 v0.3.7

## [v0.3.6] - 2026-07-12

自上一版本以来的变更 | 提交数：11 · 文件变更：18 · +669/-188 | 贡献者：dingma

### ✨ 新功能 (New Features)

- **上下文用量统计增强**: 当 API 未返回 usage 时，使用本地上下文计数补全消息 token 用量，确保上下文圆环和消息卡片中的统计保持准确；新增缺失 usage 场景的回归测试
- **历史问题计数提示优化**: 为用户问题数量增加 InfoBadge，并在新建会话和输入用户消息时正确更新可见性；同步优化相关 tooltip 样式与上下文用量展示
- **Hook Token 追踪与上下文用量堆叠图优化**: UIEngine 新增 hook token 追踪，并在上下文用量 Tooltip 的堆叠柱状图末尾显示占比百分比
- **跨组件 Token 显示同步**: UIEngine、ChatWorker 与主窗口三组件的 token 显示统一同步，避免多处 UI 数字不一致并增强上下文处理

### 🐛 问题修复 (Bug Fixes)

- **工具运行折叠框状态修复**: 修复工具调用与工具结果写入不同消息卡片时，运行折叠框偶尔无法转为完成态并持续累积的问题；通过 `tool_call_id` 关联所属卡片，并增加完成态恢复兜底与回归测试
- **上下文圆环 token 防闪现修复**: 修复刷新上下文圆环时，因 `session.messages` 还未包含本轮新增消息（陈旧）而闪现异常小值的问题；以 worker 实时 token 量为下限兜底
- **重载卡片 token 与上下文圆环同步**: 重载历史会话时，卡片底部 token 直接复用上下文圆环快照的 `used_tokens`（同一来源），避免基于 worker 估算导致显示远小于真实占用

### ♻️ 代码重构 (Refactoring)

- **Lock Screen Remote 移除命令注册**: 移除 `register_command_handler` 与 `/lock-remote` 命令注册路径，统一由设置 UI 控制开关；同步清理 `app/core/system/__init__.py` 的导出与 `main_widget.py` 的调用点
- **代码注释精简化**: 锁屏远程相关注释与单例/命令注册章节标题更新，可读性提升

### 🔧 其他 (Chores & Build)

- 更新版本号至 v0.3.6

## [v0.3.5] - 2026-07-11

自上一版本以来的变更 | 提交数：17 · 文件变更：25 · +1199/-744 | 贡献者：dingma, mading

### 🐛 问题修复 (Bug Fixes)

- **网关与聊天工作者修复**: 修复 Stop hook 续命后 full_response 丢失与 llm_config 未定义问题；为 `_prev_stophook_response` 初始化并简化三元运算，code-review 跟进增强稳定性
- **卡片滚轮竞态闪烁修复**: 解决流式输出期间 `_suppressScrollEvent=false` 同步解除但 Chromium scroll 事件异步派发引起的"卡顶部"闪烁问题；在所有 auto-scroll 入口打 `_autoScrollTime = performance.now()` 时间戳，scroll 事件回调增加 50ms 时间窗检查
- **工具流式预览增强**: tool streaming preview 实时显示字符数与文件路径提取；改为自然语言描述提升可读性
- **AGENTS.md 偶发清空修复**: `MemoryManagerCore.save_project_note` 增加空内容/纯空白保护，阻止 UI 编辑器全选删除后 300ms 防抖自动保存意外清空已有内容
- **空 AGENTS.md 恢复处理**: `read_project_notes` hook 增加 0 字节 → 恢复 INITIAL_TEMPLATE 兜底逻辑（纵深防御）
- **上下文构建与历史压缩消息过滤**: 增强 `context_builder` / `history_compactor` 的消息过滤逻辑，修复工具结果显示与消息卡片显示问题
- **终端工具内联脚本转换**: 修复 inline scripts 自动转换的 3 个 bug，提升命令面板与终端工具的可用性
- **UI 响应性优化**: `bottom_input_area` / `command_card` / `message_card` 的响应性与命令卡片参数可见性显著提升
- **CodeGraph 同步与文件监听**: 增强 CodeGraph 文件监听与同步功能，添加冷却保护防止频繁刷新
- **Hook prompt 提示词清理**: 更新 `hooks.json` 的 prompt 文案，使意图更清晰
- **更新检测信号重命名**: `update_checker` 的 `finished` 信号重命名为 `check_finished`，`thread_guard` 添加类型检查防止非 QThread 对象误处理
- **字体与样式微调**: `OpenAIChatToolWindow` 字体族 CSS 与 README 星标历史链接更新

### 🐛 问题修复 (Bug Fixes) — 历史 [Unreleased] 归并

- **AGENTS.md 偶尔被清空修复**: `MemoryManagerCore.save_project_note` 增加空内容/纯空白保护，阻止 UI 编辑器被全选删除后 300ms 防抖自动保存、或其他上游调用方传入空 content 时意外清空已有 AGENTS.md。**API 行为变化**：修复后 `save_project_note("proj", "")` / `save_project_note("proj", "   \n")` / `save_project_note("proj", None)` 一律返回 `False`（而非写入空文件），调用方需注意处理返回值。新增回归测试 `tests/core/test_memory_manager_empty_protection.py`（7 项用例覆盖空字符串/纯空白/None/边界换行/有效内容/无 workdir 场景）。

### ♻️ 代码重构 (Refactoring)

- **代码结构可读性提升**: 优化代码结构以提升可读性与可维护性
- **ui_helpers 格式化与组织**: 统一字符串引号为双引号、清理多余空行、改进函数调用清晰度、增强注释

### 🔧 其他 (Chores & Build)

- **依赖升级**: `pyproject.toml` 升级 `codegraph-py` 依赖至 1.3.4（提升代码语义探索能力）
- 更新版本号至 v0.3.5

## [v0.3.4] - 2026-07-09

自上一版本以来的变更 | 提交数：30 · 文件变更：32 · +2914/-627 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **CodeGraph 代码智能引擎**: 集成语义化代码探索引擎，支持 search/explore/callers/callees/impact 五种探索模式；移除旧 CodeGraph 插件，统一通过系统 hooks 调用并添加代码探索提示
- **Diff 视图全面升级**: 新增单栏/双栏视图模式，支持语法高亮、语言扩展映射；改进 inline diff 语法高亮处理与单词级高亮
- **工作目录管理优化**: 改进工作目录处理逻辑，支持临时工作目录创建；CodeGraph 实例在工作目录变更时自动重初始化
- **命令卡片性能优化**: 跳过容器动画减少弹出延迟；为菜单项添加 tooltip 描述并改进布局
- **团队协作与子智能体增强**: 在 SessionStart hook 中增强团队协作功能；新增子智能体任务停止功能并更新 UI 元素
- **Session 处理增强**: 引入 pending session hook 标记防止消息拦截；改进 stop hook 消息注入逻辑，防止无限循环
- **Hook 管理增强**: 添加 stop reason 匹配支持事件处理；增强会话状态选项
- **工具执行器增强**: 增加 explore/search 模式的默认 max_files/limit 参数；增强工具参数自然语言描述
- **窗口托盘管理**: 实现所选窗口的循环排列模式
- **Hook 设置 UI 增强**: 添加 matcher 标签显示，改进命令文本处理
- **格式化内存上下文增强**: 增强自动 Git 初始化安全检查与日志记录

### 🐛 问题修复 (Bug Fixes)

- **消息卡片折叠动画闪烁修复**: 优化高度过渡处理，防止 collapsible 动画期间布局闪烁
- **Diff 统计信息恢复**: 在可折叠摘要中恢复 diff 统计信息(+N/-M)
- **Diff 渲染布局优化**: 移除 tool-diff-inline 顶部间距，消除折叠头与 diff 内容之间的间隙；切换到先删后增布局
- **单词级高亮恢复**: 在单栏 diff 视图中恢复单词级高亮
- **异常处理统一**: 整合消息卡片和渲染辅助函数中的异常处理
- **CodeGraph 根路径校验**: 改进项目根路径验证，确保工作目录变更时正确重初始化

### ♻️ 代码重构 (Refactoring)

- **Diff 内联渲染精简**: 简化 diff 内联渲染为 bash 风格，移除冗余按钮

### 🔧 其他 (Chores & Build)

- 更新版本号至 v0.3.4

## [v0.3.3] - 2026-07-07

自上一版本以来的变更 | 提交数：15 · 文件变更：27 · +2979/-136 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **团队协作系统**: 新增完整的团队协作功能，包括任务邮件系统（task email system）、Leader 智能体（任务拆解/分发/监控/汇总）、团队成员列表与当前用户标识，支持 Agent 切换时同步团队工具上下文
- **团队模板管理**: 新增 `/team` 命令支持模板的保存/加载/列表/删除操作，支持用户自定义模板，加载时保留邮箱配置，添加确认对话框防止误操作，修复保存计数
- **团队窗口管理优化**: 增加新窗口待排列计数，优化自动排列逻辑，提升多窗口协作体验
- **重复窗口打开性能优化**: 跳过冗余初始化步骤，直接复制配置，显著提升重复窗口的打开速度与响应体验
- **Agent 命令权限处理增强**: 增强 OpenAIChatToolWindow 中 agent 命令的权限处理，改进 SystemCardFrame 初始化可见性
- **占位提示与日期解析增强**: 优化输入框占位提示文案，改进上下文用量统计中的日期解析逻辑

### 🐛 问题修复 (Bug Fixes)

- **参数值选择逻辑修复**: 增强参数值选择逻辑，防止在特定条件下提前退出导致流程中断
- **Leader 权限配置修复**: 更新 Leader 智能体的权限配置与任务拆分配置说明

### ♻️ 代码重构 (Refactoring)

- **团队命令选项重构**: 移除废弃的 send 命令，增强 load/delete 功能，更新相关文档
- **移除废弃 --status 命令**: 从团队管理文档中移除不再使用的 --status 命令

## [v0.3.2] - 2026-07-06

自上一版本以来的变更 | 提交数：23 · 文件变更：58 · +3267/-12012 | 贡献者：dingma, mading

### ✨ 新功能 (New Features)

- **系统 Hook 持久化内容覆盖**: 为系统 Hook 实现持久化内容覆盖机制，支持在运行中动态覆写 Hook 配置
- **多模块导入与缓存优化**: 全局优化模块导入语句并增强缓存机制，显著提升启动速度与运行性能
- **工具执行共享线程池**: 引入共享线程池重构工具执行流程，并缓存模型名称减少重复查询
- **会话持久化优化**: 优化会话持久化与多级缓存机制，减少冗余磁盘写入
- **UI 滚动条统一样式**: 统一滚动条样式并优化下拉框视觉，提升整体 UI 一致性
- **子智能体会话对话框**: 新增子智能体会话对话框，实时展示任务日志与执行摘要
- **子智能体会话对话框拖拽支持**: 为 SubAgentSessionDialog 增加可拖拽的头部与底部区域，提升交互灵活度
- **来源项目追踪**: 实现来源项目追踪机制，防止项目切换时产生会话误分配
- **PostToolUse Hook 内容替换**: 实现工具调用后的内容替换与队列管理 Hook

### 🐛 问题修复 (Bug Fixes)

- **Hook 注入与消息过滤增强**: 改进 Hook 处理和消息过滤逻辑，防止重复注入导致消息翻倍
- **message_card 滚轮 race condition**: 修复流式输出时卡片内部滚轮事件与程序 auto-scroll 之间的竞态条件导致的"偶尔卡顶部"问题——通过 auto-scroll 时间戳 + 50ms 时间窗识别程序触发事件，避免误标记用户主动滚动
- **auto-scroll 用户状态重置**: 改进自动滚动逻辑，在内容更新后正确重置用户滚动状态
- **project_card 分支标签刷新**: 修复绑定根目录后项目卡片分支标签未及时刷新的问题
- **project_card 工作目录缓存同步**: 修复绑定根目录后实例工作目录缓存未同步更新的问题

### ♻️ 代码重构 (Refactoring)

- **Stop Hook 改用 prompt 类型**: 更新 Stop Hook 使用 prompt 类型，移除废弃的 stop_cleanup.py 模块
- **移除 Hook 预设管理**: 从 OpenAIChatToolWindow 中移除 Hook 预设管理功能（命令和 UI 元素），简化架构
- **启动管理器重构**: 重构启动管理器逻辑并改进自启动功能的可靠性
- **插件管理命令路径**: 更新插件管理与标题生成相关命令的名称与路径
- **代码结构可读性提升**: 重构多处代码结构，提升整体可读性与可维护性
- **_on_provider_changed 优化**: 重构 `_on_provider_changed` 处理逻辑，优化配置更新流程

### 🔧 其他 (Chores & Build)

- **移除废弃插件文件**: 移除已废弃的插件市场卡片与命令提示注入 Hook 相关文件

## [v0.3.1] - 2026-07-02

自上一版本以来的变更 | 提交数：22 · 文件变更：57 · +16292/-260 | 贡献者：mading, dingma

### ✨ 新功能 (New Features)

- **动态主题系统**: UI 组件实现字体与颜色动态主题化，支持实时主题切换，插件 UI 与主界面风格保持一致
- **标题生成命令**: 新增 `/title_gen` 命令，支持切换标题生成的默认模型，提升对话管理灵活性
- **会话追踪支持**: 为 ChatWorker 和 SubAgentExecutor 添加 session_id 支持，实现跨会话的精确追踪与状态隔离
- **UI 插件文档增强**: 扩充 UI 插件创建器参考文档，新增字体注入、按钮样式、工具函数等实用指南
- **file-tree 拖拽移动与删除**: 新增节点拖拽移动与 Delete 键删除功能，操作体验大幅提升
- **插件清单文件**: 为 file-tree 与 system-cleaner 插件新增 `plugin.json` 元数据描述
- **SquircleAvatar 插件**: 新增 SquircleAvatar 组件用于插件图标展示
- **QThread 全局安全守卫**: 新增全局 QThread 安全守卫并优化插件加载逻辑，提升多线程稳定性
- **通用工具函数库**: 新增尺寸格式化与颜色调整等实用工具函数
- **话题摘要追踪**: OpenAIChatToolWindow 实现话题摘要生成追踪，避免重复生成

### 🐛 问题修复 (Bug Fixes)

- **子智能体缓存失效修复**: 修复 SubAgentFinished 事件中消息角色从 'system' 误设为 'assistant' 导致缓存异常的严重 bug，确保子智能体任务完成时消息队列状态一致
- **技能缓存机制优化**: 重构 `/skill` 命令执行时的技能缓存策略，显著提升技能加载性能，减少重复缓存失效
- **file-tree 对话框重构**: 用自定义 QDialog 替代 QMessageBox，背景样式通过 `#id` 选择器覆盖全局样式，按钮通过 `findChildren` 直接设置样式
- **file-tree 拖拽支持**: 为树节点添加 `ItemIsDragEnabled` / `ItemIsDropEnabled` flags，新增拖拽 hover 高亮与暗色主题对话框适配
- **QPushButton 导入修复**: 修复因缺少 `QPushButton` import 导致的 NameError
- **多插件综合修复**: 修复多处跨插件 bug 与 UI 改进

### ♻️ 代码重构 (Refactoring)

- **代码结构优化**: 重构代码结构提升可读性与可维护性

## [v0.3.0] - 2026-07-02

自上一版本以来的变更 | 提交数：15 · 文件变更：34 · +6977/-350 | 贡献者：dingma, mading

---

> 🧩 **里程碑：UI 插件系统发布** — 插件从此不仅能扩展 AI 能力，还能直接在 DriFox 界面中渲染自定义 UI 组件。三种组件类型（浮动卡片 / 内容渲染器 / 消息工厂）覆盖从卡片面板到消息渲染的全场景，极大丰富了插件可实现的内容形态。

### ✨ 新功能 (New Features)

#### 🧩 UI 插件系统（核心亮点）

- **UI 插件注册表（UIPluginRegistry）**: 新增单例注册表，标准化管理三种 UI 组件类型——浮动卡片（Floating Card）、内容渲染器（Content Renderer）、消息元素工厂（Message Factory）。插件通过 `ui/__init__.py` 中的 `register_ui(registry)` 函数注册，热插拔即时生效
- **浮动卡片（Floating Card）**: 插件可在聊天区域上方/下方注册独立 QWidget 面板，支持 toggle 显示/隐藏、自动注册 `/命令`、多窗口隔离缓存、上下文注入（项目根目录/会话ID/主题色）—— 实现即装即用的桌面级 UI 体验
- **内容渲染器（Content Renderer）**: 支持自定义消息 `custom` 类型内容块渲染，插件定义 `custom_type` 和渲染函数，消息渲染时自动匹配调用，实现消息级别的个性化展示
- **消息元素工厂（Message Factory）**: 根据消息条件判断返回自定义 QWidget，替代默认卡片渲染，为特殊消息格式提供专属 UI
- **拉模型上下文注入**: 浮动卡片通过 `set_context_provider()` 按需拉取最新上下文，主题色自动映射为图表 QColor 配色，告别硬编码 fallback，支持实时主题切换
- **4 个 UI 浮动卡片插件**: 上下文用量统计（Token 趋势/消息量/会话活跃度图表）、项目文件树（树形浏览/搜索过滤/实时监听）、Git 仪表盘（分支切换/变更清单/提交历史）、_vendor/ 依赖演示（内置打包第三方包）—— 即装即用，立体展示 UI 插件能力
- **UI 插件开发指南**: 新增 `SKILL.md` 和 `architecture.md`，提供三步开发流程（创建 `ui/__init__.py` → 实现 QWidget → 注册浮动卡片）、组件设计模式、构建序列说明，降低开发门槛

#### 🔧 基础能力增强

- **图表悬停交互**: 折线图和柱状图实现鼠标悬停高亮 + Tooltip 实时数据点显示
- **插件热重载增量机制**: 仅重载变更插件而非全量扫描，目录变更过滤减少不必要重载
- **卡片自适应尺寸**: 最小高度归零，支持内容自适应动态扩展
- **插件市场版本检查**: 支持版本比较与更新提示，完善安装流程
- **输入区恢复兜底**: 卡片关闭时强制恢复输入区，防止回调链断裂导致永久隐藏

### 🐛 问题修复 (Bug Fixes)

- 移除 `context-usage-stats` Token 消耗显示中重复的标签文本
- 修复关闭第三方插件后 `command_card` 固定高度未重置导致卡片高度异常
- 改进文件系统目录变更过滤逻辑，防止无关事件触发跨插件重载

### ♻️ 代码重构 (Refactoring)

- 优化工具调用结果顺序修复逻辑，移除已废弃的 Hook 块渲染功能

### 📚 文档 (Documentation)

- 新增 UI 插件完整说明到 README：三种组件类型详解、生命周期、现有 UI 插件一览表、开发指南与图片展示

### 🔧 其他 (Chores & Build)

- 版本号更新至 v0.3.0，同步更新 pyproject.toml / config.py / installer.iss 三处版本文件

## [v0.2.14] - 2026-07-01

自上一版本以来的变更 | 提交数：60 · 文件变更：59 · +16715/-6109 | 贡献者：dingma, mading

---

### ✨ 新功能 (New Features)

- **对话上下文用量统计插件**: 新增 Context Usage Stats 插件，基于 `.drifox/sessions.db` 实时展示最近对话的 Token 用量、消息数量趋势、会话活跃度图表
- **会话管理与上下文跟踪增强**: 优化会话管理逻辑，增强上下文使用追踪与数据持久化能力
- **UI 插件注册系统**: 新增完整的 UI 插件注册表（UIPluginRegistry），支持插件加载/卸载/重载生命周期管理、浮动卡片自动命令注册、消息工厂与内容渲染器注册 API
- **插件管理与市场增强**: 新增插件管理和插件市场功能，完善插件浏览、安装与管理流程
- **插件市场系统插件**: 新增 Plugin Marketplace 系统插件，集成市场插件浏览与管理能力
- **插件管理器 UI 集成**: 插件管理器自动检测 `ui/` 目录注册 UI 组件；启用/禁用插件自动加载/卸载 UI；重新扫描自动加载
- **主窗口插件集成**: 主窗口注入 UI 插件注册表并集成消息工厂 Hook，支持插件自定义消息内容块
- **卡片管理器外部注册**: 支持从 UI 插件外部注册卡片到主卡片管理器
- **Hook 预设系统**: 实现多窗口隔离的 Hook 预设管理与一键切换功能（HookPresetManager + UI）
- **自动上下文压缩**: 在 PostToolUse Hook 中实现自动上下文压缩，优化长对话场景的 Token 消耗，并调整触发策略与 Hook 映射
- **Agent 身份注入 Hook**: 新增 `inject_agent_identity` Hook，支持在系统提示中动态注入 Agent 身份配置
- **Token 用量与模型展示**: SubAgent 任务行增加 Token 用量和模型名称实时显示
- **流式子代理结果注入优化**: 优化流式场景中的子代理结果注入策略，提升用户体验
- **单任务完成状态提示**: 单任务完成时添加 `subagent_status` 提示
- **UI 样式与布局增强**: AgentTaskRow 和详情面板样式布局优化；命令和文件提及卡片查询渲染优化；LLM 设置卡片新增手风琴效果与样式刷新
- **图标自适应缩放**: 图标尺寸随系统字体大小自动缩放适配
- **编码规范与开发文档**: 新增编码规范、开发流程、状态管理和构建测试文档

### 🐛 问题修复 (Bug Fixes)

- **UI 插件注册表修复**: 支持带连字符的插件名称，优化命令命名空间处理逻辑
- **Hook 预设系统修复**: 编辑/新增 hook 后自动保存预设 agent_identity；预设切换同步 agent 到 hook 覆写；默认预设不可删除；弹窗主题和布局修正
- **合并冲突修复**: engine.py 改用 `approx_messages` 解决工具/模型 Token 计数冲突
- **冗余信号移除**: 移除 subagent 流注入中多余的 `_hook_messages_updated` 信号发射
- **Debug 打印清理**: 移除 OpenAIChatWorker 类中残留的 debug print 语句
- **角色标识更新**: 更新角色标识并增强 UI 插件的命令过滤
- **强制关窗运行时持久化修复**: 强制关闭窗口时正确计算并保存累计运行时长（`elapsed`），避免重启后看不到运行时长
- **会话关闭消息丢失修复**: 处理会话关闭时被中断的消息，防止数据丢失
- **子代理组件 F541 lint 修复**: 移除 `sub_agent_compact_widget` 中多余的 f-string 前缀
- **工具 schema 描述精简**: 精简工具 schema 描述文案，提升清晰度与简洁性

### ♻️ 代码重构 (Refactoring)

- **上下文处理与数据库交互重构**: 重构上下文处理流程和数据库交互层，提升数据访问效率与稳定性
- **UI 插件注册表重构**: 重构 UI 插件注册表与市场插件的架构设计
- **render_helpers 可读性改进**: 规范字符串格式化，提升代码可读性
- **Token 跟踪重构**: 重构 OpenAIChatToolWindow 的 Token 用量跟踪与压缩状态处理

## [v0.2.13] - 2026-06-29

自上一版本以来的变更 | 提交数：24 · 文件变更：57 · +4001/-2094 | 贡献者：dingma, martin98-afk

---

### ✨ 新功能 (New Features)

- **Hook 系统全面完善**: 新增 `project_intel`（项目智能）与 `safety_guard`（安全守卫）两个系统级 Hook，提供项目上下文智能理解、安全隐患检测与防护能力
- **Git 状态集成到 Memory Context Hook**: 在 PreUserMessage 内存上下文 Hook 中注入 Git 状态信息，包括文件变更统计、储藏计数、相对时间和临时文件提示
- **Git 子进程 Windows 弹窗修复**: 在 Windows 平台执行 Git 子进程时隐藏命令行窗口，避免黑窗闪烁
- **自动生成 .gitignore 规则**: 根据项目上下文自动检测并附加 .gitignore 规则，提升项目配置体验
- **BuildSystemPrompt Hook 实现与重构**: 新增 BuildSystemPrompt Hook 统一处理系统提示生成与上下文注入；重构项目笔记管理，移除 `project_notes_manager` 模块，改为直接从 `AGENTS.md` 读取项目笔记
- **Hook 系统增强**: 增强 hook 管理，支持系统插件（system plugin）与上下文注入；matcher 占位符根据当前事件类型动态更新
- **实时上下文用量显示**: 新增 `context_updated` 信号，实时推送上下文使用量，前端可即时展示上下文消耗
- **多平台 LSP 诊断与命令执行**: 增强 LSP 诊断信息处理能力，改进跨平台命令执行逻辑
- **项目管理增强**: 项目选择卡片新增"打开项目根目录"快捷功能

### 🐛 问题修复 (Bug Fixes)

- **Hook 注入空输出处理**: 处理 hook 注入时的空输出场景，避免重复触发
- **Skill 工具描述优化**: 更新 Skill 工具描述文案，提升清晰度与简洁性
- **卡片展开布局修复**: 卡片展开时正确触发布局失效与父布局激活，避免视觉残留与层级错乱
- **MCP 编辑卡片响应式**: 调整 MCP 编辑卡片高度与模式，提升响应式表现
- **PixelPet emoji 跨平台字体**: emoji 字体加载逻辑支持多平台，修复部分系统下图标显示问题
- **调试日志清理**: 移除 `OpenAIChatWorker` 与编辑器中残留的 debug print 语句，避免日志噪声

### ♻️ 代码重构 (Refactoring)

- **项目笔记管理重构**: 移除 `project_notes_manager` 模块，统一通过 `AGENTS.md` 读取项目笔记，简化调用链
- **操作约束与项目指南精简**: 精简项目指南文档与运营约束条款，提升可读性与可执行性

## [v0.2.12] - 2026-06-27

自上一版本以来的变更 | 提交数：35 · 文件变更：53 · +5987/-5440 | 贡献者：dingma, mading

---

### ✨ 新功能 (New Features)

- **Hook 系统全面升级**: 架构重构与功能增强
  - 迁移至 Claude Code 兼容 XML 格式，支持 Stop Hook 强制继续
  - 同步触发与输出注入、全局重载与跨窗口同步
  - 线程安全消息队列，PreToolUse/PostToolUse 独立队列确保消息顺序正确
  - 插件路径变量支持、字段级覆盖与持久化、Windows 命令支持、状态消息
  - PreUserMessage 钩子机制：命令提示注入、技能注入、会话元数据处理
  - 会话上下文增强：session_id 传递到 hooks 与工具执行、内存上下文与项目笔记格式化

- **消息与工具调用增强**
  - 客户端侧重复工具调用检测，自动识别并中断工具调用循环，预防 Qwen 服务端 HTTP 400 错误
  - Qwen/DashScope 流式工具调用处理增强 — 修复 `id` 字段在后续 chunk 中清空导致的聚合 key 丢失问题，新增 `_tool_calls_index_to_id` 映射
  - 自然语言工具调用预览（Inline Cards + Collapsible Headers）
  - CommandCard 和 QuestionFloatingWidget 功能增强

- **插件管理增强**: 新增更新、搜索、查看详情命令

- **桌宠系统增强**: 新增"阅读"行为替代"播放"，更新动画/时长/状态，新增阅读图标

### 🐛 问题修复 (Bug Fixes)

- **Qwen/DashScope 流式工具调用永远卡在"接收参数中"**
  - 根因：`ChatWorker._process_response` 用 `tc.id` 作为流式 tool_calls 聚合 key，但 Qwen/DashScope
    OpenAI 兼容协议在 chunk 2+ 会把 `tc.id` 清空为空字符串（OpenAI 官方 SDK 用 `tc.index` 作为聚合 key）。
    旧逻辑会为每个 `id=""` 的 chunk 创建孤立 buffer（`""`、`"index_N"` 等），无法清理，导致
    `tool_args_pending` 永远 True、主循环 `while tool_calls_found and tool_args_pending: continue`
    死循环，工具永远不执行
  - 修复：新增 `_tool_calls_index_to_id: Dict[int, str]` 映射，在 `tc.id` 缺失时通过 `tc.index`
    找回真实 id；只有 chunk 含 `name` 时才允许创建新 buffer（避免孤立）；`arguments=None`
    跳过避免 TypeError；流结束后清理 `index_to_id` 映射
  - 影响：所有 Qwen 系（qwen3-max、qwen-plus、qwen-turbo、qwen2.5/3、SiliconFlow 上的 qwen 等）
    通过 DashScope 兼容模式调用的工具调用都能正常执行
  - 文件：`app/core/workers/chat_worker.py`、`app/core/workers/chat_worker_state.py`

- **Qwen/DashScope `Repetitive tool calls detected` 错误（HTTP 400）**
  - 根因：Qwen 服务端会拒绝"连续多轮相同 (name, arguments) 的工具调用"，错误码
    `InternalError.Algo.InvalidParameter`。同样的请求序列重试仍会被拒，必须客户端主动中断
  - 修复（三层防护）：
    1. **客户端主动循环检测**：`ChatWorker._detect_repetitive_tool_loop` 在每次 API 调用
       前扫描最近 3 轮 assistant 消息的 tool_calls 签名（按 `name + arguments` 计算，忽略
       `tool_call_id` 和 JSON 空白差异），连续 3 轮完全一致就主动终止并发友好错误提示
    2. **`ErrorClassifier` 新增 `tool_loop` 分类**：识别服务端 400 + Repetitive tool calls
       模式（`REPETITIVE_TOOL_CALL_PATTERNS`），标 `retryable=False`，避免后续自动重试
    3. **`_handle_error` 中文友好提示**：万一客户端没拦住，给出根因分析和解决建议
  - 判断标准（与 qwen 服务端语义对齐）：
    - 比较**内容**：`tool_name + arguments`（不是 tool_call_id，id 每轮新生成）
    - 比较**轮次**：连续 N 轮 assistant 消息签名完全相同 → 循环
    - 中间插入不同 tool_call → 重置计数（只有连续才算）
  - 文件：`app/core/workers/chat_worker.py`、`app/core/workers/error_handler/error_classifier.py`

- **切换项目/创建会话时立即清除聊天区**: 防止旧消息残留导致视觉混乱
- **消息卡片差异渲染视觉一致性**: 添加 meta class 改进差异对比视觉效果
- **CodeWebViewer 增强**: 调整懒加载批处理大小，改进 Chromium 进程处理
- **聊天工作线程工具调用循环死锁修复**: 解决会话死锁问题，改进 HookItem/HookEditCard UI 内边距
- **输入框占位提示优化**: 改进清晰度与随机性
- **渲染间隔调整**: 优化 CodeWebViewer 立即渲染逻辑
- **PixelPet 动画时序调整**: 改进动画流畅度
- **`backend.py` logger.debug 多余 f-string 前缀**: 移除多余的 `f` 前缀避免日志格式异常

### ✅ 测试 (Tests)

- 新增 `tests/test_chat_worker_qwen_streaming.py`（5 个测试用例）
  - 核心回归：qwen 流式 tool_calls `id` 消失场景
  - 多 tool_call 并行场景
  - OpenAI 兼容模式（每个 chunk 都有 id）正常
  - `arguments` 全 `None` 不崩溃
  - 孤立 chunk（无 name 无 buffer）正确跳过
- 新增 `tests/test_chat_worker_tool_loop.py`（13 个测试用例）
  - 签名稳定性 / `tool_call_id` 不影响签名 / 空白规范化
  - 3 轮完全相同 → 检测到循环
  - args 不同 / 中间插入不同调用 / 不到阈值 → 不算循环
  - 并行 tool_calls 全相同 → 循环 / 不一致 → 不算循环
  - 错误消息包含工具名 + 参数 + 建议
  - 纯文本 assistant 消息不影响判断

### ♻️ 代码重构 (Refactoring)

- **PixelPetWidget 行为重构**: 'playing' → 'reading'，更新动画/时长/状态，新增阅读图标
- **代码结构优化**: 提高可读性和可维护性

### 📚 文档 (Docs)

- 修复 `current_datetime.py` 和 `format_memory_context.py` 中的注释错误

### 🔧 其他 (Chores & Build)

- 版本升级至 v0.2.12（config / installer）
- **CI: Release 日志自动提取修复**: 按 tag 名匹配 CHANGELOG 区块而非固定匹配第一个 `##` 章节，避免多版本共存时提取错误
- **构建修复: 保留 QtPositioning.framework**: `to_remove_macos` 列表误删 `QtPositioning.framework`，导致 QtWebEngineWidgets 加载失败、macOS 启动闪退；CI 新增静态检查（check job）和产物依赖完整性验证（macOS verify 步骤）防止复发
