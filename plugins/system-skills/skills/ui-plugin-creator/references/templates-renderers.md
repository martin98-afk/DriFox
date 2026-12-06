# UI 插件代码模板 — 内容块渲染器 / 消息元素工厂 / 输出分组

> 何时读：在聊天消息流中渲染自定义 HTML 内容、接管特定消息结构，或按阶段折叠现有消息块时。
> 前置依赖：architecture.md（渲染链路）；渲染器只做展示，交互走 data 属性桥接。
> 产出：register_content_renderer / register_message_factory / register_output_mode 注册代码。

## 二、内容块渲染器模板

### 2.1 入口

在 `ui/__init__.py` 中注册：

```python
def register_ui(registry):
    # 清理旧子模块缓存（热重载兼容）
    import sys
    prefix = "ui_plugin_<plugin_name>."
    stale = [k for k in sys.modules if k.startswith(prefix)]
    for k in stale:
        del sys.modules[k]

    from .renderers import render_my_content

    registry.register_content_renderer(
        plugin_name="<plugin-name>",
        type_name="<custom_type>",       # content 中 custom_type 字段
        render_func=render_my_content,
        priority=10,
        metadata={"description": "自定义内容渲染"},
    )
```

### 2.2 渲染器函数

```python
# -*- coding: utf-8 -*-
"""内容块渲染器"""
from html import escape
from typing import Any, Dict


def render_my_content(data: Dict[str, Any], context) -> str:
    """渲染自定义内容块

    Args:
        data: 内容数据（来自消息的 data 字段）
        context: 可选上下文

    Returns:
        HTML 字符串
    """
    # 从 data 中提取数据
    items = data.get("items", [])
    if not items:
        return '<div class="my-empty">无数据</div>'

    cards_html = ""
    for item in items:
        name = escape(item.get("name", ""))
        desc = escape(item.get("description", ""))
        cards_html += f"""
        <div class="my-card">
            <h4>{name}</h4>
            <p>{desc}</p>
            <button class="my-btn" data-id="{escape(item.get('id', ''))}">操作</button>
        </div>
        """

    return f"""
    <div class="my-container">
        {cards_html}
    </div>
    <style>
        .my-container {{ ... }}
        .my-card {{ ... }}
        .my-btn {{ ... }}
    </style>
    """
```

> 交互按钮可以用 `data-*` 属性，通过 WebView 的 bridge 透传到 Python 侧。

---

## 三、消息元素工厂模板

```python
# ui/__init__.py
def register_ui(registry):
    from .factories import my_message_condition, my_message_factory

    registry.register_message_factory(
        plugin_name="<plugin-name>",
        name="my_custom_message",
        condition_func=my_message_condition,
        factory_func=my_message_factory,
        priority=10,
    )


# ui/factories.py
def my_message_condition(message: dict) -> bool:
    """判断消息是否由此工厂处理"""
    return message.get("role") == "assistant" and "my_flag" in message


def my_message_factory(message: dict, parent) -> QWidget:
    """创建自定义消息 widget"""
    # 返回 QWidget，兜底走默认 MessageCard
    return None  # 暂时回退到默认渲染
```

## 四、消息输出方式模板（进阶：完全控制卡片输出效果）

输出方式决定「这张助手卡怎么排版」。四档强度，从轻到重：

| 手段 | 你能控制什么 | 代价 |
|---|---|---|
| `groups` | 哪些块类型折叠成一组 | 只看 `kinds` 序列，不看内容阶段 |
| `plan` | 带上阶段/工具状态做分组决策 | 同上 + 需要理解 `phase` 语义 |
| `summary` | 折叠组的标题文案 | 只拿到匿名化的组内元数据 |
| `view_factory` | **整块正文控件全接管**（任意 Qt 布局） | 自己承担渲染、增量更新、异常回退 |

### 4.1 注册签名

```python
registry.register_output_mode(
    mode_id, name, description,
    *,
    groups=None,             # (kinds, *, streaming) -> Iterable[(start, stop, opened)]
    css="",                  # 摘要按钮外观
    summary=None,            # (items) -> str
    plan=None,               # (items, *, streaming) -> Iterable[(start, stop, opened)]
    view_factory=None,       # (parent) -> QWidget（须实现 render_message(snapshot)）
    streaming_layout=None,   # 流式期复用的另一种已注册方式 id
    plugin_name,             # 必填，卸载时按此清理
)
```

**硬约束**：
- `mode_id` 不能是保留值 `"original"`，不能与已注册的重复（`message_output:<id>` 冲突）
- `plan` 优先于 `groups`，两者都给时 `groups` 被忽略
- `streaming_layout` 只能引用**已注册**且自身不带 `streaming_layout` / `view_factory` 的方式，否则注册时抛 `ValueError`
- 注册**不会自动选中**。用户要自己去设置页选

