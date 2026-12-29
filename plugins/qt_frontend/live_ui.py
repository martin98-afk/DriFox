"""在现有控件上应用安全的属性差异。跨窗口保留文档、信号、会话和输入法状态。"""

from __future__ import annotations

import ast
import inspect
import os
from collections import Counter, defaultdict
from contextlib import ExitStack

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import Qt, QThread, QTimer
from PyQt5.QtWidgets import QAbstractButton, QApplication, QLabel, QLayout, QWidget

# 仅回放纯展示属性。绝不重跑构造函数、连接信号、清空输入、打开文件或触发点击。
_READERS = {
    "setText": "text",
    "setToolTip": "toolTip",
    "setPlaceholderText": "placeholderText",
    "setWindowTitle": "windowTitle",
    "setAccessibleName": "accessibleName",
    "setAccessibleDescription": "accessibleDescription",
    "setStatusTip": "statusTip",
    "setStyleSheet": "styleSheet",
    "setSpacing": "spacing",
    "setVerticalSpacing": "verticalSpacing",
    "setHorizontalSpacing": "horizontalSpacing",
    "setContentsMargins": "contentsMargins",
    "setMinimumSize": "minimumSize",
    "setMaximumSize": "maximumSize",
    "setMinimumWidth": "minimumWidth",
    "setMaximumWidth": "maximumWidth",
    "setMinimumHeight": "minimumHeight",
    "setMaximumHeight": "maximumHeight",
    "setFixedSize": "size",
    "setFixedWidth": "width",
    "setFixedHeight": "height",
}
_BUILDERS = {"__init__", "setup_ui", "setupUi", "init_ui", "initUI", "_init_ui", "_setup_ui", "build"}
_REFRESH = {
    "refresh_theme",
    "_refresh_theme",
    "_apply_theme",
    "_apply_style",
    "_apply_styles",
    "_adjust_height_to_content",
    "_apply_agent_combo_style",
    "_apply_bottom_input_stack_style",
    "_update_style",
    "refresh_live",
}


def _target(node, aliases):
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _target(node.value, aliases)
        if base is not None:
            return base + (node.attr,)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr == "layout" and not node.args and not node.keywords:
            base = _target(node.func.value, aliases)
        elif (
            isinstance(node.func, ast.Name)
            and node.func.id in {"QVBoxLayout", "QHBoxLayout", "QGridLayout", "QStackedLayout", "QFormLayout"}
            and len(node.args) == 1
            and not node.keywords
        ):
            base = _target(node.args[0], aliases)
        else:
            return None
        if base is not None:
            return base + ("layout()",)
    return None


def _value(node):
    """支持字面值及只内插颜色常量的 QSS；不求值源码中的函数、属性描述符和表达式。"""
    if isinstance(node, ast.Constant) and type(node.value) in (str, int):
        return node.value
    if not isinstance(node, ast.JoinedStr):
        return None
    from .utils.design_tokens import Colors

    parts = []
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            parts.append(part.value)
            continue
        if not isinstance(part, ast.FormattedValue) or part.conversion != -1 or part.format_spec is not None:
            return None
        ref = part.value
        if not (
            isinstance(ref, ast.Attribute)
            and isinstance(ref.value, ast.Name)
            and ref.value.id == "Colors"
            and ref.attr.isupper()
        ):
            return None
        color = vars(Colors).get(ref.attr)
        if type(color) is not str:
            return None
        parts.append(color)
    return "".join(parts)


