---
name: ui-plugin-creator
description: "DriFox UI 插件技能。何时使用：用户要在插件内做「看得见」的界面——原位换肤、动态壁纸、字符波纹、替换整个 UI、全窗接管、原生控件迁移、设置表单、菜单、创建/修改/美化/调试浮动卡片（悬浮卡）、回复底部折叠面板、内容块渲染器、消息元素工厂、欢迎页插件 tab、输入区按钮、侧栏入口、右键菜单、设置卡、工作台页签。触发语：「加个悬浮卡/浮动卡」「消息里渲染 xxx」「欢迎页加个入口」「输入框加个按钮」「WebView 混合插件首开或滚动卡顿」「卡片显示不出来/不刷新」「美化这个插件的界面」。新建完整 UI 插件时骨架+manifest 交给 plugin-creator，本技能只管 UI 载体部分。不适用：非 UI 组件与插件发布 → plugin-creator；明确修改宿主源码 → drifox-dev。"
license: GPL-3.0-or-later
metadata:
  short-description: "原窗口换肤、壁纸和气泡用 surface，重排用 desktop。也可做卡片、工作台和整窗聊天前端。"
  compatibility: "Requires DriFox UI plugin extension points (register_ui 契约); Python 3.10+"
allowed-tools: plugin_workspace, tool_search, tool_execute, Read, Write, Edit, question
---

# ui-plugin-creator —— DriFox UI 插件开发技能

> 快速、规范地把用户意图转化为可工作的 UI 插件代码。本文件是路由面，细节按需加载 `references/`。

用户要改现有界面时，可先用 drifox_ui 核对当前控件位置、状态和装饰目标。已有偏好可用 drifox_settings 查询，用户要求调整且已授权时用 manage_settings 修改并回读。

原窗口局部外观、玻璃气泡、字符波纹、动态壁纸和输入框描边用 `ui.surfaces`，先读 `references/surfaces.md`。用 `plugin_workspace` 的 `ui="surface"` 创建并试运行。

新增界面条目的清单需要声明 `"ui.slots"`。在 `register_ui(registry)` 内获取 `slots = registry["ui.slots"]`。按 `slots("list")` 返回的参数使用 `slots("register", slot=..., entry_id=..., **options)`。插件身份由能力池提供，卸载自动回收。不要导入宿主注册表或调用其控件构造方法。

## 0. 何时用我 / 何时交回对方

| 需求 | 归属 |
|------|------|
| 插件内 UI 载体（浮动卡/渲染器/工厂/欢迎 tab/输入按钮/工作台页） | **本技能** |
| 插件界面用 HTML/JS 写、需 SDK WebView（Servo）+ QWebChannel 桥 | **本技能定壳，桥接与前端工程转 plugin-creator** `plugin-creator/references/hybrid-web-ui.md` |
| 完整 UI 插件的骨架、manifest、发布 | plugin-creator（本包只管 UI 载体） |
| 纯工具 / hook / provider / 命令等非 UI 组件 | plugin-creator |
| 改当前聊天窗口外观、布局或交互 | 本技能，先查 surface、desktop 或对应槽位 |
| 明确要求修改宿主源码 | drifox-dev |
| 写 skill 本身 | skill-creator |

## 从「插件扩展」进入制作

带灵感位任务目录时直接使用 `ui-plugin-studio`。它只需要任务内的 API.md 和文件工具。跳过以下开发流程、技能自检和宿主开发指引，禁止搜索主程序实现或其他插件。已有副本只改 work，验证看 result.json，安装留给用户。交互与回执示例见 `references/create-and-preview.md`。

需要 HTML/CSS/JavaScript 自制整套 Web 聊天前端时，使用 plugin_workspace 的 guide 和 create，传 ui=web-frontend。原生桥已提供会话能力，作者只写页面。

独立对话前端、自建输入框和消息气泡、通过能力池替换聊天界面时，用 `plugin_workspace` 的 `{"action":"guide","ui":"frontend"}` 查询协议，再用 `ui="frontend"` 创建空白草稿。仅通过会话能力访问后端。

重排原控件、替换整个 UI、全窗接管或保留原输入框重做桌面时，通过 `plugin_workspace` 查询 `{"action":"guide","components":["ui"],"ui":"desktop"}`。同样用 `ui="desktop"` 创建独立用户插件草稿，声明布局服务并自己实现原生 Qt 视图。

没有灵感位引用时也按安装版制作。使用 plugin_workspace 的 guide 查询 ui，list 续作，create 在独立草稿目录生成 UI 入口，check 做静态检查。示例 `{"action":"create","name":"my-notes","title":"随手记","components":["ui"],"ui":"native","position":"right"}`。仅访问指定草稿与随包公开说明，禁止查当前项目、主程序源码、其他插件和安装路径，不执行开发者命令。无需用户配置 Python 或下载仓库。

