---
description: metadata 键总表——register_* 各扩展点支持的附加元数据，按消费方分组，含错误用法与排障
---

# metadata 键总表

`register_*` 方法的 `metadata` 参数是自由 dict，宿主按需读取特定键。**没有 schema 校验，写错键名静默失效**。这张表是唯一索引，按消费方分组。

> 判据：如果你要的键不在这张表里，它就不存在。别猜。

---

## 1. 浮动卡片（`register_floating_card`）

| 键 | 类型 | 消费位置 | 语义 |
|---|---|---|---|
| `hide_sidebar` | bool | `tab_panel.py:2457`、`workspace_page_host.py:70` | 该卡不进侧栏。入口只经命令 / 输入按钮 / 代码弹出 |
| `sidebar_group` | str | `tab_panel.py:2464` | `"custom"` 让内置插件的卡也收进「插件扩展」弹窗，不占常驻区；`"system"` 强制常驻 |
| `primary_entry` | str \| dict | `ui_plugin_registry.py:1896` | 声明式主入口。`"titlebar"` 简写，或 `{"kind": "titlebar"\|"sidebar", "label", "priority", "icon_path"}`。框架自动派生常驻入口并绑定回调 |
| `icon_dark` / `icon_light` | str | 多处图标解析 | 双主题卡片图标路径，`icon_light` 缺省回退 `icon_dark` |
| `stack` | bool | `ui_plugin_registry.py:3807`、`:3991` | 卡片进 dock 时置 `stackInDock` 属性，参与堆叠布局 |
| `auto_config_card` | bool | `ui_plugin_registry.py:3060`、`:4610` 等 | 标记「由 config_schema 自动生成」的设置卡，插件卸载时按此识别清理 |
| `sidebar_badge` | int \| str \| dict | `ui_slots.parse_sidebar_badge`、`tab_panel.py` `_apply_plugin_badges`、`tab_manager_window.py` `_sync_replace_tab_titles` | 侧栏行与标题栏 tab 的行尾胶囊。`int`/`str` = 文本；`{"text", "tooltip", "tone", "dot", "color", "bg"}` 自定义：`tone` ∈ `muted`（默认灰）/`accent`/`success`/`warning`/`danger`，`dot=True` 只画圆点不显示文字，`color`/`bg` 直接给 `#rrggbb` 覆盖 tone。值为 `0`/空串 = 不显示。改它只更新胶囊文本，不重建侧栏行 |
| `full_card` | bool | **无消费方** | ⚠️ 见下方「常见误区」 |

**`container` 与 `full_card` 的关系**：实际判据是 `info.container == "full"`（`tab_manager_window.py:4611`）。`full_card=True` 是历史遗留键，全仓零读取（已用 `grep full_card` 核实：只在 社区插件 `agent-trace`、`plugins/assistant_hub` 的注册处出现，无任何消费方）。新代码只写 `container="full"`。

---

## 2. 工作区页面（`register_workspace_page`）

| 键 | 类型 | 消费位置 | 语义 |
|---|---|---|---|
| `hide_sidebar` | bool | `workspace_page_host.py:70` | 不创建侧栏入口 |
| `primary_entry` | str \| dict | `workspace_page_host.py:90` | 声明式主入口，`"titlebar"` 会派生标题栏常驻 tab |
| `team_only` | bool | `workspace_page_host.py:109`、`:132`、`:153`、`:179` | 该页仅在团队会话上下文中显示；非团队会话时隐藏入口与内容 |

---

## 3. 工具（`tools/*.py` 的 `register`）

由工具注册表、发现索引、脚本调度器等消费（`is_protected()` / `is_no_prune()` / `is_no_offload()` / `is_interactive()` / `is_ui_managed()` / `permission_resolve_args()`，主程序内部实现）。

