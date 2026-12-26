---
name: ui-plugin-creator
description: "DriFox UI 插件技能。何时使用：用户要在插件内做「看得见」的界面——原生控件迁移、设置表单、菜单、创建/修改/美化/调试浮动卡片（悬浮卡）、回复底部折叠面板、内容块渲染器、消息元素工厂、欢迎页插件 tab、输入区按钮、侧栏入口、右键菜单、设置卡、工作台页签。触发语：「加个悬浮卡/浮动卡」「消息里渲染 xxx」「欢迎页加个入口」「输入框加个按钮」「卡片显示不出来/不刷新」「美化这个插件的界面」。新建完整 UI 插件时骨架+manifest 交给 plugin-creator，本技能只管 UI 载体部分。不适用：非 UI 组件与插件发布 → plugin-creator；改 app/ 主程序 widget → drifox-dev。"
license: GPL-3.0-or-later
metadata:
  short-description: "开发 DriFox 插件界面、卡片、菜单和工作台。"
  compatibility: "Requires DriFox UI plugin extension points (register_ui 契约); Python 3.10+"
allowed-tools: Read, Glob, Grep, Write, Edit, Bash(python:*), question
---

# ui-plugin-creator —— DriFox UI 插件开发技能

> 快速、规范地把用户意图转化为可工作的 UI 插件代码。本文件是路由面，细节按需加载 `references/`。

## 0. 何时用我 / 何时交回对方

| 需求 | 归属 |
|------|------|
| 插件内 UI 载体（浮动卡/渲染器/工厂/欢迎 tab/输入按钮/工作台页） | **本技能** |
| 插件界面用 HTML/JS 写、需 SDK WebView（Servo）+ QWebChannel 桥 | **本技能定壳，桥接与前端工程转 plugin-creator** `plugin-creator/references/hybrid-web-ui.md` |
| 完整 UI 插件的骨架、manifest、发布 | plugin-creator（本包只管 UI 载体） |
| 纯工具 / hook / provider / 命令等非 UI 组件 | plugin-creator |
| 改 app/ 主程序内的 widget | drifox-dev |
| 写 skill 本身 | skill-creator |

## 从「插件扩展」进入制作

收到制作引用先读 `references/create-and-preview.md`。按用户的一句话和指定位置制作，未指定位置时按用途决定。「一起做」一次只用 question 问一个问题，第一轮选择后立即实现能玩的核心动作。用 --progress 反馈实际工作，适合对比的效果用 ui/studio-choice.json 和 apply_studio_choice 就地试选。有进度时用 export_studio_state 和 restore_studio_state 跨版保留。试玩后请用户选改一处或就用这版。「交给 AI」直接制作。保留用户指定的视觉版本。
新卡片或窗口用本技能 `scripts/scaffold_ui.py` 生成原生或 Web 起点，用真正可操作的功能替换示例，再运行 `scripts/preview_ui.py <试制插件目录> --stage --try "具体操作和预期效果"`。改版时加 `--changes` 概括响应的反馈。用 `--result` 检查本次真实启动结果，失败就修复工作副本并重试，用户尚未打开时不可宣称已加载。试制期间只改引用指定的 work 目录。已有插件已由宿主复制，禁止修改正式版本。只有用户在灵感位确认才能安装。

## 1. 原生界面与迁移规则

- **禁止使用 QFW（QFluentWidgets）及其变体**。禁止直接、延迟或动态导入，禁止通过依赖、内嵌包、兼容层或回退引入。维护旧插件时移除旧依赖、私有控件补丁和残留资源，保留功能、布局、快捷键及交互。
- 使用 PyQt5 和 `app.plugins.sdk`。原生控件、表单、菜单、设置卡和迁移验收见 references/native-controls.md。数据和操作走声明能力，不导入 `app.ui`、`app.widgets`、`app.utils` 或 `app.core`。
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
| "界面要现代软件观感""要动画""列表很长要流畅" | **Web 页面应用（推荐）** | `templates-webui.md`（复制 `assets/webui/` 到插件 `ui/`） |
| "独立弹窗""弹出窗口""独立出软件窗口""工具窗" | **独立弹窗** | `templates-window.md` |
| "回复底部增加折叠面板""像更改栏一样显示摘要" | **消息卡内嵌面板** | `templates-card-slots.md` §16.7 |
| "消息卡片加按钮""用户消息按钮""页脚加信息""页脚统计" | **消息卡片槽位** | `templates-card-slots.md` |
| "做个插件市场""安装/管理插件" | **完整插件** | `templates-plugins.md` + `architecture.md` |
| "第三方包" | **依赖声明** | `plugin-creator/references/manifest.md` 的 `dependencies.pip` |
| "插件要设置项/配置卡/API Key 配置" | **声明式配置** | `plugin-config.md` |
| "改现有插件""加个按钮""调样式" | **修改现有插件** | `modifying.md` |

