---
description: Engines（对话引擎替换）开发指南——EngineFactory/ClassEngineFactory 契约、必须继承内置引擎、槽位、完整模板、与对话栈的关系与排障
---

# Engines（对话引擎替换）组件开发

替换主程序的对话执行引擎。**这是最高风险的一类组件**：引擎承载整轮对话的状态机、工具循环、权限应答、流式渲染接线，main_widget 对它有大量属性与回调依赖。

一句话判据：**你要不要改「一轮对话怎么跑」本身？** 只是加工具/改渲染/加卡片，都别用这个。

### 文件位置

```
your-plugin/
├── .drifox-plugin/plugin.json   ← components.engines: true
└── engines/
    └── my_engine.py
```

### 契约

来源 `app/plugins/contracts/dialogue_engine.py`：

```python
ENGINE_SLOT_UI = "ui"            # 主窗口对话引擎
ENGINE_SLOT_GATEWAY = "gateway"  # 消息平台引擎（全局单例语义）

class EngineFactory(Protocol):
    id: str                       # 目标槽位名
    def create(self, **kwargs) -> Any:
        """创建引擎实例（kwargs 与内置 UIEngine.__init__ 完全一致）"""
```

### 硬约束：必须继承内置引擎

```python
from app.core.engines.ui import UIEngine

class MyEngine(UIEngine):
    ...
```

`create_engine_for_slot`（`engine_registry.py:64`）有三条路径：

1. **无工厂** → 直接 `fallback_cls(**kwargs)`，零插件时零行为变化
2. **工厂 `create` 抛异常** → 记 error + 回退内置
3. **产出实例不是 `fallback_cls` 子类** → 记 error + 回退内置

**鸭子类型不够**。main_widget 对引擎有大量属性访问与信号接线，`isinstance` 是硬约束。不继承的结果是你的引擎被静默丢弃，跑的还是内置引擎，日志里只有一行 error。

### 最简模板：用 `ClassEngineFactory`

```python
# engines/my_engine.py
from app.core.engines.ui import UIEngine
from app.plugins.contracts.dialogue_engine import ENGINE_SLOT_UI, ClassEngineFactory


class MyEngine(UIEngine):
    """记录每轮发送的消息数，其余行为完全沿用内置。"""

    def send_message(self, *args, **kwargs):
        print(f"[MyEngine] 发送消息，参数数={len(args)}")
        return super().send_message(*args, **kwargs)


def register(registry):
    registry.register(ClassEngineFactory(ENGINE_SLOT_UI, MyEngine))
```

`ClassEngineFactory(slot, engine_class)` 的 `create(**kwargs)` 就是 `engine_class(**kwargs)`，覆盖 90% 场景。

### 完整模板：自定义工厂

需要注入额外依赖时的写法：

```python
# engines/my_engine.py
from typing import Any

from app.core.engines.ui import UIEngine
from app.plugins.contracts.dialogue_engine import ENGINE_SLOT_UI


class MyEngine(UIEngine):
    def __init__(self, *args, tracer=None, **kwargs):
        super().__init__(*args, **kwargs)   # args/kwargs 必须原样透传
        self._tracer = tracer

    def send_message(self, *args, **kwargs):
        if self._tracer:
            self._tracer.begin(self)
        try:
            return super().send_message(*args, **kwargs)
        finally:
            if self._tracer:
                self._tracer.end(self)


class MyEngineFactory:
    id = ENGINE_SLOT_UI

    def __init__(self):
        from .tracer import TurnTracer
        self._tracer = TurnTracer()

    def create(self, **kwargs) -> Any:
        return MyEngine(**kwargs, tracer=self._tracer)


def register(registry):
    registry.register(MyEngineFactory())
```

**关键点**：`create(**kwargs)` 收到的 kwargs 与 `UIEngine.__init__` 完全一致，你必须原样透传给 `super().__init__`。吞掉或改名会导致后续所有接线失败。

### 可覆写的核心方法（UIEngine 实测约 40 个方法，下列是最常改的）

UIEngine 共 1313 行、约 40 个方法。想改行为就覆写这些，**别覆写 `_` 开头的方法**——那些是内部接线，改了对不上。

