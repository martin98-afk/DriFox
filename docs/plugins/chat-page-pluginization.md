# 对话页插件化的历史方案

> 本文保留拆分前的路径和行号作为设计记录。当前应用已经移到 `plugins/`，请按 [drifox-zero 的接入与热重载说明](drifox-zero.md) 开发。

> 目标：把当前对话页（`OpenAIChatToolWindow`）独立成一个内置插件。
> 用户前提：「插件现在应该支持注册标签页 + 对话区域了」。本文先核实这个前提，再给拆分路径。
> 结论先行：**前提只成立一半**。插件能注册「入口 / 页面 / UI 模块槽」，但没有任何契约能让插件提供「对话 tab」，也没有对话视图工厂。真正要拆的不是文件位置，是 142 个宿主依赖。

---

## 1. 插件当前能注册什么（逐项行号）

| 能力 | 注册入口 | 位置 | 作用域 |
|---|---|---|---|
| 侧边栏入口 | `register_sidebar_item` | `app/plugins/registries/ui_plugin_registry.py:1957` | 左栏项 |
| 标题栏常驻 tab | `register_titlebar_tab` | `ui_plugin_registry.py:2027` | 顶部 tab（只是入口，on_click 唤卡/唤页） |
| 右侧工作台页签 | `register_workbench_tab` | `ui_plugin_registry.py:2201` | 右栏内容 |
| **工作区页面** | `register_workspace_page` | `ui_plugin_registry.py:2566` | 塞进 `_content_area`，与对话页共用一个 stack |
| 输入区按钮 / footer | `register_input_button` / `register_footer_stat` | `ui_plugin_registry.py:2603` / `2665` | 输入区 |
| 槽位条目 | `declare_region` + `register_slot_entry` | `ui_plugin_registry.py:3103` / `3117` | menu/list/toolbar/panel/content/badge |
| **UI 模块覆盖** | `register_ui_module` | `ui_plugin_registry.py:3186` | 替换 5 个对话页装配槽之一 |

系统模块槽清单（`_SYSTEM_MODULE_ORDER`）：

```python
# app/main_widget.py:28630
_SYSTEM_MODULE_ORDER = ["title_bar", "chat_area", "system_cards", "input_card", "bottom_toolbar"]
```

### 1.1 「对话区域」= UIModule 的 `chat_area` 槽，只覆盖装配

`app/plugins/contracts/ui_module.py:19` 明确模块槽示例即 `"chat_area"`；`ChatAreaModule` 只装配滚动区、消息容器与装饰层（`app/widgets/modules/chat_area_module.py:156` 起），**消息渲染与发送业务不在模块里**。

宿主装配点（两处特判，不走统一 compose）：

- `app/main_widget.py:3587-3600`：`get_ui_module("chat_area")` → `ChatAreaModule.build(self)` 或插件实现
- `app/main_widget.py:3647-3666`：`system_cards` 同款分支 + 失败回退
- 其余三个槽走 `compose(host=self, ...)`：`main_widget.py:3522 / 3716 / 3721`

### 1.2 「标签页」= 入口，不是内容容器

- 顶部 tab 只是 `TitlebarTabInfo`（label/icon/on_click），点击后唤出卡片或页面（`ui_plugin_registry.py:2027-2085`）。
- 真正的会话 tab 由 `TabManagerWindow._windows` 持有，常量 `CHAT_TAB_ID = "chat"`（`app/widgets/tab_manager_window.py:76`），入册方法是 `add_window`（`:5434`）。
- 构造对话页是硬编码：`tab_manager_window.py:6390-6392`（`from app.main_widget import OpenAIChatToolWindow`）、`:6710-6713`（无当前窗口分支）。**没有任何 registry 查询**。

### 1.3 WorkspacePage 明确不是对话形态

`app/plugins/contracts/ui_page.py:4-6` 原文：

> 页面级（本契约）：提供全新主页面（Tab 管理器内容区新页，**非对话形态**）

页面创建与挂载：`app/widgets/workspace_page_host.py:197-208`（`_build_ui_context()` → `widget_class(parent=_content_area, context=ctx)` → `_content_area.addWidget`）。`_content_area` 是对话窗口与插件页共用的 `DeferredPaintStack`（`tab_manager_window.py:3346`），所以插件页与对话页是**互斥显示**，不是 tab 平级。

---

## 2. 对话页的真实构成