## 1. 原生界面与迁移规则

- **禁止使用 QFW（QFluentWidgets）及其变体**。禁止直接、延迟或动态导入，禁止通过依赖、内嵌包、兼容层或回退引入。维护旧插件时移除旧依赖、私有控件补丁和残留资源，保留功能、布局、快捷键及交互。
- 使用 PyQt5 和 `drifox_zero.sdk`。原生控件、表单、菜单、设置卡和迁移验收见 references/native-controls.md。数据和操作走声明能力，不导入 `app.ui`、`app.widgets`、`app.utils` 或 `app.core`。
- 需求明确时直接实现。仅在载体、关键交互或权限范围无法确定时澄清。复杂设计可按需用 brainstorming 或 frontend-design。修改已有插件读 `references/modifying.md`。
- 会话相关组件先读 `plugin-creator/references/session-lifecycle.md`，工具结果优先查 `plugin-creator/references/components/tools.md` 的 `result_view`。启动动画由 plugin-creator 处理。

## 2. 触发与第一动作（组件类型决策树）

| 用户说 | 组件类型 | 必读 references |
|--------|---------|-----------------|
| "加个卡片""统计面板""管理界面" | **浮动卡片** | `templates-cards.md` |
| "原生设置卡""菜单""遮罩表单""迁移旧控件" | **SDK 原生控件** | `native-controls.md` |
| "加个图表""柱状图""折线图""水平条形图" | **图表控件** | `widgets-charts.md`（先读 §〇 硬规则；快起用 `assets/charts_refined.py`） |
| "统计卡片""数字指标""KPI 卡" | **统计卡片** | `widgets-statcard.md` |
| "读 SQLite""查 14 天数据""字段 fallback" | **SQLite 读取** | `widgets-sqlite.md` |
| "主题色跟着变""深浅色适配" | **主题色映射** | `widgets-theme.md` |
| "聊天里显示 HTML""渲染自定义内容""消息卡片样式" | **内容块渲染器** | `templates-renderers.md` |
| "欢迎卡片加 tab""会话初始卡片" | **欢迎卡片 tab** | `templates-welcome-tab.md` |
| "欢迎卡片加 echarts/统计趋势 tab" | **欢迎 tab + echarts** | `templates-welcome-tab.md`（§8.5） |
| "欢迎 tab 数据不刷新""后台采集完不更新" | **欢迎 tab 异步回填** | `templates-welcome-tab.md`（§8.6） |
| "折叠工具执行过程" "只展开最终答复" | **消息输出分组** | `templates-renderers.md` §四 |
| "自定义消息卡片正文""接管整块渲染""按文件汇总工具调用" | **输出方式 view_factory** | `templates-renderers.md` §4.5 |
| "替换消息气泡""自定义消息控件" | **消息元素工厂** | `templates-renderers.md` |
| "输入框加按钮""截图/快捷发图按钮" | **输入框按钮** | `templates-entries.md`（全屏窗口见 `patterns.md` §10） |
| "顶部 tab 展示自定义列表""替换会话列表区域" | **标题栏配套列表** | `templates-entries.md` §11 |
| "标题栏加常驻 tab""顶部 tab 入口" | **标题栏常驻 tab** | `templates-entries.md` |
| "右侧加个页""工作台加 tab""常驻内容页" | **右侧工作台页** | `templates-workbench.md` |
| "界面用 HTML/JS 写""内嵌网页""接 xterm/播放器/图表库" | **混合 UI（Qt 壳 + Servo）** | 转 plugin-creator 的 `plugin-creator/references/hybrid-web-ui.md` |
| WebView 首开慢、频繁更新、长列表滚动和快速切换 | **混合插件性能** | `references/webview-performance.md`。安装版用 `plugin_workspace` 查询 `{"action":"guide","components":["ui"],"ui":"web-list"}`，新增长列表草稿用同名 ui 模式 |
| "界面要现代软件观感""要动画""列表很长要流畅" | **Web 页面应用（推荐）** | `templates-webui.md`（复制 `assets/webui/` 到插件 `ui/`） |
| "独立弹窗""弹出窗口""独立出软件窗口""工具窗" | **独立弹窗** | `templates-window.md` |
| "回复底部增加折叠面板""像更改栏一样显示摘要" | **消息卡内嵌面板** | `templates-card-slots.md` §16.7 |
| "消息卡片加按钮""用户消息按钮""页脚加信息""页脚统计" | **消息卡片槽位** | `templates-card-slots.md` |
| "做个插件市场""安装/管理插件" | **完整插件** | `templates-plugins.md` + `architecture.md` |
| "第三方包" | **依赖声明** | `plugin-creator/references/manifest.md` 的 `dependencies.pip` |
| "插件要设置项/配置卡/API Key 配置" | **声明式配置** | `plugin-config.md` |
| "改现有插件""加个按钮""调样式" | **修改现有插件** | `modifying.md` |