### 4.2 分组：`groups` 与 `plan`

```python
def grouped_runs(kinds, *, streaming):
    """只看块类型序列。kinds 按消息顺序排列，取值：reasoning / tool / body / blank"""
    start = None
    for i, kind in enumerate(kinds):
        if kind in ("reasoning", "tool"):
            if start is None:
                start = i
        elif start is not None:
            yield start, i, False
            start = None
    if start is not None:
        yield start, len(kinds), False
```

需要区分「过程正文 / 最终答复」时用 `plan`，它拿到的是 `LayoutItem` 元组：

```python
def group_progress(items, *, streaming):
    for index, item in enumerate(items):
        if item.kind == "body" and item.phase == "process":
            yield index, index + 1, False


def register_ui(registry):
    registry.register_output_mode(
        "fold-progress", "折叠过程说明", "把工具轮的过程正文逐段收起。",
        plan=group_progress, plugin_name="fold-progress",
    )
```

`LayoutItem(kind, phase, name, state)` 各字段：

| 字段 | 取值 |
|---|---|
| `kind` | `reasoning` / `tool` / `body` / `blank` |
| `phase` | 正文：`unknown`（未定型或旧记录）/ `process` / `final` / `stop_continuation`（Stop 续轮）。思考和工具恒为 `process` |
| `name` | 工具名，非工具为空串 |
| `state` | 工具：`running` / `done` / `failed`；非工具为空串 |

**返回值校验**（`message_layout.py:150`）：必须是 `(start, stop, opened)` 三元组，`start`/`stop` 是 `int`、`opened` 是 `bool`，`end <= start < stop <= len`，不允许重叠。任何违规整个 `layout()` 返回 `()` 并记异常——**全部块保持展开**，不会炸卡片。

**达标即停例外**：`plan` 里若检测到 `streaming=True` 且流式未结束，不要提前折叠最终答复，否则用户会看到内容在自己眼前消失。

### 4.3 摘要：`summary`

```python
def execution_label(items):
    tools = sum(item.kind == "tool" for item in items)
    return f"执行过程 · {tools} 次工具调用" if tools else "执行过程"
```

`summary(items)` 拿到该组内的 `SummaryItem(kind, name, state, target)` 只读元组：
- 返回**非空纯文本**，不返回 HTML
- 返回空串 / 抛异常 → 回退通用分类计数（「思考 N 次 · 工具 N 次」）
- `target` 是本次分组内**按相同路径字符串分配的匿名编号**，可能为 `None`。**不可跨组使用，也不能反查路径**——宿主刻意不传原始参数

失败提示由宿主另行追加，你不用管。

### 4.4 流式期复用别的方式：`streaming_layout`

```python
registry.register_output_mode(
    "focus-summary", "聚焦总结", "生成时与简洁模式一致，结束后收起过程。",
    streaming_layout="compact",     # 流式期用 compact 的分组和摘要
    plan=execution_groups,          # 结束后和历史回放用这个
    css=CSS, summary=execution_label, plugin_name=NAME,
)
```

`layout_for(streaming)` 的判定：`streaming and self.streaming_layout is not None` → 用另一个方式。这样「生成期间保持可读、结束后才折叠」不需要自己写两套逻辑。

### 4.5 完全接管正文：`view_factory`

这是最强的一档。`view_factory(parent)` 返回一个实现了 `render_message(snapshot)` 的 `QWidget` 后，宿主**不再渲染内置正文**，每张卡首次显示时创建一个控件，之后所有渲染节拍都投递给它。

```python
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel


class FileSummary(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)

    def render_message(self, snapshot):
        counts, paragraphs = {}, []
        for block in snapshot["blocks"]:
            if block["type"] == "tool_result":
                args = block.get("arguments")
                path = (args.get("path") or args.get("file_path")) if isinstance(args, dict) else None
                if isinstance(path, str) and path:
                    counts[path] = counts.get(path, 0) + 1
            elif block["type"] == "text" and block["phase"] != "process":
                paragraphs.append(block["text"])
        rows = [f"{path} · {n} 次调用" for path, n in counts.items()]
        self.setText("\n\n".join(rows + paragraphs))


def register_ui(registry):
    registry.register_output_mode(
        "file-summary", "按文件汇总", "按文件列出工具调用并保留答复。",
        view_factory=FileSummary, plugin_name="file-summary",
    )
```