| 键 | 类型 | 判定方法 | 语义 |
|---|---|---|---|
| `protect` | bool | `is_protected()` | 压缩时完整保留，**不阻止**超阈值截断。异常时回退 True（保护优先） |
| `no_prune` | bool | `is_no_prune()` | 永不截断。与 `protect` 的分工：protect 只管压缩，no_prune 连超阈值截断也豁免。异常回退 False |
| `no_offload` | bool | `is_no_offload()` | 永不落盘（不进 `tool_result_persister`）。异常回退 False |
| `interactive` | bool | `is_interactive()` | 交互式工具（UI 弹窗/人工介入）。子智能体不执行这类工具 |
| `ui_managed` | bool | `is_ui_managed()` | 专属 UI 工具，不创建通用流式块，由专属 UI 处理 |
| `permission_task` | bool | `permission_resolve_args()` | 权限按 task 模式解析。默认从 `arguments["tasks"][0]["agent"]` 取 agent |
| `permission_task_agent` | bool | 同上 | 配合 `permission_task`：改用单个 `arguments["agent"]`（缺省 `"build"`），而非 `tasks` 列表 |
| `permission_arg` | str | 同上 | 权限按 plain 模式解析，取 `arguments[该键值]` 作为判定参数 |
| `subagent_task` | bool | `card_render_core.py:1489`、`render_helpers.py:1062`、`markdown_block_viewer.py:721`、`history_loader.py:37` | 渲染层按子智能体任务语义处理（表格样式 + 图标配色） |
| `discovery_intent` | str | `CapabilityIndex.registry_rows` | 复用匹配的宿主操作意图，不用于授予权限 |
| `ptc_parallel` | bool | 脚本执行器 | 仅显式允许安全、可重入的独立工具，限制见 `tools.md` |
| `ordered_calls` | bool | `chat_worker.py:4429` | 同轮多次调用该工具时强制按顺序执行，不并发 |
| `operation_icons` | dict | `render_helpers.py:695` | 按参数值切换图标。键为参数值，值为图标路径或资源名 |
| `open_preview` | callable | `registry.py:346` | 结果可被预览时的激活回调 |
| `preview_target` | callable | `registry.py:336` | 预览目标解析回调 |
| `on_plugin_unload` | callable | `plugin_tool_loader.py:680` | 插件卸载时调用的清理函数（如 `background_task.py:167` 传 `manager.shutdown`） |

**四个「豁免」键的优先关系**：`no_prune` ⊃ `protect`（no_prune 连截断也豁免，protect 只豁免压缩）。`no_offload` 独立管落盘。`ui_managed` 独立管流式块。四者可同时声明，见 `plugins/system-core/tools/task_tools.py:169`：

```python
metadata={"protect": True, "ui_managed": True, "no_offload": True}
```

---

## 4. 其他扩展点

| 扩展点 | 键 | 语义 |
|---|---|---|
| `register_window` | `group`（方法参数，非 metadata） | `"system"` / `"custom"` / 空（跟随插件归属） |
| `register_sidebar_item` | `group`（方法参数） | 同上 |
| `register_footer_stat` | `label` | 统计项显示名 |
| 会话对象 `session.metadata` | `_pending_session_refs` | **内部键，插件不要读写**。宿主用它暂存待注入的会话引用（`main_widget.py:7689`、`engine.py:527`） |

---

## 常见误区

**1. 以为 `full_card=True` 会开启「全窗口卡」**

不会。判据是 `container="full"`。写 `full_card=True` 但 `container="bottom"` 只是个普通底部卡。

**2. 以为 `hide_sidebar` 能隐藏所有入口**

它只挡侧栏。标题栏 tab（`primary_entry`）、命令（`/<card_id>`）、输入按钮、代码弹出都还能唤起卡片。要彻底不出现，别注册入口。

**3. 以为 `protect` 能防止截断**

不能。`protect` 只管压缩阶段的完整保留，超阈值截断照常。防截断用 `no_prune`。

**4. 以为 `metadata` 有 schema 校验**

没有。键名拼错、类型写错都是静默失效。改完在 [Agent Trace 注册代码](https://github.com/martin98-afk/drifox-plugins/blob/main/plugins/agent-trace/ui/__init__.py) 的注册里对照一遍有没有对应消费方。

---

## 排障

| 症状 | 原因 |
|---|---|
| 卡片还是出现在侧栏 | `hide_sidebar` 写在了 `metadata` 外层，或该插件已注册独立 sidebar 项（sidebar 优先，卡片派生被跳过） |
| `primary_entry` 声明了但没派生出口 | `kind` 拼错（只认 `"titlebar"` / `"sidebar"`），或 `card_id` 已存在同名命令 |
| 工具结果仍被截断 | 声明的是 `protect` 而不是 `no_prune` |
| 工具结果仍落盘 | `no_offload` 没声明，或插件 `api_version >= 2` 但 capabilities 没列 `file.open` 相关能力 |
| 同轮多工具调用还是并发 | `ordered_calls` 只对声明该键的工具生效，且需同轮调用次数 > 1 |
