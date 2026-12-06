# UI 插件系统架构

> 从**插件作者视角**说明「我写的东西怎么被宿主接住」。内部实现细节不在这里——装机环境看不到主程序源码，也不需要看。

---

## 一、整体流程

```
① 你在插件里写                     ② 宿主加载时
┌────────────────────────┐        ┌──────────────────────────┐
│ plugins/<name>/ui/     │        │ PluginManager 读 plugin  │
│ └── __init__.py        │───────▶│ .json 的 components.ui   │
│     def register_ui(   │        │ → 发现有 ui/ 目录        │
│         registry):     │        │ → import ui/__init__.py  │
│       registry.xxx(...)│        │ → 调你的 register_ui()   │
└────────────────────────┘        └───────────┬──────────────┘
                                              │
                                              ▼
③ 注册表收下你的声明         ④ 运行时按需使用
┌────────────────────────┐   ┌──────────────────────────┐
│ UIPluginRegistry 单例  │   │ 用户点按钮/敲命令/开面板 │
│ 记录：                 │──▶│ → 宿主构造你的 QWidget  │
│ · 卡片（含方位/标题）  │   │ → 注入 ctx（能力+服务）  │
│ · 侧栏项 / 输入按钮    │   │ → 挂到对应容器           │
│ · 渲染器 / 输出方式    │   │                          │
│ · 设置卡 / 工作台页    │   │ 卸载插件时自动注销全部   │
└────────────────────────┘   └──────────────────────────┘
```

**三个关键点**：

1. **`register_ui(registry)` 是唯一入口**。宿主发现 `ui/__init__.py` 后调它一次，你在里面做完所有注册。
2. **注册 ≠ 立即构造控件**。`widget_class` 只登记类型，用户第一次打开时才 `widget_class(parent=...)` 实例化。
3. **卸载自动清理**。宿主按插件名记住你注册的全部条目，热重载/禁用时统一注销——你不需要写反注册逻辑。

---

## 二、插件能拿到什么

注册时拿到的 `registry` 是注册入口；卡片/页面真正显示时拿到的是 **ctx**（context），里面有两层能力：

| 来源 | 内容 | 特点 |
|------|------|------|
| `ctx["capabilities"]` | 101 个能力 ID（读会话、弹通知、发 HTTP…） | 按 manifest 声明裁剪，有审计，**优先用** |
| `ctx["services"]` | 19 个宿主服务函数 | 恒注入不裁剪，贴内部实现，能力不够时才用 |

```python
def my_context_provider():
    return {
        "capabilities": {...},   # 宿主注入
        "services": {...},       # 宿主注入
    }

registry.register_floating_card(
    plugin_name="my-plugin",
    card_id="my-card",
    widget_class=MyCard,
    container="right",
    context_provider=my_context_provider,
)
```

无 ctx 的场景（后台线程、独立弹窗、工具函数里）用 `caps_for(cap_id)` 取能力，见 `plugin-creator` 的 `plugin-surface.md`。

---

## 二、组件类型

### 2.1 浮动卡片（FloatingCard）

**用途**：像系统设置卡片一样，在聊天界面下方/上方弹出的独立面板。
**注册**：`registry.register_floating_card(...)` → 自动注册命令 `/card-id`；
metadata 里声明 `"primary_entry": {"kind": "titlebar" | "sidebar", ...}` 可自动派生
标题栏 tab / 侧栏项常驻入口（一处注册、多处分发；详见 templates-entries.md §10）
**容器**：
- `container="bottom"`：显示在聊天下方，隐藏输入区（与系统配置卡片一致）
- `container="top"`：显示在聊天上方（较少使用）
- `container="left"` / `container="right"`：停靠在 Tab 窗口左右侧停靠区（类似 IDE 侧边栏）
- `container="full"`：完整覆盖对话区（与系统配置卡片一致，走覆盖层）

> 📌 **扩展点与 metadata 的权威清单位于 `plugin-creator` 技能**：
> - 全部 34 个 UI 注册方法 → `plugin-creator/references/components/ui.md`
> - metadata 键总表（含 `hide_sidebar` / `primary_entry` / `sidebar_group` / 工具侧 `protect` 等）→ `plugin-creator/references/components/metadata-keys.md`
> - 侧栏三档可见性规则 → 同上 `ui.md` 的「侧栏可见性规则」节
>
> 本技能只维护「怎么写」的模板与踩坑，不重复维护清单，避免两边漂移。

