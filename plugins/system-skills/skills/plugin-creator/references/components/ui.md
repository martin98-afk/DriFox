---
description: UI（界面组件）开发指南——文件位置、最小模板、关键约束、排障与样例
---

# UI（界面组件）组件开发

> 🟡 **UI 插件开发请调用 `ui-plugin-creator` 技能。**
> 此处仅提供架构参考与双技能桥接信息。

### 整窗改造

独立对话前端、自建输入框和消息气泡、通过能力池替换聊天界面时，用 `plugin_workspace` 的 `{"action":"guide","ui":"frontend"}` 查询协议，再用 `ui="frontend"` 创建空白草稿。仅通过会话能力访问后端。

保留布局给原控件换肤、增加动效或描边，用 plugin_workspace 的 `{"action":"guide","ui":"surface"}`。创建和试运行均指定 ui=surface。

重排原控件、替换整个 UI、全窗接管或保留原输入框重做桌面时，通过 `plugin_workspace` 查询 `{"action":"guide","components":["ui"],"ui":"desktop"}`。同样用 `ui="desktop"` 创建独立用户插件草稿，声明布局服务并自己实现原生 Qt 视图。

### WebView 混合插件

普通页面创建时选 `"ui":"web"`。长列表选 `"ui":"web-list"` 可生成带定高虚拟滚动、按 ID 合并行更新和版本恢复的可运行示例。用 `plugin_workspace` 查询 `{"action":"guide","components":["ui"],"ui":"web-list"}`，可查看首开、状态同步、回收、滚动和验证方法。续作保留原草稿，先核对现有桥接方法。

### 多前端支持声明（DriFox 应用层）

在插件 `.drifox-plugin/plugin.json` 中可选择声明 `"frontends": ["pyqt5", "electron", "swiftui"]`。只填写已实际实现的呈现端；标识符使用小写 ASCII 字母、数字、下划线或连字符（以字母开头）。缺省时旧 UI 插件视为 PyQt5，未声明呈现端的纯后端插件不受限制。单个包可以同时包含多个呈现端，但清单仅用于兼容性检查，不会自动生成或加载 Electron/Swift 界面。Qt 内嵌 WebView 属于 `pyqt5`。该字段仅约束标准 `components.ui`（含 stdio UI），主题和启动动画资源继续使用现有兼容机制；仅有此类资源而没有 UI 的插件不能声明该字段。

插件市场在安装及更新前，包括下载落盘前核对实际清单：不匹配的纯 UI 插件不能安装；明确同时声明后端组件的插件可安装，当前 Qt 宿主跳过其不兼容 UI，市场提示仅后端可用。现阶段内置插件仅声明 `pyqt5`。推荐按 `ui/<运行时>/` 分目录：`ui/pyqt5/__init__.py` 优先，目录不存在时回退既有 `ui/__init__.py`。新目录存在但代码错误时保留上一代，不隐式降级；明确移除新目录后可回退旧入口。未来其他前端使用 `ui/electron/`、`ui/swiftui/`，尚无对应生产加载器。各前端需实现自己的加载器并调用相同后端能力，保持独立的 UI 注册和卸载。Zero 通用引擎不解析该应用层字段。

### 文件位置

新建规范目录可使用 `scaffold_ui.py --canonical`，普通草稿工具暂沿用兼容目录，不强制存量迁移。

```
<plugin>/ui/
├── __init__.py          ← 必须定义 register_ui(registry)
└── *.py                 ← widget 模块
```

清单需要声明 `"ui.slots"`。在 `register_ui(registry)` 内获取 `slots = registry["ui.slots"]`。按 `slots("list")` 返回的参数使用 `slots("register", slot=..., entry_id=..., **options)`。插件身份由能力池提供，卸载自动回收。不要导入宿主注册表或调用其控件构造方法。

### register_ui 模板

```python
def register_ui(registry):
    """由 UIPluginRegistry 加载钩子（PluginManager._load_plugin_ui）调用。"""

    # 注册浮动卡片（自动注册同名命令 /<card_id>）
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="my-card",
        widget_class=MyCardWidget,
        container="left",
        title="我的卡片",
        default_visible=False,
    )

    # 注册内容块渲染器
    registry["ui.slots"]("register", slot="message:content", entry_id="my-content", render_func=my_render_func)
```

