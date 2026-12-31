"""在现有控件上应用安全的属性差异。跨窗口保留文档、信号、会话和输入法状态。"""

from __future__ import annotations

import ast
import inspect
import os
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import Qt, QThread, QTimer
from PyQt5.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QLabel,
    QLayout,
    QPushButton,
    QRadioButton,
    QWidget,
)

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
_LOCAL_LABELS = {"QLabel": QLabel, "QPushButton": QPushButton, "QRadioButton": QRadioButton, "QCheckBox": QCheckBox}
_BUILDERS = {
    "__init__",
    "setup_ui",
    "setupUi",
    "init_ui",
    "initUI",
    "_init_ui",
    "_setup_ui",
    "build",
    "build_ui",
    "_build_ui",
    "_build_base_ui",
    "_setup_content",
    "_build_toolbar",
}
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
        elif (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1) or (
            isinstance(stmt, ast.AnnAssign) and stmt.value is not None
        ):
            target = stmt.target if isinstance(stmt, ast.AnnAssign) else stmt.targets[0]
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
                            # 没有 objectName 的局部标签也可以按明确的父控件、原文字和实际类型定位。
                            call = stmt.value
                            if (
                                writes[target.id] == 1
                                and isinstance(call.func, ast.Name)
                                and call.func.id in _LOCAL_LABELS
                                and len(call.args) == 2
                                and not call.keywords
                            ):
                                arg = call.args[0]
                                text = literals.get(arg.id) if isinstance(arg, ast.Name) else _value(arg)
                                if isinstance(text, str) and text:
                                    path = parent + (("local", call.func.id, target.id),)
                                    yield (path, "setText", 1), (text,)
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


def _property_target(widget, path, previous, args):
    target = widget
    for part in path:
        if isinstance(target, (QWidget, QLayout)) and sip.isdeleted(target):
            return
        if isinstance(part, tuple):
            if not isinstance(target, QWidget):
                return
            if part[0] == "local":
                if not previous or not args:
                    return
                kind = _LOCAL_LABELS[part[1]]
                matches = [
                    child
                    for child in target.findChildren(kind, options=Qt.FindChildOption.FindDirectChildrenOnly)
                    if type(child) is kind and _text_label(child) and child.text() == previous[0]
                ]
            else:
                matches = target.findChildren(QWidget, part[1], Qt.FindChildOption.FindDirectChildrenOnly)
            if len(matches) != 1:
                return
            target = matches[0]
        elif part == "layout()" and isinstance(target, QWidget):
            target = target.layout()
        else:
            target = getattr(target, part, None)
        if target is None:
            return
    return target


def _apply_properties(widget, properties, undo):
    # 局部变量没有持久绑定。先按旧标题定位，再一起写入，避免交换文案时误匹配刚改过的控件。
    local = None
    for path, setter, previous, args, token in properties:
        if path and isinstance(path[-1], tuple) and path[-1][0] == "local":
            target = _property_target(widget, path, previous, args)
            if target is not None:
                if local is None:
                    local = {}
                local[target] = (previous, args, token) if target not in local else None
        else:
            _apply(widget, path, setter, previous, args, token, undo)
    if local:
        for target, change in local.items():
            if change:
                previous, args, token = change
                _apply(target, (), "setText", previous, args, token, undo)


def _apply(widget, path, setter, previous, args, token, undo):
    target = _property_target(widget, path, previous, args) if path else widget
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
    if isinstance(target, QWidget) and setter.startswith(("setFixed", "setMinimum", "setMaximum")):
        restore = _restore_size
        old = (target.minimumSize(), target.maximumSize(), target.size())
    else:
        restore = _restore_property
        old = (setter, current)
    # 还原在线新增又被撤销的语句。只存 Qt 值，不保存指向宿主或其他窗口的引用。
    defaults = vars(target).get("_live_ui_defaults", {})
    if args is None and token not in defaults:
        return
    undo.callback(restore, target, *old)
    if args is None:
        original = defaults.pop(token)
        undo.callback(defaults.__setitem__, token, original)
        restore(target, *original)
    else:
        if previous is None and token not in defaults:
            target.__dict__.setdefault("_live_ui_defaults", defaults)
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
                _apply_properties(widget, _delta(change, "host"), undo)
        refresh_live = getattr(module, "refresh_live", None)
        if callable(refresh_live):
            refresh_live(widget, undo=undo)
        widget.updateGeometry()
        widget.update()


def _restore_content_input(shell):
    """同步刷新三栏共同父控件的显隐，保留主窗、焦点和草稿，不重放点击。"""
    from PyQt5.QtWidgets import QLineEdit

    focus = QApplication.focusWidget()
    selection = None
    if isinstance(focus, QLineEdit) and focus.hasSelectedText():
        # QLineEdit 失焦会取消选区，同时保留反向选择的光标位置。
        start, end = focus.selectionStart(), focus.selectionEnd()
        selection = (end, start - end) if focus.cursorPosition() == start else (start, end - start)
    shell.hide()
    if sip.isdeleted(shell):
        return
    shell.show()
    if focus is not None and not sip.isdeleted(focus) and shell.isAncestorOf(focus) and focus.isVisible():
        focus.setFocus(Qt.OtherFocusReason)
        if selection:
            focus.setSelection(*selection)