**生命周期**：
1. 用户输入 `/card-id` → CommandCard 显示 → 回车执行
2. `_show_floating_card(card_id)` → 创建 widget 实例（per-window 缓存） → 注入上下文 → 加入容器布局
3. 调用 `card_manager.toggle_card()` → 显示/隐藏
4. 关闭时发射 `closed` 信号 → CardManager 同步状态

### 2.2 内容块渲染器（ContentRenderer）

**用途**：在消息卡片内以 HTML 渲染自定义内容。
**注册**：`registry.register_content_renderer(...)`
**调用链**：
```
AI 工具返回 {"type": "custom", "custom_type": "xxx", "data": {...}}
  → ensure_content_blocks() 识别 custom 块
  → content_to_markdown() 调用注册渲染器 → 返回 HTML
  → MessageCard 注入到 WebView
```

### 2.3 消息元素工厂（MessageFactory）

**用途**：替换整个消息气泡 widget（高级用法）。
**注册**：`registry.register_message_factory(...)`
**调用链**：
```
消息到达 → 遍历工厂列表（按 priority 降序）
  → condition_func(message) 判断是否匹配
  → factory_func(message, parent) 创建 widget
  → 失败则继续尝试下一个工厂，都不匹配走默认 MessageCard
```

### 2.4 欢迎卡片插件 tab（WelcomeTab）

**用途**：在欢迎卡片（会话初始卡片）新增一个 tab，内容为纯 HTML 片段。
**注册**：`registry.register_welcome_tab(plugin_name, mode_key, label, render_func)`
**调用链**：
```
欢迎卡片构建 → _build_welcome_mode_tabs() 把插件 tab 追加到 SegmentedWidget
  → 点击 tab → set_welcome_mode(mode) → _render_welcome_body(mode)
  → 命中插件 tab → render_func(ctx) 返回 HTML 片段
  → 拼进 "### 👋 greeting\n\n{body}" → markdown 管线 → CodeWebViewer innerHTML 注入
```

**关键约束**：innerHTML 注入的 `<script>` 不执行 → 内容 Python 预渲染、
交互用 onclick 内联 JS；`<style>` 注入生效 → 样式内联；明暗用主程序注入的
`ctx["is_dark"]`（跟随 Qt 主题），prefers-color-scheme 仅作 ctx 缺失兜底。
完整模板见 `templates-welcome-tab.md`。

### 2.5 独立弹窗（PluginWindow，register_window）

**用途**：可脱离主窗的独立顶级窗口（工具窗/面板），壳复用主程序
`FramelessWindow` + `CustomTitleBar`（无边框/标题栏/拖动缩放/主题/生命周期全由主程序提供）。
**注册**：`registry.register_window(...)` → 自动注册命令 `/<window_id>`，
窗口条目自动入左侧插件栏（点击开/关切换、右键「弹出」重开）。
**打开**：`registry.open_window(window_id)`（单例：已开→前置）。
**上下文**：由插件在注册时的 `context_provider` 提供（推荐读主题 token，见 §四）。
**内容页约定**：`set_context_provider` / `show_card` / `refresh_theme` 三接口
（数据与主题统一收敛到 `show_card()`）。完整模板见 `templates-window.md`。

### 2.6 消息卡片槽位（footer_action / footer_stat）

**用途**：消息卡片上的插件入口——按钮（助手页脚/用户气泡操作行，`role` 分流）
与页脚信息项（字数/速率等，provider 拉模型）。
**注册**：`registry.register_footer_action(...)` / `registry.register_footer_stat(...)`。
完整模板见 `templates-card-slots.md`。

---

## 三、关键机制速查

下面这些是**运行时行为**，不是文件路径。装机环境里主程序是编译产物，没有 `.py` 可读；你要知道的是「谁负责什么」，而不是「去哪个文件看」。

