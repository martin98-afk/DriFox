"""只读消息展示契约。每张消息卡只解析一次方式，注册和卸载由 UI 注册表管理。"""
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, NamedTuple

from loguru import logger

PREFIX = 'message_output:'
SELECTOR = 'message_output_selection'


class LayoutItem(NamedTuple):
    kind: str
    phase: str
    name: str
    state: str


def _tool_state(block):
    if block.get("type") == "tool_streaming":
        return "running"
    return "failed" if block.get("success") is False else "done"


def layout_items(kinds, blocks):
    """仅公开排版所需的元数据，包括原本在正文区显示的编辑工具。"""
    items = []
    for kind, block in zip(kinds, blocks, strict=True):
        if block.get("type") in ("tool_result", "tool_streaming"):
            items.append(LayoutItem("tool", "process", str(block.get("name") or ""), _tool_state(block)))
        else:
            phase = "process" if kind == "reasoning" else block.get("_output_phase", "unknown")
            items.append(LayoutItem(kind, phase, "", ""))
    return tuple(items)


_VIEW_FIELDS = {
    "text": ("text",),
    "reasoning": ("content",),
    "context_activity": ("event",),
    "tool_streaming": ("name", "tool_call_id", "preview", "char_count", "completed", "add_lines", "del_lines"),
    "tool_result": ("name", "tool_call_id", "arguments", "result", "success", "diff", "echarts"),
    "custom": ("custom_type", "data"),
    "image_url": ("image_url",),
    "input_image": ("image_url", "file_id"),
    "image": ("image", "source"),
    "image_ref": ("image_ref",),
}


def message_view_snapshot(blocks, *, streaming, history):
    """只传展示字段，嵌套参数与宿主隔离。"""
    visible = []
    for block in blocks:
        kind = block.get("type")
        item = {key: deepcopy(block[key]) for key in _VIEW_FIELDS.get(kind, ()) if key in block}
        item["type"] = kind
        item["phase"] = "process" if kind in ("reasoning", "tool_streaming", "tool_result") else block.get(
            "_output_phase", "unknown"
        )
        visible.append(item)
    return {"version": 1, "streaming": streaming, "history": history, "blocks": visible}


class SummaryItem(NamedTuple):
    kind: str
    name: str
    state: str
    target: int | None


def summary_items(kinds, blocks):
    """目标只供本批去重，绝不向排版插件传原始参数、路径、预览或结果。"""
    targets = {}
    items = []
    for kind, block in zip(kinds, blocks):
        if kind != 'tool':
            items.append(SummaryItem(kind, '', '', None))
            continue
        args = block.get('arguments')
        path = (args.get('path') or args.get('file_path')) if isinstance(args, dict) else None
        target = targets.setdefault(path, len(targets)) if isinstance(path, str) and path else None
        items.append(SummaryItem(kind, str(block.get('name') or ''), _tool_state(block), target))
    return tuple(items)


def describe_group(mode, kinds, blocks):
    items = summary_items(kinds, blocks)
    label = mode.describe(items)
    tools = [item for item in items if item.kind == "tool"]
    failed = sum(item.state == "failed" for item in tools)
    if not failed:
        return label, ""
    if not mode.summary:
        return label, f" · 失败 {failed} 次"
    targets = {item.target for item in tools}
    unit = "个" if None not in targets and len(targets) == len(tools) else "次"
    return label, f"，{failed} {unit}失败"


@dataclass(frozen=True)
class OutputMode:
    id: str
    name: str
    description: str
    groups: Callable | None = None
    css: str = ''
    summary: Callable | None = None
    plan: Callable | None = None
    view_factory: Callable | None = None
    streaming_layout: "OutputMode | None" = None

    def layout_for(self, streaming):
        return self.streaming_layout if streaming and self.streaming_layout is not None else self

    @property
    def uses_phases(self):
        return self.plan is not None or self.view_factory is not None

    @property
    def grouped(self):
        return self.groups is not None or self.plan is not None

    def describe(self, items):
        if self.summary is not None:
            try:
                label = self.summary(items)
                if isinstance(label, str) and label.strip():
                    return label.strip()
            except Exception:
                logger.exception('消息摘要失败：{}，回退分类计数', self.id)
        counts = [(name, sum(i.kind == kind for i in items)) for name, kind in (('思考', 'reasoning'), ('工具', 'tool'))]
        return ' · '.join(f'{name} {n} 次' for name, n in counts if n) or '消息详情'

    def layout(self, kinds, *, streaming, items=None):
        mode = self.layout_for(streaming)
        if mode is not self:
            return mode.layout(kinds, streaming=streaming, items=items)
        if not self.grouped:
            return ()
        try:
            if self.plan is not None:
                if items is None:
                    items = tuple(LayoutItem(kind, "unknown", "", "") for kind in kinds)
                groups = tuple(self.plan(items, streaming=streaming))
            else:
                groups = tuple(self.groups(kinds, streaming=streaming))
            end = 0
            for start, stop, opened in groups:
                if (type(start) is not int or type(stop) is not int or type(opened) is not bool
                        or not end <= start < stop <= len(kinds)):
                    raise ValueError('排版区间越界、重叠或类型错误')
                end = stop
            return groups
        except Exception:
            logger.exception('消息排版失败：{}，保留全部消息块', self.id)
            return ()


ORIGINAL = OutputMode('original', '原始', '按原始消息顺序显示正文、思考和工具详情。')


def register_output_mode(registry, mode, *, plugin_name):
    if not mode.id or mode.id == ORIGINAL.id or PREFIX + mode.id in registry.list_ui_module_ids():
        raise ValueError(f'输出方式 ID 为空、保留或已注册：{mode.id}')
    registry.register_ui_module(PREFIX + mode.id, lambda: mode, plugin_name=plugin_name)


def output_modes(registry):
    return [registry.get_ui_module(key) for key in registry.list_ui_module_ids() if key.startswith(PREFIX)] + [ORIGINAL]


def _studio_steps(items, *, streaming):
    """制作时仅折叠思考和操作，保留提问和正文。用户仍可展开任意一组。"""
    start = None
    for i, item in enumerate(items):
        if item.kind in ("reasoning", "tool", "blank") or item.phase == "process":
            if start is None:
                start = i
        elif start is not None:
            yield start, i, False
            start = None
    if start is not None:
        yield start, len(items), False


def studio_mode(base):
    if base.view_factory or not base.grouped:
        return base
    return OutputMode(
        id="ui-plugin-studio", name="插件制作", description="展开查看制作细节", css=base.css,
        plan=_studio_steps, summary=lambda items: "制作细节" if items else "制作中",
    )


def selected_mode():
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    mode_id = registry.get_ui_module(SELECTOR)
    if not mode_id or mode_id == ORIGINAL.id:
        return ORIGINAL
    return registry.get_ui_module(PREFIX + mode_id) or ORIGINAL