def _watch_input_delivery(window):
    """仅在重载后跟踪当前窗口的投递，不截取或重放事件。"""
    from time import monotonic

    from PyQt5.QtCore import QEvent, QObject

    handle = window.windowHandle()
    shell = getattr(window, "_shell_content", None)
    if handle is None or shell is None or sip.isdeleted(shell):
        return
    old = getattr(handle, "_reload_probe", None)
    if old is not None:
        handle.removeEventFilter(old)
        if old.target is not None and not sip.isdeleted(old.target):
            old.target.removeEventFilter(old)
        old.deleteLater()

    class Delivery(QObject):
        def __init__(self):
            super().__init__(handle)
            self.target = None
            self.missed = None
            self.seen = set()

        def ready(self):
            return (
                not sip.isdeleted(window)
                and not sip.isdeleted(shell)
                and getattr(window, "_shell_content", None) is shell
                and shell.isVisible()
                and shell.isEnabled()
                and window.updatesEnabled()
                and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None
                and QWidget.mouseGrabber() is None
            )

        def eventFilter(self, obj, event):
            kind = event.type()
            if obj is self.target:
                if kind == self.kind:
                    self.finish(True)
                return False
            if obj is not handle:
                return False
            if kind in (QEvent.Hide, QEvent.WindowDeactivate):
                self.missed = None
                self.cancel()
            elif kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self.cancel()
                self.observe(event)
            elif kind == QEvent.Wheel and self.target is None:
                self.observe(event)
            elif self.target is not None and self.kind == QEvent.MouseButtonPress:
                if (
                    kind == QEvent.MouseMove
                    and (event.pos() - self.origin).manhattanLength() >= QApplication.startDragDistance()
                ):
                    self.cancel()
                elif kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                    # 仅计入在同一控件上按下和松开的点击，排除拖动、弹窗及布局移动。
                    if self.ready() and window.childAt(event.pos()) is self.target:
                        self.finish(False)
                    else:
                        self.cancel()
            return False

        def observe(self, event):
            if not self.ready():
                return
            target = window.childAt(event.pos())
            if target is None or not target.isEnabled() or not shell.isAncestorOf(target):
                return
            kind = event.type()
            tag = (type(target).__name__, "wheel" if kind == QEvent.Wheel else "press")
            if kind == QEvent.Wheel and tag in self.seen:
                return
            self.tag, self.kind, self.target = tag, kind, target
            self.origin = event.pos()
            target.installEventFilter(self)
            if kind == QEvent.Wheel:
                QTimer.singleShot(0, self.cancel_wheel)

        def cancel(self):
            if self.target is not None and not sip.isdeleted(self.target):
                self.target.removeEventFilter(self)
            self.target = None
            self.origin = None

        def cancel_wheel(self):
            if self.target is not None and self.kind == QEvent.Wheel:
                self.finish(False)

        def finish(self, delivered):
            target = self.target
            self.cancel()
            if self.tag not in self.seen or not delivered:
                logger.debug("[ReloadInput] pid={} type={} event={} delivered={}", os.getpid(), *self.tag, delivered)
                self.seen.add(self.tag)
            if delivered:
                self.missed = None
            elif self.kind == QEvent.MouseButtonPress and not sip.isdeleted(target):
                now = monotonic()
                address = int(sip.unwrapinstance(target))
                if self.missed and self.missed[0] != address and now - self.missed[1] < 5:
                    QTimer.singleShot(0, self.recover)
                self.missed = address, now

        def recover(self):
            if not self.missed or not self.ready() or QApplication.mouseButtons():
                return
            if getattr(handle, "_reload_probe", None) is not self:
                return
            self.stop()
            logger.warning("[ReloadInput] pid={} 不同内容控件连续未收到按下事件，恢复内容区", os.getpid())
            _restore_content_input(shell)

        def stop(self):
            if not sip.isdeleted(handle) and getattr(handle, "_reload_probe", None) is self:
                self.cancel()
                handle.removeEventFilter(self)
                del handle._reload_probe
                self.deleteLater()

    handle._reload_probe = Delivery()
    handle.installEventFilter(handle._reload_probe)
    # 一次重载最多尝试一次恢复，超过两分钟后不再干预普通交互。
    QTimer.singleShot(120_000, handle._reload_probe.stop)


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
        flags = []
        if not widget.isVisible():
            flags.append("hidden")
        if not widget.isEnabled():
            flags.append("disabled")
        if not widget.updatesEnabled():
            flags.append("updates-off")
        if widget.testAttribute(Qt.WA_TransparentForMouseEvents):
            flags.append("transparent")
        if widget.windowHandle() is not None:
            flags.append("native")
        return ",".join(flags) or "ready"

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