### UI 槽位及配套服务

> 📌 **本表是扩展点与 metadata 的权威清单**。`ui-plugin-creator` 技能只维护「怎么写」的模板与踩坑，清单以本文件为准。metadata 各键的完整语义见 `components/metadata-keys.md`。

**常用层**：

| 扩展点 | 槽位与关键参数 | 场景 |
|--------|---------------------|------|
| 浮动卡片 | `card:floating · entry_id, widget_class, container, title, default_visible, context_provider, metadata` | 独立面板/仪表板；自动注册 `/<card_id>` 命令；widget_class 需接受 parent；`metadata["primary_entry"]` 可声明式派生标题栏 tab / 侧栏项（一处注册多处分发，见下）；`metadata["hide_sidebar"]=True` 该卡不进侧栏（见「侧栏可见性规则」） |
| 独立弹窗 | `window · entry_id, widget_class, title, icon_path, width, height, min_width, min_height, context_provider, metadata, register_command, group` | 顶级窗口，可脱离主窗摆放；自动进左侧插件栏（点击开/关，右键「弹出」）；卸载/退出时销毁。`register_command=False` 关掉 `/<window_id>` 命令噪音（popout 合成窗即如此） |
| 内容块渲染器 | `message:content · entry_id, render_func, priority` | 消息流中自定义类型内容的 HTML 渲染；render_func(data, context) -> HTML |
| 消息元素工厂 | `message:factory · entry_id, condition_func, factory_func, priority` | 高级：condition 命中时接管整条消息的构造 |
| 欢迎 tab | `welcome:tab · entry_id, label, render_func, priority` | 欢迎卡片新增 tab；render_func(ctx) -> 完整 HTML；耗时采集必须回 GUI 线程单次通知（worker 禁 publish / 禁碰 QWidget，见 `ui-plugin-creator/references/templates-welcome-tab.md` §8.6） |
| 侧边栏项 | `sidebar · entry_id, label, icon_path, group, default_visible, priority, on_click, card_id` | 左侧导航自定义入口；on_click(ctx)；`card_id` 声明式绑定浮动卡（框架生成 toggle 回调，开关语义） |
| 输入框按钮 | `toolbar:input · entry_id, icon_path, icon_light_path, tooltip, group, priority, on_click, on_right_click` | 输入区旁自定义按钮 |
| 右键菜单 | `menu:<target> · entry_id, label, action_func, enabled_func, separator_before, priority` | 定制上下文菜单；action_func(ctx)->bool |
| 设置卡片 | `settings:<section> · entry_id, title, widget_class, group, priority` | 设置页自定义卡片（挂进已有分区的卡片流） |
| 设置大 tab | `settings-tab · entry_id, title, widget_class, icon, priority, metadata` | 系统设置左侧导航一级分页，整页自定布局；懒实例化，首次进入才构造。复杂配置界面用这个，不要塞卡片 |
| 标题栏配套列表 | `titlebar:list · entry_id, label, widget_factory, ...` | 顶部常驻 tab 替换会话列表及「新建对话」行。传 `card_id` 可同步打开右侧详情，宿主默认提供窄栏展开按钮；实现 `set_compact(bool)` 可自绘折叠态。点击、命令和快捷键均同步列表 |
| 标题栏内嵌 widget | `titlebar:widget · entry_id, widget_factory, priority, metadata` | 标题栏某个 slot 位置塞自定义控件；同 slot 高优先级覆盖；窗口 build 时装配 |
| 工作台页签 | `workbench:page · entry_id, label, widget_class, priority` | 右侧工作台页签；同 page_id 高优先级覆盖 |
| 工作区页面 | `workspace:page · entry_id, title, widget_class, icon_path, icon_light_path, order_hint` | 工作区整页；`metadata["hide_sidebar"]=True` 或 `metadata["primary_entry"]="titlebar"` 可改入口落点（见下） |

**高级层（一行签名）**：

