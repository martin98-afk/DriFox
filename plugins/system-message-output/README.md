# 流式输出方式

在「设置 → 插件 → 流式输出方式」选择聚焦总结、简洁或原始。首次使用继承旧简洁开关（新安装默认聚焦总结），选择保存到插件配置 `mode_id`。新卡片捕获当前方式；进行中的卡片和它重新绑定的池化视图不会改变。选中的插件不可用时展示原始模式，不删除保存的选择。

简洁模式中，已完成的分组从左到右显示动作图标、摘要和展开箭头，例如「运行了命令」。混合分组使用组内首个工具的图标，纯思考分组使用对话气泡。点击整行可展开或收起，箭头随之向下或向右。摘要使用主题辅助文字色，失败次数用警示色标出。收起会立即完成，展开保留过渡动画。回看长回复时，收起分组会保留阅读位置，头像和分组上方的正文也保持原位。

展开分组后，工具图标右上角的绿点表示执行成功，红点表示失败。运行中的工具标题以主题强调色显示。

简洁模式从首段文字开始实时预览思考内容，长思考自动滚动到最新一段。思考结束后会从原文摘出一句作为预览，优先展示已确认的发现或结论，其次是决定或下一步。预览跳过孤立标点和列表标记。模型给出小节标题时，标题加粗，与摘句一起显示。短句按内容宽度显示，长句最多两行，悬停可查看整条摘录。

流式输出时，展开的分组默认跟随最新工具和思考。向上滚动可停留在正在阅读的位置，回到底部后恢复跟随。

点击停止时，已经收到的正文一次显示完整，执行过程按当前模式收起。原本在底部的对话保持贴底，向上翻看历史时保留仍可见的阅读位置。停止后仍可点击分组标题查看过程。

## 上下文处理

「聚焦总结」和「简洁」把上下文处理放在执行过程里。生成模型摘要时显示一行动态提示，分段请求共用该行。结束后同一行显示实际采用的模型摘要、本地摘录或回退结果。工具输出缩短时显示减少的字符数，交接记录在目标会话收到后展示。点击网页视图中的记录可查看处理说明。历史用量是压缩步骤的估算值，和服务端返回的整次请求用量口径不同。

重放已经生效的摘要不会增加记录。历史记录随下一条助手消息保存，只存类别和计量，不保存摘要正文、工具正文或错误原文。操作次数仅统计工具。取消时未完成的摘要在当前卡片上标为中断。

## 为列表添加一种方式

在 UI 插件的 `ui/__init__.py` 中注册，manifest 声明 `components.ui: true`。方式 ID 须唯一，`original` 是宿主回退方式的保留 ID。

```python
def tool_groups(kinds, *, streaming):
    for i, kind in enumerate(kinds):
        if kind == 'tool':
            yield i, i + 1, False


def register_ui(registry):
    registry.register_output_mode('tools-only', '只折叠工具', '工具单项折叠，思考保持可见。',
                                  groups=tool_groups, plugin_name='tools-only')
```

## 聚焦总结与分组策略

选择「聚焦总结」后，生成期间完整沿用「简洁」的展示方式，包括工具摘要与活动组的默认展开状态。工具调用结束或 Stop 触发续轮时继续沿用此布局。整条回复结束后，工具轮的过程说明与相邻的思考、工具合并到「执行过程」，点击即可展开原文。最终答复的所有段落和 Stop hook 触发续轮后的正文保留在聊天区。重开旧会话时，缺少阶段信息的正文保持展开。

插件可以传入 `plan(items, *, streaming)` 代替 `groups`。宿主按原始块顺序提供只读元组，每项含 `kind`、`phase`、工具名 `name` 与工具状态 `state`。工具含编辑工具，状态为 `running`、`done` 或 `failed`。正文阶段为 `process`、`final`、`stop_continuation` 或 `unknown`（尚在生成或旧记录）。工具和思考归入 `process`。回调返回与 `groups` 相同的半开区间，未分组的块按原顺序展示。可用 `streaming_layout="compact"` 复用已注册方式的流式分组和摘要，当前方式的规划用于结束及历史展示。示例见 [内置策略](ui/focus.py)。

## 动态摘要

注册时可传 `summary=describe`。`describe(items)` 接收该组的只读元组，元素提供 `kind`、`name`、`state`（工具为 `running` / `done` / `failed`）和 `target`。`target` 是本次分组内按相同路径字符串分配的匿名编号，可能为 `None`；不可跨组使用，也不能反查路径。回调返回非空纯文本，不返回 HTML；失败提示由宿主另行追加。未提供回调、返回无效值或抛异常时保留通用分类计数。内置简洁方式按调用次数展示前两类动作，同票取首次发生顺序。

输入 `kinds` 按消息顺序排列（`reasoning`、`tool`、`context_activity`、`body`、`blank`）。策略只返回 `(起点, 终点, 默认展开)`，区间左闭右开，升序且不能重叠。注册参数 `css` 可选，用于定义摘要按钮的外观；宿主负责键盘交互和稳定节点。注册不会自动选中方式。插件卸载后，注册表按 `plugin_name` 清理方式，新消息自动回退到原始展示。

## 自定义助手正文视图

在 UI 插件的 `ui/__init__.py` 里注册 `view_factory(parent)`。每张使用该模式的助手卡片首次显示时创建一个控件，宿主在 Qt 主线程调用其 `render_message(snapshot)`。插件负责正文布局，卡片外层继续处理复制、页脚、滚动与会话加载。设置中选中该模式后，新建的卡片使用它。

下面的示例把同一文件的多次工具调用合并计数，并在下方展示答复正文。插件可以使用同一个入口返回带按钮或树形布局的控件。

```python
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel


class FileSummary(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)

    def render_message(self, snapshot):
        counts = {}
        paragraphs = []
        for block in snapshot["blocks"]:
            if block["type"] == "tool_result":
                args = block.get("arguments")
                path = (args.get("path") or args.get("file_path")) if isinstance(args, dict) else None
                if isinstance(path, str) and path:
                    counts[path] = counts.get(path, 0) + 1
            elif block["type"] == "text" and block["phase"] != "process":
                paragraphs.append(block["text"])
        rows = [f"{path} · {count} 次调用" for path, count in counts.items()]
        self.setText("\n\n".join(rows + paragraphs))


def register_ui(registry):
    registry.register_output_mode(
        "file-summary", "按文件汇总", "按文件列出工具调用并保留答复。",
        view_factory=FileSummary, plugin_name="file-summary",
    )
```

**快照 v1** 包含 `version`、`streaming`、`history` 和有序的 `blocks`。每次回调拿到当前卡片的完整展示状态，渲染节拍可以合并多次流式更新。需要保留展开状态的控件可按 `tool_call_id` 更新对应行。历史回放使用同样的字段，已落盘的工具直接以结果块出现。

| 块类型 | 可用字段 |
|---|---|
| `text` | `text`、`phase`（`unknown`、`process`、`final`、`stop_continuation`） |
| `reasoning` | `content` |
| `context_activity` | `event`（操作类别与计量）、`phase` 为 `process` |
| `tool_streaming` | `tool_call_id`、`name`、`preview`、`completed`、`char_count`、`add_lines`、`del_lines` |
| `tool_result` | `tool_call_id`、`name`、`arguments`、`result`、`success`，以及存在时的 `diff`、`echarts` |
| `custom`、图片 | 自定义类型的 `custom_type`、`data`，或对应的图片展示字段 |

工具参数和自定义数据经过复制，修改快照不会改动会话。控件创建或渲染抛出异常时，宿主记录日志，并为这张卡片切回内置 Qt 正文。
