# 前端插槽与 UI 插件

清单的 `capabilities` 需要声明 `"ui.slots"`。插件从入口取得当前前端的能力，按 `list` 返回的槽位和参数挂载。所有界面条目都使用 `register` 和 `unregister`，由能力池绑定插件身份。无需传入插件名或导入宿主注册表。

```python
def register_ui(registry):
    slots = registry["ui.slots"]
    available = {row["id"] for row in slots("list")}
    if "workbench:page" in available:
        slots("register", slot="workbench:page", entry_id="demo:report",
              label="报告", widget_class=ReportPage)
```

插件可用 `slots("unregister", slot="workbench:page", entry_id="demo:report")` 提前撤销。作用域销毁或插件卸载时自动清理。更新卡片角标用 `update`，详见[能力说明](capabilities.md#前端插槽uislots)。

### 入口与控制权限

`register_ui(registry)` 的参数是当前插件的前端门面。它按白名单提供已挂载视图的操作，`registry["ui.slots"]` 用于注册界面条目。给现有控件换肤可声明 `ui.surfaces`，用 `registry["ui.surfaces"]` 定位、绘制和撤销。参见[原窗口装饰指南](../../plugins/system-skills/skills/ui-plugin-creator/references/surfaces.md)。前端新增内部方法不会自动成为插件接口。`service.qt_frontend:registry` 只提供视图控制，不能取得加载入口的注册能力。隔离视图只接收对应视图桥支持的插槽。

- `registry.chat_window_snapshot()` 返回窗口映射的浅拷贝。修改返回的字典不影响宿主索引。
- `registry.view_command_names(owner)` 只返回名称。调用时用 `registry.invoke_view_command(name, args, owner=owner)` 核对归属，不转交处理函数。
- `registry.reveal_floating_card(card_id)` 确保可见，`registry.toggle_floating_card(card_id)` 切换显示。`registry.open_window(window_id)` 和 `registry.open_workbench_page(page_id)` 打开已注册内容。

白名单用于约束公开 API。进程内原生插件仍运行可信 Python 代码，执行不可信内容应使用隔离进程。

## 1. Qt 插槽参数

DriFox 0.8.0 的插件可从 `drifox_zero.sdk` 按需导入 PyQt5 控件。设置页使用 `ExpandSettingCard`，
向 `viewLayout` 添加表单行，向 `addWidget` 传入标题栏控件。动态增删行后调用 `_adjustViewSize()`。
弹窗可使用 `FormDialog(parent)`，向 `viewLayout` 添加内容并设置 `yesButton` 和 `cancelButton` 的文案。
菜单使用 `CheckableMenu` 和 `Action`，图标使用 `AppIcon`，深浅主题切换可通过 `on_theme_changed` 订阅。

插件设置表单可直接使用 SDK 的 `LineEdit`、`PasswordLineEdit`、`SearchLineEdit`、`TextEdit`、`SpinBox`、`ComboBox` 和 `EditableComboBox`。
这些控件与 `config_schema` 自动生成的表单共用主题样式。下拉框会按可用宽度省略长文字，读取完整值可用 `currentText()` 或 `currentData()`。
在控件上直接调用 `setStyleSheet()` 会替换默认样式，插件需自行维护主题切换时的外观。

### 1.1 渲染器 / 工厂（内容层）

```python
def register_ui(registry):
    # 自定义内容块渲染器（content 中 custom_type 字段的分发目标）
    registry["ui.slots"](
        "register",
        slot="message:content",
        entry_id=type_name,
        render_func=render_func,
        priority=0,
        metadata=None,
    )  # render_func: (data: dict, context) -> str(HTML)

    # 消息文本内联标签渲染器（LLM 输出中的 <tag>...</tag> 块 → 卡片 HTML）
    registry["ui.slots"](
        "register",
        slot="message:tag",
        entry_id=tag_name,
        render_func=render_func,
        priority=0,
        metadata=None,
    )  # render_func: (content: str, ctx: dict) -> str(HTML)；ctx 含 tag/completed/compact

    # 消息正文 fence 代码块渲染器（``<lang>`` 的渲染方式，内置 echarts/mermaid/svg/html 不可劫持）
    registry["ui.slots"](
        "register",
        slot="message:fence",
        entry_id=lang,
        render_func=render_func,
        streaming_placeholder=None,
        priority=0,
        assets=None,
        bridge_permissions=None,
        metadata=None,
    )  # render_func: (code: str, ctx: dict) -> str(HTML 片段)，纯函数（后台线程调用）
       # assets: {"js": "ui/assets/fence/x.js", "css": ...}（相对插件根，宿主按需注入）
       # bridge_permissions: 桥权限声明，取值见 FENCE_BRIDGE_PERMISSIONS（如 "theme"/"sendPrompt"/"storage"）

    # 消息元素工厂（condition 命中才接管该消息的 widget 构建）
    registry["ui.slots"](
        "register",
        slot="message:factory",
        entry_id=name,
        condition_func=condition_func,
        factory_func=factory_func,
        priority=0,
    )  # condition_func: (message) -> bool；factory_func: (message, parent) -> QWidget

    # 欢迎卡片插件 tab
    registry["ui.slots"](
        "register",
        slot="welcome:tab",
        entry_id=mode_key,
        label=label,
        render_func=render_func,
        priority=0,
        metadata=None,
    )  # mode_key 同时是 welcome mode 值，避开系统内置 sessions/projects

    # 欢迎卡片点击动作（.context-tag 的 data-type 派发）
    registry["ui.slots"]("register", slot="welcome:action", entry_id=action, handler=handler, metadata=None)  # handler: (content: str, ctx: dict) -> None；建议动作名带插件前缀

    # @ 提及条目提供者（@ 卡片顶部渲染的条目源）
    registry["ui.slots"](
        "register",
        slot="input:mention",
        entry_id=provider_id,
        list_func=list_func,
        on_selected=None,
        metadata=None,
    )  # list_func: () -> List[dict]，同步主线程调用；on_selected: (entry, ctx) -> None
```

### 1.2 浮动卡 / 常驻元素（控件层）

```python
def register_ui(registry):
    # 浮动卡片（container 可选 top、bottom、left、right、full 或当前对话的 completion）
    # left 卡片在会话列表右侧打开。列表先让位为图标栏，关卡片时恢复打开前的状态。
    # 拖外侧分隔条改变整栏宽度，拖内侧分隔条在列表和插件之间分配宽度。
    # 插件展开后至少保留 240 个逻辑像素。开合动画中的临时尺寸不写入宽度偏好。
    # 在图标栏主动展开会话列表会收起当前停靠的左卡，独立弹窗保持打开。
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id=card_id,
        widget_class=widget_class,
        container=container,
        title="",
        default_visible=False,
        metadata=None,
        context_provider=None,
    )  # 自动注册命令 /{card_id}；context_provider 可选覆盖全局上下文；
       # metadata["primary_entry"] = {"kind": "titlebar"|"sidebar", ...} 可声明式
       # 派生常驻入口（tab 唤出语义 / 侧栏 toggle 语义），插件无需手写 on_click 绑定

    # 侧边栏插件项（独立扩展点，与浮动卡解耦；card_id 声明式绑定等价派生）
    registry["ui.slots"](
        "register",
        slot="sidebar",
        entry_id=item_id,
        label=label,
        icon_path="",
        group="custom",
        default_visible=True,
        priority=0,
        on_click=None,
        card_id="",
        metadata=None,
    )

    # 输入区工具栏按钮（position: "start"|"before:<id>"|"after:<id>"|"end"）
    registry["ui.slots"](
        "register",
        slot="toolbar:input",
        entry_id=button_id,
        icon_path="",
        icon_light_path="",
        tooltip="",
        group="plugin",
        priority=0,
        on_click=None,
        on_right_click=None,
        metadata=None,
        position="end",
    )  # icon_path 深色 / icon_light_path 浅色（缺省回退深色），主题切换自动刷新

    # 右键菜单项（target: "message_card"|"tab"|"input_area"；按目标选择 menu:<target> 槽位）
    registry["ui.slots"](
        "register",
        slot="menu:message_card",
        entry_id=action_id,
        label=label,
        action_func=action_func,
        enabled_func=None,
        separator_before=False,
        priority=0,
        metadata=None,
    )  # action_func: (ctx) -> bool（返回 True 表示已处理）；enabled_func: (ctx) -> bool 控制灰显

    # 设置面板卡片（section: "plugins"|"llm"|"common"|"appearance"|"update"）
    registry["ui.slots"](
        "register",
        slot="settings:plugins",
        entry_id=card_id,
        title=title,
        widget_class=widget_class,
        group="plugin",
        priority=0,
        metadata=None,
    )

    # 设置面板独立大 tab（插件完整自定义配置页，适合复杂配置界面）
    registry["ui.slots"](
        "register",
        slot="settings-tab",
        entry_id=tab_id,
        title=title,
        widget_class=widget_class,
        icon=None,
        priority=0,
        metadata=None,
    )  # 导航项插在「插件」项之后（priority 降序）；页面懒实例化（首次进入才构造）
       # widget_class(parent)；页面自主布局/滚动/主题，宿主只负责导航挂载与生命周期
       # tab_id 插件内唯一（注册表 key = {plugin_name}:{tab_id}，防跨插件冲突；禁含 ":"）

    # 消息卡内嵌面板（assistant 气泡末尾的通用槽位：正文/任务看板之后、页脚之前）
    # 与浮动卡互补——无独立容器/标题/命令，生命周期跟随卡片，宿主在「新卡出现」时
    # 迁卡（旧卡摘除、新卡接管，语义同任务看板）。非独立可触发界面，不联动命令。
    registry["ui.slots"](
        "register",
        slot="message:inline",
        entry_id=panel_id,
        widget_class=widget_class,
        order=100,
        metadata=None,
        title="报告",
        icon="Search",
    )  # widget_class(parent)；面板定义 heightChanged 信号即自动接卡片高度锚定
       # 契约：必须上报「实际占高」（max(sizeHint, height) 口径），隐藏态按 0 记账
       # 宿主侧：MessageCard.ensure_inline_panel / get_inline_panel / remove_inline_panel
       # 取用：registry.attach_card_inline_panel(panel_id, main_widget=mw) → 实例
       #        registry.detach_card_inline_panel(panel_id)（卸载路径，按窗口分桶）
       # metadata={"while_streaming": True} 的面板只在当前流中创建，流结束时自动移除。
       # 合并到回复底部可实现 set_tabbed(True) 和 inline_tab()。后者无内容时返回 None，否则返回含 title、count、icon、summary 的字典。
       # 可选 extra 提供额外统计，live 标识运行中，open 建议初始展开。内容变化后发出 heightChanged。
       # 合并后 set_tabbed(True) 隐藏自身标题并展开内容，宿主按注册顺序负责切页、铺平和收放。
       # 列表行可复用 drifox_zero.sdk.InlinePanelStyle。layout_row(layout, icon_width, detail=True)
       # 对齐图标和多行文字。单行省略 detail，主副文字分别使用 text_css() 和 text_css(secondary=True)。
       # 切换主题时重新应用 row_css(行对象名)、action_css(按钮选择器) 和 style_more(按钮, 是否展开)。

    # 服务实现反置（主程序只留门面，业务实现在插件里）
    registry.register_service(
        name, instance, plugin_name="",
    )  # 主程序经 UIPluginRegistry.get_service(name) 取（history / worktree / subagent_session 先例）

    # 标题栏常驻 tab（无 × 关闭钮；点击走 on_click 回调自展示，主程序不接管内容区）
    registry["ui.slots"](
        "register",
        slot="titlebar:tab",
        entry_id=tab_id,
        label=label,
        icon_path="",
        on_click=None,
        priority=0,
        metadata=None,
        list_factory=None,
    )

    # 标题栏常驻 tab + 左侧当前会话列表区域的插件列表
    registry["ui.slots"](
        "register",
        slot="titlebar:list",
        entry_id=tab_id,
        label=label,
        widget_factory=widget_factory,
        icon_path="",
        on_click=None,
        priority=0,
        metadata=None,
        card_id="",
    )  # widget_factory: (parent, context) -> QWidget；首次点击时惰性创建
       # 列表替换「新建对话」和当前会话列表，点击「对话」tab 返回内置列表。
       # context 含 tab_id/list_id、main_widget、window_id、services、capabilities。

    # 右侧工作台 page（WorkbenchPanel 页签：按 order_hint 排序，注册即得 /{page_id} 命令）
    registry["ui.slots"](
        "register",
        slot="workbench:page",
        entry_id=page_id,
        label=label,
        widget_class=widget_class,
        priority=0,
        metadata=None,
    )

    # 工作区页面（Phase G，见 ui-workspace.md）
    registry["ui.slots"](
        "register",
        slot="workspace:page",
        entry_id=page_id,
        title=title,
        widget_class=widget_class,
        icon_path="",
        icon_light_path="",
        order_hint=500,
        metadata=None,
    )

    # 本地文件打开接管（宿主「交系统默认程序」之前的插件优先链）
    registry["ui.slots"](
        "register",
        slot="file:opener",
        entry_id=opener_id,
        can_open=lambda path: True,
        open_file=lambda path: True,
        priority=0,
        metadata=None,
    )  # 宿主入口：registry.try_open_local_file(path) -> bool
       # 优先级降序逐个问 can_open，命中即调 open_file；返回 False 继续问下一家，
       # 全都没接（或全都抛异常）才走 QDesktopServices。单插件异常只让它自己出局。
       # 现网消费点：plugins/qt_frontend/main_widget.py::_on_open_file_requested（工具卡文件地址点击）
       # 现网实现：plugins/file-tree（图片/markdown/文本 → 工作台文件树页预览）
```

详见 [`docs/plugin-architecture.md`](../plugin-architecture.md) 466-477 行。

> **标题栏列表槽位**：`titlebar:list` 会同时注册一个常驻标题栏 tab 和一个配套列表。插件列表显示期间，宿主隐藏「新建对话」，保留底部账户栏。传入 `card_id` 可在点击时同步打开详情卡片。插件可以实现 `set_compact(bool)` 自绘窄栏；省略时宿主显示展开列表的图标按钮并保留列表实例。工厂支持 `(parent, context)` 和旧式 `(parent)`，每次创建只调用一次。创建失败时显示错误提示，插件热重载可重新创建。列表可通过 `context["context_provider"]()` 获取当前主题。列表实例按 tab 惰性创建，插件卸载或热重载时自动销毁。

> **标题栏 tab 两类形态**：
> - **常驻**（`titlebar:tab`）：始终显示在标题栏 tab 区（「聊天」右侧），不可关闭，点击触发插件回调。
> - **非常驻**（`card:floating · container="full"`）：卡片打开时动态出现在标题栏（带 × 关闭钮），关闭即从标题栏移除；点击 tab 切换覆盖层显示。

空会话中，欢迎卡片占满输入区上方的聊天视口，输入框上沿的内缩托盘靠左依次显示项目名和当前 Git 分支。点击项目名向上打开搜索菜单，项目列表上下各有一条分隔线。列表下方依次是临时会话和新建项目。再次点击分支标签会关闭对应面板。临时会话在独立标签页中打开，不进入历史；在临时页选择项目会打开普通项目标签页。通过 `welcome:tab` 注册的页面共用该视口，短内容贴近底部页签，长内容从顶部开始独立滚动，图表随可用宽度伸缩。开始对话或打开已有消息的会话后，项目选择器回到会话标题行。撤销提示和消息队列共用输入框上沿的托盘，可同时显示。队列超过四条时可在托盘内滚动。

切换深浅主题时，工作台、工作区和设置中已经打开的插件页会就地刷新，后台页在下次显示时补刷。Qt 页面可实现无参 `refresh_style()`，或通过 SDK 的 `bind_theme_qss` 为控件登记样式。工作台页需要宿主颜色时，可调用 `context["context_provider"]()` 获取当前配色。欢迎页插件的 HTML 会用新的 `is_dark` 重新渲染。

> **工作台 tab（`workbench:page`）**：注册到右侧工作台（WorkbenchPanel）的页签条。★ 面板**零保留槽位、零 page_id 语义**：页序 = `(metadata["order_hint"], 注册序)`，默认落点 = `metadata["default_landing"]` 标记页（缺省顺序第一页），一个页都没注册时空态页。宿主在 `refresh_workbench` 时调 `panel.sync_plugin_pages(tabs)` reconcile；页签一律按 **tab_id** 定位（`set_current_tab_by_id` / `current_tab_id`），宿主不得假设 index。**注册即联动注册 `/{page_id}` 命令**。数据由页面**自拉**：面板只发无参 `refresh_current_page_data()`，页面实现可选协议 `refresh_data()`（从 `context` / 活跃窗口取数）。参考实现：`plugins/artifacts-manager/ui/artifacts_page.py`、`plugins/worktree-manager/ui/worktree_page.py`、`plugins/history-manager/ui/history_page.py`。

> **向工作台页定向投递**（插件 A 把内容交给插件 B 的页）：`registry.open_workbench_page(page_id)` 展开工作台、定位该页并**返回页面实例**（不可用返回 `None`），拿不到副作用时用 `registry.get_workbench_page(page_id)` 只查询已挂载实例。面板侧对应 `WorkbenchPanel.get_plugin_page(page_id)`，外部不要直接摸 `_plugin_widgets`。页面自行暴露接收方法（如文件树页的 `preview_path(path) -> bool`）。注意首次打开工作台时页面刚构建、`sync_plugin_pages` 尚未跑过，`open_workbench_page` 内部会先 reconcile 再展开；页面自身的定位/加载很可能仍是异步的（如文件树页的根扫描），接收方法不该假设「调用返回时内容已就绪」。

### 1.3 页脚 / 弹窗 / 身份 / 模块（其余扩展点）

```python
def register_ui(registry):
    # 消息身份「显示名」提供者（渲染期高频调用：须纯函数、禁止 I/O 与阻塞）
    registry["ui.slots"](
        "register",
        slot="identity:name",
        entry_id=provider_id,
        resolve_func=resolve_func,
        priority=0,
        metadata=None,
    )  # resolve_func: (ctx) -> str，空串/None=未提供；ctx 含 role/session_id/team_agent/window_id
       # priority 高者先问

    # 消息身份「头像」提供者（约束同上）
    registry["ui.slots"](
        "register",
        slot="identity:avatar",
        entry_id=provider_id,
        resolve_func=resolve_func,
        priority=0,
        metadata=None,
    )  # resolve_func 返回头像「引用」：本地图片绝对路径 / "builtin:drifox" 内置图标；
       # 空串 → 渲染层用显示名派生色块 + 首字母

    # 标题栏内嵌 widget（同 slot 高优先级覆盖低者；窗口 build 时装配）
    registry["ui.slots"](
        "register",
        slot="titlebar:widget",
        entry_id=slot,
        widget_factory=widget_factory,
        priority=0,
        metadata=None,
    )  # widget_factory: (宿主) -> QWidget

    # 模型、耗时和轮次统计均由插件注册。条目按优先级降序显示。
    # provider 在卡片构建/回合落定/流式节拍时回调，主线程。
    registry["ui.slots"]("register", slot="footer:stat", entry_id=stat_id, provider=provider, priority=0, metadata=None)  # provider: (ctx) -> Optional[{"text","color","tooltip"}]；须纯内存快速计算，不得阻塞或弹 UI

    # 助手页脚右侧操作组常显，与内置分支/复制同排。用户气泡的操作行在悬停时显示。
    registry["ui.slots"](
        "register",
        slot="footer:action",
        entry_id=action_id,
        icon_path="",
        icon_light_path="",
        tooltip="",
        on_click=None,
        priority=0,
        role="assistant",
        metadata=None,
    )  # on_click: (ctx) -> None；role: "assistant"|"user"|"both"（非法值回退 "assistant"）

    # 插件独立弹窗（顶级窗口，壳复用 FramelessWindow + CustomTitleBar）
    registry["ui.slots"](
        "register",
        slot="window",
        entry_id=window_id,
        widget_class=widget_class,
        title="",
        icon_path="",
        width=640,
        height=480,
        min_width=0,
        min_height=0,
        context_provider=None,
        metadata=None,
        register_command=True,
        group="",
    )  # 自动入左侧自定义插件栏（TabPanel）点击开/关切换；同 window_id 拒绝重复注册；
       # 生命周期随应用退出 / 插件卸载销毁；register_command=True 联动注册 /<window_id> 命令；
       # group: "system"|"custom"|""（空串跟随插件归属）

    # UI 模块实现（Phase F 模块级：多实现并存，胜者=最高 priority）
    registry["ui.slots"]("register", slot="module", entry_id=module_id, factory=factory, priority=0)  # factory: 无参可调用，延迟到 get_ui_module 时构造返回 UIModule 实例；
       # 同 module_id 多实现并存，priority 高者胜（系统基线 0，插件覆盖建议 >= 100）

    # UI 命令账本唯一登记入口（各槽位联动命令亦走此账本，卸载/重放自动管理）
    registry["ui.slots"](
        "register",
        slot="command",
        entry_id=name,
        description=description,
        handler=handler,
        override_external=True,
    )  # handler: (name: str) -> None
```

### UI 扩展点 → 自动命令（联动矩阵）

挂载以下槽位时自动登记一条系统命令到 `UIPluginRegistry` 命令账本
（`_ui_commands`），并在 `builtin_commands.register_all_commands()` 清空命令表后由
`re_register_all_commands()` **全量重放**恢复；插件卸载时按 `owner` 批量注销。
命令名优先短 id，与其它插件/系统命令重名时自动加 `<plugin>:` 前缀。

| 扩展点 | 命令语义 | 备注 |
|---|---|---|
| `card:floating` | 打开浮动卡片 | 同名系统命令优先（不抢占） |
| `workbench:page` | 展开工作台并定位该页 | `/worktree-manager`、`/artifacts-manager`、`/history-manager`（page_id 即插件名） |
| `workspace:page` | 打开工作区页面 | 由 `WorkspacePageHost` 经账本登记 |
| `sidebar` | 等价点击侧边栏项（派发 `on_click(context)`） | 无回调时不注册 |
| `toolbar:input` | 等价点击输入区按钮（派发 `on_click(context)`） | 无回调时不注册 |
| `titlebar:tab` | 等价点击标题栏常驻 tab（`on_click()`） | 无回调时不注册 |
| `titlebar:list` | 点击、命令及其快捷键使用同一入口激活页面和配套列表 | 纯列表也注册命令 |

**刻意不联动命令**的扩展点（非独立可触发界面，或需上下文）：
`menu:<target>`（依赖右键目标上下文）、`settings:<section>`
（设置面板内的分区卡，属导航而非独立界面）、`settings-tab`
（设置面板导航项，入口统一走设置面板）、`welcome:tab` /
`welcome:action`（欢迎卡片内部 tab / HTML 点击动作，需欢迎卡片在场
且携带内容参数）、`message:inline`（挂进消息卡内部，无独立界面）、
`message:content` / `message:tag` /
`message:fence` / `message:factory` / `input:mention` /
`module`（渲染/装配类，无用户可触发界面）、`file:opener`
（接管的是别人的打开动作，本身无入口）。

---

## 2. Region 通用挂载模型（Phase E）

新增 UI 槽位时不再改注册表——宿主声明区域，插件向任意区域挂条目。

### 契约

```python
# plugins/qt_frontend/contracts/ui_slots.py
@dataclass(frozen=True)
class SlotEntry:
    entry_id: str
    plugin_name: str
    region_id: str
    priority: int = 0
    payload: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)

class RegionKind:
    MENU = "menu"           # 右键菜单
    LIST_ITEM = "list_item" # 列表项（侧边栏）
    TOOLBAR_BUTTON = "toolbar_button"
    PANEL = "panel"         # 设置面板
    CONTENT = "content"

# 实际实现是模块级字符串常量（非 class），允许宿主自定义扩展值：
#   MENU / LIST_ITEM / TOOLBAR_BUTTON / PANEL / CONTENT
# VALID_REGION_KINDS = frozenset({...}) 只作合法性校验。
```

### API

```python
# 仅前端声明和消费区域
frontend.declare_region(region_id, kind, description="")
frontend.get_region_entries(region_id) -> List[SlotEntry]   # priority 降序 → 注册序
frontend.get_region_entry(region_id, entry_id) -> Optional[SlotEntry]
```

### Region ID 命名约定

| 命名 | 类型 | 示例 |
|---|---|---|
| 简单名 | 主区域 | `sidebar` / `toolbar:input` |
| `menu:<target>` | 右键菜单 | `menu:message_card` / `menu:tab` / `menu:input_area` |
| `toolbar:<area>` | 工具栏 | `toolbar:input` |
| `settings:<section>` | 设置面板 | `settings:plugins` / `settings:llm` / `settings:common` / `settings:appearance` / `settings:update` |

### 默认声明区域（主程序内置）

`UIPluginRegistry.__init__` 自动声明：

```
sidebar              LIST_ITEM      左侧边栏插件项
toolbar:input        TOOLBAR_BUTTON 输入区工具栏按钮
toolbar:composer_tray TOOLBAR_BUTTON 输入框上沿的插件入口
menu:message_card    MENU           消息卡片右键菜单
menu:tab             MENU           Tab 标签右键菜单
menu:input_area      MENU           输入框右键菜单
settings:plugins     PANEL          设置面板插件分区
settings:llm         PANEL          设置面板大模型分区插件卡
settings:common      PANEL          设置面板通用分区插件卡
settings:appearance  PANEL          设置面板外观分区插件卡
settings:update      PANEL          设置面板更新分区插件卡
```

### Payload 约定

| Region Kind | Payload 类型 | 说明 |
|---|---|---|
| `LIST_ITEM` | `SidebarItemInfo` | 侧边栏插件项注册信息 |
| `TOOLBAR_BUTTON` | `InputButtonInfo` | 输入区工具栏按钮 |
| `MENU` | `ContextMenuActionInfo` | 右键菜单项 |
| `PANEL` | `SettingsCardInfo` | 设置面板卡片 |

### 输入框上方的补全浮层

浮动卡注册时传入 `container="completion"`，即可和 `@`、`/` 共用输入框上方的位置。首页浮层对齐输入框，向上展开，普通聊天沿用输入区上方的布局。宿主按窗口、`session_id` 和卡片 ID 分别创建控件，同一时间显示一个面板。示例用命令 `/my-plugin:workshop` 或输入区按钮打开编辑器。

```python
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QPlainTextEdit


class Workshop(QPlainTextEdit):
    closed = pyqtSignal()

    def set_context_provider(self, provider):
        self.context = provider

    def show_card(self):
        area = self.context()["main_widget"].input_area
        self.setPlainText(area.toPlainText())
        self.show()


def register_ui(registry):
    key = "my-plugin:workshop"
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id=key,
        widget_class=Workshop,
        container="completion",
        title="提示词工坊",
        metadata={"hide_sidebar": True},
    )
    registry["ui.slots"](
        "register",
        slot="toolbar:input",
        entry_id="my-plugin:open",
        tooltip="打开工坊",
        on_click=lambda ctx: registry.toggle_floating_card(key, main_widget=ctx["main_widget"]),
    )
```

- 使用带插件名前缀的唯一 ID。`command` 和 `file_mention` 由宿主保留。只需命令入口时可省去按钮注册。
- `reveal_floating_card(key, window)` 可保持已打开的面板。用 `get_floating_card_widget(key, window)` 取回实例。关闭按钮发出 `closed`，输入框或面板内按 Esc 也可收起。卸载插件时宿主清理实例。
- 切换会话时，宿主在内存中保留原面板和打开状态。切回时，先前打开的面板会重新显示，手动收起的面板仍保持收起。切换过程不调用插件的 `hide_card()` 和 `show_card()`，Qt 的 `hideEvent` 和 `showEvent` 仍会触发。会话关闭、删除、归档或窗口关闭时释放对应实例。
- `get_floating_card_widget` 只返回当前会话的实例。后台回调应保留原面板的引用。切走后该面板的上下文提供器只返回原会话、窗口、插件和卡片的 ID，切回后再提供输入框和项目等上下文。
- 卡片负责绘制表面。用 `sizeHint()` 声明理想高度，长内容放进可滚动控件。可选实现 `set_completion_budget(height)` 响应首页可用高度变化，离开首页时收到 `None`。
- 后台任务返回时先更新原面板的预览。写回前重新取上下文，确认 `main_widget` 可用并核对原草稿，避免覆盖其他会话或用户后续编辑。

### 输入框共享抽屉

多个会话复用一套控件时，注册到 `drawer:composer`。系统团队插件在 `plugins/system-team/ui/__init__.py` 注册控制器工厂。宿主按优先级从高到低调用工厂返回的控制器，每个主窗口为每条注册保留一个实例。

- `resolve(current)` 根据当前窗口返回抽屉，返回 `None` 表示让下一个插件处理。抽屉提供顶栏控件、`alert`、`strip`、`set_context(width, available, queue_open)` 和 `refresh_style()`。队列展开时隐藏详情区域。
- `tracks(window)` 判断成员状态变化是否需要刷新，`release()` 清理闲置资源，`dispose()` 在注册被替换或卸载时销毁控件。跨会话复用的子控件应自行维护主题样式。
- 团队看板通过 `workspace:page` 和 `metadata={"primary_entry": "titlebar", "hide_sidebar": True, "team_only": True}` 注册到团队会话顶栏，输入框抽屉不提供看板入口。宿主按当前成员校验团队归属。可选的 `set_return_action(callback)` 接收返回发起会话的动作，收到 `None` 时隐藏入口并清除引用。

### 输入托盘插件

在 `ui/__init__.py` 中把控件工厂注册到 `toolbar:composer_tray`。宿主为每个符合条件的会话调用工厂，传入当前聊天窗口。下面的按钮把一段提示插入该成员的草稿。

```python
from PyQt5.QtWidgets import QPushButton


def make_review_button(host):
    button = QPushButton("请求审查")
    button.clicked.connect(lambda: host.input_area.insertPlainText("请审查当前改动。"))
    return button


def register_ui(registry):
    registry["ui.slots"]("register", slot='toolbar:composer_tray', entry_id='review-prompt', priority=20, payload=make_review_button, metadata={'scope': 'all'})
```

| `metadata.scope` | 显示位置 |
|---|---|
| `welcome`（默认） | 空会话的项目选择栏 |
| `chat` | 已进入对话的输入区 |
| `all` | 欢迎页和对话页 |

未挂载抽屉时，排队和撤销各自独占一行，项目与插件共用一行。挂载抽屉后，项目、成员、排队、提醒和撤销优先占用空间。插件按 `priority` 从高到低排列，同优先级按注册顺序排列。缩窄窗口时「更多」沿用原控件，因此复选框和按钮的状态会保留。工厂每次返回新的 `QWidget`，避免跨成员移动同一个实例。切换显示范围时控件可能被释放，需跨会话保存的值应写入插件配置或会话数据。

项目或主题重新加载时，宿主会调用控件可选的 `on_tray_refresh()` 方法。注册、热替换或卸载插件会自动更新入口。原有插件省略 `metadata` 时仍只显示在欢迎页。

### 条目归属

插件只操作自己作用域中的条目。相同位置使用不同 ID，按 priority 排序。已有的条目需要先撤销才能重建。

### 卸载清理

`UIPluginRegistry.unload_plugin(plugin_name)` 自动清理该插件在所有 region 的条目（Phase E 单源化）。

---

## 3. UIEventBus（Phase E 事件总线）

插件订阅主程序 UI 事件，无需在 unload_ui 手动退订——`unload_plugin` 自动清理。

### 事件常量

```python
EV_THEME_CHANGED = "theme_changed"
    # payload: theme_id (str), theme_name (str), is_dark (bool)
EV_TAB_SWITCHED = "tab_switched"
    # payload: tab_index (int), window_id (str)
EV_CARD_VISIBILITY_CHANGED = "card_visibility_changed"
    # payload: card_id (str), window_id (str), visible (bool)
EV_WINDOW_ACTIVATED = "window_activated"
    # payload: window_id (str)
EV_WELCOME_TAB_REFRESHED = "welcome_tab_refreshed"
    # payload: mode_key (str), plugin_name (str), window_id (str,可选)
    # 欢迎卡片 tab 数据已更新（异步 fetcher 完成/数据源刷新），主程序对指定 mode_key 重渲染
```

### 订阅示例

在清单的 `capabilities` 里声明 `ui.events`。订阅随作用域释放。

```python
from drifox_zero.sdk import pool_for


def register_ui(registry):
    events = pool_for(surface="ui")["ui.events"]()

    def on_theme_changed(payload):
        print(payload["theme_id"])

    events["subscribe"]("theme_changed", on_theme_changed)
```

### 异常隔离

单个订阅回调抛异常不影响其他订阅者（记 warning 日志）。

### 自建外部资源必须实现 unload_ui

`unload_plugin` 只清理注册表条目、UIEventBus 订阅与能力池订阅，**不触碰插件自建的
外部资源**。凡插件持有 `QTimer`、`threading.Thread` / `QThread`、`subprocess.Popen`、
socket / HTTP 长连接等，必须在 `ui/__init__.py` 导出 `unload_ui(registry)` 回调释放：

```python
def unload_ui(registry):
    # 热重载路径（unload → load）中旧模块仍在 sys.modules，可访问模块级单例
    if _timer is not None:
        _timer.stop()
    if _worker is not None:
        _worker.quit()
        _worker.wait(2000)
```

未实现时这些资源在卸载/热重载后继续存活（实测：`QTimer.isActive()` 仍为 True），
进程内累积多套调度器，最终卡死只能重启。`unload_ui` 抛异常不影响注册表清理。

### 主题色刷新（界面残留旧主题的根治）

仓库偏好同步在 `frontend.theme_mode.sync_theme_preferences()` 事务中一次应用主题设置，
不要求设置窗口已创建。桌面生效的 `UI.LightMode` 和 `QFluentWidgets.ThemeMode` 取本机模式，
auto 在系统探测不可用时保留本机此前的生效深浅，而不是另一台设备的派生值。
主题最终应用后统一刷新；带区域背景的侧栏滚动内容层保持透明，主窗口合成像素才代表实际底色。

宿主已自动派发：浮动卡（含隐藏卡、其他窗口）与工作台插件页在主题切换时会收到
一次 `refresh_style()`，**无需自己订阅 `EV_THEME_CHANGED`**。但 `refresh_style`
里逐个 `setStyleSheet` 的清单必然随功能演进而漏 —— 尤其是渲染期动态创建、
没进缓存表的控件（空态标签、分页按钮、滚动条）。

推荐用**主题 QSS 登记**代替裸 `setStyleSheet`：把生成函数登记到控件上，主题切换
时宿主遍历插件子树自动重放，**控件在则样式在**。

```python
from drifox_zero.sdk import bind_theme_qss, replay_theme_qss

def _build_toolbar(self):
    label = QLabel("共 12 条")
    # ✅ 登记式：颜色一律从入参 c 取，宿主/页面重放时自动带上本控件
    bind_theme_qss(label, lambda c: f"color: {c.TEXT_MUTED}; padding: 4px;")
    # ❌ 反例：构造期一次性求值，Colors 更新后字符串已与主题脱钩
    # label.setStyleSheet(f"color: {Colors.TEXT_MUTED}; padding: 4px;")

def refresh_style(self):
    replay_theme_qss(self)   # 兜底：重放本页子树里所有登记过的控件
```

| 项 | 说明 |
|---|---|
| 工厂签名 | `(colors) -> str`；兼容无参 `() -> str`（旧写法可直接搬进来） |
| 生效时机 | 浮动卡 / 工作台插件页由宿主自动重放；其他扩展点（`sidebar_item` / `input_button` / `welcome_tab`）在自己的 `refresh_style` 里调 `replay_theme_qss(self)` |
| 未登记控件 | 不受影响（也不会被修复）—— 裸 `setStyleSheet` 的旧代码继续走各自的 `refresh_style` |
| 内存 | 登记位是控件上的 Python 属性，随 C++ 对象销毁自然消失，无全局表、无泄漏 |
| 销毁安全 | 控件已销毁时重放静默跳过（吞 `RuntimeError`），无需手动解绑 |
| 批量管理 | 一组控件可用 `ThemeStyleBinder`：`bind()` 登记、`refresh()` 一键重放 |

---

## 4. IWindowHost Protocol（Phase E 显式契约）

UI 插件宿主的显式契约——收敛鸭子属性耦合，新宿主无需手抄 `_card_manager` / `_window_id` 私有属性名。

### 协议

```python
# plugins/qt_frontend/contracts/ui_host.py
@runtime_checkable
class IWindowHost(Protocol):
    @property
    def window_id(self) -> str: ...

    @property
    def card_manager(self) -> "CardManager": ...

    def as_ui_host(self) -> "IWindowHost":
        """自描述入口 — registry 探测宿主的优先路径（返回 self）"""
        ...

def is_ui_host(obj: Any) -> bool:
    """runtime 探测：对象是否实现 IWindowHost 协议"""
    if obj is None:
        return False
    return all(hasattr(obj, attr) for attr in ("window_id", "card_manager", "as_ui_host"))
```

### 新宿主接入

```python
class MyCustomWindow(QWidget):
    def __init__(self):
        super().__init__()
        self._card_manager = CardManager.get_instance()
        self._window_id = "my-window-id"

    @property
    def window_id(self) -> str:
        return self._window_id

    @property
    def card_manager(self) -> "CardManager":
        return self._card_manager

    def as_ui_host(self) -> "IWindowHost":
        return self  # 自描述
```

`UIPluginRegistry._resolve_global_host()` 优先探测 `as_ui_host()`，鸭子属性路径仅作 legacy 兜底。

---

## 5. 增强参数

### `footer:stat`（助手消息页脚）

`provider(ctx)` 在 Qt 主线程读取卡片快照，返回带 `text` 的字典或返回 `None` 隐藏条目。插件晚于卡片加载、热更新或卸载时，已挂载卡片也会刷新。长耗时查询应延迟到用户悬停后异步执行。

- `ctx` 提供 `session_id`、`turn_id`、`model_name`、`elapsed`、`token_usage`、`waiting`、`streaming`。流式采样还提供 `live_text`、`live_text_delta`、`live_gen_s`。`completed_tools` 是卡片已收到结果的工具调用数。实际执行期间，`running_tools` 为在途调用数，`running_tool_title` 和 `running_tool_s` 给出其中最早启动的一项及其耗时（秒）。没有在途调用时，`output_idle_s` 表示距最近输出或工具事件的秒数。工具调用可能早于正文，不应把空正文视为回合结束。异步读数到达后可在 UI 线程调用 `ctx["refresh_stats"]()`，刷新仍在运行的原卡片。
- `metadata.on_click(ctx)` 处理点击，模型条目可调用 `ctx["select_model"]()`。自定义悬停预览用 `metadata.tooltip_factory(ctx)` 返回 QWidget，宿主管理显示和收起。
- `metadata.paint(painter, label, decoration, dark)` 可绘制图形，`decoration` 来自 provider 返回值。`extra_width` 预留图标空间，`elide` 允许长文本中间省略。`immediate=True` 表示落定后无需延迟补刷。

[运行时轮次统计](../../plugins/runtime-insights/README.md) 提供使用示例与统计口径。

### `position`（input_button）

```python
registry["ui.slots"](
    "register",
    slot="toolbar:input",
    entry_id="btn-1",
    icon_path="...",
    tooltip="...",
    position="end",
)
```

- `start`：capsule 首位
- `before:memory`：锚定记忆按钮左侧（锚点缺失降级末尾）
- `after:history`：锚定历史按钮右侧
- `end`：默认末尾

锚点匹配 `_input_card` 内胶囊布局子控件 objectName（系统按钮已设 `memory` / `history` / `new_session`）。

### `section`（settings_card）

```python
registry["ui.slots"]("register", slot="settings:plugins", entry_id="my-card", title="我的卡片", widget_class=MyCardWidget)
```

挂载到对应设置面板分区。

### 独立大 tab（settings_tab）

```python
def register_ui(registry):
    class AdvancedPage(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            # 自主布局/滚动/主题；宿主只给一个滚动分页容器位

    registry["ui.slots"](
        "register",
        slot="settings-tab",
        entry_id="advanced",
        title="高级配置",
        widget_class=AdvancedPage,
        icon="工具",
        priority=0,
    )
```

与 `settings:<section>` 的区别：card 挂进已有分区的卡片流；tab 是系统设置
左侧导航一级分页（插在「插件」项之后），插件页面自主布局，适合复杂配置界面。
页面懒实例化：首次进入该页才构造；插件卸载/停用后导航项与页面随 `unload_plugin`
自动移除，热重载后按新 widget_class 重建。

### 全局设置搜索

用户可以按标题、分组、插件名、字段标识和关键词搜索。多个词用空格分隔。每个结果展示设置项和上级路径，同名项可按所属插件区分。方向键选择，回车或单击定位，Esc 清空。定位只展开面板和提示位置，不会执行目标按钮或切换业务开关。

宿主自动索引 `config_schema` 的可见字段和 `collapsed_group`，跳过 `hidden: true` 和用户填写的值。自定义卡和独立设置页可以在注册时传入同一种 `metadata`，页面尚未创建时也可搜索。

```python
def register_ui(registry):
    registry["ui.slots"](
        "register",
        slot="settings:plugins",
        entry_id="network",
        title="网络工具",
        widget_class=NetworkCard,
        metadata={
                "search_items": [
                    {"key": "probe", "path": ["路由", "高级", "转发", "试连"], "keywords": ["测试连接"]},
                ],
            },
    )
```

- `key` 在当前卡或页面内保持唯一、稳定。与清单字段同名时优先使用自定义路径。`path` 从面板内部开始，最后一段是设置项标题。宿主补齐插件和卡片名称，层数不限。`keywords` 可省略。
- `search_items` 也可以是返回上述条目序列的无参函数。只使用轻量的公开描述信息。索引首次搜索时建立并复用，插件重载后更新。避免构造面板、读取配置值、访问网络或执行耗时工作。
- 将 Qt 目标控件的 `objectName` 或 `settingKey` 属性设成 `key`。宿主激活祖先选项卡、堆叠页、工具箱和支持 `setExpand(True)` 的折叠容器，滚动并短暂高亮。旧卡片也可按可访问名称或唯一匹配的静态标签定位。
- 懒建子页可以在面板实现 `reveal_setting(self, key)`，准备好子页并返回所属的目标 QWidget。异步或 Web 面板可返回 `True`，由插件完成展开、滚动和高亮。不能定位时返回 `None`，宿主继续尝试上述 Qt 查找。不要调用业务按钮、自动开启依赖项或提交表单。
- 未提供字段或搜索声明的面板只能按页面入口搜索。宿主不会为了索引遍历未打开的插件控件或网页。

### `target`（context_menu_action）

```python
registry["ui.slots"]("register", slot="menu:input_area", entry_id="act-1", label="增强粘贴", action_func=lambda ctx: True)  # target: "message_card" | "tab" | "input_area"
```

新增 `input_area` target：输入框右键菜单。

---

## 6. 二/三期路线图

| 计划 | 层级 | 状态 |
|---|---|---|
| Phase E（一期） | 条目级 Region/SlotEntry | ✅ 已落地 |
| Phase F（二期） | 模块级 UIModule（替换整个区域实现） | ✅ chat_area 已完整搬迁；其余 4 模块瘦版占位，待 Phase 2 Task 4-8 完整搬迁 |
| Phase G（三期） | 页面级 WorkspacePage | ✅ 已落地 |

详见：
- [`docs/plugins/ui-modules.md`](./ui-modules.md)（模块级，待 T10 完成）
- [`docs/plugins/ui-workspace.md`](./ui-workspace.md)（页面级）