| 扩展点 | 签名要点 |
|--------|---------|
| 内联标签渲染 | `message:tag · entry_id, render_func(content, ctx)->HTML, priority`；纯函数，禁止碰 Qt widget |
| 围栏渲染 | `message:fence · entry_id, render_func, streaming_placeholder, priority, assets, bridge_permissions`；**保留 lang 不可劫持：echarts, mermaid, svg, html, widget** |
| 欢迎动作 | `welcome:action · entry_id, handler(content, ctx)`；欢迎 tab HTML 内 `.context-tag` 点击派发，重复 ID 会被拒绝 |
| @提及提供者 | `input:mention · entry_id, list_func()->[{...}], on_selected`；条目渲染在 @ 卡片顶部 |
| 标题栏 tab | `titlebar:tab · entry_id, label, icon_path, on_click, card_id, priority`；icon 无主题感知，建议纯文字 label；`card_id` 声明式绑定浮动卡（框架生成唤出回调，已可见忽略不关闭） |
| 消息身份显示名 | `identity:name · entry_id, resolve_func(ctx)->str, priority, metadata`；ctx 含 role / session_id / team_agent / window_id；返回空串表示未提供 |
| 消息身份头像 | `identity:avatar · entry_id, resolve_func, priority, metadata`；与显示名独立通道，同 id 去重 |
| 消息卡片内嵌面板 | `message:inline · entry_id, widget_class, order=100, metadata=None, history_loader=None, title="", icon=""`；传 title 后宿主绘制可折叠标题，内容可用 panel_summary() 与 summaryChanged() 更新摘要；attach 时懒创建并缓存；实现 `heightChanged` 信号会被接到卡片高度补偿；`history_loader(batch, host)` 供会话重载回看 |
| 页脚统计 | `footer:stat · entry_id, provider, priority, metadata`；消息卡片页脚左区信息项；回调在主线程，须纯内存快速计算，禁阻塞/弹 UI |
| 页脚按钮 | `footer:action · entry_id, icon_path, icon_light_path, tooltip, on_click, priority, role, metadata`；页脚右侧 hover 按钮组；`role` ∈ `assistant` / `user` / `both`，非法值回退 assistant |
| 文件打开接管 | `file:opener · entry_id, can_open, open_file, priority, metadata, accepts_meta`；交系统默认程序前按 priority 问 `can_open`，命中调 `open_file`，返回 False 放弃接管继续问下一家。**须声明能力 `file.open`** |
| 槽位条目 | `自定义区域 · region_id, entry_id, priority, payload, metadata`；宿主须先 `declare_region(region_id, kind, description)` 声明区域 |
| UI 模块 | `module · entry_id, factory, priority`；factory 延迟构造，多实现并存胜者=最高 priority，**覆盖系统实现须 priority≥100** |
| 输出模式 | `message:output · entry_id, name, description, groups, css, summary, plan, view_factory, streaming_layout`；替换消息排版方式；`streaming_layout` 必须引用已注册的单阶段排版模块，否则抛 ValueError |
| 服务实例 | `register_service(name, instance, plugin_name)`；全局单实例服务槽（无窗口语义），主程序 `get_service` 同步查询。按窗口的对象走 `window_services`，别用这个 |
| 云同步目录 | `register_sync_directory(plugin_name, provider)`；注册本地目录进云同步监控（数据外发）；未声明能力 `sync.register` 直接返回 False |
| 云同步文件 | `register_sync_file(plugin_name, provider_id, adapter)`；登记单文件路径与合并策略，所有权随插件生命周期 |
| UI 命令 | `command · entry_id, description, handler, override_external`；UI 命令唯一登记入口（浮动卡/工作台页/工作区页的命令都经此收口） |

标题栏列表工厂签名为 `widget_factory(parent, context)`，首次选中该 tab 时惰性调用。宿主会缓存返回的 `QWidget`，并在插件热重载或卸载时销毁。context 包含 `tab_id`、`list_id`、`panel`、`main_widget`、`window_id`、`services` 和 `capabilities`。选择内置「对话」tab 会恢复原生对话列表。

完整例子见 `ui-plugin-creator/examples/titlebar-list/`，注册模板见 `ui-plugin-creator/references/templates-entries.md` §11。

### 侧栏可见性规则（「我的插件为什么没在左边出现」）