def _properties(method, receiver):
    """只追踪能静态定位到原控件的展示属性，不求值表达式或重跑构造。"""
    seen = defaultdict(int)
    aliases = {receiver: ()}
    parents = {}
    if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    # 只传播一次直接赋值的字面量。分支赋值、重复绑定和动态计算都交给控件自己的刷新方法。
    writes = Counter(
        n.id for n in ast.walk(method) if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))
    )
    literals = {}
    for stmt in method.body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if isinstance(call.func, ast.Name) and call.func.id == "install_hover_tooltip" and len(call.args) == 2:
                # 复用已安装的悬停过滤器。它从控件的 toolTip() 读文本，不能重复安装。
                path, setter, args = _target(call.args[0], aliases), "setToolTip", call.args[1:]
            elif not isinstance(call.func, ast.Attribute) or call.keywords:
                continue
            elif call.func.attr == "setObjectName" and isinstance(call.func.value, ast.Name) and len(call.args) == 1:
                # 局部变量不保存在 host 上。只允许在明确的父控件下按唯一名称重新定位。
                local, name = call.func.value.id, _value(call.args[0])
                if local in parents and isinstance(name, str) and name:
                    aliases[local] = parents[local] + (("child", name),)
                continue
            elif call.func.attr in _READERS:
                path, setter, args = _target(call.func.value, aliases), call.func.attr, call.args
            else:
                continue
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if isinstance(target, ast.Name):
                if writes[target.id] == 1 and (literal := _value(stmt.value)) is not None:
                    literals[target.id] = literal
                # 局部变量 layout = QVBoxLayout(host.card) 指向已有布局。
                binding = _target(stmt.value, aliases)
                parents.pop(target.id, None)
                if binding is None:
                    aliases.pop(target.id, None)
                    if isinstance(stmt.value, ast.Call) and stmt.value.args:
                        parent = _target(stmt.value.args[-1], aliases)
                        if parent is not None:
                            parents[target.id] = parent
                else:
                    aliases[target.id] = binding
                continue
            if (
                not isinstance(stmt.value, ast.Call)
                or not isinstance(stmt.value.func, ast.Name)
                or stmt.value.func.id not in {"QLabel", "QPushButton", "QCheckBox", "QRadioButton", "_ElidedLabel"}
                or not stmt.value.args
            ):
                continue
            path, setter, args = _target(target, aliases), "setText", stmt.value.args[:1]
        else:
            continue
        values = tuple(literals.get(arg.id) if isinstance(arg, ast.Name) else _value(arg) for arg in args)
        if path is None or not values or None in values:
            continue
        key = (path, setter)
        seen[key] += 1
        yield (*key, seen[key]), values


def _delta(change, receiver="self"):
    if receiver == "self" and change.name not in _BUILDERS:
        # 不能把点击、发送、异常等分支中的状态当作控件初始属性。
        if change.name not in vars(change.owner).get("live_ui_builders", ()):
            return
    before = dict(_properties(change.before, receiver))
    after = dict(_properties(change.after, receiver))
    for key in dict.fromkeys((*after, *before)):
        if before.get(key) != after.get(key):
            token = (change.owner, change.name, *key)
            yield key[0], key[1], before.get(key), after.get(key), token


def _restore_size(target, low, high, size):
    if not sip.isdeleted(target):
        target.setMinimumSize(low)
        target.setMaximumSize(high)
        target.resize(size)


def _restore_property(target, setter, old):
    if not sip.isdeleted(target):
        getattr(target, setter)(old)


def _text_label(widget):
    return isinstance(widget, QAbstractButton) or (
        isinstance(widget, QLabel) and widget.pixmap() is None and widget.movie() is None
    )


def _label_text(widget):
    # 省略标签实际显示的只是原文片段，不能拿片段做更新判断或恢复内容。
    from .widgets.elided_label import _ElidedLabel

    return widget._full_text if isinstance(widget, _ElidedLabel) else widget.text()


def _refresh_kwargs(fn, name, undo, signatures):
    """相同 Python 方法只绑定一次签名。每个实例仍单独取方法，装饰器和动态回调照常检查。"""
    key = None
    if inspect.ismethod(fn) and inspect.isfunction(func := fn.__func__) and not vars(func):
        key = (name, func, id(func.__code__), len(func.__defaults__ or ()), tuple(func.__kwdefaults__ or ()))
        if key in signatures:
            return signatures[key]
    try:
        signature = inspect.signature(fn)
        kwargs = {"undo": undo} if name == "refresh_live" and "undo" in signature.parameters else {}
        signature.bind(**kwargs)
    except TypeError, ValueError:
        return None
    if key is not None:
        signatures[key] = kwargs
    return kwargs


def _restore_presentation(widget, sizes, properties):
    # 只在回滚时装配逐属性清理栈。即使某个 setter 抛错，其余属性和尺寸也会逆序恢复。
    with ExitStack() as restore:
        restore.callback(_restore_size, widget, *sizes)
        for setter, value in properties:
            restore.callback(_restore_property, widget, setter, value)


def _remember_presentation(widget, undo):
    """自定义刷新可能中途抛错。保存当前显示状态，不写回任何可编辑的正文。"""
    sizes = widget.minimumSize(), widget.maximumSize(), widget.size()
    properties = []
    undo.callback(_restore_presentation, widget, sizes, properties)
    for setter in (
        "setStyleSheet",
        "setToolTip",
        "setWindowTitle",
        "setAccessibleName",
        "setAccessibleDescription",
        "setStatusTip",
        "setContentsMargins",
    ):
        properties.append((setter, getattr(widget, _READERS[setter])()))
    if _text_label(widget):
        properties.append(("setText", _label_text(widget)))
    if hasattr(widget, "placeholderText") and hasattr(widget, "setPlaceholderText"):
        properties.append(("setPlaceholderText", widget.placeholderText()))


