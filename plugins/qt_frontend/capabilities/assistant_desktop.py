"""面向当前桌面主对话的语义快照与设置服务。进程边界只传递 JSON 标量。"""

from . import surfaces
from .ui_core import _can_deliver
from ..live_preview import _active, _on_main

_EXTRA = {
    "effort_btn": "推理强度",
    "balance_display": "余额按钮",
    "context_usage_ring": "上下文用量",
    "coding_plan_ring": "套餐用量",
}
_ALIASES = {
    "composer": "输入框 输入区 输入栏",
    "composer.editor": "输入框 编辑区",
    "composer.send": "发送按钮 停止按钮",
    "sidebar": "左侧边栏 会话列表",
    "workbench": "右侧边栏",
    "chat.header": "标题栏",
}


def bind(host, ctx, *, write):
    scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")

    def invoke(*, session, action, params):
        if not isinstance(params, dict) or action not in (("set",) if write else ("ui", "settings")):
            raise PermissionError("未开放此桌面操作")

        def run():
            if not _can_deliver(ctx):
                raise PermissionError("工具授权已变化，请重新查询")
            tm, chat = _active(scope, session)
            if action == "ui":
                return _snapshot(tm, chat, **params)
            from .assistant_settings import configure, inspect_settings

            return configure(**params) if write else inspect_settings(**params)

        return _on_main(run)

    return invoke


def _controls(chat):
    yield from surfaces._targets(chat, "")
    for key in _EXTRA:
        widget = getattr(chat, key, None)
        if surfaces._alive(widget):
            yield key, widget


def _snapshot(tm, chat, query=""):
    from PyQt5.QtCore import QPoint

    if not isinstance(query, str) or len(query) > 100:
        raise ValueError("请使用简短的控件标识或名称")
    query = query.strip().casefold()
    window = chat.window()
    panel = getattr(tm, "workbench_panel", None)
    card = tm._top_card_widget("settings")
    settings = surfaces._alive(card) and card.isVisible()
    tab = getattr(card, "_current_tab", "") if settings else ""
    plugins = getattr(card, "pluginSettingsPage", None) if tab == "plugins" else None
    workbench = bool(panel and panel.is_panel_visible())
    page = "settings" if settings else "welcome" if surfaces._welcome(chat) else "chat"
    data = {
        "page": page,
        "settings_tab": tab,
        "selected_plugin": plugins.selected_plugin() if plugins is not None else None,
        "sidebar_collapsed": getattr(getattr(tm, "_tab_panel", None), "_collapsed", None),
        "workbench_visible": workbench,
        "workbench_tab": panel.current_tab_id() if workbench else None,
        "window": {
            "width": window.width(),
            "height": window.height(),
            "dpr": window.devicePixelRatioF(),
            "active": window.isActiveWindow(),
            "minimized": window.isMinimized(),
        },
        "focus": None,
        "controls": [],
    }
    # 只取已知控件。绝不遍历并输出任意文本、提示、文件名、草稿或聊天正文。
    focus = window.focusWidget()
    counts = {}
    for key, widget in _controls(chat):
        label = surfaces._TARGETS.get(key) or _EXTRA[key]
        if focus is not None and (widget is focus or widget.isAncestorOf(focus)):
            data["focus"] = key
        text = f"{key} {label} {_ALIASES.get(key, '')}".casefold()
        if query and not any(word in text for word in query.split()):
            continue
        if widget.window() is not window:
            continue
        pos = widget.mapTo(window, QPoint())
        visible = widget.isVisible() and not widget.visibleRegion().isEmpty()
        if key.startswith("bubble."):
            if not visible:
                continue
            counts[key] = counts.get(key, 0) + 1
            if counts[key] > 3:
                continue
        data["controls"].append(
            {
                "id": key,
                "title": label,
                "visible": visible,
                "enabled": widget.isEnabled(),
                "hovered": widget.underMouse(),
                "surface": key in surfaces._TARGETS,
                "rect": [pos.x(), pos.y(), widget.width(), widget.height()],
            }
        )
    data["visible_bubbles"] = counts
    data["note"] = "rect 为窗口内 x、y、宽、高。每种气泡最多展示三个。遮挡、颜色和像素效果需要另行验证。"
    return data