| 机制 | 谁负责 | 你能做什么 |
|------|--------|-----------|
| 注册表 | `UIPluginRegistry` 单例（`from app.plugins.registries.ui_plugin_registry import UIPluginRegistry`） | `get_instance()` 后调各 `register_*`；查已注册项用 `get_floating_cards()` / `get_sidebar_items()` 等 |
| 插件扫描 | `PluginManager`（`from app.plugins.managers.plugin_manager import PluginManager`） | `get_instance()` 查已装插件；它按 `plugin.json` 的 `components` 自动发现 `ui/` 目录 |
| 卡片容器与状态 | CardManager 管理显示/隐藏/互斥/停靠 | 插件不直接调它，用 `register_floating_card` 声明的 `container`；运行时切换方位走 `toggle_floating_card` |
| 卡片展开/折叠 | 容器自带动画 | 卡片控件自己实现 `set_compact(bool)` 可自绘折叠态 |
| 上下文注入 | 注册表在卡片显示时调你的 `context_provider` | 返回 dict 给卡片；用 `ctx["capabilities"]` 取能力 |
| 消息内容归一化 | 宿主把消息转成统一 block 列表 | 你的渲染器/输出方式拿到的就是 block 列表，不用自己解析原始消息 |

**要看真实实现**：`plugins/system-*` 系统插件的 `.py` 是明文的（装机环境可见），那是学写法最实际的材料。主程序内部的 `.py` 看不到，也**不需要看到**——本文列出的注册方法与契约就是全部可用面。

---

## 四、上下文注入（拉模型）

```
UIPluginRegistry 为每个插件卡片创建 context_provider 闭包
  ↓ set_context_provider(provider)
卡片保存 provider 引用
  ↓ 显示时自行调用 provider()
卡片获取最新上下文 dict
  ↓ 刷新样式
```

上下文 dict 包含：
- `colors`: `{text_primary, text_secondary, border, accent, accent_warm, card_bg, scrollbar_handle, scrollbar_handle_hover, input_placeholder, ...}`
- `is_dark`: bool
- `font_family`: str
- `font_size`: int
- `project_root`: str
- `project_name`: str
- `session_id`: str
- `plugin_name`: str
- `card_id`: str

**独立弹窗场景**：窗口的 provider 由插件在 `register_window(context_provider=...)` 提供
（浮动卡是主程序自动注入；弹窗没有自动注入主程序业务上下文）。
常用写法是每次调用现取主题 token：

```python
def _ctx_provider():
    ctx = {}
    try:
        from app.utils.design_tokens import Colors
        Colors.refresh()
        ctx["colors"] = {"text_primary": Colors.TEXT_PRIMARY, ...}
    except Exception:
        pass
    return ctx
```

---

## 五、插件生命周期

```
PluginManager.initialize()
  → 扫描所有插件 → 识别 components.ui = true
  → 收集所有启用插件的 (name, path)
  → UIPluginRegistry.load_all_enabled_plugins()
    → 遍历每个插件
      → load_plugin(name, path)
        → import ui_plugin_{name}.ui.__init__
        → 调用 register_ui(registry)
        → 插件注册三种组件
        → 浮动卡片 → 自动注册 FUNCTION 命令

插件禁用/卸载 → unload_plugin(name)
  → 清理注册表
  → 移除浮动卡片 widget 实例
  → 销毁插件独立弹窗实例（close_window 逐个）
  → 注销命令

应用退出 → aboutToQuit 链
  → destroy_all_windows()（独立弹窗统一销毁）
  → 其余清理按既有链路
```

### 跨模块导入规则

宿主不把插件的 `ui/` 目录注入 sys.path（曾因各插件 `ui/` 互相顶替 `import ui` 导致
`No module named 'ui.speakup_ui'` 类事故）。插件运行时代码：

- `ui/` 内部互引：用相对导入（`from .xxx import ...`）。宿主以 `ui_plugin_{name}` 包名加载，相对导入走 `__package__` 解析，不依赖 sys.path。
- 与 hook / tool / 设置页共享单例或常量：放插件自有顶层包（如 `speakup_core/runtime.py`），或 `importlib.import_module("ui_plugin_{safe}.<mod>")`。
- 禁止裸 `from ui.xxx import ...` 这类依赖宿主注入的顶层绝对导入（插件自带 tests 不受限）。

---

## 六、现有插件参考

| 插件 | 组件 | 学习要点 |
|------|------|---------|
| `plugin-marketplace` | FloatingCard + ContentRenderer | 远程 HTTP 数据、HTML 渲染器、安装/启用/禁用/卸载管理 |
| `context-usage-stats` | FloatingCard | SQLite 数据、自定义图表 QPainter、多图表组合 |
| `calendar` | WelcomeTab | HTML 注入会话初始卡片、onclick 内联 JS、prefers-color-scheme 明暗适配 |