def _apply(widget, path, setter, previous, args, token, undo):
    target = widget
    for part in path:
        if isinstance(target, (QWidget, QLayout)) and sip.isdeleted(target):
            return
        if isinstance(part, tuple):
            if not isinstance(target, QWidget):
                return
            matches = target.findChildren(QWidget, part[1], Qt.FindDirectChildrenOnly)
            if len(matches) != 1:
                return
            target = matches[0]
        elif part == "layout()" and isinstance(target, QWidget):
            target = target.layout()
        else:
            target = getattr(target, part, None)
        if target is None:
            return
    if not isinstance(target, (QWidget, QLayout)) or sip.isdeleted(target):
        return
    if setter == "setText" and (not _text_label(target) or vars(target).get("_hl_queries")):
        return
    read, write = getattr(target, _READERS[setter], None), getattr(target, setter, None)
    if not callable(read) or not callable(write):
        return
    current = _label_text(target) if setter == "setText" else read()
    # 标题、标签和按钮可能处于发送中或已展示了动态业务内容。
    if setter == "setText" and previous is None and current:
        return
    if previous and setter in {"setWindowTitle", "setToolTip", "setText"} and current != previous[0]:
        return
    size = setter.startswith(("setFixed", "setMinimum", "setMaximum")) and isinstance(target, QWidget)
    restore = _restore_size if size else _restore_property
    old = (target.minimumSize(), target.maximumSize(), target.size()) if size else (setter, current)
    # 还原在线新增又被撤销的语句。只存 Qt 值，不保存指向宿主或其他窗口的引用。
    defaults = vars(target).setdefault("_live_ui_defaults", {})
    if args is None and token not in defaults:
        return
    undo.callback(restore, target, *old)
    if args is None:
        original = defaults.pop(token)
        undo.callback(defaults.__setitem__, token, original)
        restore(target, *original)
    else:
        if previous is None and token not in defaults:
            defaults[token] = old
            undo.callback(defaults.pop, token, None)
        write(*args)


def _refresh_styles(widget, bindings, undo):
    """只调用显式声明的无参样式方法。目标必须是当前实例已经持有的子控件。"""
    for attr, method in bindings:
        target = vars(widget).get(attr)
        if not isinstance(target, QWidget) or sip.isdeleted(target) or not widget.isAncestorOf(target):
            continue
        style = getattr(widget, method)()
        if not isinstance(style, str):
            raise TypeError(f"{type(widget).__name__}.{method} 必须返回样式字符串")
        previous = target.styleSheet()
        if style != previous:
            undo.callback(_restore_property, target, "setStyleSheet", previous)
            target.setStyleSheet(style)


def _refresh_modules(widget, affected, undo, layout_plans=None):
    """按每个窗口实际装配的模块实例刷新，覆盖模块保持自己的实现。"""
    for module in tuple(vars(widget).get("_mounted_ui_modules", {}).values()):
        changes = affected.get(type(module), ())
        globals_changed = affected.get(type(module).__module__, ())
        if changes or globals_changed:
            from .widgets.live_row import refresh_rows

            refresh_rows(widget, module, (*changes, *globals_changed), undo)
        if not changes:
            continue
        for change in changes:
            if change.name == "build":
                from .widgets.live_layout import sync_layout

                sync_layout(widget, change, "host", undo, layout_plans)
                for delta in _delta(change, "host"):
                    _apply(widget, *delta, undo)
        refresh_live = getattr(module, "refresh_live", None)
        if callable(refresh_live):
            refresh_live(widget, undo=undo)
        widget.updateGeometry()
        widget.update()