| 层 | 载体 | 规模 |
|---|---|---|
| 窗口壳 + 全部业务 | `app/main_widget.py` `OpenAIChatToolWindow`（`:899` 起） | 24473 行 / 810 方法 / 1.46 MB |
| 对话 UI 装配（5 模块） | `app/widgets/modules/*.py` | 约 1660 行（650+248+89+278+395） |
| 消息卡 | `app/widgets/message_card.py` / `card_viewers.py` / `card_render_core.py` | 6156 + 12029 + 5006 行 |
| tab 容器 | `app/widgets/tab_manager_window.py` | 8037 行 |

### 2.1 模块对宿主的依赖面（关键数字）

```powershell
# 统计命令（在仓库根执行）
Get-ChildItem app\widgets\modules\*.py | Select-String -Pattern 'host\.([A-Za-z_]\w*)' -AllMatches |
  % { $_.Matches } | % { $_.Groups[1].Value } | Sort-Object -Unique
```

结果：**142 个 host 成员，其中 122 个私有**（`_on_send_clicked`、`_card_manager`、`_is_streaming`、`_on_slash_triggered`…）。

含义：`InputCardModule.build` 直接连 `host._on_send_clicked`（`input_card_module.py:111`）、`host._on_stop_clicked`、`host._on_slash_triggered` 等 20+ 个宿主方法。模块不是独立组件，是「宿主类的方法集切片」。**把对话页搬成插件前，必须先把这个依赖面收敛成契约，否则搬迁即断。**

现有守卫已经过期（2026-12-12 实测）：

```
python -X utf8 -m pytest tests/plugins/test_setup_ui_composed.py tests/plugins/test_chat_area_module.py \
  tests/plugins/test_input_card_module.py tests/plugins/test_workspace_page_host.py -q
→ 2 failed, 19 passed
```

失败原因是 `tests/plugins/test_input_card_module.py` 的 `_Host` 桩缺 `_on_paste_image_saved`、`_install_lazy_cards`，`compose(host, ["input_card"])` 直接 build 失败（`ui_composition.py:58` 记 `failed`）。即：**模块新增宿主依赖时没有任何守卫拦住**，这正是 Stage 0 要补的洞。

### 2.2 实现链路（按职责定位）

| 职责 | 承载模块 | 位置 |
|---|---|---|
| 视图装配 | `compose` + 5 个 UIModule | `main_widget.py:3522/3587/3647/3716/3721` |
| 消息列表渲染 | `_render_message_to_card` / `_append_user_message` / `_append_assistant_message` | `main_widget.py:16367 / 17867 / 17934` |
| 消息卡本体 | `MessageCard` | `app/widgets/message_card.py`（6156 行） |
| 输入区 | `InputCardModule` → `host.input_area` | `app/widgets/modules/input_card_module.py:31`、发送信号接线 `:111` |
| 发送链路 | `_on_send_clicked` → `_handle_action_send` → 执行栈 | `main_widget.py:22403 / 24140`；`ConversationCore.create` 在 `app/core/engines/ui/engine.py:86`、`app/core/conversation/stack_factory.py:36` |
| 会话状态 | `session_manager` + `history_manager` | `_on_session_selected`:7755、`_load_session_from_record`:17617、`_switch_to_session_by_id`:21824、`_save_current_session_to_history`:24344 |

### 2.3 四个宿主耦合点（拆分时必须保留在宿主或显式注入）

| 耦合点 | 具体落点 |
|---|---|
| 会话切换 | `main_widget.py:7755 _on_session_selected`、`:21824 _switch_to_session_by_id`；tab 侧 `tab_manager_window.py:5951 get_current_window`、`:6438 spawn_tab` |
| 模型调用 | 窗口只暴露 `backend`（`main_widget.py:4586 _build_ui_context`，返回值含 `backend`），执行栈在 `app/core/engines/ui/engine.py:86` 创建 |
| 历史落库 | `main_widget.py:24344 _save_current_session_to_history`、流后清理 `:24181 _do_post_stream_cleanup`（`flush_async` 落盘） |
| 快捷键/焦点 | `main_widget.py:4805 _register_command_shortcuts`、`:1912 _focus_input_if_active`、`:22260 _clear_input_area` |

---

## 3. 插件自建对话页的缺口（能力面核实）

能力池已提供：

| 能力 | 位置 | 说明 |
|---|---|---|
| `session.read` / `session.write` / `session.persist` | `app/plugins/capabilities/providers/ui_core.py:2552-2556` | 会话读写，headless 可用 |
| `session.send` | `ui_core.py:2559`；实现 `:943-993` | **入队到 action_queue**，由宿主窗口 `_on_send_clicked` 消费 |
| `stream.subscribe` | `ui_core.py:67-96` | 连的是 `host.backend` 的信号；backend 信号清单见 `app/core/conversation/backend.py:209-258` |
| `engine.stack` / `engine.session` | `ui_core.py:2547-2551` | 自建 ConversationCore 执行栈（autoloop 路线） |