> 新增独立信息面板可用浮动卡片，图表和统计从 `widgets-*.md` 复用。原位改动保留用户指定的窗口和控件。
> ⚠️ 内容渲染器只做"展示"，交互按钮用 data 属性桥接。
> 仅改气泡背景、边框和颜色时先用 surface。确需替换消息控件时用消息元素工厂。
> ⚠️ 要独立顶级窗口（可脱离主窗、左侧栏条目 + 右键「弹出」）选独立弹窗（`templates-window.md`），不要用浮动卡硬充。

## 3. 渐进加载表

| 阶段 | 读取 | 何时使用 |
|------|------|---------|
| 0 需求与视觉 | 按需澄清 | 仅在有关键歧义时 |
| 1 组件选型 | 本文件 §2 决策树 | 任务进入时 |
| 1 架构认知 | architecture.md | 扩展点全景 |
| 2 开发流程 | workflow.md | scaffold→迭代→验证 |
| 3 卡片骨架 | templates-cards.md | 浮动卡片 |
| 3 卡片快起 | assets/card_template.py | 单文件骨架直接复制 |
| 3 图表快起 | assets/charts_refined.py | 柱/折线开箱即用（实测轴留白/自绘 tooltip/空态） |
| 3 核心模式 | patterns.md | 上下文/比例高度/异步/热重载/信号链/_vendor/全屏覆盖窗 |
| 3 渲染器 | templates-renderers.md | 内容渲染器/消息工厂/输出分组 |
| 3 欢迎 tab | templates-welcome-tab.md | 欢迎 tab/echarts/异步回填（§8.6） |
| 3 入口动作 | `templates-entries.md` | 输入框按钮/标题栏 tab/标题栏配套列表 |
| 3 声明式配置 | plugin-config.md | 设置项/config_schema/API Key 存储（服务商/模型选择统一范式见 pitfalls.md §39） |
| 3 工作台页 | templates-workbench.md | 右侧工作台页 |
| 3 独立弹窗 | templates-window.md | 独立顶级窗口（window） |
| 3 Web 页面应用 | templates-webui.md、webview-performance.md | HTML/CSS/JS 界面，复制 `assets/webui/` 统一美学基线（透明底/字号/间距/圆角，§3.0）与性能 |
| 3 卡片槽位 | templates-card-slots.md | 消息卡内嵌面板、页脚按钮与统计 |
| 3 插件级骨架 | templates-plugins.md | register_ui/plugin.json/_vendor |
| 4 控件选型 | widgets.md | 控件索引与设计原则 |
| 4 控件细节 | widgets-statcard.md 等 5 件按需 | 统计卡/图表/工具函数/SQLite/主题 |
| 4 主题适配 | widgets-theme.md | ctx→QColor |
| 4 数据读取 | widgets-sqlite.md | 路径兜底/N 天窗口/fallback |
| 5 改现有插件 | modifying.md | 小修改免前置 |
| 6 排坑 | pitfalls.md | 编码级踩坑（症状→原因→修法） |
| 7 验证 | checklist.md | 14 大类清单 |
| 7 打包验证 | testing-vendor.md | _vendor PyInstaller |

## 4. 能力选择与硬停止条件

1. 纯工具、钩子、模型适配或命令交给 plugin-creator 继续。混合任务先用它确定骨架，再回到本技能完成界面。
2. 禁用依赖检查失败时先完成迁移再交付。缺少能力时核实目标版本契约，可拆分的部分先完成。禁止访问内部模块绕过限制。
3. 用户要把原聊天窗口改为三栏，先查 `ui=desktop`。只有明确要求直接改宿主源码时才切换到 drifox-dev。
4. 结合对话、截图和现有插件判断位置。确实无法确定要在哪展示、显示什么，且会影响实现时，再问缺失的信息。
5. 替换消息控件要验证流式更新、历史消息、复制和回收。不要让样式层遮住点击或输入。

## 5. 验证与闭环

灵感位按本次提交的 result.json 判断真实启动结果，失败只修该工作副本并重新提交。整套新聊天前端优先按独立前端指南用 ui/designs.json 与 api.design，compare 实测并看图，再 choose 择优。独立聊天前端使用 plugin_workspace 的 describe 查询契约。获准试运行后用 trial 和 ui=frontend 在临时桌面验证，查看错误、截图和尺寸，修复后再运行，以最后一次修改后的结果为准。回环通过只说明本地链路已验证。原窗口装饰用 check 检查，并在获准后用 trial 和 ui=surface 核对绘制指标、截图和自然重绘。其他草稿按对应 guide 验证。明确告诉用户哪个动作可以验证本轮变化，检查通过不能代替实际操作。用户确认后才可以安装。普通制作不要运行技能自检、外部预览、源码测试或同步脚本。