def _watch_input_delivery(window):
    """核对窗口事件实际到达的控件。仅观察本窗口，不监听系统输入或记录坐标。"""
    from PyQt5.QtCore import QEvent, QObject

    handle = window.windowHandle()
    if handle is None:
        return
    probe = getattr(handle, "_reload_probe", None)
    if probe is not None:
        probe.seen.clear()
        return

    class Delivery(QObject):
        def __init__(self):
            super().__init__(handle)
            self.seen = set()
            self.target = None
            self.kind = None

        def eventFilter(self, obj, event):
            kind = event.type()
            if kind not in (QEvent.MouseButtonPress, QEvent.Wheel):
                return False
            if obj is self.target and kind == self.kind:
                self.finish(True)
            elif obj is handle and self.target is None and not sip.isdeleted(window):
                target = window.childAt(event.pos())
                if target is None or QApplication.activePopupWidget() or QWidget.mouseGrabber():
                    return False
                shell = getattr(window, "_shell_content", None)
                inside = shell is not None and (target is shell or shell.isAncestorOf(target))
                tag = ("content" if inside else "overlay", type(target).__name__, int(kind))
                if kind == QEvent.Wheel and tag in self.seen:
                    return False
                self.tag = tag
                self.target = target
                self.kind = kind
                target.installEventFilter(self)
                QTimer.singleShot(0, self.finish)
            return False

        def finish(self, delivered=False):
            target = self.target
            if target is None:
                return
            self.target = None
            if not sip.isdeleted(target):
                target.removeEventFilter(self)
                if self.tag not in self.seen or not delivered or not target.isEnabled():
                    logger.debug(
                        "[ReloadInput] pid={} area={} type={} event={} enabled={} delivered={}",
                        os.getpid(), *self.tag, target.isEnabled(), delivered,
                    )
                self.seen.add(self.tag)

    handle._reload_probe = Delivery()
    handle.installEventFilter(handle._reload_probe)


def schedule_input_check(window, plugin):
    """合并同一轮广播。等布局迁移或回滚结束再检查，不打断临时换父的拖动。"""
    if window is None or sip.isdeleted(window) or not window.isVisible():
        return
    if vars(window).get("_reload_input_pending"):
        return
    window._reload_input_pending = True

    def check():
        if sip.isdeleted(window):
            return
        window._reload_input_pending = False
        if not window.isVisible():
            return
        grab = QWidget.mouseGrabber()
        if grab is not None and grab.window() is window and not grab.isVisible():
            grab.releaseMouse()
            logger.warning(
                "[ReloadInput] pid={} {} 已释放隐藏控件的鼠标抓取 {}", os.getpid(), plugin, type(grab).__name__
            )
        trace_window_input(window, plugin)
        _watch_input_delivery(window)

    QTimer.singleShot(0, check)


def trace_window_input(window, stage):
    """仅记录类型和状态，区分模态、弹出菜单、鼠标抓取以及窗口内的遮罩。"""

    def kind(widget):
        return type(widget).__name__ if widget is not None else "-"

    def state(widget):
        if widget is None or sip.isdeleted(widget):
            return "-"
        return "".join((
            "V" if widget.isVisible() else "-",
            "E" if widget.isEnabled() else "-",
            "U" if widget.updatesEnabled() else "-",
            "T" if widget.testAttribute(Qt.WA_TransparentForMouseEvents) else "-",
            "N" if widget.windowHandle() is not None else "-",
        ))

    def hit(widget):
        if widget is None or sip.isdeleted(widget) or not widget.isVisible() or widget.window() is not window:
            return "-"
        pos = widget.mapTo(window, widget.rect().center())
        target = window.childAt(pos)
        result = f"{kind(target)}/{state(target)}"
        if QApplication.platformName() == "cocoa" and window.windowHandle() is not None:
            try:
                from qframelesswindow.utils.mac_utils import getNSWindow

                content = getNSWindow(int(window.winId())).contentView()
                local = (pos.x(), pos.y() if content.isFlipped() else content.bounds().size.height - pos.y())
                native = content.hitTest_(content.convertPoint_toView_(local, content.superview()))
                result += "/" + (str(native.className()) if native else "-")
                if native and native != content:
                    result += "(child)"
            except Exception:
                result += "/unknown"
        return result

    panel = getattr(window, "_tab_panel", None)
    chat = window.get_current_window()
    logger.debug(
        "[ReloadInput] pid={} stage={} enabled={} updates={} modal={} popup={} grab={} "
        "sidebar={} input={} shell={} splitter={} title={}",
        os.getpid(),
        stage,
        window.isEnabled(),
        window.updatesEnabled(),
        kind(QApplication.activeModalWidget()),
        kind(QApplication.activePopupWidget()),
        kind(QWidget.mouseGrabber()),
        hit(getattr(panel, "_history_search_btn", None)),
        hit(getattr(chat, "input_area", None)),
        state(getattr(window, "_shell_content", None)),
        state(getattr(window, "_splitter", None)),
        hit(getattr(getattr(window, "titleBar", None), "_sidebar_btn", None)),
    )