缺口：

1. **无「对话视图工厂」**：插件拿不到可嵌入的对话视图组件，只能自己从零写消息列表 + 输入区。
2. **`session.send` 依赖宿主窗口**：入队后由窗口消费（`ui_core.py:990-993`），插件页不能独立驱动一轮对话并拿到渲染结果。
3. **消息渲染契约是反向的**：宿主渲染时调用插件的 `register_message_factory`（`ui_plugin_registry.py:1690`），插件无法让宿主把消息渲染进插件自己的页面。
4. **无「注册对话 tab」**：`_build_new_window` 硬编码（`tab_manager_window.py:6390`）。

### 3.1 缺口清单（要新增的契约，按落地顺序）

| # | 要新增的东西 | 形态 | 谁消费 |
|---|---|---|---|
| 1 | `ChatViewHost` Protocol | 声明式，不实现 | `ChatPage` / 5 个 UIModule |
| 2 | `conversation_view` 注册契约 | `ConversationViewInfo(plugin_name, view_id, title, factory, priority)` + registry 方法 | `TabManagerWindow._build_new_window` / `spawn_tab` |
| 3 | 对话页工厂的启动时注册 | 宿主在首窗前注册 system 默认实现（`main.py:839` 之后、`:860` 之前） | `main.py` |
| 4 | （可选）`register_chat_tab` | 页面级，插件自带渲染，用于验证 API 形态 | `TabManagerWindow._content_area` |
| 5 | （可选）`chat.view_host` 能力 | 把 `window.current` 扩成可拿「对话视图句柄」 | 插件 UI 侧 |

---

## 4. 三条路径与取舍

### 路径 A：目录搬家（不推荐）

把 `main_widget.py` 移进 `plugins/system-chat/` 并在 `register_ui` 里注册。直接 import 面很小（`from app.main_widget` 仅 6 处 / 4 文件），但：

- 启动时序不允许：`main.py:860` 构造首窗，UI 插件在 `main_widget.py:4057 _init_ui_plugins_deferred` 才加载（首帧后）。
- 宿主仍强耦合：`_windows` 被 30 个文件引用 298 处、`get_current_window` 66 处。
- 结果：插件只是目录名，无法独立卸载/替换，不解决任何问题。

### 路径 B：契约抽取 + 注册反转（推荐）

1. 把「对话视图」从窗口类剥成独立 QWidget（ChatPage）；
2. 新增「对话视图注册」契约，`TabManagerWindow` 从 registry 取工厂；
3. 系统默认实现先留在 `app/widgets/`，验证通过后再移进 `plugins/system-chat/`。

收益：真正可替换、可卸载；风险可控（每步有测试锚点）。

### 路径 C：插件重写对话页（不推荐）

用现有能力面从零实现消息渲染 + 输入 + 流式。等于重写 `message_card.py` + `card_viewers.py`（18k 行）的核心，且会与宿主渲染分叉。

### 路径 D（中间形态，可作为验证）

新增 `register_chat_tab(plugin_name, tab_id, label, factory)`：插件提供一个完整页面，宿主把它作为会话 tab 的兄弟节点（不进 `_windows`，不绑 backend），插件自行用 `session.read` + `stream.subscribe` 渲染。用来验证「tab + 对话区域」的 API 形态是否顺手，不承担对话页插件化目标。

---

## 5. 路径 B 分阶段落地

### Stage 0：契约盘点（半天，零行为改动）

- 新增 `app/plugins/contracts/chat_view_host.py`：声明对话视图对宿主的需求面，按四类分组（窗口壳 / 会话业务 / 消息渲染 / 主题样式），先从 142 个成员里剔除纯样式字段（约 40 个，如 `_input_card_primary_shadow`、`_settings_btn_icon`）。
- 加签名漂移守卫：仿 `tests/plugins/test_conversation_stack_contract.py` 的做法，测试对比真实类的方法集。
- 验收：`pytest tests/plugins/test_setup_ui_composed.py tests/plugins/test_chat_area_module.py tests/plugins/test_input_card_module.py` 全绿。

### Stage 1：ChatPage 抽取（第一刀）

- 新建 `app/widgets/chat_page.py`：