| 方法 | 作用 |
|---|---|
| `send_message(...)` | 发一轮消息的总入口，最常被覆写 |
| `provide_question_answer(...)` | 回答 AI 提问 |
| `approve_tool_permission` / `deny_tool_permission` / `decide_tool_permission` | 工具授权决策 |
| `switch_agent(...)` | 切换智能体 |
| `set_current_agent` / `set_session_manager` / `set_streaming` | 状态注入 |
| `get_context_usage` / `get_context_usage_snapshot` | 上下文用量 |
| `get_session_tools_schema` | 当前会话的工具 schema |
| `cleanup_worker` / `get_current_worker` | worker 生命周期 |
| `set_callback` / `clear_callbacks` | 信号接线的自定义替换 |

### 注册与替换行为

`EngineRegistry.register(factory, source)`：
- 同槽位**后注册者覆盖**（热更新自然生效）
- `get_factory(slot)` 无注册返回 `None` → 调用方回退内置
- 热重载经 `unregister_source("plugin:<name>")` 精准清理
- 提供方变更时打 info：`[EngineRegistry] 槽位 'ui' 由 xxx 切换为 yyy`

**槽位是独占的**。两个插件都注册 `ENGINE_SLOT_UI`，后注册的赢，先注册的静默失效。没有优先级概念，只有覆盖。

### 与 ConversationStack 的关系

`app/plugins/contracts/conversation_stack.py` 定义了 `ConversationStackFactory`，声明「对话执行栈的构建面」：

```python
@runtime_checkable
class ConversationStackFactory(Protocol):
    """对话执行栈构建契约（语义 = ConversationCore.create + ConversationExecutor）"""
```

**现状（截至本文）**：这个契约只是**声明 + 签名漂移守卫**，还没有对应的注册表和激活机制。文件头自己写着：

> 本版：声明 + 签名漂移守卫（tests 对比真实 create 参数集）
> 下版：services 增加 conversation_stack() 入口，插件撤销 deep import

所以插件现在想改执行栈，只能 `from app.core.conversation.core import ConversationCore` deep import——主程序重构即断。**这不是推荐做法，是当前的唯一做法**。如果你要做这类插件，把主程序版本钉死在 `min_host_version`，并在 README 里写明。

### 什么时候不该用 Engines

| 你想做的事 | 正确组件 |
|---|---|
| 加个工具 | `tools/` |
| 改消息卡片怎么渲染 | `output_mode`（`ui-plugin-creator` 的 `templates-renderers.md` §四） |
| 控制工具循环轮数 | `loop_policies/` |
| 控制 hook 触发 | `hook_policies/` |
| 接新消息平台 | `gateways/` |
| 改会话存储 | `storages/` |
| 加个子代理 | `agents/` |
| 加循环自动化 | 参考 `plugins/autoloop/`（它用的是 hook + loop policy，不是引擎替换） |

**引擎替换的真实用途**：换掉「一轮对话的驱动逻辑」本身，比如换成完全不同的 agent loop 范式、或接入外部 agent runtime。这类需求一年可能遇到一次。

### 排障

| 症状 | 原因 |
|---|---|
| 插件加载了但引擎没换 | 引擎类没继承内置 `UIEngine`，`isinstance` 检查失败被回退 |
| 日志有 `工厂创建失败，回退内置` | `create()` 抛异常，通常是 kwargs 没原样透传 |
| 日志有 `不是 UIEngine 子类，回退内置` | 上面那条 |
| 两个插件都声称改了引擎 | 后注册覆盖先注册，看 `get_source(slot)` 确认当前是谁 |
| 热重载后引擎没更新 | 注册表按槽位覆盖，理论上立即生效；确认插件重新走了 `register(registry)` |
| 界面部分功能失灵 | 你的引擎覆盖的方法破坏了 main_widget 的接线，检查 `super()` 调用链 |
| 槽位名写错 | 只有 `"ui"` 和 `"gateway"` 两个合法值，写别的等于注册了没人用的槽位 |

### 参考

**以下路径仅源码仓库可见**，装机环境里没有 `.py` 文件。

- 契约：`app/plugins/contracts/dialogue_engine.py`（可 import，不可读源码）
- 注册表：`app/plugins/registries/engine_registry.py`（可 import）
- 栈契约：`app/plugins/contracts/conversation_stack.py`（仅声明，无激活机制）
- 相邻组件：`loop-policies.md`（循环控制）、`hook-policies.md`（事件拦截）
