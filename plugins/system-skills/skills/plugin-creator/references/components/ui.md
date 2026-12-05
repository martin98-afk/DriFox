---
description: UI（界面组件）开发指南——文件位置、最小模板、关键约束、排障与样例
---

# UI（界面组件）组件开发

> 🟡 **UI 插件开发请调用 `ui-plugin-creator` 技能。**
> 此处仅提供架构参考与双技能桥接信息。

### 文件位置

```
<plugin>/ui/
├── __init__.py          ← 必须定义 register_ui(registry)
└── *.py                 ← widget 模块
```

### register_ui 模板

```python
def register_ui(registry):
    """由 UIPluginRegistry 加载钩子（PluginManager._load_plugin_ui）调用。"""

    # 注册浮动卡片（自动注册同名命令 /<card_id>）
    registry.register_floating_card(
        plugin_name="my-plugin",
        card_id="my-card",
        widget_class=MyCardWidget,     # QWidget 子类，__init__(parent=None)
        container="left",
        title="我的卡片",
        default_visible=False,
    )

    # 注册内容块渲染器
    registry.register_content_renderer(
        plugin_name="my-plugin",
        type_name="my-content",
        render_func=my_render_func,    # (meta_dict, widget) -> HTML 字符串
    )
```

### UI 扩展点总表（UIPluginRegistry 实测 17 个注册方法，两层）

**常用层**：

| 扩展点 | 注册方法（关键参数） | 场景 |
|--------|---------------------|------|
| 浮动卡片 | `register_floating_card(plugin_name, card_id, widget_class, container, title, default_visible, context_provider, metadata)` | 独立面板/仪表板；自动注册 `/<card_id>` 命令；widget_class 需接受 parent；`metadata["primary_entry"]` 可声明式派生标题栏 tab / 侧栏项（一处注册多处分发，见下） |
| 内容块渲染器 | `register_content_renderer(plugin_name, type_name, render_func, priority)` | 消息流中自定义类型内容的 HTML 渲染；render_func(data, context) -> HTML |
| 消息元素工厂 | `register_message_factory(plugin_name, name, condition_func, factory_func, priority)` | 高级：condition 命中时接管整条消息的构造 |
| 欢迎 tab | `register_welcome_tab(plugin_name, mode_key, label, render_func, priority)` | 欢迎卡片新增 tab；render_func(ctx) -> 完整 HTML |
| 侧边栏项 | `register_sidebar_item(plugin_name, item_id, label, icon_path, group, default_visible, priority, on_click, card_id)` | 左侧导航自定义入口；on_click(ctx)；`card_id` 声明式绑定浮动卡（框架生成 toggle 回调，开关语义） |
| 输入框按钮 | `register_input_button(plugin_name, button_id, icon_path, icon_light_path, tooltip, group, priority, on_click, on_right_click)` | 输入区旁自定义按钮 |
| 右键菜单 | `register_context_menu_action(plugin_name, action_id, target, label, action_func, enabled_func, separator_before, priority)` | 定制上下文菜单；action_func(ctx)->bool |
| 设置卡片 | `register_settings_card(plugin_name, card_id, title, widget_class, group, priority, section)` | 设置页自定义卡片 |
| 标题栏配套列表 | `register_titlebar_list(plugin_name, tab_id, label, widget_factory, ...)` | 顶部常驻 tab 替换会话列表及「新建对话」行。传 `card_id` 可同步打开右侧详情，宿主默认提供窄栏展开按钮；实现 `set_compact(bool)` 可自绘折叠态。点击、命令和快捷键均同步列表 |

**高级层（一行签名）**：

| 扩展点 | 签名要点 |
|--------|---------|
| 内联标签渲染 | `register_tag_renderer(plugin_name, tag_name, render_func(content, ctx)->HTML, priority)`；纯函数，禁止碰 Qt widget |
| 围栏渲染 | `register_fence_renderer(plugin_name, lang, render_func, streaming_placeholder, priority, assets, bridge_permissions)`；**保留 lang 不可劫持：echarts, mermaid, svg, html, widget** |
| 欢迎动作 | `register_welcome_action(plugin_name, action, handler(content, ctx))`；欢迎 tab HTML 内 `.context-tag` 点击派发，后注册覆盖先注册 |
| @提及提供者 | `register_mention_provider(plugin_name, provider_id, list_func()->[{...}], on_selected)`；条目渲染在 @ 卡片顶部 |
| 标题栏 tab | `register_titlebar_tab(plugin_name, tab_id, label, icon_path, on_click, card_id, priority)`；icon 无主题感知，建议纯文字 label；`card_id` 声明式绑定浮动卡（框架生成唤出回调，已可见忽略不关闭） |

标题栏列表工厂签名为 `widget_factory(parent, context)`，首次选中该 tab 时惰性调用。宿主会缓存返回的 `QWidget`，并在插件热重载或卸载时销毁。context 包含 `tab_id`、`list_id`、`panel`、`main_widget`、`window_id`、`services` 和 `capabilities`。选择内置「对话」tab 会恢复原生对话列表。

完整例子见 `ui-plugin-creator/examples/titlebar-list/`，注册模板见 `ui-plugin-creator/references/templates-entries.md` §11。

**主入口声明（推荐，一处注册多处分发）**：在 `register_floating_card` 的 metadata 里声明
`"primary_entry": {"kind": "titlebar" | "sidebar", "label": str, "priority": int, "icon_path": str}`
（或简写 `"primary_entry": "titlebar"`），框架自动派生常驻入口，插件无需手写 tab/侧栏注册与回调绑定。派生入口随插件卸载自动注销。旧写法（手写 `on_click` + `toggle_floating_card`）仍然兼容，但新代码一律用声明式。
| 工作台页签 | `register_workbench_tab(plugin_name, page_id, label, widget_class, priority)`；同 page_id 高优先级覆盖 |
| 工作区页面 | `register_workspace_page(plugin_name, page_id, title, widget_class, icon_path, icon_light_path, order_hint)`；icon_light_path 双主题 |
| 槽位条目 | `register_slot_entry(region_id, entry_id, plugin_name, priority, payload)`；宿主须先 `declare_region` 声明区域 |
| UI 模块 | `register_ui_module(module_id, factory, plugin_name, priority)`；factory 延迟构造，多实现并存胜者=最高 priority，**覆盖系统实现须 priority≥100** |

### 参考

- 浮动卡片案例：`plugins/context-usage-stats/`、`plugins/file-tree/`
- 完整 UI 插件：`plugins/plugin-marketplace/`
- 欢迎页 tab 案例：`plugins/welcome_changelog/`
- **开发 UI 插件**：调用 `ui-plugin-creator` 技能（最小骨架见其 `examples/`）

---