```python
class ChatPage(QWidget):
    """对话视图：5 个 UIModule 的装配宿主。
    过渡期用 __getattr__ 把未下沉的成员转发给 window（零改动搬 UI），
    随后逐批下沉，转发层只减不增。"""
    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._window = window

    def __getattr__(self, name):
        return getattr(self._window, name)

    def build(self):
        from PyQt5.QtWidgets import QVBoxLayout
        from app.widgets.ui_composition import compose
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        # 保留 main_widget.py:3587-3600 / 3647-3666 的 chat_area、system_cards 兜底分支
        compose(host=self, module_ids=["title_bar", "chat_area", "system_cards", "input_card", "bottom_toolbar"])
```

注意：`compose`（`app/widgets/ui_composition.py:16`）已按 priority 选胜者并做失败隔离，但 `chat_area`/`system_cards` 在宿主里保留了「插件实现不是默认类时兜底装配」的分支（`main_widget.py:3590-3600`、`:3649-3666`），搬进 ChatPage 时要整段带走，不能只留一行 compose。

- `OpenAIChatToolWindow.setup_ui` 改为 `self.chat_page = ChatPage(self, parent=self); self.chat_page.build()`，主布局只加 ChatPage。
- 第一刀**暂留宿主**（不下沉、由 `__getattr__` 转发）：会话切换、模型调用/backend、历史落库、快捷键与焦点、tab 与多窗口管理、卡片管理、托盘与自动更新、团队与临时对话页标记。ChatPage 这一阶段只拥有 UI 装配与布局。
- 验收：现有装配测试全绿；离屏实拍对比（`QPixmap` + `widget.render()`）布局零差异。

### Stage 2：注册反转

- 新增契约 `app/plugins/contracts/conversation_view.py`：`ConversationViewInfo(plugin_name, view_id, title, factory, priority)`。
- `UIPluginRegistry` 增 `register_conversation_view` / `get_conversation_view`（同 priority 语义复用 `_ui_modules` 的 max 规则）。
- `tab_manager_window.py:6390`、`:6710` 的硬编码改为：

```python
view = UIPluginRegistry.get_instance().get_conversation_view()
factory = view.factory if view else ChatPage
new_instance = factory(homepage, source_window=source_window)
```

- 系统默认注册 `ChatPage`（`plugin_name="system"`，priority=0）；`main_widget.py:28633 _register_system_ui_modules` 旁增 `_register_system_conversation_view`。
- 启动时序：`system-chat` 若要在首窗前注册，需要把「视图工厂注册」放在 `main.py:839`（`ensure_started`）之后、`:860`（首窗构造）之前，而不是 `_init_ui_plugins_deferred`（`main_widget.py:4057`）。
- 验收：新增 `tests/plugins/test_conversation_view_registry.py`（注册/覆盖/卸载回退），并实测启动后 tab 正常。

### Stage 3：搬迁与卸载验证

- 把 `chat_page.py` 移入 `plugins/system-chat/ui/`，manifest 声明 `ui` 入口。
- 宿主保留窗口级职责：多窗口注册、快捷键、托盘、自动更新、全局信号。
- 验收：禁用 `system-chat` 插件 → 新 tab 显示降级空态而不是崩溃（宿主必须有 fallback）。

---

## 6. 风险清单

| 风险 | 依据 | 对策 |
|---|---|---|
| 142 个宿主依赖爆炸式契约 | 模块统计（§2.1） | 先分类，纯样式字段直接在 ChatPage 内自持 |
| 启动时序倒挂 | `main.py:839/860` vs `main_widget.py:4057` | 视图工厂注册前移到首窗前，或宿主内建 fallback |
| 多窗口/团队/临时页路径都构造对话页 | `tab_manager_window.py:6390/6710`、`main_widget.py:2386/2552` | 全部改走同一个工厂入口，先加一层适配 |
| 测试面大 | `tests/ui/`、`tests/plugins/` 大量装配断言 | Stage 1 用 `__getattr__` 转发保持属性名不变 |
| 额外 widget 层影响布局/绘制 | 新增 ChatPage 一层 | 离屏实拍 + 滚动帧率实测后再合入 |

---

## 7. 建议的下一步

1. 若目标是「先验证插件 API 形态」→ 做路径 D（`register_chat_tab`），约 1 天。
2. 若目标是「真正插件化对话页」→ 从 Stage 0 契约盘点开始，Stage 1 之前不要动文件位置。
3. 不建议直接搬目录（路径 A）：它会让「插件」变成名义上的目录，宿主耦合一处不减。