def _matching_widgets(app, targets):
    """单类更新让 Qt 在原生对象树里筛选，只把命中的控件带回 Python。"""
    if len(targets) != 1:
        # PyQt 的元组重载对父类和子类各返回一次匹配。同一实例不能重复迁移。
        for widget in app.allWidgets():
            if not targets or isinstance(widget, targets):
                yield widget
        return
    query = targets[0]
    for root in app.topLevelWidgets():
        # 有父窗口的对话框也会出现在 topLevelWidgets 里，随所属窗口遍历一次。
        if sip.isdeleted(root) or QWidget.parentWidget(root) is not None:
            continue
        if isinstance(root, targets):
            yield root
        yield from QWidget.findChildren(root, query)


def refresh(changes, undo):
    """源码更新后按实际类型刷新所有存活实例。控件可实现 refresh_live 处理结构性变化。"""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    if QThread.currentThread() is not app.thread():
        raise RuntimeError("界面更新必须在 Qt 主线程执行")
    from drifox_zero.live_instances import check_fields, count
    from .widgets.live_component import instance_plan, migrate, seed_fields, validate_widget

    affected = defaultdict(list)
    global_style = False
    invalidate_html = False
    for item in changes:
        previous = getattr(item, "previous_type", None)
        if isinstance(previous, type) and issubclass(previous, QWidget):
            affected[previous].append(item)
        elif isinstance(item.owner, type):
            affected[item.owner].append(item)
        elif item.owner is item.module and item.module.__name__.startswith(f"{__package__}.widgets.modules."):
            affected[item.module.__name__].append(item)
        if item.module.__name__.endswith((".design_tokens", ".theme_style", ".theme_mode", ".appearance")):
            global_style = True
        if item.module.__name__ in (
            f"{__package__}.widgets.card_render_core",
            f"{__package__}.widgets.render_helpers",
            f"{__package__}.widgets.card_markdown",
        ):
            invalidate_html = True
    if invalidate_html:
        # 未触及缓存入口本身时，辅助函数的修改也会改变相同文本的渲染结果。
        renderer = sys.modules.get(f"{__package__}.widgets.card_render_core")
        clear = vars(renderer).get("clear_global_render_cache") if renderer else None
        if callable(clear):
            undo.callback(clear)
            clear()
    # 普通模块函数已原位发布，不影响挂载行或全局主题时无需遍历整棵控件树。
    if not affected and not global_style:
        return
    suspend_customization(undo)
    from .contracts.ui_module import UIModule

    if not global_style and all(
        isinstance(owner, str)
        or (
            owner.__module__.startswith(f"{__package__}.widgets.modules.")
            and issubclass(owner, UIModule)
            and not issubclass(owner, QWidget)
        )
        for owner in affected
    ):
        # 工具栏、标题栏等仅改装配代码时，按窗口更新，不遍历全部会话的控件。
        from .widgets.ui_composition import mounted_hosts

        layout_plans = {}
        for host in mounted_hosts():
            if not sip.isdeleted(host) and not vars(host).get("_live_retired"):
                _refresh_modules(host, affected, undo, layout_plans)
        return
    # 只有 ui_composition.mount 登记的模块需要按宿主查询。普通控件改动无需读取所有窗口的实例字典。
    widget_only = not global_style and all(
        isinstance(owner, type)
        and issubclass(owner, QWidget)
        and not owner.__module__.startswith(f"{__package__}.widgets.modules.")
        for owner in affected
    )
    targets = tuple(affected) if widget_only else ()
    by_type = defaultdict(list)
    for widget in _matching_widgets(app, targets):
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
            managed_layout = False
            for item in relevant:
                if item.name in _BUILDERS:
                    if item.name in vars(item.owner).get("live_ui_managed_layouts", ()):
                        managed_layout = True
                        continue
                    from .widgets.live_layout import sync_layout

                    sync_layout(widget, item, "self", undo, layout_plans)
            if managed_layout and "refresh_live" not in methods:
                raise ValueError("已声明自行迁移布局，但缺少 refresh_live 方法")
            captured = False
            for name in method_names:
                fn = getattr(widget, name, None)
                if (
                    not callable(fn)
                    or inspect.iscoroutinefunction(fn)
                    or (kwargs := _refresh_kwargs(fn, name, undo, signatures)) is None
                ):
                    if managed_layout and name == "refresh_live":
                        raise ValueError("自行迁移布局需要可调用的同步 refresh_live 方法")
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
            _apply_properties(widget, properties, undo)
            _refresh_styles(widget, styles, undo)
            if relevant:
                check_fields(widget, required)
                validate_widget(widget)
                count(undo, "instances_checked")
            widget.updateGeometry()
            widget.update()