**控件契约**：
- **只对 `role == "assistant"` 的卡片生效**（`message_card.py:4677`），用户气泡不受影响
- `view_factory(parent)` 的 `parent` 是卡片的正文容器，返回控件会被插到正文首位
- 必须是 `QWidget` 且 `render_message` 可调用，否则创建失败
- `render_message(snapshot)` 在 **Qt 主线程**调用，每次渲染节拍一次（流式期间可能高频）
- 控件自己负责增量更新；宿主不 diff 你的内部状态

**两条隐性约束**（踩了才知道）：

1. **强制走 Qt 渲染通道**。`view_factory is not None` 时宿主直接建 `PluginMessageViewer`，绕过「内容是否需要 WebEngine」的判定（`message_card.py:4678`）。所以你的控件里**不能指望 echarts / mermaid / 公式 / 图片的 WebEngine 渲染**——那些要么自己画，要么放弃。
2. **内置正文与流式 dock 都不渲染**。`PluginMessageViewer._reconcile` 命中插件控件时直接 `return`，跳过 `super()._reconcile()`；`_sync_streaming_dock` 也只在无插件控件时才转发。所以内置思考块、工具卡、流式停靠栏全部由你的控件负责。

**snapshot v1 结构**（`message_layout.py:message_view_snapshot`）：

```python
{
  "version": 1,
  "streaming": bool,
  "history": bool,          # True = 历史回放，已落盘工具直接以结果块出现
  "blocks": [ ...有序... ],
}
```

各块类型的可用字段（宿主只投这些，其余字段不透出）：

| 块类型 | 字段 |
|---|---|
| `text` | `text`、`phase`（`unknown` / `process` / `final` / `stop_continuation`） |
| `reasoning` | `content` |
| `tool_streaming` | `tool_call_id`、`name`、`preview`、`completed`、`char_count`、`add_lines`、`del_lines` |
| `tool_result` | `tool_call_id`、`name`、`arguments`、`result`、`success`，存在时还有 `diff`、`echarts` |
| `custom` | `custom_type`、`data` |
| `image_url` / `input_image` / `image` / `image_ref` | 对应图片展示字段（`image_url` / `file_id` / `image`+`source` / `image_ref`） |

**参数是深拷贝**：改 `snapshot` 不会影响会话。但别在 `render_message` 里做重 IO，它在渲染节拍上。

**两级回退**（`plugin_message_view.py`）：
- 创建期失败（返回非 QWidget / 无 `render_message`）→ 删控件，整卡走内置 Qt 正文
- 渲染期抛异常 → 记录日志、删控件、`self._plugin_widget = None`，**这张卡**之后走内置正文

异常不会传染其他卡片，但你的控件没了就是没了，用户看不到任何提示。所以 `render_message` 内部该自己 try 兜底。

**保留的宿主能力**：卡片外层继续处理复制、页脚、滚动、会话加载。你只接管正文区，不要试图替换整张卡。

### 4.6 让用户能选中你的方式

注册只是把方式放进候选表。要让用户切换，需要提供一个 selection 槽实现：

```python
def register_ui(registry):
    def current():
        read = caps_for("plugin.config.read")
        return (read("mode_id") if read else None) or "original"

    registry.register_ui_module("message_output_selection", current, plugin_name=NAME)
    registry.register_output_mode(...)
```

`selected_mode()`（`message_layout.py:177`）读 `message_output_selection` 槽拿 mode_id，取不到或为 `"original"` 时回退内置原始展示。参考实现见 `plugins/system-message-output/ui/__init__.py` 的 `current` / `choose` / `SettingsCard` 三件套。

### 4.7 排障

| 症状 | 原因 |
|---|---|
| 注册成功但设置页看不到 | 没注册 `message_output_selection` 槽，或没做设置卡 |
| 分组完全没生效 | `plan`/`groups` 返回区间越界或重叠，整个 `layout()` 静默返回 `()` |
| 折叠组标题是「思考 N 次 · 工具 N 次」 | `summary` 返回空串或抛异常，回退通用计数 |
| 流式期排版和结束后不一样但没配 | 那是 `streaming_layout` 在生效；不想要就别声明 |
| 自定义正文控件没出现 | `view_factory` 返回值没通过 QWidget + `render_message` 校验 |
| 控件显示一会儿就变回原生 | `render_message` 抛异常被宿主兜底删除了，查 `[消息视图 ... 渲染失败]` 日志 |
| 历史会话里控件是空的 | snapshot 的 `history=True` 分支没处理，或 `tool_result` 块没有 `arguments` |
| 注册时抛「流式分组须引用已注册的单阶段排版方式」 | `streaming_layout` 指向的 id 不存在，或那个方式自己又带了 `streaming_layout`/`view_factory` |

---

