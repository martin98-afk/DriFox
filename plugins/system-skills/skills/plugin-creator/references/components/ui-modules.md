---
description: UI 模块级替换（register_ui_module）——三层扩展模型、UIModule 契约 build/teardown 铁律、内置槽位、覆盖风险与不明文档契约的处置
---

# UI 模块级替换（`register_ui_module`）

这是 UI 扩展的**第三层强度**，比 `register_slot_entry`（往区域加条目）和 `register_floating_card`（独立卡片）都要激进：**替换整个区域的装配实现**。

### 三层扩展模型

界面模块类型由 `drifox_zero.sdk.UIModule` 导出。

| 层级 | 机制 | 你做什么 | 风险 |
|---|---|---|---|
| 条目级 | `register_slot_entry(region_id, ...)` | 往既有区域加条目 | 低 |
| 卡片级 | `register_floating_card(...)` | 独立面板，不动宿主布局 | 低 |
| **模块级** | `register_ui_module(module_id, factory, ...)` | **替换整个区域的装配** | **高** |
| 页面级 | `register_workspace_page(...)` | 提供全新页面 | 中 |

### 契约

```python
class UIModule:
    module_id: str = ""          # 子类必填：模块槽 ID（如 "chat_area"）

    def build(self, host) -> None:
        """构建模块 UI。所有产物 setattr(host, <原属性名>, <widget>)"""

    def teardown(self, host) -> None:
        """销毁模块产物（默认空：Qt 父子树随窗口销毁）"""
```

### 铁律：属性名必须与宿主原 `setup_ui` 一致

> build 产物属性必须 `setattr` 挂回 host（与原 setup_ui 同名），宿主类其余代码靠属性访问，**属性名变更 = 破坏性重构，禁止**。

举例：如果宿主原本的 `setup_ui` 里是 `self.chat_input = ChatInput(...)`，你的模块就必须 `setattr(host, "chat_input", your_widget)`。宿主其余 3000 行代码都在用 `host.chat_input` 访问，名字对不上就是 `AttributeError` 连环崩。

`host.layout()` 在 `build` 里可拿到根布局，但**首个模块 build 前需已创建**。别在 `build` 里试图重建根布局。

### 注册与解析

```python
from drifox_zero.sdk import UIModule

class MyChatArea(UIModule):
    module_id = "chat_area"

    def build(self, host):
        from PyQt5.QtWidgets import QWidget
        w = QWidget(host)
        # ... 构建你的布局
        setattr(host, "chat_area", w)      # ← 必须与原属性名一致

def register_ui(registry):
    registry.register_ui_module(
        module_id="chat_area",
        factory=lambda: MyChatArea(),      # 延迟构造，get_ui_module 时才调
        plugin_name="my-plugin",
        priority=200,                      # ≥100 才能覆盖系统实现
    )
```

**解析规则**（`UIPluginRegistry.get_ui_module`）：
- 同 `module_id` 多实现并存，**胜者 = 最高 priority**
- 系统基线 priority = 0
- 覆盖系统实现**建议 ≥ 100**（不是硬性校验，但是约定）
- 插件卸载时按 `plugin_name` 清理
- `factory` 无参可调用，延迟到首次 `get_ui_module(module_id)` 时构造

### 内置模块槽（实测）

`UIPluginRegistry` 目前已占用的 `module_id` 前缀与已知槽：

| module_id / 前缀 | 用途 |
|---|---|
| `chat_area` | 对话区装配 |
| `message_output:` + `<id>` | 消息输出方式（由 `register_output_mode` 内部占用，**别直接注册这个前缀**） |
| `message_output_selection` | 当前选中的输出方式 id（**单值槽，见下**） |
| `ui_host:` 前缀 | 宿主相关 |

完整槽位清单以 `UIPluginRegistry` 运行时为准：`list_ui_module_ids()` 可查当前已占用槽位。

### 窗口依赖

界面模块由前端装配。插件只在 `register_ui(registry)` 中注册工厂，数据与动作通过清单授权的服务取得。控件要保留宿主规定的名称和功能，例如输入区、滚动区、消息布局。上面的结构示意只描述注册流程，完整替换还要满足该区域的全部调用方。

在有上下文的回调中读 `ctx["capabilities"]`。需要跨组件复用时，用 `services/__init__.py` 的 `apply(ctx)` 发布明确的操作，生命周期跟随服务作用域。使用方应声明准确的服务 ID 并在依赖就绪后绑定，见 [服务组件](services.md)。

### 覆盖系统实现的风险清单

| 风险 | 后果 |
|---|---|
| 属性名不完全对齐 | `AttributeError` 连环崩，通常在某个不常走的分支才暴露 |
| `teardown` 没清理外部资源 | 热重载后旧资源泄漏（线程、WebEngine、定时器） |
| 漏了某个原属性 | 宿主某功能静默失效，无报错 |
| priority 冲突 | 两个插件都注册同槽时高者胜，低者静默失效 |
| 与主题系统冲突 | 自绘控件不吃 QSS，主题切换后颜色不对 |

**降级建议**：能用卡片层解决就别用模块层。90% 的「我想改对话区」需求，`register_floating_card(container="bottom")` 或 `register_output_mode(view_factory=...)` 就够。

### 单值槽的坑：`message_output_selection`

这类槽只存一个值，多个插件都注册会互相顶掉：

```python
registry.register_ui_module("message_output_selection", current_provider, plugin_name=NAME)
```

`selected_mode()`（`message_layout.py:177`）读这个槽拿 mode_id。两个插件都注册，priority 高的赢，低的静默失效，**而且没有 warning**。

如果你只是想让自己的输出方式可选，不要去抢这个槽——内置的 `system-message-output` 已经占了它，并且提供了完整的设置卡 UI。把你的 `mode_id` 交给它管理才是正路（或直接告诉用户用 `/` 命令切）。

### 排障

| 症状 | 原因 |
|---|---|
| 注册了但界面没变 | priority ≤ 系统实现的 priority（0） |
| 界面变了但某功能崩 | 属性名没对齐，或漏了某个原属性 |
| 热重载后资源泄漏 | `teardown` 没实现外部资源清理 |
| 两个插件互相顶掉 | 同槽多实现，看 `get_ui_module` 的 priority |
| 主题切换后样式丢失 | 自绘控件需实现 `refresh_style` |
| 找 `EngineHost` / `ConversationStackFactory` 文档找不到 | 见上「三个未公开文档的契约」 |

### 参考

- 界面契约通过 `drifox_zero.sdk.UIModule` 导出。
- 用当前前端公开的模块标识定位插槽。
- `register_ui(registry)` 传入的注册表提供 `register_ui_module` 和 `get_ui_module`。
- 全量扩展点：`ui.md` 的「UI 扩展点总表」
- metadata 键：`metadata-keys.md`