侧栏条目分三档，不是全有或全无：

| 情况 | 左侧栏表现 |
|---|---|
| 仓库内置插件（`type: system` 或用户影子副本 `overridden_by=system`） | 进常驻区，直接一行 |
| 用户目录安装的插件（`~/.drifox/plugins/`） | 收进「插件扩展」折叠入口，只显示数量徽标，点开是网格弹窗 |
| 注册时带 `metadata={"hide_sidebar": True}` | 完全不进侧栏，只能经命令 / 输入按钮 / 代码弹出 |
| 工作台页或浮动卡声明 `metadata={"primary_entry": "titlebar"}` | 派生标题栏常驻 tab，不进侧栏 |
| `popout:` 前缀的合成弹窗 | 不进侧栏（避免与源卡片重复条目） |

归属判定优先序：用户 pin > 显式 `group` > 插件归属。调整手段：

- 彻底不出现 → `metadata={"hide_sidebar": True}`
- 内置插件也收进「插件扩展」弹窗 → 浮动卡 `metadata={"sidebar_group": "custom"}`
- 长期占一行 → `sidebar · ..., group="system"`，或右键「固定到常驻区」（写 `app_state.json` 的 `pinned_plugins`）
- 同插件已注册独立 sidebar 项时 → 它的浮动卡不再派生侧栏条目（sidebar 优先）

**主入口声明（推荐，一处注册多处分发）**：在 `card:floating` 的 metadata 里声明
`"primary_entry": {"kind": "titlebar" | "sidebar", "label": str, "priority": int, "icon_path": str}`
（或简写 `"primary_entry": "titlebar"`），框架自动派生常驻入口，插件无需手写 tab/侧栏注册与回调绑定。派生入口随插件卸载自动注销。旧写法（手写 `on_click` + `toggle_floating_card`）仍然兼容，但新代码一律用声明式。
**行尾胶囊（计数/状态点）**：同一份 metadata 里写 `"sidebar_badge"`，侧栏行与标题栏 tab 都会显示：
```python
metadata={"sidebar_badge": 3}                                   # 灰色数字胶囊
metadata={"sidebar_badge": {"text": "NEW", "tone": "danger"}}    # 预设色文本
metadata={"sidebar_badge": {"dot": True}}                        # 只画圆点，不显示数字
metadata={"sidebar_badge": {"dot": True, "bg": "#22c55e"}}       # 自定义颜色
```
`tone` 取 `muted`/`accent`/`success`/`warning`/`danger`；`0` 或空串 = 不显示。改它的值只需重新
`card:floating`（同 card_id 覆盖），宿主只更新胶囊文本，不重建侧栏行。

### 不在 `ui/` 里的注册表

以下注册表不归 `UIPluginRegistry` 管，走各自组件文档：

| 注册表 | 干什么 | 文档 |
|---|---|---|
| `ContributionRegistry` | 运行时注入斜杠命令 / 动态技能源 / 智能体定义 | `components/commands.md`、`components/skills.md`、`components/agents.md` |
| `ContextPolicyRegistry` | 上下文 tier 与预算解析器（`register_tier` / `register_budget_resolver`） | 暂无专文，契约见 [上下文策略](protocol-layer.md)（可 import） |
| `StreamSinkRegistry` | 归一化 StreamEvent 接收器，无该 id 回退 `openai_chat` | `components/model-adapters.md` |
| `TransportRegistry` | 协议传输器，无该 id 回退 `openai_chat`，全无返回 None | `components/model-adapters.md` |
| `SubagentExecutorRegistry` | 按 `executor.kind` 选子代理执行器（UI 侧同名方法见上表） | 暂无专文 |
| `window_services` | 按 `window_id` 分桶的窗口级服务槽，多窗口各持一份实例 | 暂无专文 |

### 参考

- 浮动卡片案例：`plugins/context-usage-stats/`、`plugins/file-tree/`
- 完整 UI 插件：`plugins/plugin-marketplace/`
- 欢迎页 tab 案例：`plugins/welcome_changelog/`
- **开发 UI 插件**：调用 `ui-plugin-creator` 技能（最小骨架见其 `examples/`）

---