def suspend_customization(undo):
    """在操作原布局前临时交还控件。提交或回滚后再按新树的目标应用用户布局。"""
    from .ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry._instance
    if registry is not None:
        extension = registry.get_ui_module("desktop_customization")
        if extension is not None and callable(getattr(extension, "suspend", None)):
            resume = extension.suspend()
            if callable(resume):
                undo.callback(resume)
                undo.after_commit(resume)


def refresh(changes, undo):
    """源码更新后按实际类型刷新所有存活实例。控件可实现 refresh_live 处理结构性变化。"""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    if QThread.currentThread() is not app.thread():
        raise RuntimeError("界面更新必须在 Qt 主线程执行")
    from drifox_zero.live_instances import check_fields, count
    from .widgets.live_component import instance_plan, migrate, seed_fields, validate_widget

    suspend_customization(undo)
    affected = defaultdict(list)
    global_style = False
    for item in changes:
        previous = getattr(item, "previous_type", None)
        if isinstance(previous, type) and issubclass(previous, QWidget):
            affected[previous].append(item)
        elif isinstance(item.owner, type):
            affected[item.owner].append(item)
        elif item.owner is item.module:
            affected[item.module.__name__].append(item)
        if item.module.__name__.endswith((".design_tokens", ".theme_style", ".theme_mode", ".appearance")):
            global_style = True
    # 只有 ui_composition.mount 登记的模块需要按宿主查询。普通控件改动无需读取所有窗口的实例字典。
    widget_only = not global_style and all(
        isinstance(owner, type)
        and issubclass(owner, QWidget)
        and not owner.__module__.startswith(f"{__package__}.widgets.modules.")
        for owner in affected
    )
    targets = tuple(affected) if widget_only else ()
    by_type = defaultdict(list)
    for widget in app.allWidgets():
        if widget_only and not isinstance(widget, targets):
            continue
        if sip.isdeleted(widget) or vars(widget).get("_live_retired"):
            continue
        by_type[type(widget)].append(widget)
    # 仅在本轮复用源码分析。控件、信号、定时器及回滚动作始终按实例创建。
    layout_plans, timer_plans, signatures = {}, {}, {}
    plans = []
    for cls, instances in by_type.items():
        relevant = [item for base in cls.__mro__ for item in affected.get(base, ())]
        if not relevant and not (global_style and cls.__module__.startswith(f"{__package__}.")):
            continue
        defaults, changed, required = instance_plan(relevant)
        if defaults:
            for widget in instances:
                seed_fields(widget, defaults, undo)
        plans.append((cls, instances, relevant, changed, required))
    if not widget_only:
        for instances in by_type.values():
            for widget in instances:
                if not sip.isdeleted(widget):
                    _refresh_modules(widget, affected, undo, layout_plans)
    for cls, instances, relevant, changed, required in plans:
        styles = tuple(
            binding for base in cls.__mro__ if base in affected for binding in vars(base).get("live_ui_styles", ())
        )
        properties = [
            delta
            for item in relevant
            if isinstance(item.after, (ast.FunctionDef, ast.AsyncFunctionDef))
            for delta in _delta(item)
        ]
        methods = {item.name for item in relevant} & _REFRESH
        if hasattr(cls, "refresh_live"):
            methods = {"refresh_live"}
        if global_style and hasattr(cls, "refresh_theme"):
            methods.add("refresh_theme")
        method_names = sorted(methods)
        for widget in instances:
            if sip.isdeleted(widget):
                continue
            if relevant and migrate(widget, relevant, changed, undo, timer_plans):
                continue
            for item in relevant:
                if item.name in _BUILDERS:
                    from .widgets.live_layout import sync_layout

                    sync_layout(widget, item, "self", undo, layout_plans)
            captured = False
            for name in method_names:
                fn = getattr(widget, name, None)
                if not callable(fn) or inspect.iscoroutinefunction(fn):
                    continue
                kwargs = _refresh_kwargs(fn, name, undo, signatures)
                if kwargs is None:
                    continue
                if not captured:
                    _remember_presentation(widget, undo)
                    captured = True
                if name == "refresh_theme" and hasattr(widget, "_last_color_key"):
                    undo.callback(setattr, widget, "_last_color_key", widget._last_color_key)
                    widget._last_color_key = None
                fn(**kwargs)
                if sip.isdeleted(widget):
                    break
            if sip.isdeleted(widget):
                continue
            for delta in properties:
                _apply(widget, *delta, undo)
            _refresh_styles(widget, styles, undo)
            if relevant:
                check_fields(widget, required)
                validate_widget(widget)
                count(undo, "instances_checked")
            widget.updateGeometry()
            widget.update()
