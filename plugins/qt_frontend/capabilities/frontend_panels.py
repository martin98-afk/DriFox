"""按当前注册表在调用方的容器中新建一个视图，不搬走原窗口的实例。"""

import inspect

from PyQt5 import sip
from PyQt5.QtCore import QThread, QTimer
from PyQt5.QtWidgets import QApplication, QFrame, QScrollArea, QVBoxLayout, QWidget

from .mounts import mount
from .resources import _main


def _pages(reg):
    from ..widgets.cards.settings.llm_settings_card import LLMSettingsCard

    for group, tabs in LLMSettingsCard.NAV_GROUPS:
        for tab, title, _ in tabs:
            yield "settings", tab, title, "qt_frontend", group, None
    for tab in reg.get_settings_tabs():
        yield "settings-tab", f"{tab.plugin_name}:{tab.tab_id}", tab.title, tab.plugin_name, "插件设置", tab
    for row in reg.get_settings_cards():
        yield "settings-card", f"{row.plugin_name}:{row.card_id}", row.title, row.plugin_name, row.section, row
    for key, row in reg.get_floating_cards().items():
        yield "card", key, row.title, row.plugin_name, row.container, row
    for row in reg.get_window_infos():
        yield "window", row.window_id, row.title, row.plugin_name, "窗口", row
    for row in reg.get_workspace_pages():
        yield "workspace", row.page_id, row.title, row.plugin_name, "工作区", row
    for row in reg.get_workbench_tabs():
        yield "workbench", row.page_id, row.label, row.plugin_name, "工作台", row


def _registry():
    from ..ui_plugin_registry import UIPluginRegistry

    return UIPluginRegistry.get_instance()


def _find(reg, panel):
    return next((row for row in _pages(reg) if row[0] + ":" + row[1] == panel), None)


def _content(reg, row, parent):
    from ..ui_plugin_registry import callback_context
    from .ui_core import _resolve_tab_window, _window_active

    kind, key, _, name, _, info = row
    if kind == "settings":
        from ..widgets.cards.global_card_controller import GlobalCardController

        return GlobalCardController.embedded_settings(parent, _resolve_tab_window(), key)
    win = _window_active(None)()
    kwargs = {}
    if kind in ("workspace", "workbench"):
        kwargs["context"] = callback_context(name, win, {"page_id": key})
    factory = info.widget_class
    try:
        sig = inspect.signature(factory)
    except ValueError, TypeError:
        sig = None
    if (
        sig is not None
        and "context" not in sig.parameters
        and not any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values())
    ):
        kwargs.clear()
    if sig and "parent" not in sig.parameters and not any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()):
        widget = factory(**kwargs) if not sig.parameters else factory(parent, **kwargs)
    else:
        widget = factory(parent=parent, **kwargs)
    if not isinstance(widget, QWidget) or widget.parent() not in (None, parent):
        raise ValueError("插件需要返回新建的子控件")
    if widget.parent() is None:
        widget.setParent(parent)
    if kind == "settings-card" and (info.metadata or {}).get("auto_config_card") and hasattr(widget, "setExpand"):
        # 列表中的配置卡默认折叠。单独打开时直接给出表单，长内容交给外层滚动。
        scroll = QScrollArea(parent)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setObjectName("drifoxFrontendForm")
        scroll.setWidget(widget)
        widget.setExpand(True)
        return scroll
    if kind in ("card", "window"):
        provider = (
            reg._make_context_provider(info, getattr(win, "_window_id", None))
            if kind == "card"
            else info.context_provider
        )
        if provider:
            if callable(getattr(widget, "set_context_provider", None)):
                widget.set_context_provider(provider)
            elif callable(getattr(widget, "set_context", None)):
                widget.set_context(provider())
            else:
                widget._card_context_provider = provider
                widget._card_context = provider()
        show = getattr(widget, "show_card", None)
        if callable(show):
            show()
    return widget


def panels(host, ctx):
    def invoke(action, *, panel="", parent=None):
        app = QApplication.instance()
        if app is None or app.thread() is not QThread.currentThread():
            raise RuntimeError("面板只支持 Qt 主线程")
        reg = _registry()
        if action == "list":
            return [
                dict(id=kind + ":" + key, kind=kind, key=key, title=title, plugin=name, group=group)
                for kind, key, title, name, group, _ in _pages(reg)
            ]
        if action != "create" or not isinstance(parent, QWidget) or sip.isdeleted(parent):
            raise ValueError("需要有效的前端容器")
        row = _find(reg, panel)
        if not row:
            raise ValueError("找不到已注册的面板")
        if ctx.scope is None or ctx.scope.closed:
            raise PermissionError("创建面板需要有效的插件作用域")
        frame = None

        def detach():
            if frame is not None and not sip.isdeleted(frame):
                frame.hide()
                frame.deleteLater()

        with mount(ctx.scope, _main, detach) as unmount:
            frame = QFrame(parent)
            frame.setAutoFillBackground(True)
            frame.setObjectName("drifoxFrontendPanel")
            frame.setProperty("panel", panel)
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(0, 0, 0, 0)
            frame.destroyed.connect(lambda: unmount())
            widget = _content(reg, row, frame)
            layout.addWidget(widget)
            widget.show()
            if hasattr(widget, "closed"):
                widget.closed.connect(lambda: unmount())
            # 注册项撤销或换代后，旧工厂的视图也要退场。
            if row[-1] is not None:

                def check():
                    live = _find(_registry(), panel)
                    if not live or live[-1] is not row[-1]:
                        unmount()

                timer = QTimer(frame)
                timer.timeout.connect(check)
                timer.start(500)
            return frame

    return invoke


def preferences(host, ctx):
    """仅转发已授权的偏好操作，不接收宿主内部参数。"""
    from ..dependencies import ui_settings

    def invoke(action, *, plugin, key="", expected=None, value=None):
        if getattr(ctx, "check_access", None):
            ctx.check_access()
        return ui_settings.preferences(action, plugin=plugin, key=key, expected=expected, value=value)

    return invoke
