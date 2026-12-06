---
description: UI 模块级替换（register_ui_module）——三层扩展模型、UIModule 契约 build/teardown 铁律、内置槽位、覆盖风险与不明文档契约的处置
---

# UI 模块级替换（`register_ui_module`）

这是 UI 扩展的**第三层强度**，比 `register_slot_entry`（往区域加条目）和 `register_floating_card`（独立卡片）都要激进：**替换整个区域的装配实现**。

### 三层扩展模型

来源 `app/plugins/contracts/ui_module.py`：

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
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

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

### ⚠️ 三个未公开文档的契约，为什么

`app/plugins/contracts/` 下有 23 个契约文件，其中 3 个在本技能包文档里**只提到名字不展开**：

| 契约 | 现实状况 |
|---|---|
| `UIModule` | 就本文这个。它要求改宿主属性名，等于和主程序内部实现强耦合，主程序一重构就断 |
| `EngineHost` | 对话引擎可用的宿主服务面，`ctx["services"]` 的全部 19 键。**这是你要用的，不是要绕的**，见下节 |
| `ConversationStackFactory` | 文件头自己写着「本版：声明 + 签名漂移守卫」，**没有注册表和激活机制**，插件现在只能 deep import 绕过 |

#### EngineHost 的 19 个服务（`ctx["services"]`）

这 19 个键是 UI 插件与引擎类拿宿主能力的正规入口。文件头写得很清楚：运行时仍注入 dict，不强制包对象；这个 Protocol 是**语义锚点**——插件作者照它写代码拿 IDE 补全，主程序靠 tests 守卫键集不漂移。

| 分类 | 服务 | 说明 |
|---|---|---|
| **对话栈** | `get_model_config()` | 当前模型配置（provider/api_key/base_url/model） |
| | `get_provider_config(provider="", model="")` | **取模型配置的唯一正确入口**，返回含明文 API_KEY 的完整配置。自己 `json.load` 磁盘 app.config 会拿到密文或空串，表现为 401 Missing API key |
| | `get_tool_executor()` | 全局工具执行器（能力面最宽，慎用） |
| | `get_agent_manager()` | Agent 管理器 |
| | `get_agent_prompt(name)` | 指定 agent 的系统提示词 |
| | `get_tools_schema(agent_name)` | 指定 agent 视角的工具 schema |
| | `conversation_stack()` | 对话执行栈 |
| | `create_engine_session(...)` | 创建引擎会话 |
| | `save_messages_to_session(...)` | 消息落库 |
| **工作目录** | `set_workdir(...)` / `get_workdir()` / `sync_working_directory(...)` | 工作目录读写与同步 |
| **UI 控制** | `enter_exclusive_ui_mode(...)` / `exit_exclusive_ui_mode(...)` | 独占 UI 模式 |
| | `hide_card(...)` | 隐藏卡片 |
| | `notify(...)` | 弹 InfoBar |
| **平台** | `send_to_platform(...)` | 向 IM 平台发消息 |
| | `list_platform_sessions(...)` / `list_platforms()` | 平台会话与平台清单 |

**用法**（有 ctx 的场景）：

```python
def my_card_context(ctx):
    cfg = ctx["services"]["get_model_config"]()      # 或 ctx["capabilities"]["model.metadata"]
    provider_cfg = ctx["services"]["get_provider_config"]("my-provider")
```

**注意分工**：这 19 个是「服务函数」，与 ability 池（`ctx["capabilities"]` 的 101 个能力）是两套东西。能力池按 manifest 声明裁剪、可审计；services 恒注入、不裁剪。**优先用 capabilities**，能力不够时才用 services，因为这层更贴近内部实现。

**统一原则**：这三层要动主程序内部结构，主程序重构时没有兼容承诺。文档不展开它们，是因为照着写出来的插件在主程序升级后大概率碎掉，而且碎得静默。

如果你确实需要这三层能力：

1. 先把主程序版本钉死：`plugin.json` 里写 `min_host_version` 和 `drifox.max_version`
2. 在 README 明确写「本插件依赖宿主内部实现，不保证跨版本兼容」
3. 用 `tests/` 里的真实用例做回归，别靠文档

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

- 契约：`app.plugins.contracts.ui_module`（可 import）
- 契约：`app.plugins.contracts.ui_slots`（区域/槽位声明，可 import）
- 注册表：`app.plugins.registries.ui_plugin_registry`（`register_ui_module` / `get_ui_module`）
- 全量扩展点：`ui.md` 的「UI 扩展点总表」
- metadata 键：`metadata-keys.md`