> ⚠️ 新插件优先浮动卡片（最常见形态）；图表/统计是卡片内组件，从 `widgets-*.md` 复用。
> ⚠️ 内容渲染器只做"展示"，交互按钮用 data 属性桥接。
> ⚠️ 消息工厂是高级用法——99% 场景用浮动卡片就够（见 §4 硬停止 6）。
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
| 3 图表快起 | assets/charts_refined.py | 柱/折线开箱即用（实测轴留白/自绘 tooltip/空态），可直接复制或 `python charts_refined.py` 看效果 |
| 3 核心模式 | patterns.md | 上下文/比例高度/异步/热重载/信号链/_vendor/全屏覆盖窗 |
| 3 渲染器 | templates-renderers.md | 内容渲染器/消息工厂/输出分组 |
| 3 欢迎 tab | templates-welcome-tab.md | 欢迎 tab/echarts/异步回填（§8.6） |
| 3 入口动作 | `templates-entries.md` | 输入框按钮/标题栏 tab/标题栏配套列表 |
| 3 声明式配置 | plugin-config.md | 设置项/config_schema/API Key 存储（服务商/模型选择统一范式见 pitfalls.md §39） |
| 3 工作台页 | templates-workbench.md | 右侧工作台页 |
| 3 独立弹窗 | templates-window.md | 独立顶级窗口（register_window） |
| 3 Web 页面应用 | templates-webui.md | HTML/CSS/JS 界面，复制 `assets/webui/` 统一美学基线（透明底/字号/间距/圆角，§3.0）与性能 |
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

## 4. 硬停止（触达即停）

1. 无 UI 载体（纯工具/hook/provider/命令）→ 停，转 plugin-creator
2. 禁用依赖检查失败 → 先完成迁移再交付
3. 缺少宿主能力 → 核实目标版本契约，禁止访问内部模块绕过
4. 改主程序 app/ 内 widget → 停，转 drifox-dev
5. "加个面板/卡片"载体不明 → 停，question 问清再动
6. 消息工厂（99% 场景用浮动卡片）→ 提示确认后才能用

## 5. 验证

```bash
# 技能包结构自检（本包校验，两包通用脚本）
python ../plugin-creator/scripts/check_skill_package.py .
# 每次生成、修改和发布前，检查目标插件（含清单和内嵌依赖）
python ../plugin-creator/scripts/check_plugin_imports.py ~/.drifox/plugins/<name>
```

运行时验证（主题色实测 / 性能 / 跨环境 / 打包）按 `references/checklist.md` 执行；静态检查不能证明宿主可加载或交互正常。
**改样式/布局/重做卡片 → 先读 `references/checklist.md` §16「视觉自优化闭环」**：合成数据 → 独立预览进程连拍 → 读图 + 读数字 → 改 → 重拍，两三轮再交付。

## 6. 闭环

- 新踩的坑 → 写回 `references/pitfalls.md`（症状→原因→修法）；插件级流程坑 → `modifying.md`
- 技能改进 → writeback / 明确 none-with-reason
- 收尾前跑 §5 自检留证据

## 附：技能衔接

```
ui-plugin-creator（本技能）
├─ 🟡 新建插件 → plugin-creator 负责骨架，本技能负责界面
├─ 遵循 drifox-dev 编码规范 → drifox-dev/references/conventions.md
├─ 复杂功能拆多步 → subagent-driven-development
└─ 调试 bug → diagnose
```
